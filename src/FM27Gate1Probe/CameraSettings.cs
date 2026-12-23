using System;
using BepInEx.Configuration;

namespace FM27Gate1Probe;

/// <summary>
/// The player's height and zoom for each UE5 camera view and the free camera's speed, kept in the plugin's BepInEx config.
/// </summary>
internal static class CameraSettings
{
    internal const int MaxLevel = 20;
    internal const int DefaultLevel = 10;

    // By UE5 camera mode. FM27 Live follows FM27's own camera and the free camera is moved by hand, so they have no levels.
    private static readonly string[] _viewKeys = { "BroadcastTv", null, null, "TeleBroadcast", "EndToEnd", "FullWidth" };
    internal static readonly int ViewCount = _viewKeys.Length;

    private static readonly ConfigEntry<int>[] _height = new ConfigEntry<int>[_viewKeys.Length];
    private static readonly ConfigEntry<int>[] _zoom = new ConfigEntry<int>[_viewKeys.Length];
    private static ConfigEntry<int> _freeSpeed;
    private static ConfigFile _config;
    private static bool _changed;

    internal static int FreeSpeed => _freeSpeed?.Value ?? 2;

    internal static bool HasLevels(uint mode) => mode < _viewKeys.Length && _viewKeys[mode] != null;

    internal static int Height(uint view) => _height[view]?.Value ?? DefaultLevel;

    internal static int Zoom(uint view) => _zoom[view]?.Value ?? DefaultLevel;

    internal static void Load(ConfigFile config)
    {
        var level = new ConfigDescription("0 to 20. 10 is the view as it is.", new AcceptableValueRange<int>(0, MaxLevel));
        for (int view = 0; view < _viewKeys.Length; view++)
        {
            if (_viewKeys[view] == null)
                continue;
            _height[view] = config.Bind("Camera", _viewKeys[view] + "Height", DefaultLevel, level);
            _zoom[view] = config.Bind("Camera", _viewKeys[view] + "Zoom", DefaultLevel, level);
        }
        _freeSpeed = config.Bind("Camera", "FreeCameraSpeed", 2,
            new ConfigDescription("1 slow, 2 normal, 3 fast.", new AcceptableValueRange<int>(1, 3)));

        // Dragging a slider changes a value many times: write the file once, in SaveIfChanged.
        config.SaveOnConfigSet = false;
        _config = config;
    }

    internal static void SetHeight(uint view, int level) => Set(_height[view], level);

    internal static void SetZoom(uint view, int level) => Set(_zoom[view], level);

    internal static void CycleFreeSpeed() => Set(_freeSpeed, FreeSpeed % 3 + 1);

    internal static void SaveIfChanged()
    {
        if (!_changed)
            return;
        _changed = false;
        _config.Save();
    }

    // The config entry keeps the value inside its range.
    private static void Set(ConfigEntry<int> entry, int value)
    {
        if (entry == null)
            return;
        int before = entry.Value;
        entry.Value = value;
        _changed |= entry.Value != before;
    }
}
