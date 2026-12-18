using System;
using System.Collections.Generic;
using FM.Graphics;
using FM.Graphics.Lighting;
using FM.Match.Camera;
using Unity.Cinemachine;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.Universal;

namespace FM27Gate1Probe;

internal static class UrpProbe
{
    private const float FovDeltaDegrees = 12f;
    private const float ProbeGrassHeight = 0.06f;
    private const float ProbeGrassDistance = 250f;
    private const float ProbeFogMultiplier = 0.15f;
    private const float ProbeLightBoost = 1.8f;

    private static bool _overrideActive;

    private static GameObject _probeVolumeGo;
    private static Volume _probeVolume;

    private static Camera _cachedCamera;
    private static PresetLightingSystem _cachedLighting;
    private static float _origFogMultiplier;

    private static Light _cachedLight;
    private static float _origLightIntensity;
    private static Color _origLightColor;
    private static float _origLightTemp;
    private static bool _origUseColorTemp;

    private static DetailedGrassController _cachedGrass;
    private static bool _origGrassEnabled;
    private static float _origGrassHeight;
    private static float _origGrassDistance;
    private static float _origGrassMinSize;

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
            ? $"enabled={grass.m_enabled} height={grass.m_grassHeight:F3} maxDist={grass.m_maxGrassDistance:F1} minSize={grass.m_minSizeOnScreen:F3} shader={(grass.m_grassMaterial != null && grass.m_grassMaterial.shader != null ? grass.m_grassMaterial.shader.name : "null")}"
            : "none";

        // Since the 9 Dec 2026 patch m_urpQualityManager is the IURPQualityManager interface, which has no RenderScale or MSAA.
        var qmi = pls != null ? pls.m_urpQualityManager : null;
        var qm = qmi != null ? qmi.TryCast<URPQualityManager>() : null;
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
                volSummary.Add($"{v.name}(global={v.isGlobal},p={v.priority:F0},w={v.weight:F2},comps={compCount})");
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
            Reset(destroyVolume: false);
            return;
        }

        ApplyOverride();
    }

    internal static void OnCinemachineLateUpdate(CinemachineBrain brain)
    {
        if (!_overrideActive)
            return;

        Camera cam = brain != null && brain.OutputCamera != null ? brain.OutputCamera : _cachedCamera;
        if (cam != null)
            cam.fieldOfView = Math.Max(15f, cam.fieldOfView - FovDeltaDegrees);
    }

    internal static void OnMatchLateUpdate()
    {
        if (!_overrideActive)
            return;

        ApplyFrameOverrides();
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
            changes.Add($"Camera.fov -{FovDeltaDegrees:F0}deg (after CinemachineBrain.LateUpdate)");
        }

        if (pls != null)
        {
            _cachedLighting = pls;
            _origFogMultiplier = pls._FogMultiplier_k__BackingField;
            changes.Add($"FogMult {_origFogMultiplier:F2}->{ProbeFogMultiplier:F2}");
        }

        if (light != null)
        {
            _cachedLight = light;
            _origLightIntensity = light.intensity;
            _origLightColor = light.color;
            _origLightTemp = light.colorTemperature;
            _origUseColorTemp = light.useColorTemperature;
            changes.Add($"Light({light.name}).intensity {_origLightIntensity:F2}->{(_origLightIntensity * ProbeLightBoost):F2}");
        }

        if (grass != null)
        {
            _cachedGrass = grass;
            _origGrassEnabled = grass.m_enabled;
            _origGrassHeight = grass.m_grassHeight;
            _origGrassDistance = grass.m_maxGrassDistance;
            _origGrassMinSize = grass.m_minSizeOnScreen;
            grass.SetActive(true);
            changes.Add($"Grass active {_origGrassEnabled}->True, height {_origGrassHeight:F3}->{ProbeGrassHeight:F3}, dist {_origGrassDistance:F1}->{ProbeGrassDistance:F0}");
        }

        string volumeSummary = EnsureProbeVolume();
        changes.Add(volumeSummary);

        _overrideActive = true;
        ApplyFrameOverrides();
        log?.LogInfo($"[URPProbe] Override ON: {string.Join(" | ", changes)}");
    }

    private static string EnsureProbeVolume()
    {
        if (_probeVolumeGo == null || _probeVolume == null)
        {
            _probeVolumeGo = new GameObject("FM27Gate1_UrpVolume");
            _probeVolume = _probeVolumeGo.AddComponent<Volume>();
            _probeVolume.isGlobal = true;
            _probeVolume.priority = 999f;
            _probeVolume.weight = 1.0f;

            var profile = ScriptableObject.CreateInstance<VolumeProfile>();
            var created = new List<string>();

            var colorAdj = profile.Add<ColorAdjustments>(true);
            if (colorAdj != null)
            {
                colorAdj.active = true;
                colorAdj.postExposure.Override(0.45f);
                colorAdj.contrast.Override(32f);
                colorAdj.saturation.Override(28f);
                colorAdj.colorFilter.Override(new Color(1.0f, 0.95f, 0.86f, 1.0f));
                created.Add("ColorAdjustments");
            }

            var vignette = profile.Add<Vignette>(true);
            if (vignette != null)
            {
                vignette.active = true;
                vignette.intensity.Override(0.32f);
                vignette.smoothness.Override(0.40f);
                created.Add("Vignette");
            }

            var bloom = profile.Add<Bloom>(true);
            if (bloom != null)
            {
                bloom.active = true;
                bloom.threshold.Override(0.85f);
                bloom.intensity.Override(0.45f);
                created.Add("Bloom");
            }

            _probeVolume.profile = profile;
            return $"Volume(p=999,comps=[{string.Join(",", created)}])";
        }

        _probeVolume.enabled = true;
        _probeVolume.weight = 1.0f;
        return "Volume(p=999,reactivated)";
    }

    private static void ApplyFrameOverrides()
    {
        if (_cachedLighting != null)
            _cachedLighting._FogMultiplier_k__BackingField = ProbeFogMultiplier;

        if (_cachedLight != null)
        {
            _cachedLight.intensity = _origLightIntensity * ProbeLightBoost;
            _cachedLight.color = new Color(1.0f, 0.92f, 0.80f, 1.0f);
            if (_cachedLight.useColorTemperature)
                _cachedLight.colorTemperature = 5000f;
        }

        if (_cachedGrass != null)
        {
            _cachedGrass.m_enabled = true;
            _cachedGrass.m_grassHeight = ProbeGrassHeight;
            _cachedGrass.m_maxGrassDistance = ProbeGrassDistance;
            _cachedGrass.m_minSizeOnScreen = 0f;
        }
    }

    internal static void Reset(bool destroyVolume)
    {
        bool wasActive = _overrideActive;
        _overrideActive = false;

        if (_probeVolume != null)
        {
            _probeVolume.weight = 0f;
            _probeVolume.enabled = false;
        }

        if (destroyVolume && _probeVolumeGo != null)
        {
            UnityEngine.Object.Destroy(_probeVolumeGo);
            _probeVolumeGo = null;
            _probeVolume = null;
        }

        if (wasActive)
        {
            if (_cachedLighting != null)
                _cachedLighting._FogMultiplier_k__BackingField = _origFogMultiplier;

            if (_cachedLight != null)
            {
                _cachedLight.intensity = _origLightIntensity;
                _cachedLight.color = _origLightColor;
                _cachedLight.useColorTemperature = _origUseColorTemp;
                if (_cachedLight.useColorTemperature)
                    _cachedLight.colorTemperature = _origLightTemp;
            }

            if (_cachedGrass != null)
            {
                _cachedGrass.m_grassHeight = _origGrassHeight;
                _cachedGrass.m_maxGrassDistance = _origGrassDistance;
                _cachedGrass.m_minSizeOnScreen = _origGrassMinSize;
                _cachedGrass.SetActive(_origGrassEnabled);
            }

            Plugin.PluginLog?.LogInfo("[URPProbe] Override OFF: original URP values restored.");
        }

        _cachedCamera = null;
        _cachedLighting = null;
        _cachedLight = null;
        _cachedGrass = null;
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
