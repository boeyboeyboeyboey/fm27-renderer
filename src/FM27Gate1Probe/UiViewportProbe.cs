using System;
using FM.Match;
using FM.Match.Camera;
using UnityEngine;
using UnityEngine.Rendering.Universal;
using UnityEngine.UIElements;

namespace FM27Gate1Probe;

internal static class UiViewportProbe
{
    private const int MaxUiDocsToLog = 30;

    private static Camera _culledCamera;
    private static int _savedCullingMask;
    private static bool _cullTestActive;

    internal static void LogUiAndCameraDiagnostics(MatchPlaybackController controller)
    {
        var log = Plugin.PluginLog;
        if (log == null)
            return;

        log.LogInfo($"[Diag:UiProbe] Screen={Screen.width}x{Screen.height} Gfx={SystemInfo.graphicsDeviceType} ({SystemInfo.graphicsDeviceVersion}) controller={(controller != null ? controller.name : "null")}");

        Camera mainMatchCam = FindMainMatchCamera();
        Camera mainCam = Camera.main;

        Camera[] cameras = null;
        try
        {
            cameras = Camera.allCameras;
        }
        catch (Exception ex)
        {
            log.LogWarning($"[Diag:UiProbe] Camera.allCameras failed: {ex.GetType().Name}: {ex.Message}");
        }

        int camCount = cameras != null ? cameras.Length : 0;
        log.LogInfo($"[Diag:UiProbe] Cameras({camCount}) mainMatchCam={(mainMatchCam != null ? mainMatchCam.name : "null")} Camera.main={(mainCam != null ? mainCam.name : "null")} cullTestActive={_cullTestActive}");

        if (cameras != null)
        {
            for (int i = 0; i < cameras.Length; i++)
            {
                Camera cam = cameras[i];
                if (cam == null)
                    continue;

                try
                {
                    bool isMatch = mainMatchCam != null && cam.GetInstanceID() == mainMatchCam.GetInstanceID();
                    bool isMain = mainCam != null && cam.GetInstanceID() == mainCam.GetInstanceID();
                    string flags = (isMatch ? "[MAIN_MATCH]" : "") + (isMain ? "[CAMERA_MAIN]" : "");

                    RenderTexture rt = cam.targetTexture;
                    string rtDesc = rt != null ? $"{rt.name}({rt.width}x{rt.height} {rt.format})" : "null(backbuffer)";

                    string urpDesc = "urpData=none";
                    try
                    {
                        var urpData = cam.GetComponent<UniversalAdditionalCameraData>();
                        if (urpData != null)
                        {
                            int stackCount = urpData.cameraStack != null ? urpData.cameraStack.Count : 0;
                            urpDesc = $"renderType={urpData.renderType} stack={stackCount} postFx={urpData.renderPostProcessing}";
                        }
                    }
                    catch (Exception ex)
                    {
                        urpDesc = $"urpData=err({ex.GetType().Name})";
                    }

                    Rect r = cam.rect;
                    Rect pr = cam.pixelRect;
                    log.LogInfo(
                        $"[Diag:UiProbe] Cam[{i}] '{cam.name}'{flags} enabled={cam.enabled} active={cam.isActiveAndEnabled} " +
                        $"depth={cam.depth:F1} rect=({r.x:F2},{r.y:F2},{r.width:F2},{r.height:F2}) " +
                        $"pixelRect=({pr.x:F0},{pr.y:F0},{pr.width:F0},{pr.height:F0}) " +
                        $"cullMask=0x{cam.cullingMask:X8} clearFlags={cam.clearFlags} type={cam.cameraType} " +
                        $"target={rtDesc} {urpDesc}");
                }
                catch (Exception ex)
                {
                    log.LogWarning($"[Diag:UiProbe] Cam[{i}] inspect failed: {ex.GetType().Name}: {ex.Message}");
                }
            }
        }

        UIDocument[] uiDocs = null;
        try
        {
            uiDocs = UnityEngine.Object.FindObjectsOfType<UIDocument>();
        }
        catch (Exception ex)
        {
            log.LogWarning($"[Diag:UiProbe] FindObjectsOfType<UIDocument> failed: {ex.GetType().Name}: {ex.Message}");
        }

        int docCount = uiDocs != null ? uiDocs.Length : 0;
        int logged = 0;
        log.LogInfo($"[Diag:UiProbe] UIDocuments(total={docCount}, logging up to {MaxUiDocsToLog} active)");
        if (uiDocs != null)
        {
            for (int i = 0; i < uiDocs.Length && logged < MaxUiDocsToLog; i++)
            {
                UIDocument doc = uiDocs[i];
                if (doc == null || !doc.isActiveAndEnabled)
                    continue;

                try
                {
                    string goName = doc.gameObject != null ? doc.gameObject.name : "null";
                    PanelSettings ps = doc.panelSettings;
                    string psDesc;
                    if (ps != null)
                    {
                        RenderTexture psRt = ps.targetTexture;
                        string psRtDesc = psRt != null ? $"{psRt.width}x{psRt.height}" : "null";
                        psDesc = $"panel='{ps.name}' pSort={ps.sortingOrder} pTarget={psRtDesc} clearColor={ps.clearColor} clearDepth={ps.clearDepthStencil}";
                    }
                    else
                    {
                        psDesc = "panel=null";
                    }

                    log.LogInfo($"[Diag:UiProbe] UIDoc[{logged}] go='{goName}' sort={doc.sortingOrder:F1} {psDesc}");
                    logged++;
                }
                catch (Exception ex)
                {
                    log.LogWarning($"[Diag:UiProbe] UIDoc inspect failed: {ex.GetType().Name}: {ex.Message}");
                }
            }
        }
    }

    internal static void ToggleMatchCameraCullTest()
    {
        var log = Plugin.PluginLog;
        if (_cullTestActive)
        {
            RestoreCullMask(log);
            return;
        }

        Camera cam = FindMainMatchCamera() ?? Camera.main;
        if (cam == null)
        {
            log?.LogWarning("[Diag:UiProbe] No active match camera found for F7 cull test.");
            return;
        }

        _culledCamera = cam;
        _savedCullingMask = cam.cullingMask;
        cam.cullingMask = 0;
        _cullTestActive = true;
        log?.LogInfo($"[Diag:UiProbe] MatchCamera '{cam.name}' cullingMask -> 0 (saved=0x{_savedCullingMask:X8})");
    }

    internal static void Reset()
    {
        if (_cullTestActive)
            RestoreCullMask(Plugin.PluginLog);
    }

    private static void RestoreCullMask(BepInEx.Logging.ManualLogSource log)
    {
        try
        {
            if (_culledCamera != null)
            {
                _culledCamera.cullingMask = _savedCullingMask;
                log?.LogInfo($"[Diag:UiProbe] MatchCamera '{_culledCamera.name}' cullingMask restored -> 0x{_savedCullingMask:X8}");
            }
        }
        catch (Exception ex)
        {
            log?.LogWarning($"[Diag:UiProbe] RestoreCullMask failed: {ex.GetType().Name}: {ex.Message}");
        }
        finally
        {
            _culledCamera = null;
            _savedCullingMask = 0;
            _cullTestActive = false;
        }
    }

    private static Camera FindMainMatchCamera()
    {
        try
        {
            var camDir = UnityEngine.Object.FindObjectOfType<CameraDirectorComponent>();
            if (camDir != null && camDir.m_mainMatchCamera != null)
                return camDir.m_mainMatchCamera;
        }
        catch (Exception ex)
        {
            Plugin.LogRateLimited("UiProbe:FindMainMatchCamera", ex);
        }

        return null;
    }
}
