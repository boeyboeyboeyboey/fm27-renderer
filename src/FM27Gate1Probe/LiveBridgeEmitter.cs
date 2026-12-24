using System;
using System.Diagnostics;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using FM.Match;
using FM.Match.Animation;
using FM.Match.Camera;
using SI.Match;
using SI.Marshalling;
using SIShared.Skinning;
using Unity.Collections;
using Unity.Cinemachine;
using Unity.Mathematics;
using UnityEngine;

namespace FM27Gate1Probe;

internal static unsafe class LiveBridgeEmitter
{
    private const string DebugLogPath = @"E:\Projects\fm27-renderer\recordings\live_bridge_debug.log";

    private static MemoryMappedFile _mmf;
    private static MemoryMappedViewAccessor _accessor;
    private static byte* _basePtr;
    private static byte* _stagingSlot;

    private static bool _initialized;
    private static bool _streamingEnabled = true;

    internal static bool IsInitialized => _initialized;
    internal static bool IsMatchStreaming => _initialized && _streamingEnabled && _hasPendingFrame;
    private static ulong _sessionId;
    private static uint _matchGeneration;
    private static ulong _metaSeq;
    private static ulong _frameSeq;
    private static uint _droppedOrSkipped;

    private static IntPtr _currentSetupPtr;
    private static Camera _cachedMainCamera;
    private static Ball _cachedBall;
    private static int _cameraFindCooldown;

    private static bool _hasPendingFrame;
    private static bool _hasPrevBall;
    private static bool _loggedBallDiag;
    private static float _prevBallMatchTime;
    private static Vector3 _prevBallPos;

    private static float _pitchHalfLen = 52.5f;
    private static float _pitchHalfWid = 34.0f;
    private static readonly byte[] _cachedKind = new byte[LiveBridgeSchema.MaxEntities];
    private static readonly bool[] _cachedHumanoid86 = new bool[LiveBridgeSchema.MaxEntities];

    private static readonly long TickFreqUs = Stopwatch.Frequency;

    internal static void Initialize()
    {
        if (_initialized)
            return;

        LiveBridgeSchema.ValidateLayout();

        _mmf = MemoryMappedFile.CreateOrOpen(
            LiveBridgeSchema.MapName,
            LiveBridgeSchema.TotalBytes,
            MemoryMappedFileAccess.ReadWrite);
        _accessor = _mmf.CreateViewAccessor(0, LiveBridgeSchema.TotalBytes, MemoryMappedFileAccess.ReadWrite);
        _accessor.SafeMemoryMappedViewHandle.AcquirePointer(ref _basePtr);
        _basePtr += _accessor.PointerOffset;

        _stagingSlot = (byte*)Marshal.AllocHGlobal(LiveBridgeSchema.SlotBytes);
        Unsafe.InitBlockUnaligned(_basePtr, 0, LiveBridgeSchema.TotalBytes);
        Unsafe.InitBlockUnaligned(_stagingSlot, 0, LiveBridgeSchema.SlotBytes);

        uint pid = (uint)Environment.ProcessId;
        _sessionId = ((ulong)DateTime.UtcNow.Ticks << 16) ^ pid;
        if (_sessionId == 0)
            _sessionId = 1;

        _matchGeneration = 0;
        _metaSeq = 0;
        _frameSeq = 0;
        _droppedOrSkipped = 0;
        _hasPendingFrame = false;
        _hasPrevBall = false;
        _loggedBallDiag = false;
        _currentSetupPtr = IntPtr.Zero;
        _cachedMainCamera = null;
        _cachedBall = null;
        _streamingEnabled = true;

        var hdr = (GlobalHeader*)_basePtr;
        hdr->Version = LiveBridgeSchema.SchemaVersion;
        hdr->HeaderBytes = LiveBridgeSchema.HeaderBytes;
        hdr->MetaOffset = LiveBridgeSchema.MetaOffset;
        hdr->MetaBytes = LiveBridgeSchema.MetaBytes;
        hdr->RingOffset = LiveBridgeSchema.RingOffset;
        hdr->SlotBytes = LiveBridgeSchema.SlotBytes;
        hdr->RingSlotCount = LiveBridgeSchema.RingSlotCount;
        hdr->MaxEntities = LiveBridgeSchema.MaxEntities;
        hdr->BoneCount = LiveBridgeSchema.BoneCount;
        hdr->WriterPid = pid;
        hdr->SessionId = _sessionId;
        hdr->MatchGeneration = 0;
        hdr->StreamFlags = (uint)LiveStreamFlags.StreamingEnabled;
        hdr->WriteSeq = 0;
        hdr->LatestSlotIndex = 0;
        hdr->DroppedOrSkippedFrames = 0;
        hdr->LastHeartbeatMs = Environment.TickCount64;
        hdr->TotalBytes = LiveBridgeSchema.TotalBytes;
        Thread.MemoryBarrier();
        Volatile.Write(ref hdr->Magic, LiveBridgeSchema.MagicValue);
        Thread.MemoryBarrier();

        _initialized = true;
        string initMsg = $"[LiveBridge] Initialized MMF '{LiveBridgeSchema.MapName}' ({LiveBridgeSchema.TotalBytes}B, 8 slots x {LiveBridgeSchema.SlotBytes}B). Streaming=ON (F11 to toggle).";
        Plugin.PluginLog?.LogInfo(initMsg);
        LogTrace(initMsg);
    }

    private static void LogTrace(string msg)
    {
        try
        {
            string dir = Path.GetDirectoryName(DebugLogPath);
            if (!string.IsNullOrEmpty(dir))
                Directory.CreateDirectory(dir);
            File.AppendAllText(DebugLogPath, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss.fff} {msg}{Environment.NewLine}");
        }
        catch
        {
        }
    }

    internal static void Dispose()
    {
        if (!_initialized)
            return;

        LogTrace("Dispose()");

        try
        {
            if (_basePtr != null)
            {
                var hdr = (GlobalHeader*)_basePtr;
                Volatile.Write(ref hdr->StreamFlags, 0u);
                Volatile.Write(ref hdr->LastHeartbeatMs, Environment.TickCount64);
                Thread.MemoryBarrier();
            }
        }
        catch (Exception ex)
        {
            Plugin.LogRateLimited("LiveBridge.DisposeHeader", ex);
        }
        finally
        {
            _initialized = false;
            _hasPendingFrame = false;

            if (_basePtr != null && _accessor != null)
            {
                _accessor.SafeMemoryMappedViewHandle.ReleasePointer();
                _basePtr = null;
            }
            _accessor?.Dispose();
            _accessor = null;
            _mmf?.Dispose();
            _mmf = null;

            if (_stagingSlot != null)
            {
                Marshal.FreeHGlobal((IntPtr)_stagingSlot);
                _stagingSlot = null;
            }
        }
    }

    internal static void ToggleStreaming()
    {
        _streamingEnabled = !_streamingEnabled;
        if (!_streamingEnabled)
            _hasPendingFrame = false;

        if (_initialized && _basePtr != null)
        {
            var hdr = (GlobalHeader*)_basePtr;
            uint flags = Volatile.Read(ref hdr->StreamFlags);
            if (_streamingEnabled)
                flags |= (uint)LiveStreamFlags.StreamingEnabled;
            else
                flags &= ~(uint)LiveStreamFlags.StreamingEnabled;
            Volatile.Write(ref hdr->StreamFlags, flags);
            Volatile.Write(ref hdr->LastHeartbeatMs, Environment.TickCount64);
        }

        Plugin.PluginLog?.LogInfo($"[LiveBridge] Live streaming {(_streamingEnabled ? "ENABLED" : "PAUSED")}.");
        LogTrace($"ToggleStreaming -> {_streamingEnabled}");
    }

    internal static string GetStatusSummary()
    {
        if (!_initialized || _basePtr == null)
            return "uninitialized";
        var hdr = (GlobalHeader*)_basePtr;
        return $"enabled={_streamingEnabled} gen={_matchGeneration} writeSeq={_frameSeq} latestSlot={hdr->LatestSlotIndex} skipped={_droppedOrSkipped}";
    }

    internal static void OnMatchShutdown()
    {
        LogTrace($"OnMatchShutdown (writeSeq={_frameSeq})");
        if (_hasPendingFrame)
            FlushPendingWithFallbackCamera();

        _hasPendingFrame = false;
        _hasPrevBall = false;
        _loggedBallDiag = false;
        _currentSetupPtr = IntPtr.Zero;
        _cachedMainCamera = null;
        _cachedBall = null;
        _cameraFindCooldown = 0;
        Array.Clear(_cachedKind, 0, _cachedKind.Length);
        Array.Clear(_cachedHumanoid86, 0, _cachedHumanoid86.Length);

        if (_initialized && _basePtr != null)
        {
            var hdr = (GlobalHeader*)_basePtr;
            uint flags = _streamingEnabled ? (uint)LiveStreamFlags.StreamingEnabled : 0u;
            Volatile.Write(ref hdr->StreamFlags, flags);
            Volatile.Write(ref hdr->LastHeartbeatMs, Environment.TickCount64);
        }
    }

    internal static void OnAnimationUpdated(Match3DAnimation anim)
    {
        if (anim == null)
            return;

        var animState = anim.m_animationState;
        var setup = anim.m_setup;
        var frame = anim.m_currentFrame;
        if (animState == null || setup == null || frame == null)
            return;
        if (!animState.WorldTransforms.IsCreated || !animState.BoneTransforms.IsCreated)
            return;
        if (animState.BoneCount < 86)
            return;

        if (!_initialized)
            Initialize();

        if (!_initialized || _basePtr == null)
            return;

        if (setup.Pointer != _currentSetupPtr)
        {
            WriteMatchMetadata(anim, animState, setup);
        }

        if (!_streamingEnabled)
        {
            var hdr = (GlobalHeader*)_basePtr;
            Volatile.Write(ref hdr->LastHeartbeatMs, Environment.TickCount64);
            return;
        }

        if (_hasPendingFrame)
        {
            FlushPendingWithFallbackCamera();
        }

        StageCurrentFrame(anim, animState, setup, frame);
    }

    internal static void OnCinemachineLateUpdate(CinemachineBrain brain)
    {
        if (!_initialized || _basePtr == null || !_streamingEnabled || !_hasPendingFrame)
            return;

        Camera cam = brain != null && brain.OutputCamera != null ? brain.OutputCamera : ResolveFallbackCamera();
        var slot = (FrameSlot*)_stagingSlot;
        if (TryWriteCamera(cam, ref slot->Camera))
        {
            slot->FrameFlags |= (uint)LiveFrameFlags.CameraValid;
            if (brain != null && brain.OutputCamera != null)
                slot->FrameFlags |= (uint)LiveFrameFlags.CameraFromCinemachine;
        }

        if (_cachedBall != null && _cachedBall.transform != null)
        {
            Vector3 bPos = _cachedBall.transform.position;
            Quaternion bRot = _cachedBall.transform.rotation;
            if (IsFinite3(bPos.x, bPos.y, bPos.z) && IsFinite4(bRot.x, bRot.y, bRot.z, bRot.w))
            {
                slot->Ball.Pos[0] = bPos.x;
                slot->Ball.Pos[1] = bPos.y;
                slot->Ball.Pos[2] = bPos.z;
                slot->Ball.Rot[0] = bRot.x;
                slot->Ball.Rot[1] = bRot.y;
                slot->Ball.Rot[2] = bRot.z;
                slot->Ball.Rot[3] = bRot.w;
                slot->FrameFlags |= (uint)LiveFrameFlags.BallValid;
            }
        }

        PublishStagedSlot();
    }

    private static void FlushPendingWithFallbackCamera()
    {
        if (!_hasPendingFrame || !_initialized || _basePtr == null)
            return;

        Camera cam = ResolveFallbackCamera();
        var slot = (FrameSlot*)_stagingSlot;
        if (TryWriteCamera(cam, ref slot->Camera))
            slot->FrameFlags |= (uint)LiveFrameFlags.CameraValid;

        PublishStagedSlot();
    }

    private static Camera ResolveFallbackCamera()
    {
        if (_cachedMainCamera != null)
            return _cachedMainCamera;

        if (_cameraFindCooldown > 0)
        {
            _cameraFindCooldown--;
            return null;
        }

        _cameraFindCooldown = 60;
        var camDir = UnityEngine.Object.FindObjectOfType<CameraDirectorComponent>();
        if (camDir != null && camDir.m_mainMatchCamera != null)
            _cachedMainCamera = camDir.m_mainMatchCamera;
        return _cachedMainCamera;
    }

    /// <summary>Temperature and place of the match, for how much players sweat. A match must not fail without them.</summary>
    internal static bool TryReadClimate(MatchSetup setup, out float temperatureC, out float latitude, out float longitude)
    {
        temperatureC = latitude = longitude = 0f;
        try
        {
            temperatureC = setup.MatchLightingAndWeatherSetup.temperature;
            var location = setup.MatchStadiumLocationSetup;
            latitude = location.latitude;
            longitude = location.longitude;
            return true;
        }
        catch (Exception ex)
        {
            Plugin.PluginLog?.LogWarning($"[LiveBridge] No climate from the game: {ex.Message}");
            return false;
        }
    }

    private static void WriteMatchMetadata(Match3DAnimation anim, CustomAnimationState animState, MatchSetup setup)
    {
        _currentSetupPtr = setup.Pointer;
        _cachedMainCamera = null;
        _cachedBall = anim.m_scene != null ? anim.m_scene.Ball : null;
        _cameraFindCooldown = 0;
        _hasPrevBall = false;
        _loggedBallDiag = false;
        _matchGeneration++;

        var camDir = UnityEngine.Object.FindObjectOfType<CameraDirectorComponent>();
        if (camDir != null && camDir.m_mainMatchCamera != null)
            _cachedMainCamera = camDir.m_mainMatchCamera;

        var pitch = setup.Stadium.pitchSetupInfo;
        var weather = setup.MatchLightingAndWeatherSetup;
        var scene = anim.m_scene;

        _pitchHalfLen = pitch.pitchLength > 10f ? pitch.pitchLength * 0.5f : 52.5f;
        _pitchHalfWid = pitch.pitchWidth > 10f ? pitch.pitchWidth * 0.5f : 34.0f;

        var meta = (MatchMetaBlock*)(_basePtr + LiveBridgeSchema.MetaOffset);
        _metaSeq++;
        ulong oddMeta = 2UL * _metaSeq - 1UL;
        ulong evenMeta = 2UL * _metaSeq;
        LogTrace($"WriteMatchMetadata start gen={_matchGeneration} boneCount={animState.BoneCount} entCount={animState.EntityCount}");
        Volatile.Write(ref meta->MetaSeq, oddMeta);
        Thread.MemoryBarrier();

        try
        {
            Unsafe.InitBlockUnaligned((byte*)meta + 8, 0, LiveBridgeSchema.MetaBytes - 8);

            meta->MatchGeneration = _matchGeneration;
            meta->PitchLength = pitch.pitchLength;
            meta->PitchWidth = pitch.pitchWidth;
            meta->WetnessStrength = pitch.wetnessStrength;
            meta->FogDensity = weather.fogDensity;
            meta->WindStrength = weather.windStrength;
            meta->TimeOfDay = weather.time;
            meta->WeatherDay = weather.day;
            meta->PitchPattern = pitch.pitchPattern;
            meta->PitchConditionRating = pitch.pitchConditionRating;
            meta->PitchRatingValid = 1u;
            meta->PrecipitationType = MapPrecipitationType(weather.precipitationType.ToString(), weather.precipitationIntensity);
            meta->PrecipitationIntensity = Math.Clamp(weather.precipitationIntensity, 0f, 1f);
            meta->StadiumId = unchecked((int)setup.Stadium.stadiumSetupInfo.stadiumID);
            if (TryReadClimate(setup, out meta->TemperatureC, out meta->StadiumLatitude, out meta->StadiumLongitude))
            {
                meta->ClimateValid = 1u;
                Plugin.PluginLog?.LogInfo($"[LiveBridge] Climate: {meta->TemperatureC:F1} C, lat {meta->StadiumLatitude:F2}, lon {meta->StadiumLongitude:F2}, day {weather.day}, wind {weather.windStrength:F2}");
            }

            if (scene?.HomeTeam != null)
            {
                var tk = scene.HomeTeam.m_teamKit;
                meta->HomeTeamId = unchecked((int)tk.teamID);
                meta->HomeOutfieldKitType = (sbyte)tk.kitType;
                meta->HomeGoalkeeperKitType = (sbyte)tk.kitType;
                WriteKitBlock(tk.playerKit, &meta->HomeOutfield);
                WriteKitBlock(tk.goalKeeperKit, &meta->HomeGoalkeeper);
            }
            if (scene?.AwayTeam != null)
            {
                var tk = scene.AwayTeam.m_teamKit;
                meta->AwayTeamId = unchecked((int)tk.teamID);
                meta->AwayOutfieldKitType = (sbyte)tk.kitType;
                meta->AwayGoalkeeperKitType = (sbyte)tk.kitType;
                WriteKitBlock(tk.playerKit, &meta->AwayOutfield);
                WriteKitBlock(tk.goalKeeperKit, &meta->AwayGoalkeeper);
            }

            for (int b = 0; b < LiveBridgeSchema.BoneCount; b++)
                meta->BoneIndices[b] = LiveBridgeSchema.BoneIndices35[b];

            var parentArr = animState.m_parentBoneIndices;
            var heightArr = animState.HeightScales;
            int boneCount = animState.BoneCount;
            int entSetupLen = setup.Entities != null ? setup.Entities.Length : 0;
            int descCount = Math.Min(LiveBridgeSchema.MaxEntities, entSetupLen);
            meta->EntityDescriptorCount = (uint)descCount;

            Array.Clear(_cachedKind, 0, _cachedKind.Length);
            Array.Clear(_cachedHumanoid86, 0, _cachedHumanoid86.Length);

            for (int i = 0; i < descCount; i++)
            {
                MatchEntitySetup ent = setup.Entities[i];
                byte kindCode = MapEntityKind(ent.kind);
                bool humanoid86 = IsHumanoid86Entity(i, kindCode, boneCount, parentArr);
                _cachedKind[i] = kindCode;
                _cachedHumanoid86[i] = humanoid86;

                var desc = (EntityDescriptor*)(meta->EntitiesRaw + i * LiveBridgeSchema.EntityDescriptorBytes);
                desc->EntityIndex = i;
                desc->UniqueId = ent.uniqueID;
                desc->TeamIndex = ent.teamIndex;
                desc->ShirtNumber = ent.shirtNumber;
                desc->Kind = kindCode;

                byte flags = 0;
                if (ent.isWearingGoalKeeperKit.value != 0)
                    flags |= (byte)LiveEntityDescFlags.IsGoalkeeper;
                if (ent.isMale.value != 0)
                    flags |= (byte)LiveEntityDescFlags.IsMale;
                if (humanoid86)
                    flags |= (byte)LiveEntityDescFlags.IsHumanoid86;
                desc->Flags = flags;

                desc->HeightMetres = ent.heightMetres;
                desc->HeightScale = (heightArr.IsCreated && i < heightArr.Length) ? heightArr[i] : 1.0f;
                desc->WeightKilograms = ent.weightKilograms;
                WriteBlittableUtf8(ent.shirtName, desc->ShirtNameUtf8, 40);

                var app = (EntityAppearance*)(meta->EntityAppearancesRaw + i * LiveBridgeSchema.EntityAppearanceBytes);
                WriteEntityAppearance(ent, app);
            }
        }
        finally
        {
            Thread.MemoryBarrier();
            Volatile.Write(ref meta->MetaSeq, evenMeta);
        }

        var hdr = (GlobalHeader*)_basePtr;
        Volatile.Write(ref hdr->MatchGeneration, _matchGeneration);
        uint sFlags = Volatile.Read(ref hdr->StreamFlags) | (uint)LiveStreamFlags.MatchActive;
        Volatile.Write(ref hdr->StreamFlags, sFlags);
        Volatile.Write(ref hdr->LastHeartbeatMs, Environment.TickCount64);
        LogTrace($"WriteMatchMetadata done gen={_matchGeneration} descCount={meta->EntityDescriptorCount}");
    }

    private static bool IsHumanoid86Entity(int entityIdx, byte kindCode, int boneCount, NativeArray<int> parentArr)
    {
        if (kindCode == (byte)LiveEntityKindCode.Manager)
            return false;
        if (boneCount < 86 || !parentArr.IsCreated)
            return false;
        int start = entityIdx * boneCount;
        if (start + boneCount > parentArr.Length)
            return false;
        if (parentArr[start] != -1)
            return false;
        for (int b = 1; b < 86; b++)
        {
            int p = parentArr[start + b];
            if (p < 0 || p >= b)
                return false;
        }
        return boneCount == 86 || parentArr[start + 86] == -1;
    }

    private static byte MapEntityKind(EntityKind kind)
    {
        return kind switch
        {
            EntityKind.Player => (byte)LiveEntityKindCode.Player,
            EntityKind.Referee => (byte)LiveEntityKindCode.Referee,
            EntityKind.AssistantReferee => (byte)LiveEntityKindCode.AssistantReferee,
            EntityKind.Manager => (byte)LiveEntityKindCode.Manager,
            EntityKind.Unused => (byte)LiveEntityKindCode.Unknown,
            _ => (byte)LiveEntityKindCode.Other,
        };
    }

    private static void WriteEntityAppearance(MatchEntitySetup ent, EntityAppearance* app)
    {
        app->SkinTone = 255;
        app->SkinToneIndex = -1;
        app->Ethnicity = 255;
        app->BodyType = 0;
        app->GenderIndex = -1;
        app->Age = -1;
        app->HairLength = 255;
        app->HairIndex = -1;
        app->FacialHairLength = 255;
        app->FacialHairIndex = -1;
        app->FaceDetailIndex = -1;

        try
        {
            byte flags = (byte)LiveEntityAppearanceFlags.HasAppearanceData;
            if (ent.isRegenerated.value != 0)
                flags |= (byte)LiveEntityAppearanceFlags.IsRegenerated;
            if (ent.isWearingHeadBandage.value != 0)
                flags |= (byte)LiveEntityAppearanceFlags.IsWearingHeadBandage;
            if (ent.isWearingFaceMask.value != 0)
                flags |= (byte)LiveEntityAppearanceFlags.IsWearingFaceMask;
            if (ent.isWearingHijab.value != 0)
                flags |= (byte)LiveEntityAppearanceFlags.IsWearingHijab;
            app->AppearanceFlags = flags;

            int skinRaw = (int)ent.skinTone;
            app->SkinTone = (skinRaw >= 0 && skinRaw < 20) ? (byte)skinRaw : (byte)255;

            Color hc = ent.hairColour;
            app->HairColorRgb[0] = (byte)Math.Clamp((int)MathF.Round(hc.r * 255f), 0, 255);
            app->HairColorRgb[1] = (byte)Math.Clamp((int)MathF.Round(hc.g * 255f), 0, 255);
            app->HairColorRgb[2] = (byte)Math.Clamp((int)MathF.Round(hc.b * 255f), 0, 255);

            AppearanceData ad = ent.appearanceData;
            app->SkinToneIndex = ad.SkinToneIndex;
            int ethRaw = (int)ad.Ethnicity;
            app->Ethnicity = (ethRaw >= 0 && ethRaw < 11) ? (byte)ethRaw : (byte)255;
            int bodyRaw = (int)ad.BodyType;
            app->BodyType = (bodyRaw >= 0 && bodyRaw <= 5) ? (byte)bodyRaw : (byte)0;
            app->GenderIndex = ad.GenderIndex;
            app->Age = ad.Age;

            int hairLenRaw = (int)ad.HairLength;
            app->HairLength = (hairLenRaw >= 0 && hairLenRaw < 4) ? (byte)hairLenRaw : (byte)255;
            app->HairIndex = ad.HairIndex;
            app->HairColorHsb[0] = ad.HairColourH;
            app->HairColorHsb[1] = ad.HairColourS;
            app->HairColorHsb[2] = ad.HairColourB;

            int facialLenRaw = (int)ad.FacialHairLength;
            app->FacialHairLength = (facialLenRaw >= 0 && facialLenRaw < 4) ? (byte)facialLenRaw : (byte)255;
            app->FacialHairIndex = ad.FacialHairIndex;
            app->FacialHairColorHsb[0] = ad.FacialHairColourH;
            app->FacialHairColorHsb[1] = ad.FacialHairColourS;
            app->FacialHairColorHsb[2] = ad.FacialHairColourB;

            app->EyeColorHsb[0] = ad.EyeColourH;
            app->EyeColorHsb[1] = ad.EyeColourS;
            app->EyeColorHsb[2] = ad.EyeColourB;
            app->FaceDetailIndex = ad.FaceDetailIndex;
            app->WeightMorph = float.IsFinite(ad.WeightMorph) ? ad.WeightMorph : 0f;
            app->AgeMorph = float.IsFinite(ad.AgeMorph) ? ad.AgeMorph : 0f;
        }
        catch (Exception ex)
        {
            LogTrace($"WriteEntityAppearance fallback for uid={ent.uniqueID}: {ex.Message}");
        }
    }

    private static void WriteKitBlock(PlayerKitSetup pk, KitColorsBlock* dst)
    {
        WriteRgba(pk.shirtBackgroundColor, dst->ShirtBg);
        WriteRgba(pk.shirtForegroundColor, dst->ShirtFg);
        WriteRgba(pk.shirtNumberColor, dst->ShirtNumber);
        WriteRgba(pk.shortsBackgroundColor, dst->ShortsBg);
        WriteRgba(pk.socksBackgroundColor, dst->SocksBg);
    }

    private static void WriteRgba(Color c, float* dst)
    {
        dst[0] = c.r;
        dst[1] = c.g;
        dst[2] = c.b;
        dst[3] = c.a;
    }

    private static void WriteBlittableUtf8(BlittableString bs, byte* dst, int capacity)
    {
        if (bs.c_string == IntPtr.Zero || capacity <= 1)
            return;
        string str = Marshal.PtrToStringUTF8(bs.c_string);
        if (string.IsNullOrEmpty(str))
            return;
        fixed (char* chars = str)
        {
            Encoding.UTF8.GetEncoder().Convert(
                chars,
                str.Length,
                dst,
                capacity - 1,
                true,
                out _,
                out int written,
                out _);
            dst[written] = 0;
        }
    }

    private static void StageCurrentFrame(
        Match3DAnimation anim,
        CustomAnimationState animState,
        MatchSetup setup,
        MatchFrame frame)
    {
        Unsafe.InitBlockUnaligned(_stagingSlot, 0, LiveBridgeSchema.SlotBytes);
        var slot = (FrameSlot*)_stagingSlot;

        long ts = Stopwatch.GetTimestamp();
        long nowUs = (ts / TickFreqUs) * 1_000_000L + ((ts % TickFreqUs) * 1_000_000L) / TickFreqUs;
        float matchTime = frame._CurrentTime_k__BackingField;

        var controller = setup.MatchPlaybackController;
        var match = controller != null ? controller.m_match : null;

        int playbackMode = (int)frame._CurrentPlaybackMode_k__BackingField;
        bool isReplay = (playbackMode == 1 || playbackMode == 2 || playbackMode == 5 || playbackMode == 6) ||
                        (controller != null && controller._IsPkmReplay_k__BackingField);
        bool isPaused = (controller != null && controller._IsPausedLocally_k__BackingField) || playbackMode == 5;
        bool isTactics = match != null && match._IsInTacticsMode_k__BackingField;
        bool isCutscene = false;

        slot->TimestampUs = nowUs;
        slot->MatchGeneration = _matchGeneration;
        slot->MatchTime = matchTime;
        slot->TimeSlice = frame._CurrentTimeSlice_k__BackingField;
        slot->ClockMinutes = frame._ClockMinutes_k__BackingField;
        slot->ClockSeconds = frame._ClockSeconds_k__BackingField;
        slot->InjuryTime = frame._InjuryTime_k__BackingField;
        slot->MatchPeriod = match != null ? (int)match._MatchPeriod_k__BackingField : -1;
        slot->MatchStateFlags = (int)frame._MatchStateFlags_k__BackingField;
        slot->PlaybackMode = playbackMode;
        slot->PlaybackSpeed = frame._CurrentPlaybackSpeed_k__BackingField;
        slot->HomeGoals = frame._HomeGoals_k__BackingField;
        slot->AwayGoals = frame._AwayGoals_k__BackingField;

        uint frameFlags = 0;
        if (isPaused) frameFlags |= (uint)LiveFrameFlags.IsPaused;
        if (isReplay) frameFlags |= (uint)LiveFrameFlags.IsReplay;
        if (isTactics) frameFlags |= (uint)LiveFrameFlags.IsInTacticsMode;
        if (isCutscene) frameFlags |= (uint)LiveFrameFlags.IsCutscenePlaying;

        var (ballValid, ballPos, ballRot) = ReadBallTransform(anim, controller);
        if (ballValid && IsFinite3(ballPos.x, ballPos.y, ballPos.z) && IsFinite4(ballRot.x, ballRot.y, ballRot.z, ballRot.w))
        {
            frameFlags |= (uint)LiveFrameFlags.BallValid;
            slot->Ball.Pos[0] = ballPos.x;
            slot->Ball.Pos[1] = ballPos.y;
            slot->Ball.Pos[2] = ballPos.z;
            slot->Ball.Rot[0] = ballRot.x;
            slot->Ball.Rot[1] = ballRot.y;
            slot->Ball.Rot[2] = ballRot.z;
            slot->Ball.Rot[3] = ballRot.w;
        }

        var worldArr = animState.WorldTransforms;
        var boneArr = animState.BoneTransforms;
        int worldCount = worldArr.IsCreated ? worldArr.Length : 0;
        int boneFloat4Count = boneArr.IsCreated ? boneArr.Length : 0;
        int boneCount = animState.BoneCount;
        int strideFloat4 = boneCount * 2;
        float* bonePtr = (boneFloat4Count > 0 && boneArr.m_Buffer != null) ? (float*)boneArr.m_Buffer : null;

        int maxEnt = Math.Min(LiveBridgeSchema.MaxEntities, Math.Min(animState.EntityCount, worldCount));
        ushort activeCount = 0;
        ulong activeMask = 0;
        ulong onPitchMask = 0;
        float boundX = _pitchHalfWid + 3.0f;
        float boundZ = _pitchHalfLen + 3.0f;

        if (bonePtr != null)
        {
            for (int e = 0; e < maxEnt; e++)
            {
                byte kind = _cachedKind[e];
                bool isPlayer = kind == (byte)LiveEntityKindCode.Player;
                bool isOfficial = kind == (byte)LiveEntityKindCode.Referee || kind == (byte)LiveEntityKindCode.AssistantReferee;
                if ((!isPlayer && !isOfficial) || !_cachedHumanoid86[e])
                    continue;
                if ((e + 1) * strideFloat4 > boneFloat4Count)
                    continue;

                RigidTransform rt = worldArr[e];
                if (!IsFinite3(rt.pos.x, rt.pos.y, rt.pos.z) ||
                    !IsFinite4(rt.rot.value.x, rt.rot.value.y, rt.rot.value.z, rt.rot.value.w))
                {
                    _droppedOrSkipped++;
                    continue;
                }

                var entDst = (EntityFrame*)(slot->EntitiesRaw + e * LiveBridgeSchema.EntityFrameBytes);
                entDst->RootPos[0] = rt.pos.x;
                entDst->RootPos[1] = rt.pos.y;
                entDst->RootPos[2] = rt.pos.z;
                entDst->RootRot[0] = rt.rot.value.x;
                entDst->RootRot[1] = rt.rot.value.y;
                entDst->RootRot[2] = rt.rot.value.z;
                entDst->RootRot[3] = rt.rot.value.w;

                int entityBaseFloat4 = e * strideFloat4;
                bool entityFinite = true;
                for (int b = 0; b < LiveBridgeSchema.BoneCount; b++)
                {
                    int fmIdx = LiveBridgeSchema.BoneIndices35[b];
                    int pOff = (entityBaseFloat4 + fmIdx) * 4;
                    int rOff = (entityBaseFloat4 + boneCount + fmIdx) * 4;

                    float px = bonePtr[pOff];
                    float py = bonePtr[pOff + 1];
                    float pz = bonePtr[pOff + 2];
                    float rx = bonePtr[rOff];
                    float ry = bonePtr[rOff + 1];
                    float rz = bonePtr[rOff + 2];
                    float rw = bonePtr[rOff + 3];

                    if (!IsFinite3(px, py, pz) || !IsFinite4(rx, ry, rz, rw))
                    {
                        entityFinite = false;
                        break;
                    }

                    int dstP = b * 3;
                    int dstR = b * 4;
                    entDst->BonePos[dstP] = px;
                    entDst->BonePos[dstP + 1] = py;
                    entDst->BonePos[dstP + 2] = pz;
                    entDst->BoneRot[dstR] = rx;
                    entDst->BoneRot[dstR + 1] = ry;
                    entDst->BoneRot[dstR + 2] = rz;
                    entDst->BoneRot[dstR + 3] = rw;
                }

                if (!entityFinite)
                {
                    Unsafe.InitBlockUnaligned(entDst, 0, LiveBridgeSchema.EntityFrameBytes);
                    _droppedOrSkipped++;
                    continue;
                }

                uint eFlags = (uint)LiveEntityFrameFlags.Valid;
                if (isPlayer) eFlags |= (uint)LiveEntityFrameFlags.IsPlayer;
                if (isOfficial) eFlags |= (uint)LiveEntityFrameFlags.IsOfficial;

                bool onPitch = MathF.Abs(rt.pos.x) <= boundX && MathF.Abs(rt.pos.z) <= boundZ;
                if (onPitch)
                {
                    eFlags |= (uint)LiveEntityFrameFlags.OnPitch;
                    onPitchMask |= 1UL << e;
                }

                entDst->EntityFlags = eFlags;
                activeMask |= 1UL << e;
                activeCount++;
            }
        }

        slot->ActiveEntityCount = activeCount;
        slot->FrameFlags = frameFlags;
        slot->ActiveEntityMask = activeMask;
        slot->OnPitchEntityMask = onPitchMask;

        uint sFlags = (uint)LiveStreamFlags.MatchActive | (uint)LiveStreamFlags.StreamingEnabled;
        if (isPaused) sFlags |= (uint)LiveStreamFlags.IsPaused;
        if (isReplay) sFlags |= (uint)LiveStreamFlags.IsReplay;
        if (isTactics) sFlags |= (uint)LiveStreamFlags.IsInTacticsMode;
        if (isCutscene) sFlags |= (uint)LiveStreamFlags.IsCutscenePlaying;

        var hdr = (GlobalHeader*)_basePtr;
        Volatile.Write(ref hdr->StreamFlags, sFlags);

        _hasPendingFrame = true;
    }

    private static void PublishStagedSlot()
    {
        var staging = (FrameSlot*)_stagingSlot;
        if ((staging->FrameFlags & (uint)LiveFrameFlags.BallValid) != 0u)
        {
            Vector3 ballPos = new Vector3(staging->Ball.Pos[0], staging->Ball.Pos[1], staging->Ball.Pos[2]);
            float matchTime = staging->MatchTime;
            if (_hasPrevBall)
            {
                float dt = matchTime - _prevBallMatchTime;
                if (dt > 1e-4f && dt < 0.25f)
                {
                    float invDt = 1.0f / dt;
                    float vx = (ballPos.x - _prevBallPos.x) * invDt;
                    float vy = (ballPos.y - _prevBallPos.y) * invDt;
                    float vz = (ballPos.z - _prevBallPos.z) * invDt;
                    if (IsFinite3(vx, vy, vz))
                    {
                        staging->Ball.Vel[0] = vx;
                        staging->Ball.Vel[1] = vy;
                        staging->Ball.Vel[2] = vz;
                        staging->FrameFlags |= (uint)LiveFrameFlags.BallVelValid;
                    }
                }
            }
            _prevBallPos = ballPos;
            _prevBallMatchTime = matchTime;
            _hasPrevBall = true;
        }
        else
        {
            _hasPrevBall = false;
        }

        _frameSeq++;
        uint slotIdx = (uint)((_frameSeq - 1UL) % LiveBridgeSchema.RingSlotCount);
        ulong oddSeq = 2UL * _frameSeq - 1UL;
        ulong evenSeq = 2UL * _frameSeq;

        staging->SlotSeq = evenSeq;
        staging->FrameSeq = _frameSeq;

        byte* ringSlotBytes = _basePtr + LiveBridgeSchema.RingOffset + (slotIdx * LiveBridgeSchema.SlotBytes);
        var dstSlot = (FrameSlot*)ringSlotBytes;

        Volatile.Write(ref dstSlot->SlotSeq, oddSeq);
        Thread.MemoryBarrier();

        Buffer.MemoryCopy(
            _stagingSlot + 8,
            ringSlotBytes + 8,
            LiveBridgeSchema.SlotBytes - 8,
            LiveBridgeSchema.SlotBytes - 8);

        Thread.MemoryBarrier();
        Volatile.Write(ref dstSlot->SlotSeq, evenSeq);
        Thread.MemoryBarrier();

        var hdr = (GlobalHeader*)_basePtr;
        Volatile.Write(ref hdr->LatestSlotIndex, slotIdx);
        Volatile.Write(ref hdr->DroppedOrSkippedFrames, _droppedOrSkipped);
        Volatile.Write(ref hdr->LastHeartbeatMs, Environment.TickCount64);
        Volatile.Write(ref hdr->WriteSeq, _frameSeq);

        if (_frameSeq == 1)
            LogTrace($"First frame published (active={staging->ActiveEntityCount}, camValid={(staging->FrameFlags & (uint)LiveFrameFlags.CameraValid) != 0})");

        _hasPendingFrame = false;
    }

    private static (bool valid, Vector3 pos, Quaternion rot) ReadBallTransform(
        Match3DAnimation anim,
        MatchPlaybackController controller)
    {
        var ball = (anim.m_scene != null && anim.m_scene.Ball != null) ? anim.m_scene.Ball : _cachedBall;
        if (ball != null)
            _cachedBall = ball;

        if (!_loggedBallDiag && ball != null)
        {
            _loggedBallDiag = true;
            Vector3 trPos = ball.transform != null ? ball.transform.position : Vector3.zero;
            Vector3 propPos = ball.Position;
            Vector3 ctrlPos = Vector3.zero;
            if (controller != null)
            {
                RigidTransform ctrlRt = controller.GetBallWorldTransform(1.0f);
                ctrlPos = new Vector3(ctrlRt.pos.x, ctrlRt.pos.y, ctrlRt.pos.z);
            }
            LogTrace($"BallDiag transform=({trPos.x:F3},{trPos.y:F3},{trPos.z:F3}) ball.Position=({propPos.x:F3},{propPos.y:F3},{propPos.z:F3}) ctrl(1.0f)=({ctrlPos.x:F3},{ctrlPos.y:F3},{ctrlPos.z:F3})");
        }

        if (ball != null && ball.transform != null)
        {
            return (true, ball.transform.position, ball.transform.rotation);
        }

        if (ball != null)
        {
            return (true, ball.Position, Quaternion.identity);
        }

        if (controller != null)
        {
            RigidTransform rt = controller.GetBallWorldTransform(1.0f);
            return (
                true,
                new Vector3(rt.pos.x, rt.pos.y, rt.pos.z),
                new Vector3(rt.rot.value.x, rt.rot.value.y, rt.rot.value.z).sqrMagnitude >= 0f
                    ? new Quaternion(rt.rot.value.x, rt.rot.value.y, rt.rot.value.z, rt.rot.value.w)
                    : Quaternion.identity);
        }

        return (false, Vector3.zero, Quaternion.identity);
    }

    private static bool TryWriteCamera(Camera cam, ref CameraState dst)
    {
        if (cam == null)
            return false;

        Transform tr = cam.transform;
        if (tr == null)
            return false;

        Vector3 pos = tr.position;
        Quaternion rot = tr.rotation;
        float fov = cam.fieldOfView;
        float nearClip = cam.nearClipPlane;
        float farClip = cam.farClipPlane;
        float aspect = cam.aspect;

        if (!IsFinite3(pos.x, pos.y, pos.z) ||
            !IsFinite4(rot.x, rot.y, rot.z, rot.w) ||
            !IsFinite4(fov, nearClip, farClip, aspect))
        {
            return false;
        }

        dst.Pos[0] = pos.x;
        dst.Pos[1] = pos.y;
        dst.Pos[2] = pos.z;
        dst.Rot[0] = rot.x;
        dst.Rot[1] = rot.y;
        dst.Rot[2] = rot.z;
        dst.Rot[3] = rot.w;
        dst.VertFovDeg = fov;
        dst.NearClip = nearClip;
        dst.FarClip = farClip;
        dst.Aspect = aspect;
        return true;
    }

    private static byte MapPrecipitationType(string rawName, float intensity)
    {
        if (string.IsNullOrWhiteSpace(rawName))
            return (byte)LivePrecipitationType.None;
        string s = rawName.Trim().ToLowerInvariant();
        if (s.Contains("none") || s.Contains("clear"))
            return (byte)LivePrecipitationType.None;
        if (s.Contains("snow") || s.Contains("sleet") || s.Contains("hail"))
            return (byte)LivePrecipitationType.Snow;
        if (s.Contains("heavy") || s.Contains("storm"))
            return (byte)LivePrecipitationType.HeavyRain;
        if (s.Contains("shower") || s.Contains("drizzle"))
            return intensity < 0.7f ? (byte)LivePrecipitationType.Drizzle : (byte)LivePrecipitationType.Rain;
        if (s.Contains("rain"))
            return intensity >= 0.8f ? (byte)LivePrecipitationType.HeavyRain : (byte)LivePrecipitationType.Rain;
        return (byte)LivePrecipitationType.None;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    private static bool IsFinite3(float a, float b, float c) =>
        float.IsFinite(a) && float.IsFinite(b) && float.IsFinite(c);

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    private static bool IsFinite4(float a, float b, float c, float d) =>
        float.IsFinite(a) && float.IsFinite(b) && float.IsFinite(c) && float.IsFinite(d);
}
