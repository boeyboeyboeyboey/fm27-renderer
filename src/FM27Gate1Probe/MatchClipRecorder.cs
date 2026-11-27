using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using FM.Match;
using FM.Match.Animation;
using SI.Match;
using SI.Marshalling;
using SIShared.Skinning;
using Unity.Collections;
using Unity.Mathematics;
using UnityEngine;

namespace FM27Gate1Probe;

internal static class MatchClipRecorder
{
    private const string OutputDir = @"E:\Projects\fm27-renderer\recordings";
    private const float TargetSampleIntervalSeconds = 1.0f / 30.0f;
    private const float MaxClipDurationSeconds = 60.0f;

    private static Match3DAnimation _latestAnim;
    private static bool _loggedMatchSummary;

    private static bool _recording;
    private static string _clipBaseName;
    private static BinaryWriter _binWriter;
    private static FileStream _binStream;
    private static string _binPath;

    private static float _startMatchTime;
    private static float _lastSampledMatchTime;
    private static int _frameCount;
    private static int _capturedEntityCount;
    private static int _capturedBoneCount;
    private static int _capturedBoneFloat4Count;
    private static bool _loggedUnsafeCrossCheck;

    private static ClipMetadata _metadata;
    private static readonly List<SampleFrameDto> _sampleFrames = new(3);
    private static readonly HashSet<string> _seenEventKeys = new();

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        WriteIndented = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull
    };

    internal static void ClearMatchContext()
    {
        _latestAnim = null;
        _loggedMatchSummary = false;
    }

    internal static void LogDiagnostics(MatchPlaybackController controller)
    {
        var log = Plugin.PluginLog;
        if (log == null)
            return;

        if (controller == null)
        {
            log.LogInfo("[Diag:Match] MatchPlaybackController is null.");
            return;
        }

        string matchInfo = "unknown";
        var match = controller.m_match;
        if (match != null)
        {
            var ms = match.m_matchState;
            matchInfo = $"time={ms.Time:F2}s slice={ms.TimeSlice} clock={ms.ClockMinutes}:{ms.ClockSeconds:D2} score={ms.HomeGoals}-{ms.AwayGoals}";
        }

        if (_latestAnim == null || _latestAnim.m_animationState == null)
        {
            log.LogInfo($"[Diag:Match] {matchInfo} | Match3DAnimation or m_animationState not active yet (ensure 3D pitch view is open).");
            return;
        }

        var animState = _latestAnim.m_animationState;
        int worldLen = animState.WorldTransforms.IsCreated ? animState.WorldTransforms.Length : -1;
        int boneLen = animState.BoneTransforms.IsCreated ? animState.BoneTransforms.Length : -1;
        int scaleLen = animState.BoneScales.IsCreated ? animState.BoneScales.Length : -1;
        int parentLen = animState.m_parentBoneIndices.IsCreated ? animState.m_parentBoneIndices.Length : -1;
        int transformListCount = animState.m_transformList != null ? animState.m_transformList.Count : -1;

        string pitchSummary = "no_setup";
        if (_latestAnim.m_setup != null)
        {
            var p = _latestAnim.m_setup.Stadium.pitchSetupInfo;
            pitchSummary = $"pitch={p.pitchLength:F2}x{p.pitchWidth:F2} entities={(_latestAnim.m_setup.Entities != null ? _latestAnim.m_setup.Entities.Length : 0)}";
        }

        log.LogInfo(
            $"[Diag:Match] {matchInfo} | {pitchSummary} | EntityCount={animState.EntityCount} BoneCount={animState.BoneCount} " +
            $"WorldTransforms={worldLen} BoneTransforms(float4)={boneLen} BoneScales={scaleLen} ParentIndices={parentLen} TransformList={transformListCount}");
    }

    internal static void ToggleRecording()
    {
        if (_recording)
        {
            StopRecording("user_toggle");
            return;
        }

        StartRecording();
    }

    private static void StartRecording()
    {
        var log = Plugin.PluginLog;
        if (_latestAnim == null || _latestAnim.m_animationState == null || _latestAnim.m_setup == null)
        {
            log?.LogWarning("[Recorder] Cannot start recording: open a 3D match or replay first so Match3DAnimation is active.");
            return;
        }

        var animState = _latestAnim.m_animationState;
        if (!animState.BoneTransforms.IsCreated || !animState.WorldTransforms.IsCreated)
        {
            log?.LogWarning("[Recorder] CustomAnimationState buffers are not initialized yet.");
            return;
        }

        Directory.CreateDirectory(OutputDir);
        string stamp = DateTime.Now.ToString("yyyyMMdd_HHmmss");
        _clipBaseName = $"clip_{stamp}";
        _binPath = Path.Combine(OutputDir, $"{_clipBaseName}.frames.bin");

        _capturedEntityCount = animState.EntityCount;
        _capturedBoneCount = animState.BoneCount;
        _capturedBoneFloat4Count = animState.BoneTransforms.Length;

        _binStream = new FileStream(_binPath, FileMode.Create, FileAccess.Write, FileShare.Read, 262144);
        _binWriter = new BinaryWriter(_binStream, Encoding.UTF8, leaveOpen: false);
        _binWriter.Write(Encoding.ASCII.GetBytes("FM27CLIP"));
        _binWriter.Write((uint)1);
        _binWriter.Write(_capturedEntityCount);
        _binWriter.Write(_capturedBoneCount);
        _binWriter.Write(_capturedBoneFloat4Count);

        _frameCount = 0;
        _startMatchTime = _latestAnim.m_currentFrame != null ? _latestAnim.m_currentFrame._CurrentTime_k__BackingField : 0f;
        _lastSampledMatchTime = -9999f;
        _loggedUnsafeCrossCheck = false;
        _sampleFrames.Clear();
        _seenEventKeys.Clear();
        _metadata = CaptureMetadata(_latestAnim, animState);
        _recording = true;

        log?.LogInfo($"[Recorder] Started 60s recording -> {_binPath} (EntityCount={_capturedEntityCount}, BoneCount={_capturedBoneCount}, BoneFloat4={_capturedBoneFloat4Count})");
    }

    internal static void StopRecording(string reason)
    {
        if (!_recording)
            return;

        _recording = false;
        var log = Plugin.PluginLog;

        try
        {
            _binWriter?.Flush();
            _binWriter?.Dispose();
        }
        catch (Exception ex)
        {
            Plugin.LogRateLimited("StopRecording.Writer", ex);
        }
        finally
        {
            _binWriter = null;
            _binStream = null;
        }

        if (_metadata == null || string.IsNullOrEmpty(_clipBaseName))
            return;

        _metadata.StopReason = reason;
        _metadata.RecordedFrames = _frameCount;
        _metadata.DurationSeconds = _frameCount > 0 ? Math.Max(0f, _lastSampledMatchTime - _startMatchTime) : 0f;
        _metadata.EndMatchTime = _lastSampledMatchTime;

        string metaPath = Path.Combine(OutputDir, $"{_clipBaseName}.meta.json");
        string samplePath = Path.Combine(OutputDir, $"{_clipBaseName}.sample.json");

        try
        {
            File.WriteAllText(metaPath, JsonSerializer.Serialize(_metadata, JsonOptions));
            File.WriteAllText(samplePath, JsonSerializer.Serialize(new SamplePackDto
            {
                ClipBaseName = _clipBaseName,
                EntityCount = _capturedEntityCount,
                BoneCount = _capturedBoneCount,
                BoneFloat4Count = _capturedBoneFloat4Count,
                SampleFrames = _sampleFrames
            }, JsonOptions));

            long binBytes = File.Exists(_binPath) ? new FileInfo(_binPath).Length : 0;
            long metaBytes = new FileInfo(metaPath).Length;
            long sampleBytes = new FileInfo(samplePath).Length;
            log?.LogInfo(
                $"[Recorder] Stopped ({reason}). Frames={_frameCount}, MatchDuration={_metadata.DurationSeconds:F2}s, Events={_metadata.Events.Count}. " +
                $"Files: bin={binBytes}B ({_binPath}), meta={metaBytes}B, sample={sampleBytes}B");
        }
        catch (Exception ex)
        {
            Plugin.LogRateLimited("StopRecording.Json", ex);
        }
        finally
        {
            _metadata = null;
            _clipBaseName = null;
        }
    }

    internal static unsafe void OnAnimationUpdated(Match3DAnimation anim)
    {
        if (anim == null)
            return;

        _latestAnim = anim;
        var animState = anim.m_animationState;
        if (animState == null)
            return;

        if (!_loggedMatchSummary)
        {
            _loggedMatchSummary = true;
            int wLen = animState.WorldTransforms.IsCreated ? animState.WorldTransforms.Length : -1;
            int bLen = animState.BoneTransforms.IsCreated ? animState.BoneTransforms.Length : -1;
            int pLen = animState.m_parentBoneIndices.IsCreated ? animState.m_parentBoneIndices.Length : -1;
            int tLen = animState.m_transformList != null ? animState.m_transformList.Count : -1;
            Plugin.PluginLog?.LogInfo(
                $"[Recorder] Active match detected: EntityCount={animState.EntityCount}, BoneCount={animState.BoneCount}, " +
                $"WorldTransforms={wLen}, BoneTransforms={bLen}, ParentBoneIndices={pLen}, TransformList={tLen}. Press F9 to record 60s.");
        }

        if (!_recording || _binWriter == null)
            return;

        var frame = anim.m_currentFrame;
        if (frame == null)
            return;

        float matchTime = frame._CurrentTime_k__BackingField;
        if (_frameCount > 0 && matchTime - _lastSampledMatchTime < TargetSampleIntervalSeconds)
        {
            CollectFrameEvents(frame);
            return;
        }

        if (_frameCount == 0)
            _startMatchTime = matchTime;

        _lastSampledMatchTime = matchTime;
        CollectFrameEvents(frame);

        var (ballPos, ballRot) = ReadBallTransform(anim);
        var worldArr = animState.WorldTransforms;
        int worldCount = worldArr.IsCreated ? worldArr.Length : 0;
        var boneArr = animState.BoneTransforms;
        int boneFloat4Count = boneArr.IsCreated ? boneArr.Length : 0;

        _binWriter.Write(matchTime);
        _binWriter.Write(frame._CurrentTimeSlice_k__BackingField);
        _binWriter.Write(frame._ClockMinutes_k__BackingField);
        _binWriter.Write(frame._ClockSeconds_k__BackingField);
        _binWriter.Write(frame._HomeGoals_k__BackingField);
        _binWriter.Write(frame._AwayGoals_k__BackingField);

        _binWriter.Write(ballPos.x);
        _binWriter.Write(ballPos.y);
        _binWriter.Write(ballPos.z);
        _binWriter.Write(ballRot.x);
        _binWriter.Write(ballRot.y);
        _binWriter.Write(ballRot.z);
        _binWriter.Write(ballRot.w);

        _binWriter.Write(worldCount);
        for (int i = 0; i < worldCount; i++)
        {
            RigidTransform rt = worldArr[i];
            _binWriter.Write(rt.pos.x);
            _binWriter.Write(rt.pos.y);
            _binWriter.Write(rt.pos.z);
            _binWriter.Write(rt.rot.value.x);
            _binWriter.Write(rt.rot.value.y);
            _binWriter.Write(rt.rot.value.z);
            _binWriter.Write(rt.rot.value.w);
        }

        _binWriter.Write(boneFloat4Count);
        if (boneFloat4Count > 0 && boneArr.m_Buffer != null)
        {
            float* ptr = (float*)boneArr.m_Buffer;
            if (!_loggedUnsafeCrossCheck)
            {
                _loggedUnsafeCrossCheck = true;
                float4 idx0 = boneArr[0];
                Plugin.PluginLog?.LogInfo(
                    $"[Recorder] BoneTransforms cross-check [0]: ptr=({ptr[0]:F4},{ptr[1]:F4},{ptr[2]:F4},{ptr[3]:F4}) " +
                    $"indexer=({idx0.x:F4},{idx0.y:F4},{idx0.z:F4},{idx0.w:F4})");
            }

            int totalFloats = boneFloat4Count * 4;
            for (int i = 0; i < totalFloats; i++)
                _binWriter.Write(ptr[i]);
        }

        if (_sampleFrames.Count < 3)
            _sampleFrames.Add(BuildSampleFrame(frame, matchTime, ballPos, ballRot, worldArr, boneArr, _capturedEntityCount, _capturedBoneCount));

        _frameCount++;
        if (matchTime - _startMatchTime >= MaxClipDurationSeconds)
            StopRecording("completed_60s");
    }

    private static (Vector3 pos, Quaternion rot) ReadBallTransform(Match3DAnimation anim)
    {
        var controller = anim.m_setup != null ? anim.m_setup.MatchPlaybackController : null;
        if (controller != null)
        {
            RigidTransform rt = controller.GetBallWorldTransform(1.0f);
            return (new Vector3(rt.pos.x, rt.pos.y, rt.pos.z), new Quaternion(rt.rot.value.x, rt.rot.value.y, rt.rot.value.z, rt.rot.value.w));
        }

        var ball = anim.m_scene != null ? anim.m_scene.Ball : null;
        if (ball != null)
            return (ball.Position, ball.transform != null ? ball.transform.rotation : Quaternion.identity);

        return (Vector3.zero, Quaternion.identity);
    }

    private static void CollectFrameEvents(MatchFrame frame)
    {
        if (_metadata == null)
            return;

        var list = frame._CommentaryEvents_k__BackingField;
        if (list == null)
            return;

        int count = list.Count;
        for (int i = 0; i < count; i++)
        {
            MatchCommentaryEvent evt = list[i];
            int p0 = evt.PlayerUniqueIDs != null && evt.PlayerUniqueIDs.Length > 0 ? evt.PlayerUniqueIDs[0] : 0;
            int p1 = evt.PlayerUniqueIDs != null && evt.PlayerUniqueIDs.Length > 1 ? evt.PlayerUniqueIDs[1] : 0;
            string key = $"{evt.TimeSlice}:{(int)evt.CommentaryEventID}:{p0}:{p1}";
            if (!_seenEventKeys.Add(key))
                continue;

            int[] playerIds = Array.Empty<int>();
            if (evt.PlayerUniqueIDs != null && evt.PlayerUniqueIDs.Length > 0)
            {
                playerIds = new int[evt.PlayerUniqueIDs.Length];
                for (int j = 0; j < evt.PlayerUniqueIDs.Length; j++)
                    playerIds[j] = evt.PlayerUniqueIDs[j];
            }

            string textPresent = null;
            if (evt.TextPresent != null && evt.TextPresent.Length > 0)
                textPresent = evt.TextPresent[0];

            _metadata.Events.Add(new EventDto
            {
                TimeSlice = evt.TimeSlice,
                DurationTimeSlices = evt.Duration,
                CommentaryEvent = evt.CommentaryEventID.ToString(),
                CommentaryEventId = (int)evt.CommentaryEventID,
                TextPresent = textPresent,
                Importance = evt.CommentaryImportance.ToString(),
                IncidentImportance = evt.IncidentImportance.ToString(),
                PlayerIds = playerIds,
                Data1 = evt.Data1
            });
        }
    }

    private static SampleFrameDto BuildSampleFrame(
        MatchFrame frame,
        float matchTime,
        Vector3 ballPos,
        Quaternion ballRot,
        NativeArray<RigidTransform> worldArr,
        NativeArray<float4> boneArr,
        int entityCount,
        int boneCount)
    {
        var dto = new SampleFrameDto
        {
            MatchTime = matchTime,
            TimeSlice = frame._CurrentTimeSlice_k__BackingField,
            Clock = $"{frame._ClockMinutes_k__BackingField}:{frame._ClockSeconds_k__BackingField:D2}",
            HomeGoals = frame._HomeGoals_k__BackingField,
            AwayGoals = frame._AwayGoals_k__BackingField,
            BallPos = new[] { ballPos.x, ballPos.y, ballPos.z },
            BallRot = new[] { ballRot.x, ballRot.y, ballRot.z, ballRot.w },
            SampleEntities = new List<SampleEntityDto>()
        };

        int maxEntities = worldArr.IsCreated ? Math.Min(4, worldArr.Length) : 0;
        for (int e = 0; e < maxEntities; e++)
        {
            RigidTransform rt = worldArr[e];
            var boneFloats = new List<float[]>();
            int floatsPerBone = boneCount > 0 ? Math.Max(0, boneArr.Length / Math.Max(1, entityCount) / boneCount) : 0;
            int stride = boneCount * floatsPerBone;
            if (boneArr.IsCreated && stride > 0 && e * stride + Math.Min(6, stride) <= boneArr.Length)
            {
                int sampleBones = Math.Min(6, stride);
                for (int b = 0; b < sampleBones; b++)
                {
                    float4 f4 = boneArr[e * stride + b];
                    boneFloats.Add(new[] { f4.x, f4.y, f4.z, f4.w });
                }
            }

            dto.SampleEntities.Add(new SampleEntityDto
            {
                Index = e,
                RootPos = new[] { rt.pos.x, rt.pos.y, rt.pos.z },
                RootRot = new[] { rt.rot.value.x, rt.rot.value.y, rt.rot.value.z, rt.rot.value.w },
                FirstBoneFloat4s = boneFloats
            });
        }

        return dto;
    }

    private static ClipMetadata CaptureMetadata(Match3DAnimation anim, CustomAnimationState animState)
    {
        var setup = anim.m_setup;
        var scene = anim.m_scene;
        var pitch = setup.Stadium.pitchSetupInfo;
        var weather = setup.MatchLightingAndWeatherSetup;

        var meta = new ClipMetadata
        {
            ClipBaseName = _clipBaseName,
            RecordedAtUtc = DateTime.UtcNow.ToString("O"),
            StartMatchTime = _startMatchTime,
            EntityCount = animState.EntityCount,
            BoneCount = animState.BoneCount,
            WorldTransformsLength = animState.WorldTransforms.IsCreated ? animState.WorldTransforms.Length : 0,
            BoneTransformsFloat4Length = animState.BoneTransforms.IsCreated ? animState.BoneTransforms.Length : 0,
            BoneScalesLength = animState.BoneScales.IsCreated ? animState.BoneScales.Length : 0,
            ParentBoneIndices = ReadIntArray(animState.m_parentBoneIndices),
            BoneTransformNames = ReadTransformNames(animState.m_transformList, animState.BoneCount),
            HeightScales = ReadFloatArray(animState.HeightScales),
            Pitch = new PitchDto
            {
                Length = pitch.pitchLength,
                Width = pitch.pitchWidth,
                WetnessStrength = pitch.wetnessStrength,
                ConditionRating = pitch.pitchConditionRating,
                Precipitation = pitch.precipitationType.ToString(),
                PitchType = pitch.pitchType,
                PitchPattern = pitch.pitchPattern
            },
            Weather = new WeatherDto
            {
                Day = weather.day,
                TimeOfDay = weather.time,
                Precipitation = weather.precipitationType.ToString(),
                PrecipitationIntensity = weather.precipitationIntensity,
                FogDensity = weather.fogDensity,
                WindStrength = weather.windStrength
            },
            HomeKit = scene?.HomeTeam != null ? ReadKit(scene.HomeTeam) : null,
            AwayKit = scene?.AwayTeam != null ? ReadKit(scene.AwayTeam) : null,
            Entities = new List<EntitySetupDto>(),
            Events = new List<EventDto>()
        };

        if (setup.Entities != null)
        {
            for (int i = 0; i < setup.Entities.Length; i++)
            {
                MatchEntitySetup ent = setup.Entities[i];
                meta.Entities.Add(new EntitySetupDto
                {
                    Index = i,
                    UniqueId = ent.uniqueID,
                    Kind = ent.kind.ToString(),
                    TeamIndex = ent.teamIndex,
                    ShirtNumber = ent.shirtNumber,
                    ShirtName = ReadBlittableString(ent.shirtName),
                    BillboardName = ReadBlittableString(ent.billboardName),
                    IsGoalkeeper = ent.isWearingGoalKeeperKit.value != 0,
                    IsMale = ent.isMale.value != 0,
                    HeightMetres = ent.heightMetres,
                    WeightKilograms = ent.weightKilograms
                });
            }
        }

        return meta;
    }

    private static string ReadBlittableString(BlittableString bs)
    {
        if (bs.c_string == IntPtr.Zero)
            return string.Empty;
        return Marshal.PtrToStringUTF8(bs.c_string) ?? string.Empty;
    }

    private static TeamKitDto ReadKit(Team team)
    {
        var tk = team.m_teamKit;
        return new TeamKitDto
        {
            TeamId = tk.teamID,
            InternalTeamIndex = team._ID_k__BackingField,
            KitType = tk.kitType,
            Outfield = ConvertPlayerKit(tk.playerKit),
            Goalkeeper = ConvertPlayerKit(tk.goalKeeperKit)
        };
    }

    private static PlayerKitDto ConvertPlayerKit(PlayerKitSetup pk) => new()
    {
        ShirtStyle = pk.shirtStyle,
        ShortsStyle = pk.shortsStyle,
        SocksStyle = pk.socksStyle,
        ShirtBg = ColorToRgba(pk.shirtBackgroundColor),
        ShirtFg = ColorToRgba(pk.shirtForegroundColor),
        ShirtNumber = ColorToRgba(pk.shirtNumberColor),
        ShortsBg = ColorToRgba(pk.shortsBackgroundColor),
        SocksBg = ColorToRgba(pk.socksBackgroundColor)
    };

    private static float[] ColorToRgba(Color c) => new[] { c.r, c.g, c.b, c.a };

    private static List<int> ReadIntArray(NativeArray<int> arr)
    {
        var list = new List<int>();
        if (!arr.IsCreated)
            return list;
        for (int i = 0; i < arr.Length; i++)
            list.Add(arr[i]);
        return list;
    }

    private static List<float> ReadFloatArray(NativeArray<float> arr)
    {
        var list = new List<float>();
        if (!arr.IsCreated)
            return list;
        for (int i = 0; i < arr.Length; i++)
            list.Add(arr[i]);
        return list;
    }

    private static List<string> ReadTransformNames(Il2CppSystem.Collections.Generic.List<Transform> transforms, int boneCount)
    {
        var names = new List<string>();
        if (transforms == null)
            return names;
        int limit = Math.Min(transforms.Count, Math.Max(64, boneCount * 2));
        for (int i = 0; i < limit; i++)
        {
            Transform tr = transforms[i];
            names.Add(tr != null ? tr.name : "<null>");
        }
        return names;
    }

    private sealed class ClipMetadata
    {
        public string ClipBaseName { get; set; }
        public string RecordedAtUtc { get; set; }
        public string StopReason { get; set; }
        public float StartMatchTime { get; set; }
        public float EndMatchTime { get; set; }
        public float DurationSeconds { get; set; }
        public int RecordedFrames { get; set; }
        public int EntityCount { get; set; }
        public int BoneCount { get; set; }
        public int WorldTransformsLength { get; set; }
        public int BoneTransformsFloat4Length { get; set; }
        public int BoneScalesLength { get; set; }
        public List<int> ParentBoneIndices { get; set; }
        public List<string> BoneTransformNames { get; set; }
        public List<float> HeightScales { get; set; }
        public PitchDto Pitch { get; set; }
        public WeatherDto Weather { get; set; }
        public TeamKitDto HomeKit { get; set; }
        public TeamKitDto AwayKit { get; set; }
        public List<EntitySetupDto> Entities { get; set; }
        public List<EventDto> Events { get; set; }
    }

    private sealed class PitchDto
    {
        public float Length { get; set; }
        public float Width { get; set; }
        public float WetnessStrength { get; set; }
        public short ConditionRating { get; set; }
        public string Precipitation { get; set; }
        public byte PitchType { get; set; }
        public byte PitchPattern { get; set; }
    }

    private sealed class WeatherDto
    {
        public int Day { get; set; }
        public float TimeOfDay { get; set; }
        public string Precipitation { get; set; }
        public float PrecipitationIntensity { get; set; }
        public float FogDensity { get; set; }
        public float WindStrength { get; set; }
    }

    private sealed class TeamKitDto
    {
        public long TeamId { get; set; }
        public sbyte InternalTeamIndex { get; set; }
        public sbyte KitType { get; set; }
        public PlayerKitDto Outfield { get; set; }
        public PlayerKitDto Goalkeeper { get; set; }
    }

    private sealed class PlayerKitDto
    {
        public sbyte ShirtStyle { get; set; }
        public sbyte ShortsStyle { get; set; }
        public sbyte SocksStyle { get; set; }
        public float[] ShirtBg { get; set; }
        public float[] ShirtFg { get; set; }
        public float[] ShirtNumber { get; set; }
        public float[] ShortsBg { get; set; }
        public float[] SocksBg { get; set; }
    }

    private sealed class EntitySetupDto
    {
        public int Index { get; set; }
        public int UniqueId { get; set; }
        public string Kind { get; set; }
        public sbyte TeamIndex { get; set; }
        public int ShirtNumber { get; set; }
        public string ShirtName { get; set; }
        public string BillboardName { get; set; }
        public bool IsGoalkeeper { get; set; }
        public bool IsMale { get; set; }
        public float HeightMetres { get; set; }
        public float WeightKilograms { get; set; }
    }

    private sealed class EventDto
    {
        public int TimeSlice { get; set; }
        public int DurationTimeSlices { get; set; }
        public string CommentaryEvent { get; set; }
        public int CommentaryEventId { get; set; }
        public string TextPresent { get; set; }
        public string Importance { get; set; }
        public string IncidentImportance { get; set; }
        public int[] PlayerIds { get; set; }
        public int Data1 { get; set; }
    }

    private sealed class SamplePackDto
    {
        public string ClipBaseName { get; set; }
        public int EntityCount { get; set; }
        public int BoneCount { get; set; }
        public int BoneFloat4Count { get; set; }
        public List<SampleFrameDto> SampleFrames { get; set; }
    }

    private sealed class SampleFrameDto
    {
        public float MatchTime { get; set; }
        public int TimeSlice { get; set; }
        public string Clock { get; set; }
        public sbyte HomeGoals { get; set; }
        public sbyte AwayGoals { get; set; }
        public float[] BallPos { get; set; }
        public float[] BallRot { get; set; }
        public List<SampleEntityDto> SampleEntities { get; set; }
    }

    private sealed class SampleEntityDto
    {
        public int Index { get; set; }
        public float[] RootPos { get; set; }
        public float[] RootRot { get; set; }
        public List<float[]> FirstBoneFloat4s { get; set; }
    }
}
