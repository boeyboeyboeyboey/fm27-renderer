using System;
using System.Collections.Generic;
using FM.Graphics;
using FM.Graphics.Lighting;
using FM.Match.Camera;
using UnityEngine;
using UnityEngine.Rendering;

namespace FM27Gate1Probe;

internal static class UrpProbe
{
    private static bool _overrideActive;

    private static Camera _cachedCamera;
    private static float _origFov;

    private static PresetLightingSystem _cachedLighting;
    private static float _origFogMultiplier;

    private static Light _cachedLight;
    private static float _origLightIntensity;
    private static Color _origLightColor;
    private static float _origLightTemp;

    private static DetailedGrassController _cachedGrass;
    private static float _origGrassHeight;
    private static float _origGrassDistance;

    internal static void LogDiagnostics()
    {
        var log = Plugin.PluginLog;
        if (log == null)
            return;

        var camDir = UnityEngine.Object.FindObjectOfType<CameraDirectorComponent>();
        var cam = camDir != null ? camDir.m_mainMatchCamera : null;
        string camDesc = cam != null
            ? $"fov={cam.fieldOfView:F1} near={cam.nearClipPlane:F2} far={cam.farClipPlane:F1} pos={cam.transform.position}"
            : "none";

        var pls = UnityEngine.Object.FindObjectOfType<PresetLightingSystem>();
        var light = ResolveKeyLight(pls);
        string plsDesc = pls != null
            ? $"floodlights={pls.m_floodlightsOn} fogMult={pls._FogMultiplier_k__BackingField:F2} umbraSupport={pls.IsUmbraShadowsSupport()} radiantSupport={pls.IsRadiantGISupported()}"
            : "none";
        string lightDesc = light != null
            ? $"{light.name}(intensity={light.intensity:F2}, temp={light.colorTemperature:F0}K, shadows={light.shadows})"
            : "none";

        var grass = UnityEngine.Object.FindObjectOfType<DetailedGrassController>();
        string grassDesc = grass != null
            ? $"enabled={grass.m_enabled} height={grass.m_grassHeight:F3} maxDist={grass.m_maxGrassDistance:F1} shader={(grass.m_grassMaterial != null && grass.m_grassMaterial.shader != null ? grass.m_grassMaterial.shader.name : "null")}"
            : "none";

        var qm = pls != null ? pls.m_urpQualityManager : null;
        string urpDesc = qm != null
            ? $"tier={qm.CurrentQualityTier} scale={qm.RenderScale:F2} MSAA={qm.MSAA} Shadows={qm.Shadows} " +
              $"RadiantGI={qm.RadiantGI} UmbraFeature={(URPQualityManager.s_umbraRendererFeature != null)} RadiantFeature={(URPQualityManager.s_radiantGIRendererFeature != null)}"
            : $"qm=null UmbraFeature={(URPQualityManager.s_umbraRendererFeature != null)} RadiantFeature={(URPQualityManager.s_radiantGIRendererFeature != null)}";

        var volumes = UnityEngine.Object.FindObjectsOfType<Volume>();
        var volSummary = new List<string>();
        if (volumes != null)
        {
            for (int i = 0; i < Math.Min(6, volumes.Length); i++)
            {
                Volume v = volumes[i];
                var profile = v.sharedProfile != null ? v.sharedProfile : v.profile;
                int compCount = profile != null && profile.components != null ? profile.components.Count : 0;
                volSummary.Add($"{v.name}(global={v.isGlobal},w={v.weight:F2},comps={compCount})");
            }
        }

        log.LogInfo($"[Diag:URP] Camera: {camDesc}");
        log.LogInfo($"[Diag:URP] Lighting: {plsDesc} | KeyLight: {lightDesc}");
        log.LogInfo($"[Diag:URP] Grass: {grassDesc}");
        log.LogInfo($"[Diag:URP] Quality: {urpDesc}");
        log.LogInfo($"[Diag:URP] Volumes({(volumes != null ? volumes.Length : 0)}): {string.Join(", ", volSummary)}");
    }

    internal static void ToggleOverride()
    {
        if (_overrideActive)
        {
            Reset();
            return;
        }

        ApplyOverride();
    }

    private static void ApplyOverride()
    {
        var log = Plugin.PluginLog;
        var camDir = UnityEngine.Object.FindObjectOfType<CameraDirectorComponent>();
        var cam = camDir != null ? camDir.m_mainMatchCamera : null;
        var pls = UnityEngine.Object.FindObjectOfType<PresetLightingSystem>();
        var light = ResolveKeyLight(pls);
        var grass = UnityEngine.Object.FindObjectOfType<DetailedGrassController>();

        if (cam == null && pls == null && light == null && grass == null)
        {
            log?.LogWarning("[URPProbe] No match URP components found yet. Open a 3D match first.");
            return;
        }

        var changes = new List<string>();

        if (cam != null)
        {
            _cachedCamera = cam;
            _origFov = cam.fieldOfView;
            cam.fieldOfView = Math.Max(15f, _origFov - 10f);
            changes.Add($"Camera.fov {_origFov:F1}->{cam.fieldOfView:F1}");
        }

        if (pls != null)
        {
            _cachedLighting = pls;
            _origFogMultiplier = pls._FogMultiplier_k__BackingField;
            pls._FogMultiplier_k__BackingField = 0.25f;
            changes.Add($"FogMult {_origFogMultiplier:F2}->{pls._FogMultiplier_k__BackingField:F2}");
        }

        if (light != null)
        {
            _cachedLight = light;
            _origLightIntensity = light.intensity;
            _origLightColor = light.color;
            _origLightTemp = light.colorTemperature;
            light.intensity = _origLightIntensity * 1.5f;
            light.color = new Color(1.0f, 0.90f, 0.78f, 1.0f);
            if (light.useColorTemperature)
                light.colorTemperature = 5000f;
            changes.Add($"Light({light.name}).intensity {_origLightIntensity:F2}->{light.intensity:F2}");
        }

        if (grass != null)
        {
            _cachedGrass = grass;
            _origGrassHeight = grass.m_grassHeight;
            _origGrassDistance = grass.m_maxGrassDistance;
            grass.m_grassHeight = _origGrassHeight * 2.5f;
            grass.m_maxGrassDistance = _origGrassDistance * 2.0f;
            changes.Add($"Grass.height {_origGrassHeight:F3}->{grass.m_grassHeight:F3}, dist {_origGrassDistance:F1}->{grass.m_maxGrassDistance:F1}");
        }

        _overrideActive = true;
        log?.LogInfo($"[URPProbe] Override ON: {string.Join(" | ", changes)}");
    }

    internal static void Reset()
    {
        if (!_overrideActive)
            return;

        if (_cachedCamera != null)
            _cachedCamera.fieldOfView = _origFov;

        if (_cachedLighting != null)
            _cachedLighting._FogMultiplier_k__BackingField = _origFogMultiplier;

        if (_cachedLight != null)
        {
            _cachedLight.intensity = _origLightIntensity;
            _cachedLight.color = _origLightColor;
            if (_cachedLight.useColorTemperature)
                _cachedLight.colorTemperature = _origLightTemp;
        }

        if (_cachedGrass != null)
        {
            _cachedGrass.m_grassHeight = _origGrassHeight;
            _cachedGrass.m_maxGrassDistance = _origGrassDistance;
        }

        _cachedCamera = null;
        _cachedLighting = null;
        _cachedLight = null;
        _cachedGrass = null;
        _overrideActive = false;

        Plugin.PluginLog?.LogInfo("[URPProbe] Override OFF: original URP values restored.");
    }

    private static Light ResolveKeyLight(PresetLightingSystem pls)
    {
        if (pls == null)
            return null;
        if (pls.m_shadowLight != null)
            return pls.m_shadowLight;
        return pls.m_sun != null ? pls.m_sun.GetComponent<Light>() : null;
    }
}
