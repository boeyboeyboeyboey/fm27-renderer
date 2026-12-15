# Board spec format

One file per stadium: `board_specs/<stadium id>.json`. It redraws the real board's match graphics as simple layers.
`8700726.json` (Allianz Arena) is a complete example. Render a spec with:

```
PYTHONPATH=src python -m fm27_to_ue5.stadium_boards preview <id> --photo <reference image> --out <sheet.jpg>
```

The sheet shows the photo, the normal state and the goal state side by side.

## Top-level fields

| Field | Meaning |
|---|---|
| `id`, `stadium` | Stadium folder id and name |
| `evidence` | `match_photo` (score visible), `nonmatch_photo` (screen seen, other content) or `none` |
| `confidence` | `high`, `medium` or `low` |
| `sources` | Page URLs of the photos used |
| `notes` | What the photo shows, season, and what was guessed |
| `size` | `[width_px, height_px]`. Use the width:height ratio of the 3D screen. Video boards: width 1024. Wide ribbons: up to 2048 |
| `dots` | `true` for old LED dot-matrix boards. `size` is then in LEDs, at most 256 x 256 (for example `[128, 48]`), and the plugin draws each LED as a round dot |
| `home_name`, `home_code` | As the real board writes them. Shared grounds with no fixed home club: `""`, and the live home club is used (put preview values in `sample`) |
| `away_word` | Shown when the away club's name is unknown: the real board's word, for example `Gast`, `Visitante`, `Ospiti`, `Away` |
| `away_code_word` | Optional short version, for example `GAS` |
| `sample` | Values for the preview: `home_name` (shared grounds only), `away_name`, `away_code`, `hs`, `as`, `min`, `sec`, `add`. Copy the photo's values |
| `normal` | Layers for normal play. Must show `{HS}` and `{AS}` |
| `goal` | Layers for about 10 seconds after a home goal |

## Layers

Drawn in order, later on top. Coordinates are fractions of the screen (0 to 1), `box` is `[x, y, width, height]`.

| `t` | Fields |
|---|---|
| `rect` | `box`, `fill`, optional `fill2` (gradient end), `dir` (`v` or `h`), `radius`, `alpha` |
| `ellipse` | `box`, `fill`, optional `alpha` |
| `poly` | `points` `[[x, y], ...]`, `fill`, optional `alpha` (slanted panels, stripes, arrows) |
| `dial` | `box`, `fill`, `color` (hands). A round analog clock |
| `text` | `box`, `s`, `font`, `color`, optional `align` (`l`, `c`, `r`), `upper` (default true for live text) |
| `crest` | `box`, `side` (`home` or `away`). The real crest is added at runtime |

- Colours are `#RRGGBB`.
- The height of a text box is the height of the capital letters, so size it tightly around the letters.
- Text that is too wide is squeezed, then shrunk. Leave room for long away names.
- Static layers come first. Crests and text with a `{token}` must come after every static layer.

Tokens: `{HN}` home name, `{AN}` away name, `{HC}` home code, `{AC}` away code, `{HS}` home score, `{AS}` away score,
`{MM}` minute, `{MM2}` minute with two digits, `{SS}` seconds, `{ADD}` added time such as `+2` (empty otherwise),
`{P}` half (1 or 2).

The live data has no player names, scorers, shots or attendance. Leave those areas as plain background.

## Fonts

`din`, `din_semi`, `din_bold`, `din_cond`, `din_cond_light` (clean sporty sans), `arial`, `arial_bold`, `arial_black`,
`arial_narrow`, `arial_bold_italic`, `impact`, `segoe_bold`, `segoe_black`, `segoe_black_italic`, `gothic_bold` (round
geometric), `verdana_bold`, `tahoma_bold`, `trebuchet_bold`, `georgia_bold` (serif), `mono_bold`, and `dot` (5x7 LED
letters, use with `dots`; heights of 7, 14 or 21 LEDs stay sharp).

## Third-party material

Write sponsor names as plain text only where the real board shows them in its score layout. No logos, photos or crests
go in this folder.
