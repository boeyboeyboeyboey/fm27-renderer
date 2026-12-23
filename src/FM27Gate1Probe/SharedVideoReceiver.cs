using System;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Threading;
using FM.Match;
using FM.Match.Camera;
using Unity.Cinemachine;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.Universal;
using UnityEngine.UIElements;

namespace FM27Gate1Probe;

internal struct SharedVideoUiSnapshot
{
    public bool InjectionRequested;
    public bool ReadyToBlit;
    public bool ViewportVisible;
    public bool Is2DView; // FM27 is drawing its 2D pitch with the match camera, so ViewportVisible is false
    public bool Ue5Connected;
    public uint ActiveWidth;
    public uint ActiveHeight;
    public uint ActiveCameraMode;
    public uint Ue5StatusFlags;
    public byte LightingPreset;
    public byte WeatherPreset;
    public byte EffectiveLighting;
    public byte EffectiveWeather;
    public float MeasuredUe5Fps;
    public ulong FrameAgeMs; // time since UE5 last delivered a new frame; 0 while no frames are expected
}

internal static unsafe class SharedVideoReceiver
{
    private const string NativeDllName = "FM27SharedTexD3D11.dll";

    [DllImport(NativeDllName, CallingConvention = CallingConvention.Cdecl)]
    private static extern int FM27Tex_InitFromUnitySrv(IntPtr unitySrvPtr);

    [DllImport(NativeDllName, CallingConvention = CallingConvention.Cdecl, CharSet = CharSet.Unicode)]
    private static extern int FM27Tex_OpenSlot(
        int slotIndex,
        string ntSharedName,
        uint expectedDxgiFormat,
        out IntPtr outSrvPtr,
        out uint outWidth,
        out uint outHeight,
        out uint outActualFormat);

    [DllImport(NativeDllName, CallingConvention = CallingConvention.Cdecl)]
    private static extern void FM27Tex_ReleaseSlot(int slotIndex);

    [DllImport(NativeDllName, CallingConvention = CallingConvention.Cdecl)]
    private static extern void FM27Tex_Shutdown();

    [DllImport(NativeDllName, CallingConvention = CallingConvention.Cdecl)]
    private static extern int FM27Tex_GetLastHResult();

    private static MemoryMappedFile _mmf;
    private static MemoryMappedViewAccessor _accessor;
    private static byte* _basePtr;
    private static bool _mmfInitialized;
    private static bool _nativeLoaded;
    private static bool _d3dInitialized;
    private static bool _renderHookRegistered;

    private static Action<ScriptableRenderContext, Camera> _endCameraHandler;
    private static RenderTexture _uiPanelRt;
    private static bool _loggedUiRt;
    private static Material _uiBlendMat;
    private static bool _triedUiBlendMat;

    private static bool _injectionRequested;
    private static bool _flipY = true;
    private static bool _readyToBlit;
    private static bool _wasViewportVisible;
    private static bool _visualsAre2D;
    private static bool _is2DView;
    private static int _lastVisuals = -1;
    private static ulong _lastVisualsPollMs;
    private const ulong VisualsPollMs = 100;
    private static MatchPlaybackController _matchController;
    private static ulong _coverUntilMs;
    private const ulong CoverMaxMs = 1000;
    private static ulong _minSeqToBlit;
    private static uint _openedUe5Pid;
    private static uint _openedGeneration;
    private static uint _openedSlotCount;
    private static uint _openedWidth;
    private static uint _openedHeight;
    private static uint _openedFormat;
    private static ulong _lastBlittedSeq;

    private static Texture2D _dummyTex;
    private static readonly Texture2D[] _slotTextures = new Texture2D[SharedVideoSchema.MaxSlots];

    private static Camera _activeMatchCam;
    private static Camera _suppressedCam;
    private static int _savedCullMask;
    private static CameraClearFlags _savedClearFlags;
    private static bool _cameraSuppressed;

    private static Camera _overrideCam;
    private static float _savedOverrideFov = 35f;
    private static float _writtenOverrideFov;
    private static bool _camOverrideActive;

    private static ulong _fpsSampleMs;
    private static ulong _fpsSampleSeq;
    private static float _measuredUe5Fps;
    private static ulong _lastSeenFrameSeq;
    private static ulong _lastNewFrameMs;
    private static ulong _lastCommandMs;
    private static uint _commandsSent;

    private static long _lastErrorTick;

    [DllImport("kernel32.dll")]
    private static extern ulong GetTickCount64();

    internal static bool IsInjectionRequested => _injectionRequested;
    internal static bool IsReadyToBlit => _readyToBlit;
    internal static ulong LastCommandMs => _lastCommandMs;
    internal static uint CommandsSent => _commandsSent;

    internal static void Initialize()
    {
        if (!_nativeLoaded)
        {
            try
            {
                string dllDir = Path.GetDirectoryName(typeof(SharedVideoReceiver).Assembly.Location) ?? string.Empty;
                string dllPath = Path.Combine(dllDir, NativeDllName);
                if (File.Exists(dllPath))
                {
                    NativeLibrary.Load(dllPath);
                    _nativeLoaded = true;
                }
                else
                {
                    Plugin.PluginLog?.LogWarning($"[SharedVideo] Native helper not found at '{dllPath}'.");
                }
            }
            catch (Exception ex)
            {
                Plugin.PluginLog?.LogWarning($"[SharedVideo] Failed to load {NativeDllName}: {ex.GetType().Name}: {ex.Message}");
            }
        }

        EnsureMmf();
        EnsureRenderHook();
    }

    internal static void ToggleInjection()
    {
        Initialize();
        _injectionRequested = !_injectionRequested;
        Plugin.PluginLog?.LogInfo($"[SharedVideo] UE5 viewport injection -> {(_injectionRequested ? "ON" : "OFF")} (flipY={_flipY})");
        if (_injectionRequested)
        {
            if (_mmfInitialized && _basePtr != null)
            {
                var block = (SharedVideoBlock*)_basePtr;
                _minSeqToBlit = block->FrameSeq;
            }
        }
        else
        {
            _readyToBlit = false;
            RestoreCameraState();
        }
    }

    internal static void SendCommand(uint commandId)
    {
        Initialize();
        if (!_mmfInitialized || _basePtr == null)
            return;

        var block = (SharedVideoBlock*)_basePtr;
        uint nextSeq = block->CommandSeq + 1u;
        block->CommandRing[nextSeq % SharedVideoSchema.CommandRingSize] = (byte)commandId;
        block->CommandId = commandId;
        Thread.MemoryBarrier();
        block->CommandSeq = nextSeq;
        Thread.MemoryBarrier();
        _lastCommandMs = GetTickCount64();
        _commandsSent++;
        Plugin.PluginLog?.LogInfo($"[SharedVideo] Sent UE5 command id={commandId} seq={nextSeq}");
    }

    internal static void WriteCameraControls(FreeCamButtons held)
    {
        if (!_mmfInitialized || _basePtr == null)
            return;

        var block = (SharedVideoBlock*)_basePtr;
        for (uint view = 0; view < CameraSettings.ViewCount; view++)
        {
            block->ViewHeight[view] = (byte)CameraSettings.Height(view);
            block->ViewZoom[view] = (byte)CameraSettings.Zoom(view);
        }
        block->FreeCamSpeed = (byte)CameraSettings.FreeSpeed;
        block->FreeCamButtons = (ushort)held;
        Thread.MemoryBarrier();
        block->CamControls = (byte)(CameraPanel.Failed ? 0 : 1);
    }

    internal static void ToggleFlipY()
    {
        _flipY = !_flipY;
        Plugin.PluginLog?.LogInfo($"[SharedVideo] Vertical flip -> {(_flipY ? "ON" : "OFF")}");
    }

    internal static void Update(MatchPlaybackController controller)
    {
        if (!_mmfInitialized && !EnsureMmf())
            return;

        if (!_renderHookRegistered)
            EnsureRenderHook();

        Camera mainMatchCam = FindMainMatchCamera();
        _activeMatchCam = mainMatchCam;
        ulong nowMs = GetTickCount64();
        _matchController = controller;
        PollVisuals(controller, mainMatchCam, nowMs);

        // FM27 draws its 2D pitch with the same camera but stops posing the 3D players, so UE5 would show a frozen picture.
        bool matchCamOn = mainMatchCam != null && mainMatchCam.isActiveAndEnabled;
        _is2DView = matchCamOn && _visualsAre2D;
        bool viewportVisible = matchCamOn && !_visualsAre2D;

        var block = (SharedVideoBlock*)_basePtr;

        if (viewportVisible && !_wasViewportVisible)
        {
            _minSeqToBlit = block->FrameSeq;
            StartCover(nowMs);
        }
        if (!viewportVisible || !_injectionRequested)
        {
            _coverUntilMs = 0;
        }
        _wasViewportVisible = viewportVisible;

        block->FmPid = (uint)Environment.ProcessId;
        block->ViewportVisible = viewportVisible ? 1u : 0u;
        block->InjectionRequested = _injectionRequested ? 1u : 0u;
        block->DesiredWidth = (uint)Math.Max(0, Screen.width);
        block->DesiredHeight = (uint)Math.Max(0, Screen.height);
        block->FmHeartbeatMs = nowMs;

        bool ue5Fresh = block->Ue5HeartbeatMs != 0 &&
                        (nowMs >= block->Ue5HeartbeatMs ? (nowMs - block->Ue5HeartbeatMs) < 15000UL : true);
        uint ue5Pid = block->Ue5Pid;
        uint gen = block->Generation;
        uint slotCount = Math.Min(block->SlotCount, SharedVideoSchema.MaxSlots);
        ulong frameSeq = block->FrameSeq;

        UpdateFrameStats(nowMs, frameSeq, ue5Fresh && _injectionRequested && viewportVisible);

        if ((_openedUe5Pid != 0 && (ue5Pid != _openedUe5Pid || gen != _openedGeneration)) || frameSeq < _minSeqToBlit)
        {
            _minSeqToBlit = 0;
        }

        if (!_injectionRequested || !viewportVisible || !ue5Fresh || gen == 0 || slotCount == 0 || frameSeq == 0 || frameSeq <= _minSeqToBlit || !_nativeLoaded)
        {
            if (_readyToBlit && viewportVisible && ue5Fresh)
                StartCover(nowMs); // UE5 is recreating its textures, for example after a window resize
            _readyToBlit = false;
            RestoreCameraState();
            return;
        }

        if (!_d3dInitialized && !TryInitD3D())
        {
            _readyToBlit = false;
            RestoreCameraState();
            return;
        }

        if (ue5Pid != _openedUe5Pid || gen != _openedGeneration || block->ActiveWidth != _openedWidth || block->ActiveHeight != _openedHeight || _slotTextures[0] == null)
        {
            if (!OpenSharedSlots(ue5Pid, gen, slotCount, block->DxgiFormat))
            {
                _readyToBlit = false;
                RestoreCameraState();
                return;
            }
        }

        ApplyCameraSuppression(mainMatchCam);
        if (_uiPanelRt == null || !_uiPanelRt.IsCreated())
        {
            _uiPanelRt = FindDefaultUiPanelTarget();
            if (_uiPanelRt != null && !_loggedUiRt)
            {
                _loggedUiRt = true;
                Plugin.PluginLog?.LogInfo($"[SharedVideo] UI panel RT found: '{_uiPanelRt.name}' ({_uiPanelRt.width}x{_uiPanelRt.height} fmt={_uiPanelRt.format} sRGB={_uiPanelRt.sRGB})");
            }
        }
        _readyToBlit = true;
        _coverUntilMs = 0;
    }

    /// <summary>
    /// UE5 rests while no 3D match is showing and needs about 0.3 s to deliver its next frame. Until then the screen stays
    /// black instead of flashing FM27's own graphics. The time limit covers a UE5 that has just stopped.
    /// </summary>
    private static void StartCover(ulong nowMs)
    {
        var block = (SharedVideoBlock*)_basePtr;
        ulong hb = block->Ue5HeartbeatMs;
        bool ue5Fresh = hb != 0 && (nowMs < hb || nowMs - hb < 2000UL);
        if (_injectionRequested && _nativeLoaded && ue5Fresh && _coverUntilMs == 0)
            _coverUntilMs = nowMs + CoverMaxMs;
    }

    private static bool IsCovering()
    {
        ulong nowMs = GetTickCount64();
        if (_is2DView)
        {
            // FM27 can leave 2D after this frame's Update, so look again before its 3D picture reaches the screen.
            PollVisuals(_matchController, _activeMatchCam, nowMs);
            if (_visualsAre2D)
                return false;
            StartCover(nowMs);
        }
        else if (!_wasViewportVisible && !_visualsAre2D)
        {
            StartCover(nowMs); // FM27 switched its match camera on after this frame's Update
        }
        return _coverUntilMs != 0 && nowMs < _coverUntilMs;
    }

    internal static SharedVideoUiSnapshot GetUiSnapshot()
    {
        var snap = new SharedVideoUiSnapshot
        {
            InjectionRequested = _injectionRequested,
            ReadyToBlit = _readyToBlit,
            ViewportVisible = _wasViewportVisible,
            Is2DView = _is2DView,
            MeasuredUe5Fps = _measuredUe5Fps,
        };
        ulong snapMs = GetTickCount64();
        if (_lastNewFrameMs != 0 && snapMs > _lastNewFrameMs)
            snap.FrameAgeMs = snapMs - _lastNewFrameMs;

        if (!_mmfInitialized || _basePtr == null)
            return snap;

        var block = (SharedVideoBlock*)_basePtr;
        ulong hb = block->Ue5HeartbeatMs;
        bool ue5Fresh = hb != 0 && block->Ue5Pid != 0 && (snapMs >= hb ? (snapMs - hb) < 15000UL : true);

        snap.Ue5Connected = ue5Fresh;
        snap.ActiveWidth = block->ActiveWidth;
        snap.ActiveHeight = block->ActiveHeight;
        snap.ActiveCameraMode = block->ActiveCameraMode;
        snap.Ue5StatusFlags = block->Ue5StatusFlags;
        snap.LightingPreset = block->ActiveLightingPreset;
        snap.WeatherPreset = block->ActiveWeatherPreset;
        snap.EffectiveLighting = block->EffectiveLightingMode;
        snap.EffectiveWeather = block->EffectiveWeatherMode;
        return snap;
    }

    private static void UpdateFrameStats(ulong nowMs, ulong frameSeq, bool active)
    {
        if (!active)
        {
            _lastNewFrameMs = 0;
        }
        else if (_lastNewFrameMs == 0 || frameSeq != _lastSeenFrameSeq)
        {
            _lastNewFrameMs = nowMs;
        }
        _lastSeenFrameSeq = frameSeq;

        if (!active || frameSeq == 0)
        {
            // FrameSeq drops to 0 when UE5 recreates its textures and then resumes at a high number, so the next real
            // frame has to start a new sample instead of being measured against 0.
            _fpsSampleMs = 0;
            _fpsSampleSeq = 0;
            _measuredUe5Fps = 0f;
            return;
        }

        if (_fpsSampleMs == 0 || frameSeq < _fpsSampleSeq)
        {
            _fpsSampleMs = nowMs;
            _fpsSampleSeq = frameSeq;
            return;
        }

        ulong dtMs = nowMs >= _fpsSampleMs ? (nowMs - _fpsSampleMs) : 0UL;
        if (dtMs >= 1000UL)
        {
            ulong dFrames = frameSeq - _fpsSampleSeq;
            _measuredUe5Fps = (float)(dFrames * 1000.0 / dtMs);
            _fpsSampleMs = nowMs;
            _fpsSampleSeq = frameSeq;
        }
    }

    internal static string GetStatusSummary()
    {
        if (!_mmfInitialized || _basePtr == null)
            return $"mmf=uninit native={_nativeLoaded} req={_injectionRequested}";

        var block = (SharedVideoBlock*)_basePtr;
        ulong nowMs = GetTickCount64();
        ulong hbAge = (block->Ue5HeartbeatMs != 0 && nowMs >= block->Ue5HeartbeatMs)
            ? (nowMs - block->Ue5HeartbeatMs)
            : 99999UL;
        return $"req={_injectionRequested} ready={_readyToBlit} vis={block->ViewportVisible} ue5Pid={block->Ue5Pid} " +
               $"hbAge={hbAge}ms gen={block->Generation} openedGen={_openedGeneration} " +
               $"size={_openedWidth}x{_openedHeight} fmt={_openedFormat} seq={block->FrameSeq} minSeq={_minSeqToBlit} latest={block->LatestSlot} " +
               $"blittedSeq={_lastBlittedSeq} flipY={_flipY} camSuppressed={_cameraSuppressed} uiRt={(_uiPanelRt != null)} " +
               $"camMode={block->ActiveCameraMode} camOvr={block->CamOverrideValid}/{_camOverrideActive} ue5Flags=0x{block->Ue5StatusFlags:X}";
    }

    internal static void OnCinemachineLateUpdate(CinemachineBrain brain)
    {
        Camera cam = (brain != null && brain.OutputCamera != null) ? brain.OutputCamera : _activeMatchCam;
        if (cam == null)
            return;
        if (_activeMatchCam != null && cam.GetInstanceID() != _activeMatchCam.GetInstanceID())
            return;

        if (!_readyToBlit || _basePtr == null)
        {
            // CinemachineBrain.LateUpdate just wrote the fresh native FOV to OutputCamera; only restore
            // saved FOV when we didn't get a live Cinemachine OutputCamera.
            if (brain != null && brain.OutputCamera != null)
            {
                _camOverrideActive = false;
                _overrideCam = null;
            }
            else
            {
                RestoreCameraOverrideFov();
            }
            return;
        }

        var block = (SharedVideoBlock*)_basePtr;
        uint valid = 0u;
        float px = 0f, py = 0f, pz = 0f;
        float rx = 0f, ry = 0f, rz = 0f, rw = 1f;
        float fov = 0f;

        bool consistent = false;
        for (int attempt = 0; attempt < 3; attempt++)
        {
            uint seq1 = Volatile.Read(ref block->CamSeq);
            if ((seq1 & 1u) != 0u)
                continue;
            Thread.MemoryBarrier();

            valid = block->CamOverrideValid;
            if (valid != 0u)
            {
                px = block->CamPos[0];
                py = block->CamPos[1];
                pz = block->CamPos[2];
                rx = block->CamRot[0];
                ry = block->CamRot[1];
                rz = block->CamRot[2];
                rw = block->CamRot[3];
                fov = block->CamVertFovDeg;
            }

            Thread.MemoryBarrier();
            uint seq2 = Volatile.Read(ref block->CamSeq);
            if (seq1 == seq2)
            {
                consistent = true;
                break;
            }
        }

        if (!consistent)
            return;

        if (valid == 0u)
        {
            if (brain != null && brain.OutputCamera != null)
            {
                _camOverrideActive = false;
                _overrideCam = null;
            }
            else
            {
                RestoreCameraOverrideFov();
            }
            return;
        }

        if (!float.IsFinite(px) || !float.IsFinite(py) || !float.IsFinite(pz) ||
            !float.IsFinite(rx) || !float.IsFinite(ry) || !float.IsFinite(rz) || !float.IsFinite(rw) ||
            !float.IsFinite(fov) || fov < 5f || fov > 120f)
        {
            return;
        }

        float magSq = rx * rx + ry * ry + rz * rz + rw * rw;
        if (magSq < 1e-6f)
            return;

        Transform tr = cam.transform;
        if (tr == null)
            return;

        if (!_camOverrideActive || _overrideCam == null || _overrideCam.GetInstanceID() != cam.GetInstanceID())
        {
            RestoreCameraOverrideFov();
            _overrideCam = cam;
            _savedOverrideFov = cam.fieldOfView;
            _camOverrideActive = true;
        }

        float invLen = 1f / Mathf.Sqrt(magSq);
        tr.position = new Vector3(px, py, pz);
        tr.rotation = new Quaternion(rx * invLen, ry * invLen, rz * invLen, rw * invLen);
        cam.fieldOfView = fov;
        _writtenOverrideFov = cam.fieldOfView;
    }

    internal static void OnMatchShutdown()
    {
        _readyToBlit = false;
        _wasViewportVisible = false;
        _visualsAre2D = false;
        _is2DView = false;
        _lastVisuals = -1;
        _lastVisualsPollMs = 0;
        _matchController = null;
        _coverUntilMs = 0;
        _minSeqToBlit = 0;
        _fpsSampleMs = 0;
        _fpsSampleSeq = 0;
        _measuredUe5Fps = 0f;
        _lastSeenFrameSeq = 0;
        _lastNewFrameMs = 0;
        _activeMatchCam = null;
        _uiPanelRt = null;
        _loggedUiRt = false;
        RestoreCameraState();
        if (_mmfInitialized && _basePtr != null)
        {
            var block = (SharedVideoBlock*)_basePtr;
            block->ViewportVisible = 0;
            block->FmHeartbeatMs = GetTickCount64();
        }
    }

    internal static void Dispose()
    {
        _readyToBlit = false;
        _injectionRequested = false;
        _uiPanelRt = null;
        _loggedUiRt = false;
        RestoreCameraState();
        UnregisterRenderHook();
        ReleaseSlotTextures();

        if (_uiBlendMat != null)
        {
            try { UnityEngine.Object.Destroy(_uiBlendMat); } catch { }
            _uiBlendMat = null;
        }
        _triedUiBlendMat = false;

        if (_dummyTex != null)
        {
            try { UnityEngine.Object.Destroy(_dummyTex); } catch { }
            _dummyTex = null;
        }

        if (_d3dInitialized && _nativeLoaded)
        {
            try { FM27Tex_Shutdown(); } catch { }
            _d3dInitialized = false;
        }

        if (_mmfInitialized)
        {
            try
            {
                if (_basePtr != null)
                {
                    var block = (SharedVideoBlock*)_basePtr;
                    block->ViewportVisible = 0;
                    block->InjectionRequested = 0;
                    block->FmHeartbeatMs = 0;
                }
            }
            catch { }

            try { _accessor?.SafeMemoryMappedViewHandle.ReleasePointer(); } catch { }
            _basePtr = null;
            try { _accessor?.Dispose(); } catch { }
            _accessor = null;
            try { _mmf?.Dispose(); } catch { }
            _mmf = null;
            _mmfInitialized = false;
        }
    }

    private static bool EnsureMmf()
    {
        if (_mmfInitialized)
            return true;

        try
        {
            SharedVideoSchema.ValidateLayout();
            _mmf = MemoryMappedFile.CreateOrOpen(
                SharedVideoSchema.MapName,
                SharedVideoSchema.TotalBytes,
                MemoryMappedFileAccess.ReadWrite);
            _accessor = _mmf.CreateViewAccessor(0, SharedVideoSchema.TotalBytes, MemoryMappedFileAccess.ReadWrite);
            _accessor.SafeMemoryMappedViewHandle.AcquirePointer(ref _basePtr);
            _basePtr += _accessor.PointerOffset;

            var block = (SharedVideoBlock*)_basePtr;
            if (block->Magic != SharedVideoSchema.MagicValue || block->Version != SharedVideoSchema.SchemaVersion)
            {
                Unsafe.InitBlockUnaligned(_basePtr, 0, SharedVideoSchema.TotalBytes);
                block->Magic = SharedVideoSchema.MagicValue;
                block->Version = SharedVideoSchema.SchemaVersion;
                block->TotalBytes = SharedVideoSchema.TotalBytes;
                block->SlotCount = SharedVideoSchema.MaxSlots;
            }

            block->FmPid = (uint)Environment.ProcessId;
            block->FmHeartbeatMs = GetTickCount64();
            _mmfInitialized = true;
            return true;
        }
        catch (Exception ex)
        {
            LogRateLimited("SharedVideo:EnsureMmf", ex);
            return false;
        }
    }

    private static void EnsureRenderHook()
    {
        if (_renderHookRegistered)
            return;

        try
        {
            _endCameraHandler = OnEndCameraRendering;
            RenderPipelineManager.add_endCameraRendering(_endCameraHandler);
            _renderHookRegistered = true;
            Plugin.PluginLog?.LogInfo("[SharedVideo] Registered RenderPipelineManager.endCameraRendering hook.");
        }
        catch (Exception ex)
        {
            LogRateLimited("SharedVideo:EnsureRenderHook", ex);
        }
    }

    private static void UnregisterRenderHook()
    {
        if (!_renderHookRegistered || _endCameraHandler == null)
            return;

        try
        {
            RenderPipelineManager.remove_endCameraRendering(_endCameraHandler);
        }
        catch { }
        _endCameraHandler = null;
        _renderHookRegistered = false;
    }

    private static void OnEndCameraRendering(ScriptableRenderContext ctx, Camera cam)
    {
        if (cam == null || _activeMatchCam == null || _basePtr == null || (!_readyToBlit && !_injectionRequested))
            return;

        try
        {
            if (cam.GetInstanceID() != _activeMatchCam.GetInstanceID())
                return;

            bool covering = !_readyToBlit;
            if (covering && !IsCovering())
                return;

            var block = (SharedVideoBlock*)_basePtr;
            uint latest = block->LatestSlot;
            if (!covering && latest >= SharedVideoSchema.MaxSlots)
                return;

            Texture2D tex = covering ? Texture2D.blackTexture : _slotTextures[latest];
            if (tex == null)
                return;

            if (covering && (_uiPanelRt == null || !_uiPanelRt.IsCreated()))
                _uiPanelRt = FindDefaultUiPanelTarget();

            bool prevSrgb = GL.sRGBWrite;
            try
            {
                GL.sRGBWrite = false;
                if (_flipY)
                    Graphics.Blit(tex, (RenderTexture)null, new Vector2(1f, -1f), new Vector2(0f, 1f));
                else
                    Graphics.Blit(tex, (RenderTexture)null);

                if (_uiPanelRt != null && EnsureUiBlendMaterial())
                {
                    GL.sRGBWrite = _uiPanelRt.sRGB;
                    Graphics.Blit(_uiPanelRt, (RenderTexture)null, _uiBlendMat);
                }
            }
            finally
            {
                GL.sRGBWrite = prevSrgb;
            }

            if (!covering)
                _lastBlittedSeq = block->FrameSeq;
        }
        catch (Exception ex)
        {
            LogRateLimited("SharedVideo:Blit", ex);
        }
    }

    private static bool EnsureUiBlendMaterial()
    {
        if (_uiBlendMat != null)
            return true;
        if (_triedUiBlendMat)
            return false;

        _triedUiBlendMat = true;
        string[] candidates = { "UI/Default", "Sprites/Default", "Unlit/Transparent" };
        for (int i = 0; i < candidates.Length; i++)
        {
            Shader s = Shader.Find(candidates[i]);
            if (s != null)
            {
                _uiBlendMat = new Material(s) { hideFlags = HideFlags.HideAndDontSave };
                Plugin.PluginLog?.LogInfo($"[SharedVideo] UI blend shader: '{candidates[i]}'");
                return true;
            }
        }

        try
        {
            Shader[] allShaders = Resources.FindObjectsOfTypeAll<Shader>();
            if (allShaders != null)
            {
                for (int i = 0; i < allShaders.Length; i++)
                {
                    Shader s = allShaders[i];
                    if (s == null) continue;
                    if (s.name == "UI/Default" || s.name == "Sprites/Default")
                    {
                        _uiBlendMat = new Material(s) { hideFlags = HideFlags.HideAndDontSave };
                        Plugin.PluginLog?.LogInfo($"[SharedVideo] UI blend shader (fallback scan): '{s.name}'");
                        return true;
                    }
                }
            }
        }
        catch { }

        Plugin.PluginLog?.LogWarning("[SharedVideo] No UI blend shader found (tried UI/Default, Sprites/Default, Unlit/Transparent).");
        return false;
    }

    private static RenderTexture FindDefaultUiPanelTarget()
    {
        try
        {
            UIDocument[] docs = UnityEngine.Object.FindObjectsOfType<UIDocument>();
            if (docs == null)
                return null;

            RenderTexture fallback = null;
            for (int i = 0; i < docs.Length; i++)
            {
                UIDocument doc = docs[i];
                if (doc == null || !doc.isActiveAndEnabled)
                    continue;
                PanelSettings ps = doc.panelSettings;
                if (ps == null || ps.targetTexture == null)
                    continue;
                if (ps.name == "DefaultLayerSettings")
                    return ps.targetTexture;
                if (fallback == null)
                    fallback = ps.targetTexture;
            }
            return fallback;
        }
        catch (Exception ex)
        {
            LogRateLimited("SharedVideo:FindUiRt", ex);
            return null;
        }
    }

    private static bool TryInitD3D()
    {
        try
        {
            if (_dummyTex == null)
            {
                _dummyTex = new Texture2D(1, 1, TextureFormat.RGBA32, false);
                _dummyTex.SetPixel(0, 0, Color.black);
                _dummyTex.Apply(false, false);
            }

            IntPtr srvPtr = _dummyTex.GetNativeTexturePtr();
            if (srvPtr == IntPtr.Zero)
                return false;

            int rc = FM27Tex_InitFromUnitySrv(srvPtr);
            if (rc != 0)
            {
                Plugin.PluginLog?.LogWarning($"[SharedVideo] FM27Tex_InitFromUnitySrv failed rc={rc} hr=0x{FM27Tex_GetLastHResult():X8}");
                return false;
            }

            _d3dInitialized = true;
            Plugin.PluginLog?.LogInfo("[SharedVideo] Initialized D3D11.1 device from Unity SRV.");
            return true;
        }
        catch (Exception ex)
        {
            LogRateLimited("SharedVideo:TryInitD3D", ex);
            return false;
        }
    }

    private static bool OpenSharedSlots(uint ue5Pid, uint generation, uint slotCount, uint expectedDxgiFormat)
    {
        ReleaseSlotTextures();

        uint openedW = 0, openedH = 0, openedFmt = 0;
        for (int i = 0; i < (int)slotCount; i++)
        {
            string name = $"{SharedVideoSchema.TexNamePrefix}{i}";
            int rc = FM27Tex_OpenSlot(i, name, expectedDxgiFormat, out IntPtr srvPtr, out uint w, out uint h, out uint actualFmt);
            if (rc != 0 || srvPtr == IntPtr.Zero || w == 0 || h == 0)
            {
                Plugin.PluginLog?.LogWarning($"[SharedVideo] FM27Tex_OpenSlot[{i}] '{name}' failed rc={rc} hr=0x{FM27Tex_GetLastHResult():X8}");
                ReleaseSlotTextures();
                return false;
            }

            TextureFormat unityFmt = MapDxgiToUnityFormat(actualFmt);
            Texture2D ext = Texture2D.CreateExternalTexture((int)w, (int)h, unityFmt, false, false, srvPtr);
            if (ext == null)
            {
                Plugin.PluginLog?.LogWarning($"[SharedVideo] CreateExternalTexture[{i}] failed ({w}x{h} {unityFmt}).");
                ReleaseSlotTextures();
                return false;
            }

            ext.wrapMode = TextureWrapMode.Clamp;
            ext.filterMode = FilterMode.Bilinear;
            _slotTextures[i] = ext;
            openedW = w;
            openedH = h;
            openedFmt = actualFmt;
        }

        _openedUe5Pid = ue5Pid;
        _openedGeneration = generation;
        _openedSlotCount = slotCount;
        _openedWidth = openedW;
        _openedHeight = openedH;
        _openedFormat = openedFmt;
        Plugin.PluginLog?.LogInfo($"[SharedVideo] Opened {slotCount} shared textures: {openedW}x{openedH} dxgi={openedFmt} gen={generation} pid={ue5Pid}");
        return true;
    }

    private static void ReleaseSlotTextures()
    {
        for (int i = 0; i < _slotTextures.Length; i++)
        {
            if (_slotTextures[i] != null)
            {
                try { UnityEngine.Object.Destroy(_slotTextures[i]); } catch { }
                _slotTextures[i] = null;
            }
            if (_nativeLoaded && _d3dInitialized)
            {
                try { FM27Tex_ReleaseSlot(i); } catch { }
            }
        }
        _openedUe5Pid = 0;
        _openedGeneration = 0;
        _openedSlotCount = 0;
    }

    private static void ApplyCameraSuppression(Camera cam)
    {
        if (cam == null)
            return;

        if (_cameraSuppressed && _suppressedCam != null && _suppressedCam.GetInstanceID() == cam.GetInstanceID())
            return;

        if (_cameraSuppressed)
            RestoreCameraState();

        _suppressedCam = cam;
        if (cam.cullingMask != 0) // 0 is our own value coming back; keep the last real one
        {
            _savedCullMask = cam.cullingMask;
            _savedClearFlags = cam.clearFlags;
        }

        cam.cullingMask = 0;
        cam.clearFlags = CameraClearFlags.Nothing;

        _cameraSuppressed = true;
    }

    private static void RestoreCameraOverrideFov()
    {
        if (!_camOverrideActive)
            return;

        try
        {
            // A different value means FM27 has already set its own zoom, for example for the 2D view.
            if (_overrideCam != null && _savedOverrideFov >= 5f && _savedOverrideFov <= 120f &&
                Mathf.Abs(_overrideCam.fieldOfView - _writtenOverrideFov) < 0.01f)
            {
                _overrideCam.fieldOfView = _savedOverrideFov;
            }
        }
        catch { }
        finally
        {
            _overrideCam = null;
            _camOverrideActive = false;
        }
    }

    private static void RestoreCameraState()
    {
        RestoreCameraOverrideFov();
        if (!_cameraSuppressed)
            return;

        try
        {
            if (_suppressedCam != null)
            {
                // If FM27 set the camera up for another view in the meantime, its values win over the saved ones.
                if (_suppressedCam.cullingMask == 0)
                    _suppressedCam.cullingMask = _savedCullMask;
                if (_suppressedCam.clearFlags == CameraClearFlags.Nothing)
                    _suppressedCam.clearFlags = _savedClearFlags;
            }
        }
        catch { }
        finally
        {
            _suppressedCam = null;
            _cameraSuppressed = false;
        }
    }

    private static TextureFormat MapDxgiToUnityFormat(uint dxgiFmt)
    {
        // DXGI_FORMAT values: R8G8B8A8_UNORM = 28, R8G8B8A8_UNORM_SRGB = 29,
        // B8G8R8A8_UNORM = 87, B8G8R8A8_UNORM_SRGB = 91, R10G10B10A2_UNORM = 24
        return dxgiFmt switch
        {
            87 or 91 => TextureFormat.BGRA32,
            _ => TextureFormat.RGBA32
        };
    }

    /// <summary>Reads whether FM27 shows the match in 3D or 2D. If that fails, the view counts as 3D, as it did before.</summary>
    private static void PollVisuals(MatchPlaybackController controller, Camera cam, ulong nowMs)
    {
        // In 2D and during the black cover every frame counts, because the wrong picture shows until the change is noticed.
        if (controller == null || (!_visualsAre2D && _coverUntilMs == 0 && nowMs - _lastVisualsPollMs < VisualsPollMs))
            return;
        _lastVisualsPollMs = nowMs;

        try
        {
            int visuals = ReadVisuals(controller);
            _visualsAre2D = visuals == 1;
            if (visuals == _lastVisuals)
                return;

            _lastVisuals = visuals;
            string view = visuals switch { 0 => "3D", 1 => "2D", 2 => "simulation", _ => $"unknown value {visuals}, treated as 3D" };
            string camState = cam == null
                ? "none"
                : $"on={cam.isActiveAndEnabled} mask=0x{cam.cullingMask:X8} clear={cam.clearFlags} ortho={cam.orthographic}";
            Plugin.PluginLog?.LogInfo(
                $"[SharedVideo] FM27 match view -> {view} (camera {camState}, suppressed={_cameraSuppressed} savedMask=0x{_savedCullMask:X8} savedClear={_savedClearFlags})");
        }
        catch (Exception ex)
        {
            _visualsAre2D = false;
            LogRateLimited("SharedVideo:Visuals", ex);
        }
    }

    /// <summary>
    /// FM.Match.Visuals: 0 = 3D, 1 = 2D, 2 = simulation. Use Value here: the generated m_value getter boxes twice and returns junk.
    /// Kept out of line so that a game update that removes the property fails inside the caller's try.
    /// </summary>
    [MethodImpl(MethodImplOptions.NoInlining)]
    private static int ReadVisuals(MatchPlaybackController controller) => (int)controller.m_currentVisuals.Value;

    private static Camera FindMainMatchCamera()
    {
        try
        {
            var camDir = UnityEngine.Object.FindObjectOfType<CameraDirectorComponent>();
            if (camDir != null && camDir.m_mainMatchCamera != null)
                return camDir.m_mainMatchCamera;
        }
        catch { }
        return null;
    }

    private static void LogRateLimited(string context, Exception ex)
    {
        long now = Environment.TickCount64;
        if (now - _lastErrorTick < 5000)
            return;
        _lastErrorTick = now;
        Plugin.PluginLog?.LogWarning($"[{context}] {ex.GetType().Name}: {ex.Message}");
    }
}
