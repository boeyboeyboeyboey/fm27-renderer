using System;
using System.Runtime.InteropServices;
using BepInEx;
using BepInEx.Logging;
using BepInEx.Unity.IL2CPP;
using FM.Match;
using FM.Match.Animation;
using HarmonyLib;
using Unity.Cinemachine;

namespace FM27Gate1Probe;

[BepInPlugin("com.fm27renderer.gate1probe", "FM27 Gate 1 Probe", "0.1.0")]
public sealed class Plugin : BasePlugin
{
    internal static ManualLogSource PluginLog;
    private static Harmony _harmony;

    private static bool _f5WasDown;
    private static bool _f6WasDown;
    private static bool _f7WasDown;
    private static bool _f8WasDown;
    private static bool _f9WasDown;
    private static bool _f10WasDown;
    private static bool _f11WasDown;
    private static long _lastErrorTick;

    [DllImport("user32.dll")]
    private static extern short GetAsyncKeyState(int vKey);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    public override void Load()
    {
        PluginLog = Log;
        var maxClipSeconds = Config.Bind("Recorder", "MaxClipSeconds", 60f,
            "Match seconds per F9 clip. Recording stops after this many match seconds or on a second F9.");
        MatchClipRecorder.SetMaxClipDurationSeconds(maxClipSeconds.Value);
        CameraSettings.Load(Config);
        _harmony = new Harmony("com.fm27renderer.gate1probe");
        _harmony.PatchAll(typeof(Hooks));
        Log.LogInfo($"FM27 Gate 1 Probe loaded. Match hotkeys: F5=Cycle UE5 camera (Shift+F5=Officials), F6=Flip Y (Shift+F6=Lighting), F7=Toggle UE5 viewport (Shift+F7=Weather), F8=Inspect, F9=Record {(int)MatchClipRecorder.MaxClipDurationSeconds}s clip, F10=Toggle URP override, F11=Toggle live bridge.");
    }

    public override bool Unload()
    {
        MatchClipRecorder.StopRecording("plugin_unload");
        UiViewportProbe.Reset();
        Ue5ControlOverlay.Dispose();
        SharedVideoReceiver.Dispose();
        if (LiveBridgeEmitter.IsInitialized)
            LiveBridgeEmitter.Dispose();
        UrpProbe.Reset(destroyVolume: true);
        _harmony?.UnpatchSelf();
        return base.Unload();
    }

    internal static bool IsGameFocused()
    {
        IntPtr hwnd = GetForegroundWindow();
        if (hwnd == IntPtr.Zero)
            return false;
        GetWindowThreadProcessId(hwnd, out uint pid);
        return pid == (uint)Environment.ProcessId;
    }

    private static bool WasKeyPressed(int vKey, ref bool wasDown)
    {
        bool isDown = (GetAsyncKeyState(vKey) & 0x8000) != 0;
        bool pressed = isDown && !wasDown;
        wasDown = isDown;
        return pressed;
    }

    internal static void LogRateLimited(string context, Exception ex)
    {
        long now = Environment.TickCount64;
        if (now - _lastErrorTick < 5000)
            return;
        _lastErrorTick = now;
        PluginLog?.LogError($"[{context}] {ex.GetType().Name}: {ex.Message}");
    }

    internal static class Hooks
    {
        [HarmonyPatch(typeof(MatchPlaybackController), nameof(MatchPlaybackController.Update))]
        [HarmonyPostfix]
        private static void MatchPlaybackController_Update_Postfix(MatchPlaybackController __instance)
        {
            try
            {
                SharedVideoReceiver.Update(__instance);
            }
            catch (Exception ex)
            {
                LogRateLimited("SharedVideoUpdate", ex);
            }

            // Own try: the overlay also tells UE5 when a held camera button is released.
            try
            {
                Ue5ControlOverlay.Update(__instance);

                if (!IsGameFocused())
                {
                    _f5WasDown = false;
                    _f6WasDown = false;
                    _f7WasDown = false;
                    _f8WasDown = false;
                    _f9WasDown = false;
                    _f10WasDown = false;
                    _f11WasDown = false;
                    return;
                }

                bool shiftDown = (GetAsyncKeyState(0x10) & 0x8000) != 0;

                if (WasKeyPressed(0x74, ref _f5WasDown))
                {
                    SharedVideoReceiver.SendCommand(shiftDown
                        ? SharedVideoCommandId.ToggleOfficials
                        : SharedVideoCommandId.CycleCameraMode);
                }

                if (WasKeyPressed(0x75, ref _f6WasDown))
                {
                    if (shiftDown)
                        SharedVideoReceiver.SendCommand(SharedVideoCommandId.CycleLighting);
                    else
                        SharedVideoReceiver.ToggleFlipY();
                }

                if (WasKeyPressed(0x76, ref _f7WasDown))
                {
                    if (shiftDown)
                        SharedVideoReceiver.SendCommand(SharedVideoCommandId.CycleWeather);
                    else
                        SharedVideoReceiver.ToggleInjection();
                }

                if (WasKeyPressed(0x77, ref _f8WasDown))
                {
                    MatchClipRecorder.LogDiagnostics(__instance);
                    UrpProbe.LogDiagnostics();
                    UiViewportProbe.LogUiAndCameraDiagnostics(__instance);
                    PluginLog?.LogInfo($"[Diag:LiveBridge] {LiveBridgeEmitter.GetStatusSummary()}");
                    PluginLog?.LogInfo($"[Diag:SharedVideo] {SharedVideoReceiver.GetStatusSummary()}");
                }

                if (WasKeyPressed(0x78, ref _f9WasDown))
                {
                    MatchClipRecorder.ToggleRecording();
                }

                if (WasKeyPressed(0x79, ref _f10WasDown))
                {
                    UrpProbe.ToggleOverride();
                }

                if (WasKeyPressed(0x7A, ref _f11WasDown))
                {
                    LiveBridgeEmitter.ToggleStreaming();
                }
            }
            catch (Exception ex)
            {
                LogRateLimited("Update", ex);
            }
        }

        [HarmonyPatch(typeof(Match3DAnimation), nameof(Match3DAnimation.UpdateCharacterAnimation))]
        [HarmonyPostfix]
        private static void Match3DAnimation_UpdateCharacterAnimation_Postfix(Match3DAnimation __instance)
        {
            try
            {
                MatchClipRecorder.OnAnimationUpdated(__instance);
                LiveBridgeEmitter.OnAnimationUpdated(__instance);
            }
            catch (Exception ex)
            {
                LogRateLimited("OnAnimationUpdated", ex);
            }
        }

        [HarmonyPatch(typeof(MatchPlaybackController), nameof(MatchPlaybackController.LateUpdate))]
        [HarmonyPostfix]
        private static void MatchPlaybackController_LateUpdate_Postfix()
        {
            try
            {
                UrpProbe.OnMatchLateUpdate();
            }
            catch (Exception ex)
            {
                LogRateLimited("MatchLateUpdate", ex);
            }
        }

        [HarmonyPatch(typeof(CinemachineBrain), nameof(CinemachineBrain.LateUpdate))]
        [HarmonyPostfix]
        private static void CinemachineBrain_LateUpdate_Postfix(CinemachineBrain __instance)
        {
            try
            {
                if (LiveBridgeEmitter.IsMatchStreaming)
                    LiveBridgeEmitter.OnCinemachineLateUpdate(__instance);
                UrpProbe.OnCinemachineLateUpdate(__instance);
            }
            catch (Exception ex)
            {
                LogRateLimited("CinemachineLateUpdate", ex);
            }

            // Own try: an error in the live link or the URP probe must not drop recorded camera frames.
            try
            {
                MatchClipRecorder.OnCinemachineLateUpdate(__instance);
            }
            catch (Exception ex)
            {
                LogRateLimited("RecorderCamera", ex);
            }

            // Apply reverse camera override LAST so LiveBridgeEmitter and MatchClipRecorder capture
            // FM27's native camera, while FM27's PlayerBillboards and pitch-click raycasts match UE5.
            try
            {
                SharedVideoReceiver.OnCinemachineLateUpdate(__instance);
            }
            catch (Exception ex)
            {
                LogRateLimited("SharedVideoCameraOverride", ex);
            }
        }

        [HarmonyPatch(typeof(MatchPlaybackController), nameof(MatchPlaybackController.Shutdown))]
        [HarmonyPrefix]
        private static void MatchPlaybackController_Shutdown_Prefix(MatchPlaybackController __instance)
        {
            try
            {
                MatchClipRecorder.StopRecording("match_shutdown");
                MatchClipRecorder.ClearMatchContext();
                UiViewportProbe.Reset();
                Ue5ControlOverlay.OnMatchShutdown(__instance);
                SharedVideoReceiver.OnMatchShutdown();
                if (LiveBridgeEmitter.IsInitialized)
                    LiveBridgeEmitter.OnMatchShutdown();
                UrpProbe.Reset(destroyVolume: true);
            }
            catch (Exception ex)
            {
                LogRateLimited("Shutdown", ex);
            }
        }
    }
}
