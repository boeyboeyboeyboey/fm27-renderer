using System;
using System.Runtime.InteropServices;
using FM.Match;
using UnityEngine;
using UnityEngine.UIElements;

namespace FM27Gate1Probe;

/// <summary>
/// Minimal collapsible UE5 control strip and auto-fading status toast hosted inside FM27's
/// native UI Toolkit overlay (MainUIDocument on DefaultLayerSettings).
/// </summary>
internal static class Ue5ControlOverlay
{
    private const ulong RefreshIntervalMs = 250UL;
    private const ulong AttachRetryMs = 1000UL;
    private const ulong ToastDurationMs = 2400UL;
    private const ulong ToastFadeMs = 450UL;
    private const ulong LivenessCheckMs = 1000UL;
    private const ulong StalledFrameMs = 2000UL;
    private const ulong CommandToastWindowMs = 3000UL;
    private const ulong ShutdownSettleMs = 3000UL;
    private const float DisabledOpacity = 0.45f;

    private static readonly Color SurfaceBg = new Color(0.071f, 0.086f, 0.133f, 0.90f);
    private static readonly Color DrawerBg = new Color(0.071f, 0.086f, 0.133f, 0.98f);
    internal static readonly Color ButtonBg = new Color(0.118f, 0.141f, 0.212f, 0.95f);
    internal static readonly Color ButtonHoverBg = new Color(0.180f, 0.212f, 0.310f, 0.98f);
    private static readonly Color ButtonPressedBg = new Color(0.086f, 0.106f, 0.169f, 0.98f);
    internal static readonly Color AccentBg = new Color(0.486f, 0.227f, 0.929f, 0.95f);
    private static readonly Color AccentHoverBg = new Color(0.530f, 0.290f, 0.940f, 0.98f);
    private static readonly Color AccentPressedBg = new Color(0.400f, 0.180f, 0.780f, 0.98f);
    private static readonly Color BorderCol = new Color(1f, 1f, 1f, 0.14f);
    internal static readonly Color TextPrimary = new Color(0.953f, 0.961f, 0.980f, 1f);
    internal static readonly Color TextSecondary = new Color(0.651f, 0.690f, 0.776f, 1f);
    private static readonly Color DotGreen = new Color(0.133f, 0.773f, 0.369f, 1f);
    private static readonly Color DotAmber = new Color(0.961f, 0.620f, 0.043f, 1f);
    internal static readonly Color DotSlate = new Color(0.392f, 0.455f, 0.545f, 1f);
    private static readonly Color DotRed = new Color(0.937f, 0.267f, 0.267f, 1f);

    private static UIDocument _attachedDoc;
    private static IntPtr _attachedRootPtr;
    private static VisualElement _overlayRoot;
    private static VisualElement _anchorCol;
    private static Button _pillButton;
    private static VisualElement _dotEl;
    private static Label _pillLabel;
    private static VisualElement _drawer;
    private static Label _statusLine;
    private static Button _toggleBtn;
    private static Button _cameraBtn;
    private static Button _officialsBtn;
    private static Button _lightingBtn;
    private static Button _weatherBtn;

    private static VisualElement _toastWrap;
    private static VisualElement _toastBox;
    private static Label _toastLabel;

    private static bool _expanded;
    private static bool _dirty = true;
    private static ulong _lastAttachAttemptMs;
    private static ulong _lastLivenessMs;
    private static ulong _logLayoutAtMs;
    private static IntPtr _shutdownController;
    private static ulong _lastShutdownMs;
    private static bool _pictureGoneSinceShutdown;
    private static ulong _lastRefreshMs;

    private static ulong _toastUntilMs;
    private static bool _toastVisible;
    private static string _lastToastText = string.Empty;

    private static bool _hasPrevSnapshot;
    private static SharedVideoUiSnapshot _prevSnapshot;
    private static bool _readyToastArmed;
    private static uint _prevCommandsSent;

    private static string _lastPillText = string.Empty;
    private static string _lastStatusText = string.Empty;
    private static string _lastToggleText = string.Empty;
    private static string _lastCameraText = string.Empty;
    private static string _lastOfficialsText = string.Empty;
    private static string _lastLightingText = string.Empty;
    private static string _lastWeatherText = string.Empty;
    private static Color _lastDotColor;
    private static bool _toggleAccent;
    private static bool _commandsEnabled = true;

    private static readonly Button[] _feedbackButtons = new Button[6];
    private static readonly Color[] _feedbackColors = new Color[6];

    private static long _lastErrorTick;

    [DllImport("kernel32.dll")]
    private static extern ulong GetTickCount64();

    internal static void Update(MatchPlaybackController controller)
    {
        FreeCamButtons held = FreeCamButtons.None;
        try
        {
            ulong nowMs = GetTickCount64();
            SharedVideoUiSnapshot snap = SharedVideoReceiver.GetUiSnapshot();
            if (IsBlockedAfterShutdown(controller, in snap, nowMs) || !EnsureAttached(nowMs))
                return;

            DetectTransitionsForToast(in snap, nowMs);
            UpdateToast(nowMs);
            UpdateButtonFeedback();
            if (_expanded)
                held = UpdateCameraPanel(in snap, nowMs);
            LogLayoutOnce(nowMs);

            if (!_dirty && nowMs >= _lastRefreshMs && (nowMs - _lastRefreshMs) < RefreshIntervalMs)
                return;

            _lastRefreshMs = nowMs;
            _dirty = false;
            RefreshControls(in snap);
        }
        catch (Exception ex)
        {
            LogRateLimited("Ue5Overlay:Update", ex);
        }
        finally
        {
            SharedVideoReceiver.WriteCameraControls(held);
        }
    }

    private static FreeCamButtons UpdateCameraPanel(in SharedVideoUiSnapshot snap, ulong nowMs)
    {
        try
        {
            return CameraPanel.Update(in snap, _overlayRoot, nowMs);
        }
        catch (Exception ex)
        {
            LogRateLimited("Ue5Overlay:CameraPanel", ex); // the rest of the strip still works
            return FreeCamButtons.None;
        }
    }

    internal static void ShowToast(string message)
    {
        if (string.IsNullOrEmpty(message))
            return;

        ulong nowMs = GetTickCount64();
        _toastUntilMs = nowMs + ToastDurationMs;
        _toastVisible = true;
        if (_toastLabel != null && message != _lastToastText)
        {
            _toastLabel.text = message;
            _lastToastText = message;
        }
        if (_toastBox != null)
        {
            _toastBox.style.display = new StyleEnum<DisplayStyle>(DisplayStyle.Flex);
            _toastBox.style.opacity = new StyleFloat(1f);
        }
    }

    internal static void OnMatchShutdown(MatchPlaybackController controller)
    {
        _shutdownController = controller != null ? controller.Pointer : IntPtr.Zero;
        _lastShutdownMs = GetTickCount64();
        _pictureGoneSinceShutdown = false;
        ResetForMatchEnd();
    }

    internal static void Dispose()
    {
        ResetForMatchEnd();
    }

    private static void ResetForMatchEnd()
    {
        Detach();
        _hasPrevSnapshot = false;
        _readyToastArmed = false;
        _expanded = false;
    }

    /// <summary>
    /// FM27 can keep updating a controller after its Shutdown, which would put the strip back on the menus. A different
    /// controller may attach at once; the same one only after the old picture has gone and a new one is showing.
    /// </summary>
    private static bool IsBlockedAfterShutdown(MatchPlaybackController controller, in SharedVideoUiSnapshot snap, ulong nowMs)
    {
        if (_shutdownController == IntPtr.Zero)
            return false;

        bool matchShowing = snap.ViewportVisible || snap.Is2DView;
        if (!matchShowing)
            _pictureGoneSinceShutdown = true;

        bool sameController = controller == null || controller.Pointer == _shutdownController;
        bool newPicture = matchShowing && _pictureGoneSinceShutdown && nowMs - _lastShutdownMs >= ShutdownSettleMs;
        if (sameController && !newPicture)
            return true;

        _shutdownController = IntPtr.Zero;
        return false;
    }

    private static bool EnsureAttached(ulong nowMs)
    {
        if (_overlayRoot != null)
        {
            if (nowMs - _lastLivenessMs < LivenessCheckMs)
                return true;
            _lastLivenessMs = nowMs;
            if (IsAttachmentLive())
                return true;
            Detach();
        }

        if (_lastAttachAttemptMs != 0 && nowMs >= _lastAttachAttemptMs && (nowMs - _lastAttachAttemptMs) < AttachRetryMs)
            return false;

        _lastAttachAttemptMs = nowMs;

        UIDocument doc = FindMatchUiDocument();
        VisualElement docRoot = doc != null ? doc.rootVisualElement : null;
        if (docRoot == null)
            return false;

        BuildTree(docRoot);
        _attachedDoc = doc;
        _attachedRootPtr = docRoot.Pointer;
        _lastLivenessMs = nowMs;
        _logLayoutAtMs = nowMs + 1000UL;
        _dirty = true;
        Plugin.PluginLog?.LogInfo("[Ue5Overlay] Attached UE5 control strip to MainUIDocument.");
        return true;
    }

    // FM27 may disable the document or rebuild its root, which leaves our tree parented to a root nobody draws.
    private static bool IsAttachmentLive()
    {
        if (_attachedDoc == null || !_attachedDoc.isActiveAndEnabled)
            return false;
        VisualElement root = _attachedDoc.rootVisualElement;
        VisualElement parent = _overlayRoot.parent;
        return root != null && root.Pointer == _attachedRootPtr &&
               parent != null && parent.Pointer == _attachedRootPtr &&
               _overlayRoot.panel != null;
    }

    private static void LogLayoutOnce(ulong nowMs)
    {
        if (_logLayoutAtMs == 0 || nowMs < _logLayoutAtMs || _overlayRoot == null || _pillButton == null)
            return;
        _logLayoutAtMs = 0;
        Rect panel = _overlayRoot.worldBound;
        Rect pill = _pillButton.worldBound;
        Plugin.PluginLog?.LogInfo(
            $"[Ue5Overlay] Layout: screen={Screen.width}x{Screen.height} panel={panel.width:F0}x{panel.height:F0} " +
            $"pill=({pill.x:F0},{pill.y:F0},{pill.width:F0}x{pill.height:F0})");
    }

    private static UIDocument FindMatchUiDocument()
    {
        UIDocument[] docs = UnityEngine.Object.FindObjectsOfType<UIDocument>();
        if (docs == null)
            return null;

        for (int i = 0; i < docs.Length; i++)
        {
            UIDocument doc = docs[i];
            if (doc == null || !doc.isActiveAndEnabled || doc.rootVisualElement == null)
                continue;
            PanelSettings ps = doc.panelSettings;
            if (ps == null || ps.targetTexture == null)
                continue;
            if (doc.gameObject != null && doc.gameObject.name == "MainUIDocument")
                return doc;
        }
        return null;
    }

    private static void BuildTree(VisualElement docRoot)
    {
        _overlayRoot = new VisualElement();
        _overlayRoot.pickingMode = PickingMode.Ignore;
        _overlayRoot.style.position = new StyleEnum<Position>(Position.Absolute);
        _overlayRoot.style.left = new StyleLength(0f);
        _overlayRoot.style.top = new StyleLength(0f);
        _overlayRoot.style.right = new StyleLength(0f);
        _overlayRoot.style.bottom = new StyleLength(0f);

        // Same row as FM27's top-right buttons (y 12..45), left of them and of the playback panel that opens below them
        // (right inset 19..341, y 50..117), so neither the pill nor the open drawer covers a stock control.
        _anchorCol = new VisualElement();
        _anchorCol.pickingMode = PickingMode.Ignore;
        _anchorCol.style.position = new StyleEnum<Position>(Position.Absolute);
        _anchorCol.style.top = new StyleLength(12f);
        _anchorCol.style.right = new StyleLength(350f);
        _anchorCol.style.flexDirection = new StyleEnum<FlexDirection>(FlexDirection.Column);
        _anchorCol.style.alignItems = new StyleEnum<Align>(Align.FlexEnd);

        // Collapsed toggle pill.
        _pillButton = new Button();
        _pillButton.text = string.Empty;
        _pillButton.pickingMode = PickingMode.Position;
        DisableFocus(_pillButton);
        _pillButton.style.flexDirection = new StyleEnum<FlexDirection>(FlexDirection.Row);
        _pillButton.style.alignItems = new StyleEnum<Align>(Align.Center);
        _pillButton.style.justifyContent = new StyleEnum<Justify>(Justify.Center);
        _pillButton.style.height = new StyleLength(33f);
        _pillButton.style.paddingLeft = new StyleLength(10f);
        _pillButton.style.paddingRight = new StyleLength(10f);
        _pillButton.style.paddingTop = new StyleLength(0f);
        _pillButton.style.paddingBottom = new StyleLength(0f);
        _pillButton.style.marginLeft = new StyleLength(0f);
        _pillButton.style.marginRight = new StyleLength(0f);
        _pillButton.style.marginTop = new StyleLength(0f);
        _pillButton.style.marginBottom = new StyleLength(0f);
        _pillButton.style.backgroundColor = new StyleColor(SurfaceBg);
        ApplyBorder(_pillButton.style, 1f, BorderCol, 6f);
        _pillButton.add_clicked((Il2CppSystem.Action)OnPillClicked);

        _dotEl = new VisualElement();
        _dotEl.pickingMode = PickingMode.Ignore;
        _dotEl.style.width = new StyleLength(8f);
        _dotEl.style.height = new StyleLength(8f);
        _dotEl.style.marginRight = new StyleLength(6f);
        _dotEl.style.backgroundColor = new StyleColor(DotSlate);
        ApplyRadius(_dotEl.style, 4f);
        _pillButton.Add(_dotEl);

        _pillLabel = new Label("UE5 · Off ▼");
        _pillLabel.pickingMode = PickingMode.Ignore;
        _pillLabel.style.color = new StyleColor(TextPrimary);
        _pillLabel.style.fontSize = new StyleLength(13f);
        _pillLabel.style.unityFontStyleAndWeight = new StyleEnum<FontStyle>(FontStyle.Bold);
        ClearSpacing(_pillLabel.style);
        _pillButton.Add(_pillLabel);

        _anchorCol.Add(_pillButton);

        // Expandable control drawer.
        _drawer = new VisualElement();
        _drawer.pickingMode = PickingMode.Position;
        _drawer.style.display = new StyleEnum<DisplayStyle>(_expanded ? DisplayStyle.Flex : DisplayStyle.None);
        _drawer.style.marginTop = new StyleLength(6f);
        _drawer.style.width = new StyleLength(236f);
        _drawer.style.paddingLeft = new StyleLength(8f);
        _drawer.style.paddingRight = new StyleLength(8f);
        _drawer.style.paddingTop = new StyleLength(8f);
        _drawer.style.paddingBottom = new StyleLength(8f);
        _drawer.style.flexDirection = new StyleEnum<FlexDirection>(FlexDirection.Column);
        _drawer.style.backgroundColor = new StyleColor(DrawerBg);
        ApplyBorder(_drawer.style, 1f, BorderCol, 8f);

        _statusLine = new Label("Showing FM27 graphics");
        _statusLine.pickingMode = PickingMode.Ignore;
        _statusLine.style.color = new StyleColor(TextSecondary);
        _statusLine.style.fontSize = new StyleLength(12f);
        ClearSpacing(_statusLine.style);
        _statusLine.style.marginBottom = new StyleLength(6f);
        _statusLine.style.paddingLeft = new StyleLength(2f);
        _statusLine.style.paddingRight = new StyleLength(2f);
        _drawer.Add(_statusLine);

        _toggleBtn = CreateDrawerButton("UE5 graphics: Off (F7)", 28f, OnToggleRendererClicked);
        _toggleBtn.style.marginBottom = new StyleLength(5f);
        _drawer.Add(_toggleBtn);

        _cameraBtn = CreateDrawerButton("Camera", 28f, OnCycleCameraClicked);
        _cameraBtn.style.marginBottom = new StyleLength(5f);
        _drawer.Add(_cameraBtn);
        try
        {
            CameraPanel.Build(_drawer);
        }
        catch (Exception ex)
        {
            CameraPanel.Detach();
            LogRateLimited("Ue5Overlay:CameraPanel", ex);
        }

        _officialsBtn = CreateDrawerButton("Officials", 28f, OnToggleOfficialsClicked);
        _officialsBtn.style.marginBottom = new StyleLength(5f);
        _drawer.Add(_officialsBtn);

        _lightingBtn = CreateDrawerButton("Lighting", 28f, OnCycleLightingClicked);
        _lightingBtn.style.marginBottom = new StyleLength(5f);
        _drawer.Add(_lightingBtn);

        _weatherBtn = CreateDrawerButton("Weather", 28f, OnCycleWeatherClicked);
        _drawer.Add(_weatherBtn);

        _anchorCol.Add(_drawer);
        _overlayRoot.Add(_anchorCol);

        // Top-centre status toast below the scoreboard and league crest; never takes clicks.
        _toastWrap = new VisualElement();
        _toastWrap.pickingMode = PickingMode.Ignore;
        _toastWrap.style.position = new StyleEnum<Position>(Position.Absolute);
        _toastWrap.style.top = new StyleLength(60f);
        _toastWrap.style.left = new StyleLength(0f);
        _toastWrap.style.right = new StyleLength(0f);
        _toastWrap.style.alignItems = new StyleEnum<Align>(Align.Center);

        _toastBox = new VisualElement();
        _toastBox.pickingMode = PickingMode.Ignore;
        _toastBox.style.display = new StyleEnum<DisplayStyle>(DisplayStyle.None);
        _toastBox.style.paddingLeft = new StyleLength(12f);
        _toastBox.style.paddingRight = new StyleLength(12f);
        _toastBox.style.paddingTop = new StyleLength(5f);
        _toastBox.style.paddingBottom = new StyleLength(5f);
        _toastBox.style.backgroundColor = new StyleColor(SurfaceBg);
        ApplyBorder(_toastBox.style, 1f, BorderCol, 6f);

        _toastLabel = new Label(string.Empty);
        _toastLabel.pickingMode = PickingMode.Ignore;
        _toastLabel.style.color = new StyleColor(TextPrimary);
        _toastLabel.style.fontSize = new StyleLength(13f);
        ClearSpacing(_toastLabel.style);
        _toastLabel.style.unityFontStyleAndWeight = new StyleEnum<FontStyle>(FontStyle.Bold);
        _toastLabel.style.unityTextAlign = new StyleEnum<TextAnchor>(TextAnchor.MiddleCenter);
        _toastBox.Add(_toastLabel);

        _toastWrap.Add(_toastBox);
        _overlayRoot.Add(_toastWrap);

        docRoot.Add(_overlayRoot);
        _overlayRoot.BringToFront();

        _lastToastText = string.Empty;
        _lastPillText = string.Empty;
        _lastStatusText = string.Empty;
        _lastToggleText = string.Empty;
        _lastCameraText = string.Empty;
        _lastOfficialsText = string.Empty;
        _lastLightingText = string.Empty;
        _lastWeatherText = string.Empty;
        _lastDotColor = default;
        _toggleAccent = false;
        _commandsEnabled = true;

        _feedbackButtons[0] = _pillButton;
        _feedbackButtons[1] = _toggleBtn;
        _feedbackButtons[2] = _cameraBtn;
        _feedbackButtons[3] = _officialsBtn;
        _feedbackButtons[4] = _lightingBtn;
        _feedbackButtons[5] = _weatherBtn;
        for (int i = 0; i < _feedbackColors.Length; i++)
            _feedbackColors[i] = default;
    }

    // Focusable buttons would keep keyboard/gamepad focus after a click, so Enter or A would press them again.
    private static void DisableFocus(Button btn)
    {
        btn.focusable = false;
        btn.tabIndex = -1;
    }

    // FM27's theme gives labels margins and paddings of their own.
    internal static void ClearSpacing(IStyle style)
    {
        var zero = new StyleLength(0f);
        style.paddingLeft = zero;
        style.paddingRight = zero;
        style.paddingTop = zero;
        style.paddingBottom = zero;
        style.marginLeft = zero;
        style.marginRight = zero;
        style.marginTop = zero;
        style.marginBottom = zero;
    }

    /// <summary>
    /// Inline colours hide the theme's :hover and :active rules, so read the button state and colour it here.
    /// </summary>
    private static void UpdateButtonFeedback()
    {
        int count = _expanded ? _feedbackButtons.Length : 1;
        for (int i = 0; i < count; i++)
        {
            Button btn = _feedbackButtons[i];
            if (btn == null)
                continue;

            bool enabled = i < 2 || _commandsEnabled;
            PseudoStates state = enabled ? btn.pseudoStates : default;
            bool pressed = (state & PseudoStates.Active) != 0;
            bool hovered = (state & PseudoStates.Hover) != 0;
            bool accent = i == 1 && _toggleAccent;
            Color normal = i == 0 ? SurfaceBg : (accent ? AccentBg : ButtonBg);
            Color color = pressed
                ? (accent ? AccentPressedBg : ButtonPressedBg)
                : (hovered ? (accent ? AccentHoverBg : ButtonHoverBg) : normal);
            if (color != _feedbackColors[i])
            {
                btn.style.backgroundColor = new StyleColor(color);
                _feedbackColors[i] = color;
            }
        }
    }

    internal static Button CreateDrawerButton(string text, float heightPx, Action onClick)
    {
        var btn = new Button();
        btn.text = text;
        btn.pickingMode = PickingMode.Position;
        DisableFocus(btn);
        btn.style.height = new StyleLength(heightPx);
        btn.style.paddingLeft = new StyleLength(8f);
        btn.style.paddingRight = new StyleLength(8f);
        btn.style.paddingTop = new StyleLength(0f);
        btn.style.paddingBottom = new StyleLength(0f);
        btn.style.marginLeft = new StyleLength(0f);
        btn.style.marginRight = new StyleLength(0f);
        btn.style.marginTop = new StyleLength(0f);
        btn.style.marginBottom = new StyleLength(0f);
        btn.style.backgroundColor = new StyleColor(ButtonBg);
        btn.style.color = new StyleColor(TextPrimary);
        btn.style.fontSize = new StyleLength(13f);
        btn.style.unityFontStyleAndWeight = new StyleEnum<FontStyle>(FontStyle.Normal);
        btn.style.unityTextAlign = new StyleEnum<TextAnchor>(TextAnchor.MiddleCenter);
        ApplyBorder(btn.style, 1f, BorderCol, 5f);
        btn.add_clicked((Il2CppSystem.Action)onClick);
        return btn;
    }

    private static void DetectTransitionsForToast(in SharedVideoUiSnapshot snap, ulong nowMs)
    {
        uint commandsSent = SharedVideoReceiver.CommandsSent;
        if (!_hasPrevSnapshot)
        {
            _prevSnapshot = snap;
            _prevCommandsSent = commandsSent;
            _hasPrevSnapshot = true;
            _readyToastArmed = snap.InjectionRequested && !snap.Ue5Connected;
            return;
        }

        string message = null;
        if (snap.InjectionRequested != _prevSnapshot.InjectionRequested)
        {
            _readyToastArmed = snap.InjectionRequested && !snap.Ue5Connected;
            message = !snap.InjectionRequested
                ? "FM27 graphics"
                : (snap.Ue5Connected ? "UE5 graphics on" : "UE5 graphics on. Waiting for UE5");
        }
        else if (snap.InjectionRequested && !snap.Ue5Connected && _prevSnapshot.Ue5Connected)
        {
            _readyToastArmed = true;
            message = "UE5 disconnected. Showing FM27 graphics";
        }
        else if (_readyToastArmed && snap.ReadyToBlit)
        {
            // Only after waiting for UE5: ReadyToBlit also drops for a few frames at the start of every highlight.
            _readyToastArmed = false;
            message = $"UE5 ready ({snap.ActiveWidth}x{snap.ActiveHeight})";
        }

        if (commandsSent != _prevCommandsSent && !snap.Ue5Connected)
            message = Append(message, "UE5 is not running");

        // Only changes the player asked for: UE5 also changes these itself when it starts or first shows a match.
        if (snap.Ue5Connected && _prevSnapshot.Ue5Connected &&
            nowMs - SharedVideoReceiver.LastCommandMs < CommandToastWindowMs)
        {
            if (snap.ActiveCameraMode != _prevSnapshot.ActiveCameraMode)
            {
                message = Append(message, $"Camera: {CameraModeLabel(snap.ActiveCameraMode)}");
                if (snap.ActiveCameraMode == 2u && !_expanded)
                    message = Append(message, "Open the UE5 panel to move it");
            }
            if (((snap.Ue5StatusFlags ^ _prevSnapshot.Ue5StatusFlags) & SharedVideoUe5Flags.OfficialsOn) != 0)
                message = Append(message, OfficialsText(in snap));
            if (snap.LightingPreset != _prevSnapshot.LightingPreset)
                message = Append(message, $"Lighting: {PresetLabel(LightingLabel(snap.LightingPreset), LightingLabel(snap.EffectiveLighting))}");
            if (snap.WeatherPreset != _prevSnapshot.WeatherPreset)
                message = Append(message, $"Weather: {PresetLabel(WeatherLabel(snap.WeatherPreset), WeatherLabel(snap.EffectiveWeather))}");
        }

        if (message != null)
        {
            ShowToast(message);
            _dirty = true;
        }

        _prevSnapshot = snap;
        _prevCommandsSent = commandsSent;
    }

    private static string Append(string message, string part) => message == null ? part : $"{message} · {part}";

    private static void UpdateToast(ulong nowMs)
    {
        if (!_toastVisible || _toastBox == null)
            return;

        if (nowMs >= _toastUntilMs)
        {
            _toastVisible = false;
            _toastBox.style.display = new StyleEnum<DisplayStyle>(DisplayStyle.None);
            _toastBox.style.opacity = new StyleFloat(0f);
            return;
        }

        ulong remaining = _toastUntilMs - nowMs;
        float alpha = remaining < ToastFadeMs ? (remaining / (float)ToastFadeMs) : 1f;
        _toastBox.style.opacity = new StyleFloat(alpha);
    }

    private static void RefreshControls(in SharedVideoUiSnapshot snap)
    {
        if (_pillLabel == null || _dotEl == null)
            return;

        Color dotColor;
        string pillSummary;
        string statusText;

        if (snap.InjectionRequested)
        {
            if (!snap.Ue5Connected)
            {
                dotColor = DotRed;
                pillSummary = "UE5 · Not running";
                statusText = "UE5 is not running";
            }
            else if (snap.Is2DView)
            {
                dotColor = DotAmber;
                pillSummary = "UE5 · 2D view";
                statusText = "Paused while FM27 shows 2D";
            }
            else if (!snap.ViewportVisible)
            {
                dotColor = DotAmber;
                pillSummary = "UE5 · Idle";
                statusText = "Paused between highlights";
            }
            else if (!snap.ReadyToBlit)
            {
                dotColor = DotAmber;
                pillSummary = "UE5 · Loading";
                statusText = "Waiting for the first frame";
            }
            else if (snap.FrameAgeMs >= StalledFrameMs)
            {
                dotColor = DotAmber;
                pillSummary = "UE5 · Stalled";
                statusText = "No new frames from UE5";
            }
            else
            {
                dotColor = DotGreen;
                pillSummary = $"UE5 · {CameraModeShort(snap.ActiveCameraMode)}";
                int fpsInt = Mathf.RoundToInt(snap.MeasuredUe5Fps);
                statusText = fpsInt > 0
                    ? $"{snap.ActiveWidth}x{snap.ActiveHeight} · {fpsInt} fps"
                    : $"{snap.ActiveWidth}x{snap.ActiveHeight}";
            }
        }
        else
        {
            dotColor = DotSlate;
            pillSummary = "UE5 · Off";
            statusText = snap.Ue5Connected ? "Showing FM27 graphics" : "UE5 is not running";
        }

        string pillText = $"{pillSummary} {(_expanded ? "▲" : "▼")}";
        if (pillText != _lastPillText)
        {
            _pillLabel.text = pillText;
            _lastPillText = pillText;
        }
        if (dotColor != _lastDotColor)
        {
            _dotEl.style.backgroundColor = new StyleColor(dotColor);
            _lastDotColor = dotColor;
        }

        if (!_expanded)
            return;

        if (statusText != _lastStatusText)
        {
            _statusLine.text = statusText;
            _lastStatusText = statusText;
        }

        string toggleText = snap.InjectionRequested ? "UE5 graphics: On (F7)" : "UE5 graphics: Off (F7)";
        if (toggleText != _lastToggleText)
        {
            _toggleBtn.text = toggleText;
            _lastToggleText = toggleText;
        }
        _toggleAccent = snap.InjectionRequested && snap.Ue5Connected;

        // Without UE5 there is no real state to show and nothing to receive a command.
        bool connected = snap.Ue5Connected;
        if (connected != _commandsEnabled)
        {
            _commandsEnabled = connected;
            SetCommandButtonEnabled(_cameraBtn, connected);
            SetCommandButtonEnabled(_officialsBtn, connected);
            SetCommandButtonEnabled(_lightingBtn, connected);
            SetCommandButtonEnabled(_weatherBtn, connected);
        }

        string camText = connected ? $"Camera: {CameraModeLabel(snap.ActiveCameraMode)} (F5)" : "Camera";
        if (camText != _lastCameraText)
        {
            _cameraBtn.text = camText;
            _lastCameraText = camText;
        }

        string offText = connected ? OfficialsText(in snap) : "Officials";
        if (offText != _lastOfficialsText)
        {
            _officialsBtn.text = offText;
            _lastOfficialsText = offText;
        }

        string lightText = connected
            ? $"Lighting: {PresetLabel(LightingLabel(snap.LightingPreset), LightingLabel(snap.EffectiveLighting))}"
            : "Lighting";
        if (lightText != _lastLightingText)
        {
            _lightingBtn.text = lightText;
            _lastLightingText = lightText;
        }

        string wxText = connected
            ? $"Weather: {PresetLabel(WeatherLabel(snap.WeatherPreset), WeatherLabel(snap.EffectiveWeather))}"
            : "Weather";
        if (wxText != _lastWeatherText)
        {
            _weatherBtn.text = wxText;
            _lastWeatherText = wxText;
        }
    }

    private static void SetCommandButtonEnabled(Button btn, bool enabled)
    {
        btn.SetEnabled(enabled);
        btn.style.opacity = new StyleFloat(enabled ? 1f : DisabledOpacity);
    }

    private static void OnPillClicked()
    {
        _expanded = !_expanded;
        if (_drawer != null)
        {
            _drawer.style.display = new StyleEnum<DisplayStyle>(_expanded ? DisplayStyle.Flex : DisplayStyle.None);
        }
        if (_expanded && _overlayRoot != null)
        {
            _overlayRoot.BringToFront();
        }
        _dirty = true;
    }

    private static void OnToggleRendererClicked()
    {
        SharedVideoReceiver.ToggleInjection();
        _dirty = true;
    }

    private static void OnCycleCameraClicked()
    {
        SharedVideoReceiver.SendCommand(SharedVideoCommandId.CycleCameraMode);
        _dirty = true;
    }

    private static void OnToggleOfficialsClicked()
    {
        SharedVideoReceiver.SendCommand(SharedVideoCommandId.ToggleOfficials);
        _dirty = true;
    }

    private static void OnCycleLightingClicked()
    {
        SharedVideoReceiver.SendCommand(SharedVideoCommandId.CycleLighting);
        _dirty = true;
    }

    private static void OnCycleWeatherClicked()
    {
        SharedVideoReceiver.SendCommand(SharedVideoCommandId.CycleWeather);
        _dirty = true;
    }

    private static void Detach()
    {
        try
        {
            _overlayRoot?.RemoveFromHierarchy();
        }
        catch { }

        _attachedDoc = null;
        _attachedRootPtr = IntPtr.Zero;
        _logLayoutAtMs = 0;
        _toastVisible = false;
        _toastUntilMs = 0;
        Array.Clear(_feedbackButtons, 0, _feedbackButtons.Length);
        _overlayRoot = null;
        _anchorCol = null;
        _pillButton = null;
        _dotEl = null;
        _pillLabel = null;
        _drawer = null;
        _statusLine = null;
        _toggleBtn = null;
        _cameraBtn = null;
        CameraPanel.Detach();
        _officialsBtn = null;
        _lightingBtn = null;
        _weatherBtn = null;
        _toastWrap = null;
        _toastBox = null;
        _toastLabel = null;
    }

    internal static void ApplyBorder(IStyle style, float widthPx, Color color, float radiusPx)
    {
        style.borderTopWidth = new StyleFloat(widthPx);
        style.borderBottomWidth = new StyleFloat(widthPx);
        style.borderLeftWidth = new StyleFloat(widthPx);
        style.borderRightWidth = new StyleFloat(widthPx);
        style.borderTopColor = new StyleColor(color);
        style.borderBottomColor = new StyleColor(color);
        style.borderLeftColor = new StyleColor(color);
        style.borderRightColor = new StyleColor(color);
        ApplyRadius(style, radiusPx);
    }

    internal static void ApplyRadius(IStyle style, float radiusPx)
    {
        var r = new StyleLength(radiusPx);
        style.borderTopLeftRadius = r;
        style.borderTopRightRadius = r;
        style.borderBottomLeftRadius = r;
        style.borderBottomRightRadius = r;
    }

    private static string CameraModeLabel(uint mode) => mode switch
    {
        0u => "Broadcast TV",
        1u => "FM27 Live",
        2u => "Free Camera",
        3u => "Tele Broadcast",
        4u => "End to End",
        5u => "Full Width",
        6u => "Spidercam",
        7u => "Player Camera",
        8u => "Manager's View",
        _ => $"Mode {mode}"
    };

    private static string CameraModeShort(uint mode) => mode switch
    {
        0u => "Broadcast",
        1u => "FM27 Live",
        2u => "Free Camera",
        3u => "Tele",
        4u => "End to End",
        5u => "Full Width",
        6u => "Spidercam",
        7u => "Player Cam",
        8u => "Manager",
        _ => $"Cam {mode}"
    };

    private static string OfficialsText(in SharedVideoUiSnapshot snap) =>
        (snap.Ue5StatusFlags & SharedVideoUe5Flags.OfficialsOn) != 0 ? "Officials: On" : "Officials: Off";

    private static string LightingLabel(byte preset) => preset switch
    {
        0 => "Auto",
        1 => "Day",
        2 => "Golden hour",
        3 => "Night",
        _ => $"{preset}"
    };

    private static string WeatherLabel(byte preset) => preset switch
    {
        0 => "Auto",
        1 => "Clear",
        2 => "Overcast",
        3 => "Rain",
        4 => "Heavy rain",
        5 => "Snow",
        _ => $"{preset}"
    };

    // What is on screen can differ from the choice: Auto follows the match, and a closed roof keeps out rain and snow.
    private static string PresetLabel(string chosen, string effective) =>
        effective == chosen || effective == "Auto" ? chosen : $"{chosen} ({effective})";

    private static void LogRateLimited(string context, Exception ex)
    {
        long now = Environment.TickCount64;
        if (now - _lastErrorTick < 5000)
            return;
        _lastErrorTick = now;
        Plugin.PluginLog?.LogWarning($"[{context}] {ex.GetType().Name}: {ex.Message}");
    }
}
