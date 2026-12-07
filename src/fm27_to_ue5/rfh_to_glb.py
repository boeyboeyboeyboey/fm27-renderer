"""Convert FM27 RealFaces .rfh (RFH1) head files to glTF 2.0 binary (.glb) for UE5 glTFRuntime."""

from __future__ import annotations

import argparse
import io
import json
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def parse_rfh_chunks(raw: bytes) -> dict[str, bytes]:
    if len(raw) < 12:
        raise ValueError(f"RFH file too short ({len(raw)} B)")
    magic, ver, nchunks = struct.unpack_from("<4sII", raw, 0)
    if magic != b"RFH1" or ver != 1:
        raise ValueError(f"Unexpected RFH header magic={magic!r} ver={ver}")
    chunks: dict[str, bytes] = {}
    off = 12
    for _ in range(nchunks):
        if off + 8 > len(raw):
            raise ValueError("Truncated RFH chunk header")
        tag_b, clen = struct.unpack_from("<4sI", raw, off)
        off += 8
        if off + clen > len(raw):
            raise ValueError(f"Truncated RFH chunk {tag_b!r}")
        chunks[tag_b.decode("ascii")] = raw[off : off + clen]
        off += clen
    return chunks


def decode_rfh_mesh(
    comp_bytes: bytes,
    y_base: float,
    tuck_neck: bool = False,
    extend_skirt_m: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    dec = zlib.decompress(comp_bytes)
    vc, ic = struct.unpack_from("<II", dec, 0)
    if vc == 0 or ic == 0 or (ic % 3) != 0:
        raise ValueError(f"Invalid mesh counts vc={vc}, ic={ic}")
    expected_len = 8 + 34 * vc + 4 * ic
    if len(dec) != expected_len:
        raise ValueError(f"Mesh size mismatch: got {len(dec)}, expected {expected_len}")

    pos_u = np.frombuffer(dec, dtype="<f4", count=vc * 3, offset=8).reshape(vc, 3).copy()
    uv_u = np.frombuffer(dec, dtype="<f4", count=vc * 2, offset=8 + 12 * vc).reshape(vc, 2).copy()
    nrm_i16 = np.frombuffer(dec, dtype="<i2", count=vc * 3, offset=8 + 20 * vc).reshape(vc, 3)
    idx_u = np.frombuffer(dec, dtype="<u4", count=ic, offset=8 + 34 * vc).reshape(-1, 3).copy()

    if not np.all(np.isfinite(pos_u)) or not np.all(np.isfinite(uv_u)):
        raise ValueError("Non-finite vertex positions or UVs in RFH mesh")
    if int(idx_u.max()) >= vc:
        raise ValueError(f"Triangle index out of bounds: max={int(idx_u.max())} vc={vc}")

    # Convert Unity Y-up left-handed -> glTF Y-up right-handed by mirroring X, flipping winding, and flipping V
    pos_g = pos_u
    pos_g[:, 0] = -pos_g[:, 0]
    pos_g[:, 1] -= y_base

    if tuck_neck:
        # Taper the lower PES neck/chest shelf (y < 0.110 m) smoothly backward and inward into the
        # chest cavity so it dives cleanly behind the crew-neck jersey collar without poking out.
        neck_y = pos_g[:, 1]
        ref = (neck_y >= 0.105) & (neck_y <= 0.135)
        cx = float(pos_g[ref, 0].mean()) if np.any(ref) else 0.0
        cz = float(pos_g[ref, 2].mean()) if np.any(ref) else 0.0
        low = neck_y < 0.110
        if np.any(low):
            u = np.clip((0.110 - neck_y[low]) / 0.085, 0.0, 1.0)
            t = u * u * (3.0 - 2.0 * u)
            cz_target = cz - 0.030 * t
            dx = pos_g[low, 0] - cx
            dz = pos_g[low, 2] - cz
            rad = np.hypot(dx, dz)
            target_r = np.minimum(rad, rad * (1.0 - t) + 0.026 * t)
            scale = target_r / np.maximum(rad, 1e-6)
            pos_g[low, 0] = cx + dx * scale
            pos_g[low, 2] = cz_target + dz * scale

    uv_g = uv_u
    uv_g[:, 1] = 1.0 - uv_g[:, 1]

    nrm_g = nrm_i16.astype(np.float32) / 32767.0
    nrm_g[:, 0] = -nrm_g[:, 0]
    norms = np.linalg.norm(nrm_g, axis=1, keepdims=True)
    bad_nrm = norms[:, 0] < 1e-6
    nrm_g = np.where(bad_nrm[:, None], np.array([0.0, 0.0, 1.0], dtype=np.float32), nrm_g / np.maximum(norms, 1e-6))

    # Pick winding per mesh: choose whichever index order makes triangles agree with the vertex normals
    e1 = pos_g[idx_u[:, 1]] - pos_g[idx_u[:, 0]]
    e2 = pos_g[idx_u[:, 2]] - pos_g[idx_u[:, 0]]
    fn = np.cross(e1, e2)
    vn = nrm_g[idx_u[:, 0]] + nrm_g[idx_u[:, 1]] + nrm_g[idx_u[:, 2]]
    if float((np.sum(fn * vn, axis=1) > 0.0).mean()) < 0.5:
        tris = idx_u[:, [0, 2, 1]]
    else:
        tris = idx_u

    if extend_skirt_m > 0.0:
        # Extrude the open lower neck rim downward into the collar so the DQS shader seam stays hidden.
        edge_counts: dict[tuple[int, int], int] = {}
        for a, b, c in tris.tolist():
            for u, v in ((a, b), (b, c), (c, a)):
                edge_counts[(u, v)] = edge_counts.get((u, v), 0) + 1
        rim_edges = [
            (u, v) for (u, v), cnt in edge_counts.items()
            if cnt == 1 and edge_counts.get((v, u), 0) == 0
            and pos_g[u, 1] < 0.03 and pos_g[v, 1] < 0.03
        ]
        if rim_edges:
            rim_verts = sorted({idx_v for e in rim_edges for idx_v in e})
            cx = float(pos_g[rim_verts, 0].mean())
            cz = float(pos_g[rim_verts, 2].mean())
            new_pos = pos_g[rim_verts].copy()
            new_pos[:, 0] = cx + (new_pos[:, 0] - cx) * 0.95
            new_pos[:, 2] = cz + (new_pos[:, 2] - cz) * 0.95
            new_pos[:, 1] -= extend_skirt_m
            new_nrm = nrm_g[rim_verts].copy()
            new_uv = uv_g[rim_verts].copy()
            vert_map = {old_i: vc + k for k, old_i in enumerate(rim_verts)}
            skirt_tris = []
            for u, v in rim_edges:
                u2 = vert_map[u]
                v2 = vert_map[v]
                skirt_tris.append((v, u, u2))
                skirt_tris.append((v, u2, v2))
            pos_g = np.vstack([pos_g, new_pos])
            nrm_g = np.vstack([nrm_g, new_nrm])
            uv_g = np.vstack([uv_g, new_uv])
            tris = np.vstack([tris, np.asarray(skirt_tris, dtype=np.uint32)])

    idx_g = tris.reshape(-1)
    return pos_g.astype("<f4"), nrm_g.astype("<f4"), uv_g.astype("<f4"), idx_g.astype("<u4")


def build_hair_rgba_png(hcol_bytes: bytes, halp_bytes: bytes) -> bytes:
    col_img = Image.open(io.BytesIO(hcol_bytes)).convert("RGB")
    alp_img = Image.open(io.BytesIO(halp_bytes)).convert("L")
    if alp_img.size != col_img.size:
        alp_img = alp_img.resize(col_img.size, Image.Resampling.BILINEAR)

    rgb = np.array(col_img, dtype=np.uint8)
    alpha = np.array(alp_img, dtype=np.uint8)
    valid = alpha > 24
    if not np.any(valid):
        valid = alpha > 0
    if np.any(valid) and not np.all(valid):
        out_rgb = rgb.copy()
        filled = valid.copy()
        h, w = alpha.shape
        # Dilate valid hair RGB into transparent pixels so mipmapping never bleeds white background strips
        for _ in range(8):
            if np.all(filled):
                break
            next_filled = filled.copy()
            pad_rgb = np.pad(out_rgb, ((1, 1), (1, 1), (0, 0)), mode="edge")
            pad_ok = np.pad(filled, ((1, 1), (1, 1)), mode="constant", constant_values=False)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dy == 0 and dx == 0:
                        continue
                    nb_ok = pad_ok[1 + dy : 1 + dy + h, 1 + dx : 1 + dx + w]
                    take = (~next_filled) & nb_ok
                    if np.any(take):
                        out_rgb[take] = pad_rgb[1 + dy : 1 + dy + h, 1 + dx : 1 + dx + w][take]
                        next_filled[take] = True
            filled = next_filled
        if not np.all(filled):
            out_rgb[~filled] = np.median(rgb[valid], axis=0).astype(np.uint8)
        rgb = out_rgb

    out = io.BytesIO()
    Image.fromarray(np.dstack([rgb, alpha]), mode="RGBA").save(out, format="PNG")
    return out.getvalue()


def convert_rfh_bytes_to_glb(raw: bytes) -> bytes:
    chunks = parse_rfh_chunks(raw)
    if "FMSH" not in chunks or "FTEX" not in chunks:
        raise ValueError(f"RFH missing required FMSH/FTEX chunks (found {sorted(chunks.keys())})")

    # Use fixed anatomical collar baseline (1.43 m in FM/PES head space) so every player head aligns at the same neck height
    y_base = 1.43
    node_extras: dict[str, Any] = {"y_base": y_base}
    if "META" in chunks:
        try:
            meta = json.loads(chunks["META"].decode("utf-8"))
            for key in ("neckCut", "pesEyeY", "pesNose", "yRange", "zRange"):
                if key in meta:
                    node_extras[key] = meta[key]
        except Exception:
            pass

    bin_buf = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    textures: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    primitives: list[dict[str, Any]] = []

    def append_bin(data: bytes, target: int | None = None) -> int:
        while (len(bin_buf) % 4) != 0:
            bin_buf.append(0)
        offset = len(bin_buf)
        bin_buf.extend(data)
        bv: dict[str, Any] = {"buffer": 0, "byteOffset": offset, "byteLength": len(data)}
        if target is not None:
            bv["target"] = target
        bv_idx = len(buffer_views)
        buffer_views.append(bv)
        return bv_idx

    def add_mesh_primitive(mesh_bytes: bytes, mat_idx: int, tuck_neck: bool = False, extend_skirt_m: float = 0.0) -> None:
        pos, nrm, uv, idx = decode_rfh_mesh(mesh_bytes, y_base, tuck_neck=tuck_neck, extend_skirt_m=extend_skirt_m)
        vc = int(pos.shape[0])
        ic = int(idx.shape[0])
        bv_pos = append_bin(pos.tobytes(), 34962)
        bv_nrm = append_bin(nrm.tobytes(), 34962)
        bv_uv = append_bin(uv.tobytes(), 34962)
        bv_idx = append_bin(idx.tobytes(), 34963)

        acc_pos = len(accessors)
        accessors.append(
            {
                "bufferView": bv_pos,
                "componentType": 5126,
                "count": vc,
                "type": "VEC3",
                "min": [float(pos[:, 0].min()), float(pos[:, 1].min()), float(pos[:, 2].min())],
                "max": [float(pos[:, 0].max()), float(pos[:, 1].max()), float(pos[:, 2].max())],
            }
        )
        acc_nrm = len(accessors)
        accessors.append({"bufferView": bv_nrm, "componentType": 5126, "count": vc, "type": "VEC3"})
        acc_uv = len(accessors)
        accessors.append({"bufferView": bv_uv, "componentType": 5126, "count": vc, "type": "VEC2"})
        acc_idx = len(accessors)
        accessors.append({"bufferView": bv_idx, "componentType": 5125, "count": ic, "type": "SCALAR"})

        primitives.append(
            {
                "attributes": {"POSITION": acc_pos, "NORMAL": acc_nrm, "TEXCOORD_0": acc_uv},
                "indices": acc_idx,
                "material": mat_idx,
            }
        )

    # Face texture & material
    bv_ftex = append_bin(chunks["FTEX"])
    img_face = len(images)
    images.append({"bufferView": bv_ftex, "mimeType": "image/jpeg"})
    tex_face = len(textures)
    textures.append({"sampler": 0, "source": img_face})
    mat_face = len(materials)
    materials.append(
        {
            "name": "FaceSkin",
            "pbrMetallicRoughness": {
                "baseColorTexture": {"index": tex_face},
                "metallicFactor": 0.0,
                "roughnessFactor": 0.75,
            },
        }
    )
    add_mesh_primitive(chunks["FMSH"], mat_face, tuck_neck=True, extend_skirt_m=0.0)

    # Optional hair mesh & texture
    if "HMSH" in chunks and "HCOL" in chunks and "HALP" in chunks:
        hair_png = build_hair_rgba_png(chunks["HCOL"], chunks["HALP"])
        bv_htex = append_bin(hair_png)
        img_hair = len(images)
        images.append({"bufferView": bv_htex, "mimeType": "image/png"})
        tex_hair = len(textures)
        textures.append({"sampler": 0, "source": img_hair})
        mat_hair = len(materials)
        materials.append(
            {
                "name": "Hair",
                "pbrMetallicRoughness": {
                    "baseColorTexture": {"index": tex_hair},
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.92,
                },
                "alphaMode": "MASK",
                "alphaCutoff": 0.35,
                "doubleSided": True,
            }
        )
        add_mesh_primitive(chunks["HMSH"], mat_hair)

    while (len(bin_buf) % 4) != 0:
        bin_buf.append(0)

    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "fm27_rfh_to_glb"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "RealFaceHead", "extras": node_extras}],
        "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071}],
        "images": images,
        "textures": textures,
        "materials": materials,
        "meshes": [{"primitives": primitives}],
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_buf)}],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while (len(json_bytes) % 4) != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_buf)
    header = struct.pack("<3I", 0x46546C67, 2, total_len)
    c0 = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    c1 = struct.pack("<II", len(bin_buf), 0x004E4942) + bytes(bin_buf)
    return header + c0 + c1


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert FM27 RealFaces .rfh files into glTF 2.0 .glb meshes.")
    parser.add_argument("--zip", type=Path, help="Input zip containing .rfh files")
    parser.add_argument("--in-dir", type=Path, help="Input directory containing .rfh files")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for <unique_id>.glb files")
    args = parser.parse_args()

    if not args.zip and not args.in_dir:
        raise SystemExit("Provide --zip or --in-dir")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    ok = 0
    failed: list[tuple[str, str]] = []

    if args.zip:
        with zipfile.ZipFile(args.zip) as zf:
            rfh_entries = [n for n in sorted(zf.namelist()) if n.lower().endswith(".rfh")]
            for entry in rfh_entries:
                stem = Path(entry).stem
                try:
                    glb = convert_rfh_bytes_to_glb(zf.read(entry))
                    (args.out_dir / f"{stem}.glb").write_bytes(glb)
                    ok += 1
                except Exception as exc:
                    failed.append((entry, str(exc)))
    else:
        for p in sorted(args.in_dir.rglob("*.rfh")):
            try:
                glb = convert_rfh_bytes_to_glb(p.read_bytes())
                (args.out_dir / f"{p.stem}.glb").write_bytes(glb)
                ok += 1
            except Exception as exc:
                failed.append((str(p), str(exc)))

    print(f"rfh_to_glb complete: ok={ok}, failed={len(failed)}")
    for name, err in failed[:10]:
        print(f"  FAIL {name}: {err}")
    return 0 if ok > 0 and not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
