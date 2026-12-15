"""Phase 3B pixel checks: reactive LED perimeter, stadium scoreboard, ball-contact furniture, winter ball.

Stat checks (LED/jumbotron counts, board event number, NOAA sun elevation, winter-ball flag) live in
verify_broadcast_phase3b.py because those values only exist inside UE. Rects are fractions (x0, y0, x1, y1).

Calibration run: recordings/ue5/qa_broadcast_phase3b/run3. Thresholds are about 40% of the value measured there.
Shots 01/02/03 share one camera (Emirates night rain, led_cam) and differ only in board event and crowd mood.
"""

import os

from . import check, load_png, mad

# LED perimeter strip: thin band along the far touchline, about y 0.49-0.52 of the frame (roughly 8 px tall at
# the 500 px preview), widened a little. Rows below it are turf and rows above are hoardings and stands.
LED_STRIP = (0.0, 0.47, 1.0, 0.54)
# The stadium screen in shots 13-15, which are framed on it.
BOARD = (0.2, 0.35, 0.8, 0.65)
# Corner flag pole and cloth, below the crowd rows (crowd and camera crew move between 06 and 07 and would add noise).
FLAG_RECT = (0.38, 0.22, 0.62, 0.60)
FLAG_CONTROL = (0.0, 0.22, 0.3, 0.6)
# Winter-ball close-up: ball sits in the middle of the frame.
BALL_RECT = (0.3, 0.2, 0.7, 0.8)


def _load(run_dir, name):
    path = os.path.join(run_dir, name + ".png")
    return load_png(path) if os.path.isfile(path) else None


def _missing(name):
    return check(f"missing:{name}", False, value=None, expect="capture present")


def run(run_dir, report):
    out = []
    idle = _load(run_dir, "01_night_rain_normal_led")
    goal = _load(run_dir, "02_night_rain_goal_led")
    var = _load(run_dir, "03_night_rain_var_check")

    # 1. LED strip shows the triggered events. Run3 values: idle vs GOAL 52.6, idle vs VAR 49.6; threshold 20.0.
    #    Fails with FM27_DISABLE_FEATURES=leds (no panels, so the strip is the same in all three).
    for label, other in (("goal", goal), ("var", var)):
        if idle is None or other is None:
            out.append(_missing(f"01/{label}"))
            continue
        v = mad(idle, other, LED_STRIP)
        out.append(check(f"led_strip_differs_idle_vs_{label}", v >= 20.0, value=round(v, 2), expect="mad >= 20.0 in (0,0.47,1,0.54)"))

    # 2. The stadium screen shows the score and the goal graphic. An away goal only changes a digit, so its bar is low.
    #    Fails when the club's board is not baked (stadiums/5114336/board) or the score never reaches the texture.
    normal = _load(run_dir, "13_board_normal")
    for name, least in (("14_board_home_goal", 15.0), ("15_board_away_goal", 2.5)):
        other = _load(run_dir, name)
        if normal is None or other is None:
            out.append(_missing(f"13/{name}"))
            continue
        v = mad(normal, other, BOARD)
        out.append(check(f"board_differs_normal_vs_{name}", v >= least, value=round(v, 2), expect=f"mad >= {least} in {BOARD}"))

    # 3. Ball contact (CornerFlag id 6) moves the flag: wind-rest vs impact, same camera.
    #    Value 20.8 MAD around the pole; control region away from the flag 4.0 (crew and crowd). Threshold 8.3.
    #    Fails when trigger_ball_contact_for_test does nothing (both frames show the flag at rest).
    rest = _load(run_dir, "06_corner_flag_wind_rest")
    bent = _load(run_dir, "07_corner_flag_impact_bent")
    if rest is None or bent is None:
        out.append(_missing("06/07"))
    else:
        v = mad(rest, bent, FLAG_RECT)
        control = mad(rest, bent, FLAG_CONTROL)
        out.append(check("corner_flag_impact_moves", v >= 8.3, value={"flag_mad": round(v, 2), "control_mad": round(control, 2)},
                         expect="flag_mad >= 8.3 in (0.38,0.22,0.62,0.60)"))

    # 4. Winter ball: white classic vs hi-vis yellow ball close-up. Value 104 MAD in the ball rect, threshold 40.0.
    #    Fails when IsWinterBall does not reach the ball material.
    summer = _load(run_dir, "11_matchball_summer_closeup")
    winter = _load(run_dir, "12_matchball_winter_closeup")
    if summer is None or winter is None:
        out.append(_missing("11/12"))
    else:
        v = mad(summer, winter, BALL_RECT)
        out.append(check("winter_ball_differs", v >= 40.0, value=round(v, 2), expect="mad >= 40.0 in (0.3,0.2,0.7,0.8)"))

    return out
