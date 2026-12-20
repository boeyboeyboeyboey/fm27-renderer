"""Average humidity of the world, one value per 2.5 degrees and month, as a C++ table for the sweat level.

FM27 sends temperature but no humidity. Source: NASA POWER climatology (MERRA-2, 2001 to 2025), parameter T2MDEW, the
dew point 2 m above ground in deg C: https://power.larc.nasa.gov/docs/services/api/temporal/climatology/

  python src/fm27_to_ue5/climate_table.py          asks NASA for what is missing, then writes the table
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "assets" / "climate"
OUT = ROOT / "ue5/FM27Gate2/Plugins/FM27LiveBridge/Source/FM27LiveBridge/Private/FM27DewPointTable.inl"
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
LAT0, LAT1, STEP = -50, 70, 2.5          # no football ground lies outside these latitudes
ZERO = 80                                # a table character is the dew point + 80, so -46..+46 deg C is printable


def fetch(box: tuple[int, int]) -> None:
    lat, lon = box
    path = CACHE / f"dew_{lat}_{lon}.json"
    if path.exists():
        return
    url = ("https://power.larc.nasa.gov/api/temporal/climatology/regional?parameters=T2MDEW&community=AG&format=JSON"
           f"&latitude-min={lat}&latitude-max={lat + 10}&longitude-min={lon}&longitude-max={lon + 10}")
    for wait in (5, 20, 60, 0):
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                data = json.load(r)
            rows = [[*f["geometry"]["coordinates"][:2], *(f["properties"]["parameter"]["T2MDEW"][m] for m in MONTHS)] for f in data["features"]]
            path.write_text(json.dumps(rows), encoding="utf-8")
            return
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            print(box, e, flush=True)
            time.sleep(wait)
    raise RuntimeError(f"no answer for {box}")


def table() -> list[str]:
    """One string per row from south to north: for every 2.5 degrees of longitude the 12 months."""
    rows, cols = int((LAT1 - LAT0) / STEP) + 1, int(360 / STEP)
    total = [[[0.0] * 12 for _ in range(cols)] for _ in range(rows)]
    count = [[0] * cols for _ in range(rows)]
    for path in CACHE.glob("dew_*.json"):
        for lon, lat, *dew in json.loads(path.read_text(encoding="utf-8")):
            r, c = round((lat - LAT0) / STEP), round((lon + 180) / STEP) % cols
            if 0 <= r < rows and min(dew) > -900:
                count[r][c] += 1
                for m in range(12):
                    total[r][c][m] += dew[m]
    out = []
    for r in range(rows):
        if 0 in count[r]:
            raise RuntimeError(f"holes in row {r}")
        out.append("".join(chr(ZERO + max(-46, min(46, round(total[r][c][m] / count[r][c])))) for c in range(cols) for m in range(12)))
    return out


def main() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    boxes = [(lat, lon) for lat in range(LAT0, LAT1, 10) for lon in range(-180, 180, 10)]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(fetch, boxes))
    rows = table()
    text = "".join('\t"' + row.replace("\\", "\\\\").replace('"', '\\"') + '",\n' for row in rows)
    OUT.write_text("// Made by src/fm27_to_ue5/climate_table.py. Dew point in deg C + 80, as characters; rows from 50 S to 70 N every\n"
                   "// 2.5 degrees, columns from 180 W every 2.5 degrees, 12 months each. Source: NASA POWER (MERRA-2, 2001 to 2025).\n"
                   f"static const char* const GDewPointRows[{len(rows)}] = {{\n{text}}};\n", encoding="utf-8", newline="\n")
    print("rows", len(rows), "bytes", OUT.stat().st_size)


if __name__ == "__main__":
    main()
