using System;
using System.Runtime.InteropServices;
using UnityEngine;
using UnityEngine.UIElements;

namespace FM27Gate1Probe;

/// <summary>
/// The camera part of the UE5 drawer: height and zoom for the TV views, move, look and zoom buttons for the free camera, and the
/// choice of the player for the player camera.
/// </summary>
internal static class CameraPanel
{
    private const uint FreeCameraMode = 2u;
    private const uint PlayerCameraMode = 7u;
    private const uint ManagerViewMode = 8u;
    private const uint NoView = uint.MaxValue;
    private const float ButtonPx = 26f;
    private const float GapPx = 4f;

    private static VisualElement _levelPage;
    private static VisualElement _freePage;
    private static VisualElement _playerPage;
    private static LevelRow _heightRow;
    private static LevelRow _zoomRow;
    private static HoldButton _resetViewBtn;
    private static HoldButton _speedBtn;
    private static HoldButton _resetFreeBtn;
    private static HoldButton _previousPlayerBtn;
    private static HoldButton _nextPlayerBtn;
    private static VisualElement _upDown;
    private static readonly HoldButton[] _freeButtons = new HoldButton[12]; // in the bit order of FreeCamButtons
    private static bool _mouseDown;
    private static int _mouseUpFrames;
    private static int _shownSpeed;
    private static uint _shownView;
    private static bool _shownReplay;

    [StructLayout(LayoutKind.Sequential)]
    private struct NativePoint
    {
        public int X;
        public int Y;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect
    {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [DllImport("user32.dll")]
    private static extern short GetAsyncKeyState(int vKey);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern bool GetCursorPos(out NativePoint point);

    [DllImport("user32.dll")]
    private static extern bool ScreenToClient(IntPtr hWnd, ref NativePoint point);

    [DllImport("user32.dll")]
    private static extern bool GetClientRect(IntPtr hWnd, out NativeRect rect);

    /// <summary>The panel could not be built, so UE5 must not offer a camera that needs it.</summary>
    internal static bool Failed { get; private set; }

    internal static void Build(VisualElement drawer)
    {
        Failed = true;
        _levelPage = NewBox(FlexDirection.Column);
        _heightRow = new LevelRow(_levelPage, "Height");
        _zoomRow = new LevelRow(_levelPage, "Zoom");
        _resetViewBtn = new HoldButton("Reset this camera", 0f, repeats: false);
        _resetViewBtn.Element.style.marginBottom = new StyleLength(5f);
        _levelPage.Add(_resetViewBtn.Element);

        _freePage = NewBox(FlexDirection.Column);
        VisualElement pads = NewRow(_freePage, 3f * ButtonPx + 2f * GapPx);
        AddPad(pads, "Move", FreeCamButtons.Forward, FreeCamButtons.Back, FreeCamButtons.Left, FreeCamButtons.Right);
        AddPad(pads, "Look", FreeCamButtons.LookUp, FreeCamButtons.LookDown, FreeCamButtons.LookLeft, FreeCamButtons.LookRight);

        VisualElement lift = NewRow(_freePage, ButtonPx);
        VisualElement upDown = NewBox(FlexDirection.Row);
        HoldButton up = AddFreeButton(upDown, FreeCamButtons.Up, "Up", 43f);
        up.Element.style.marginRight = new StyleLength(GapPx);
        AddFreeButton(upDown, FreeCamButtons.Down, "Down", 45f);
        lift.Add(upDown);
        _upDown = upDown;
        VisualElement zoom = NewBox(FlexDirection.Row);
        AddFreeButton(zoom, FreeCamButtons.ZoomOut, "\u2013", ButtonPx);
        zoom.Add(NewLabel("Zoom", 40f, TextAnchor.MiddleCenter));
        AddFreeButton(zoom, FreeCamButtons.ZoomIn, "+", ButtonPx);
        lift.Add(zoom);

        VisualElement last = NewRow(_freePage, ButtonPx);
        _speedBtn = new HoldButton(string.Empty, 107f, repeats: false);
        _resetFreeBtn = new HoldButton("Reset", 107f, repeats: false);
        last.Add(_speedBtn.Element);
        last.Add(_resetFreeBtn.Element);

        _playerPage = NewBox(FlexDirection.Column);
        VisualElement players = NewRow(_playerPage, ButtonPx);
        _previousPlayerBtn = new HoldButton("Previous player", 107f, repeats: false);
        _nextPlayerBtn = new HoldButton("Next player", 107f, repeats: false);
        players.Add(_previousPlayerBtn.Element);
        players.Add(_nextPlayerBtn.Element);

        _shownSpeed = 0;
        _shownView = NoView;
        SetVisible(_levelPage, false);
        SetVisible(_freePage, false);
        SetVisible(_playerPage, false);
        drawer.Add(_levelPage);
        drawer.Add(_freePage);
        drawer.Add(_playerPage);
        ReplayPanel.Build(drawer);
        Failed = false;
    }

    internal static void Detach()
    {
        _levelPage = null;
        _freePage = null;
        _playerPage = null;
        _heightRow = null;
        _zoomRow = null;
        _resetViewBtn = null;
        _speedBtn = null;
        _resetFreeBtn = null;
        _previousPlayerBtn = null;
        _nextPlayerBtn = null;
        _upDown = null;
        ReplayPanel.Detach();
        Array.Clear(_freeButtons, 0, _freeButtons.Length);
    }

    /// <summary>Runs every frame while the drawer is open. Returns the free camera buttons that are held down.</summary>
    internal static FreeCamButtons Update(in SharedVideoUiSnapshot snap, VisualElement overlayRoot, ulong nowMs)
    {
        if (_levelPage == null || _freePage == null || _playerPage == null)
            return FreeCamButtons.None;

        uint view = snap.Ue5Connected ? snap.ActiveCameraMode : NoView;
        bool levels = CameraSettings.HasLevels(view);
        bool manager = view == ManagerViewMode;
        bool free = view == FreeCameraMode || manager; // he walks, looks and zooms with the same buttons
        bool replaying = ReplayPanel.IsReplaying(in snap);
        bool player = view == PlayerCameraMode || replaying || manager; // in the replay: whom the camera goes around, the manager: which bench
        if (view != _shownView || replaying != _shownReplay)
        {
            _shownView = view;
            _shownReplay = replaying;
            SetVisible(_levelPage, levels);
            SetVisible(_freePage, free);
            SetVisible(_playerPage, player);
            SetVisible(_upDown, !manager); // he stands on the ground and walks at one speed
            SetVisible(_speedBtn.Element, !manager);
            _previousPlayerBtn.Element.text = manager ? "Left bench" : "Previous player";
            _nextPlayerBtn.Element.text = manager ? "Right bench" : "Next player";
            _heightRow.StopDragging();
            _zoomRow.StopDragging();
        }

        // FM27 may never hear about a mouse button that is released outside its window.
        _mouseDown = Plugin.IsGameFocused() && ((GetAsyncKeyState(0x01) | GetAsyncKeyState(0x02)) & 0x8000) != 0;
        _mouseUpFrames = _mouseDown ? 0 : _mouseUpFrames + 1;
        FreeCamButtons held = FreeCamButtons.None;
        if (levels)
        {
            CameraSettings.SetHeight(view, _heightRow.Update(CameraSettings.Height(view), overlayRoot, nowMs));
            CameraSettings.SetZoom(view, _zoomRow.Update(CameraSettings.Zoom(view), overlayRoot, nowMs));
            _resetViewBtn.Update(nowMs);
            if (_resetViewBtn.Stepped)
            {
                CameraSettings.SetHeight(view, CameraSettings.DefaultLevel);
                CameraSettings.SetZoom(view, CameraSettings.DefaultLevel);
            }
            _heightRow.Show(CameraSettings.Height(view));
            _zoomRow.Show(CameraSettings.Zoom(view));
        }
        else if (free)
        {
            for (int bit = 0; bit < _freeButtons.Length; bit++)
            {
                _freeButtons[bit].Update(nowMs);
                if (_freeButtons[bit].Held)
                    held |= (FreeCamButtons)(1 << bit);
            }
            _resetFreeBtn.Update(nowMs);
            if (_resetFreeBtn.Stepped)
                SharedVideoReceiver.SendCommand(SharedVideoCommandId.ResetFreeCamera);
            _speedBtn.Update(nowMs);
            if (_speedBtn.Stepped)
                CameraSettings.CycleFreeSpeed();
            ShowSpeed(CameraSettings.FreeSpeed);
        }
        if (player)
        {
            _previousPlayerBtn.Update(nowMs);
            _nextPlayerBtn.Update(nowMs);
            if (_previousPlayerBtn.Stepped)
                SharedVideoReceiver.SendCommand(SharedVideoCommandId.PreviousPlayer);
            if (_nextPlayerBtn.Stepped)
                SharedVideoReceiver.SendCommand(SharedVideoCommandId.NextPlayer);
        }

        held |= ReplayPanel.Update(in snap, nowMs);

        if (!_mouseDown)
            CameraSettings.SaveIfChanged();
        return held;
    }

    private static void ShowSpeed(int speed)
    {
        if (speed == _shownSpeed)
            return;
        _shownSpeed = speed;
        _speedBtn.Element.text = speed switch
        {
            1 => "Speed: Slow",
            3 => "Speed: Fast",
            _ => "Speed: Normal"
        };
    }

    /// <summary>The mouse's horizontal place in the units of the UI, which are not screen pixels.</summary>
    private static bool TryGetCursorX(VisualElement overlayRoot, out float x)
    {
        x = 0f;
        IntPtr window = GetForegroundWindow();
        if (!GetCursorPos(out NativePoint point) || !ScreenToClient(window, ref point) ||
            !GetClientRect(window, out NativeRect client) || client.Right <= 0)
            return false;
        x = point.X * overlayRoot.worldBound.width / client.Right;
        return true;
    }

    private static void AddPad(VisualElement parent, string name, FreeCamButtons up, FreeCamButtons down, FreeCamButtons left, FreeCamButtons right)
    {
        const float step = ButtonPx + GapPx;
        const float size = 3f * ButtonPx + 2f * GapPx;
        VisualElement pad = NewBox(FlexDirection.Column);
        pad.style.width = new StyleLength(size);
        pad.style.height = new StyleLength(size);
        AddArrow(pad, up, step, 0f, 0f);
        AddArrow(pad, down, step, 2f * step, 180f);
        AddArrow(pad, left, 0f, step, 270f);
        AddArrow(pad, right, 2f * step, step, 90f);

        Label label = NewLabel(name, ButtonPx + 2f * GapPx, TextAnchor.MiddleCenter);
        label.style.fontSize = new StyleLength(11f);
        Place(label, step - GapPx, step);
        pad.Add(label);
        parent.Add(pad);
    }

    // FM27's font has the up arrow (it is on the strip's own button). The others are the same arrow, turned.
    private static void AddArrow(VisualElement pad, FreeCamButtons flag, float left, float top, float degrees)
    {
        HoldButton button = AddFreeButton(pad, flag, string.Empty, ButtonPx);
        Place(button.Element, left, top);
        Label arrow = NewLabel("\u25B2", ButtonPx - 2f, TextAnchor.MiddleCenter);
        arrow.style.height = new StyleLength(ButtonPx - 2f);
        arrow.style.color = new StyleColor(Ue5ControlOverlay.TextPrimary);
        arrow.style.rotate = new StyleRotate(new Rotate(Angle.Degrees(degrees)));
        Place(arrow, 0f, 0f);
        button.Element.Add(arrow);
    }

    private static HoldButton AddFreeButton(VisualElement parent, FreeCamButtons flag, string text, float width)
    {
        var button = new HoldButton(text, width, repeats: false);
        _freeButtons[System.Numerics.BitOperations.TrailingZeroCount((uint)flag)] = button;
        parent.Add(button.Element);
        return button;
    }

    internal static VisualElement NewBox(FlexDirection direction)
    {
        var box = new VisualElement();
        box.pickingMode = PickingMode.Ignore;
        box.style.flexDirection = new StyleEnum<FlexDirection>(direction);
        return box;
    }

    internal static VisualElement NewRow(VisualElement parent, float height)
    {
        VisualElement row = NewBox(FlexDirection.Row);
        row.style.height = new StyleLength(height);
        row.style.marginBottom = new StyleLength(5f);
        row.style.alignItems = new StyleEnum<Align>(Align.Center);
        row.style.justifyContent = new StyleEnum<Justify>(Justify.SpaceBetween);
        parent.Add(row);
        return row;
    }

    private static Label NewLabel(string text, float width, TextAnchor align)
    {
        var label = new Label(text);
        label.pickingMode = PickingMode.Ignore;
        Ue5ControlOverlay.ClearSpacing(label.style);
        label.style.width = new StyleLength(width);
        label.style.height = new StyleLength(ButtonPx);
        label.style.color = new StyleColor(Ue5ControlOverlay.TextSecondary);
        label.style.fontSize = new StyleLength(12f);
        label.style.unityTextAlign = new StyleEnum<TextAnchor>(align);
        return label;
    }

    private static void Place(VisualElement element, float left, float top)
    {
        element.style.position = new StyleEnum<Position>(Position.Absolute);
        element.style.left = new StyleLength(left);
        element.style.top = new StyleLength(top);
    }

    internal static void SetVisible(VisualElement element, bool visible)
    {
        element.style.display = new StyleEnum<DisplayStyle>(visible ? DisplayStyle.Flex : DisplayStyle.None);
    }

    /// <summary>
    /// A button that acts from the moment it is pressed. UI Toolkit only reports finished clicks, so the pressed state is read
    /// every frame, and a click shorter than a frame is taken from the click event.
    /// </summary>
    internal sealed class HoldButton
    {
        private const ulong FirstRepeatMs = 400UL;
        private const ulong RepeatMs = 90UL;
        private const ulong QuickClickMs = 120UL;

        internal readonly Button Element;
        private readonly bool _repeats;
        private readonly bool _coloured;
        private bool _clicked;
        private bool _counted; // this mouse press has already acted
        private bool _stale;   // still marked as pressed although the mouse button has been up
        private ulong _nextRepeatMs;
        private ulong _heldUntilMs;
        private Color _color;

        /// <summary>Down now.</summary>
        internal bool Held { get; private set; }

        /// <summary>True in the frame of the press, and again at every repeat while it is held.</summary>
        internal bool Stepped { get; private set; }

        internal HoldButton(string text, float width, bool repeats, bool coloured = true)
        {
            _repeats = repeats;
            _coloured = coloured;
            Element = Ue5ControlOverlay.CreateDrawerButton(text, ButtonPx, () => _clicked = true);
            Element.style.paddingLeft = new StyleLength(0f);
            Element.style.paddingRight = new StyleLength(0f);
            if (width > 0f)
                Element.style.width = new StyleLength(width);
        }

        internal void Update(ulong nowMs)
        {
            PseudoStates state = Element.pseudoStates;
            bool marked = (state & PseudoStates.Active) != 0;
            bool mouseIsUp = _mouseUpFrames > 2; // FM27's UI can hear about the release a frame later than Windows
            _stale = marked && (_stale || mouseIsUp);
            bool active = _mouseDown && marked && !_stale;

            // The click event ends a press. If that press was never seen, it was shorter than a frame.
            bool quickClick = _clicked && !_counted;
            if (_clicked || mouseIsUp)
                _counted = false;
            _clicked = false;

            bool pressed = active && !_counted;
            Stepped = pressed || quickClick;
            if (pressed)
            {
                _counted = true;
                _nextRepeatMs = nowMs + FirstRepeatMs;
            }
            else if (active && _repeats && nowMs >= _nextRepeatMs)
            {
                _nextRepeatMs = nowMs + RepeatMs;
                Stepped = true;
            }
            if (quickClick)
                _heldUntilMs = nowMs + QuickClickMs;
            Held = active || nowMs < _heldUntilMs;

            if (!_coloured)
                return;
            Color color = Held
                ? Ue5ControlOverlay.AccentBg
                : ((state & PseudoStates.Hover) != 0 ? Ue5ControlOverlay.ButtonHoverBg : Ue5ControlOverlay.ButtonBg);
            if (color != _color)
            {
                Element.style.backgroundColor = new StyleColor(color);
                _color = color;
            }
        }
    }

    /// <summary>Name, minus, a bar to drag, the number, plus.</summary>
    private sealed class LevelRow
    {
        private const float KnobPx = 10f;

        private readonly HoldButton _minus = new HoldButton("\u2013", ButtonPx, repeats: true);
        private readonly HoldButton _plus = new HoldButton("+", ButtonPx, repeats: true);
        private readonly HoldButton _track = new HoldButton(string.Empty, 78f, repeats: false, coloured: false);
        private readonly VisualElement _fill;
        private readonly VisualElement _knob;
        private readonly Label _value;
        private bool _dragging;
        private int _shownLevel = -1;

        internal LevelRow(VisualElement parent, string name)
        {
            VisualElement row = NewRow(parent, ButtonPx);
            row.Add(NewLabel(name, 44f, TextAnchor.MiddleLeft));
            row.Add(_minus.Element);

            Button track = _track.Element;
            track.style.backgroundColor = new StyleColor(Color.clear);
            Ue5ControlOverlay.ApplyBorder(track.style, 0f, Color.clear, 0f);
            VisualElement line = AddBar(track, Ue5ControlOverlay.DotSlate, 4f);
            line.style.right = new StyleLength(0f);
            _fill = AddBar(track, Ue5ControlOverlay.AccentBg, 4f);
            _knob = AddBar(track, Ue5ControlOverlay.TextPrimary, KnobPx);
            _knob.style.width = new StyleLength(KnobPx);
            _knob.style.marginLeft = new StyleLength(-0.5f * KnobPx);
            row.Add(track);

            _value = NewLabel(string.Empty, 20f, TextAnchor.MiddleCenter);
            _value.style.color = new StyleColor(Ue5ControlOverlay.TextPrimary);
            row.Add(_value);
            row.Add(_plus.Element);
        }

        /// <summary>Returns the level the player wants now.</summary>
        internal int Update(int level, VisualElement overlayRoot, ulong nowMs)
        {
            _minus.Update(nowMs);
            _plus.Update(nowMs);
            if (_minus.Stepped)
                level--;
            if (_plus.Stepped)
                level++;

            // A drag starts on the bar and goes on until the mouse button is released, also when the mouse slips off the bar.
            _track.Update(nowMs);
            _dragging = _mouseDown && (_dragging || _track.Stepped);
            if ((_dragging || _track.Stepped) && TryGetCursorX(overlayRoot, out float x))
            {
                Rect bar = _track.Element.worldBound;
                if (bar.width > 1f)
                    level = Mathf.RoundToInt(Mathf.Clamp01((x - bar.x) / bar.width) * CameraSettings.MaxLevel);
            }
            return Math.Clamp(level, 0, CameraSettings.MaxLevel);
        }

        internal void StopDragging() => _dragging = false;

        internal void Show(int level)
        {
            if (level == _shownLevel)
                return;
            _shownLevel = level;
            var length = new StyleLength(Length.Percent(100f * level / CameraSettings.MaxLevel));
            _fill.style.width = length;
            _knob.style.left = length;
            _value.text = level.ToString();
        }

        private static VisualElement AddBar(VisualElement track, Color color, float height)
        {
            var bar = new VisualElement();
            bar.pickingMode = PickingMode.Ignore;
            Place(bar, 0f, 0.5f * (ButtonPx - height));
            bar.style.height = new StyleLength(height);
            bar.style.backgroundColor = new StyleColor(color);
            Ue5ControlOverlay.ApplyRadius(bar.style, 0.5f * height);
            track.Add(bar);
            return bar;
        }
    }
}
