"""Generate UE5 Interchange-ready OBJ meshes for Stage C weather VFX.

Writes:
  - assets/generated/SM_WeatherParticleQuad.obj: 1 cm crossed-quad particle card
    centered at origin (X/Y/Z in [-0.5, +0.5] cm, UVs [0, 1]^2) for 3D instanced
    rain streaks, snowflakes, and boot/ball water spray puffs.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(r"E:\Projects\fm27-renderer")
GEN_DIR = ROOT / "assets" / "generated"


def write_weather_particle_quad(out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 1 cm crossed-quad particle card for UE5 InstancedStaticMesh weather VFX", "o SM_WeatherParticleQuad"]
    # Two orthogonal 1x1 cm planes sharing the Z axis (ideal for velocity-aligned rain streaks and 3D flakes/spray).
    quads = (
        ((-0.5, 0.0, -0.5), (0.5, 0.0, -0.5), (0.5, 0.0, 0.5), (-0.5, 0.0, 0.5), (0.0, 1.0, 0.0)),
        ((0.0, -0.5, -0.5), (0.0, 0.5, -0.5), (0.0, 0.5, 0.5), (0.0, -0.5, 0.5), (1.0, 0.0, 0.0)),
    )
    uvs = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
    v_idx = 1
    for p0, p1, p2, p3, nrm in quads:
        pts = (p0, p1, p2, p3)
        for p, uv in zip(pts, uvs):
            lines.append(f"v {p[0]:.3f} {p[1]:.3f} {p[2]:.3f}")
            lines.append(f"vt {uv[0]:.3f} {uv[1]:.3f}")
            lines.append(f"vn {nrm[0]:.3f} {nrm[1]:.3f} {nrm[2]:.3f}")
        a, b, c, d = v_idx, v_idx + 1, v_idx + 2, v_idx + 3
        lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")
        lines.append(f"f {a}/{a}/{a} {c}/{c}/{c} {d}/{d}/{d}")
        v_idx += 4
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    p_quad = GEN_DIR / "SM_WeatherParticleQuad.obj"
    write_weather_particle_quad(p_quad)
    print(f"Generated {p_quad} ({p_quad.stat().st_size} B)")


if __name__ == "__main__":
    main()
