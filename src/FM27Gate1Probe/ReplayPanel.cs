using UnityEngine.UIElements;

namespace FM27Gate1Probe;

/// <summary>
/// The replay part of the UE5 drawer: starts the replay of the last half minute, and while it runs plays, winds, slows down, and sets
/// the photo mode. Where the camera stands is up to the buttons of the free camera, which work in the replay too.
/// </summary>
internal static class ReplayPanel
{
    private const float ThirdPx = 70f;
    private const float HalfPx = 107f;

    private static VisualElement _page;
    private static CameraPanel.HoldButton _openBtn;
    private static CameraPanel.HoldButton _linesBtn;
    private static CameraPanel.HoldButton _droneBtn;
    private static CameraPanel.HoldButton _backBtn;
    private static CameraPanel.HoldButton _forwardBtn;
    private static CameraPanel.HoldButton _lessBtn;
    private static CameraPanel.HoldButton _moreBtn;
    private static (CameraPanel.HoldButton Button, uint Command)[] _taps = System.Array.Empty<(CameraPanel.HoldButton, uint)>();
    private static bool _replaying;

    internal static void Build(VisualElement drawer)
    {
        _openBtn = new CameraPanel.HoldButton("Replay last 30 s", 0f, repeats: false);
        _openBtn.Element.style.marginBottom = new StyleLength(5f);
        drawer.Add(_openBtn.Element);
        _linesBtn = new CameraPanel.HoldButton("Tactical lines: next", 0f, repeats: false);
        _linesBtn.Element.style.marginBottom = new StyleLength(5f);
        drawer.Add(_linesBtn.Element);
        _droneBtn = new CameraPanel.HoldButton("Drone picture: next", 0f, repeats: false);
        _droneBtn.Element.style.marginBottom = new StyleLength(5f);
        drawer.Add(_droneBtn.Element);

        _page = CameraPanel.NewBox(FlexDirection.Column);
        VisualElement wind = NewRow();
        _backBtn = Add(wind, "Back", ThirdPx);
        CameraPanel.HoldButton play = Add(wind, "Play", ThirdPx);
        _forwardBtn = Add(wind, "Forward", ThirdPx);
        VisualElement speed = NewRow();
        CameraPanel.HoldButton slower = Add(speed, "Slower", ThirdPx);
        CameraPanel.HoldButton faster = Add(speed, "Faster", ThirdPx);
        CameraPanel.HoldButton hide = Add(speed, "Hide bar", ThirdPx);
        VisualElement photo = NewRow();
        CameraPanel.HoldButton photoMode = Add(photo, "Photo mode", HalfPx);
        CameraPanel.HoldButton save = Add(photo, "Save picture", HalfPx);
        VisualElement setting = NewRow();
        CameraPanel.HoldButton previous = Add(setting, "Previous", ThirdPx);
        CameraPanel.HoldButton next = Add(setting, "Next", ThirdPx);
        CameraPanel.HoldButton reset = Add(setting, "Reset", ThirdPx);
        VisualElement value = NewRow();
        _lessBtn = Add(value, "Less", HalfPx);
        _moreBtn = Add(value, "More", HalfPx);
        _taps = new[]
        {
            (play, SharedVideoCommandId.ReplayPlayPause),
            (slower, SharedVideoCommandId.ReplaySlower),
            (faster, SharedVideoCommandId.ReplayFaster),
            (hide, SharedVideoCommandId.ReplayHideBar),
            (photoMode, SharedVideoCommandId.ReplayPhoto),
            (save, SharedVideoCommandId.ReplaySavePicture),
            (previous, SharedVideoCommandId.ReplayPreviousSetting),
            (next, SharedVideoCommandId.ReplayNextSetting),
            (reset, SharedVideoCommandId.ReplayResetPhoto)
        };
        CameraPanel.SetVisible(_page, false);
        drawer.Add(_page);
        _replaying = false;
    }

    internal static void Detach()
    {
        _page = null;
        _openBtn = null;
        _linesBtn = null;
        _droneBtn = null;
        _backBtn = null;
        _forwardBtn = null;
        _lessBtn = null;
        _moreBtn = null;
        _taps = System.Array.Empty<(CameraPanel.HoldButton, uint)>();
    }

    internal static bool IsReplaying(in SharedVideoUiSnapshot snap) =>
        snap.Ue5Connected && (snap.Ue5StatusFlags & SharedVideoUe5Flags.Replaying) != 0;

    /// <summary>Runs every frame while the drawer is open. Returns the buttons that are held down.</summary>
    internal static FreeCamButtons Update(in SharedVideoUiSnapshot snap, ulong nowMs)
    {
        if (_page == null)
            return FreeCamButtons.None;

        bool replaying = IsReplaying(in snap);
        if (replaying != _replaying)
        {
            _replaying = replaying;
            _openBtn.Element.text = replaying ? "End the replay" : "Replay last 30 s";
            CameraPanel.SetVisible(_page, replaying);
        }
        _linesBtn.Update(nowMs);
        if (_linesBtn.Stepped)
            SharedVideoReceiver.SendCommand(SharedVideoCommandId.TacticLines);
        _droneBtn.Update(nowMs);
        if (_droneBtn.Stepped)
            SharedVideoReceiver.SendCommand(SharedVideoCommandId.DronePicture);
        _openBtn.Update(nowMs);
        if (_openBtn.Stepped)
            SharedVideoReceiver.SendCommand(SharedVideoCommandId.Replay);
        if (!replaying)
            return FreeCamButtons.None;

        foreach ((CameraPanel.HoldButton button, uint command) in _taps)
        {
            button.Update(nowMs);
            if (button.Stepped)
                SharedVideoReceiver.SendCommand(command);
        }
        return Held(_backBtn, FreeCamButtons.WindBack, nowMs) | Held(_forwardBtn, FreeCamButtons.WindForward, nowMs) |
               Held(_lessBtn, FreeCamButtons.ValueDown, nowMs) | Held(_moreBtn, FreeCamButtons.ValueUp, nowMs);
    }

    private static FreeCamButtons Held(CameraPanel.HoldButton button, FreeCamButtons flag, ulong nowMs)
    {
        button.Update(nowMs);
        return button.Held ? flag : FreeCamButtons.None;
    }

    private static VisualElement NewRow() => CameraPanel.NewRow(_page, 26f);

    private static CameraPanel.HoldButton Add(VisualElement row, string text, float width)
    {
        var button = new CameraPanel.HoldButton(text, width, repeats: false);
        row.Add(button.Element);
        return button;
    }
}
