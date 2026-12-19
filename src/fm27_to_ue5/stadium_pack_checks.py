"""Check the pitch and default Broadcast TV sightlines for a pack export."""

from __future__ import annotations

import json
import math
import mmap
from pathlib import Path
import re
import struct

import numpy as np


PITCH_HALF_X = 5250
PITCH_HALF_Y = 3400
NATIVE_TURF_VISUAL_Z_CM = -0.10
NATIVE_TURF_COPLANAR_TOLERANCE_CM = 0.2
BOUNDARY_DETAIL_DEPTH_CM = 100
BOUNDARY_DETAIL_MAX_Z_CM = 5
BOUNDARY_DETAIL_MAX_OVERLAP_CM2 = 30 * 100 ** 2
CORNER_FLAG_NAMES = ("mesh_va_flag", "mesh_flag")
PITCH_RAY_FLOOR_CM = 2
PLAYER_TOP_CM = 250
BROADCAST_HALF_X = 3600
BROADCAST_BASE_Y = -5400
BROADCAST_BASE_Z = 2450
BROADCAST_PAN_Y = 700
ANCHOR = "st081_pitch_0"
MARKINGS = "st081_pitch_1"
SOURCE_PITCH_NAME = re.compile(r"st081_pitch_[01](?:\.\d+)?", re.IGNORECASE)
SOURCE_TURF_MATERIAL_NAME = re.compile(r"st\d+_turf\d+(?:\.\d+)?", re.IGNORECASE)
ROLL_OUT_OFFSETS = (
    (0, 250), (0, 500), (-500, 200), (-750, 350), (-1000, 500),
    (-1250, 200), (-1500, 100), (-1250, 600), (-1500, 500),
    (-1500, 950), (-1700, 500), (-1700, 1100), (-1900, 500),
    (-1950, 600), (-2050, 1000), (-2150, 1500), (-2200, 2200),
    (-1000, -400), (-1250, -600), (-1500, -800), (-1700, -400),
    (-1700, -900), (-1700, -1300), (-1900, -600), (-1900, -1100),
    (-2000, -1500), (-2200, -400), (-2200, -1000), (-2200, -1600),
    (-2200, 0), (-2200, 600), (-2200, 1200), (-1700, 1800),
    (-2200, 2600), (0, 1200), (0, 2000),
    (-1250, -1750), (-1500, -1750), (-1700, -1750), (-2000, -1750),
    (-2200, -1750), (-2200, -1850),
    (-2200, -750), (-2200, -1250), (-2200, -1400), (-2000, -750),
    (-2000, -1250), (-1800, -750), (-1800, -1250), (-1600, -1250),
    (-1400, -1250), (-2200, -500), (-2200, -250), (-2000, -500),
    (-1800, -500), (-2200, -1500), (-2000, -1400), (-1800, -1400),
)
TRIANGLE_BATCH = 4096
MAX_GLB_JSON_BYTES = 32 * 1024 * 1024
# Independently measured source template dimensions. The thresholds allow
# small stadium-specific differences without accepting an arbitrary yaw.
MARKING_SPAN_CM = (10590, 6816)
MARKING_SPAN_TOLERANCE_CM = (180, 140)
BOX_CORNERS = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)])
YAW_90 = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]])
GLTF_TO_UE_CM = np.array([[0, 0, -100], [100, 0, 0], [0, 100, 0]])

# Phase 3C deterministic offline geometry analysis constants (mirroring FM27LiveBridgeActor.cpp).
PHASE3_DEFAULT_ROOF_CUTAWAY_Y_CM = -3350.0
PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM = 1150.0
PHASE3_ROOF_CUTAWAY_Y_RANGE_CM = (-6000.0, -1200.0)
PHASE3_ROOF_CUTAWAY_MIN_Z_RANGE_CM = (450.0, 4500.0)
# Day Clear sun direction, FRotator(-46, 32, 0) in FM27LiveBridgeActor_Atmosphere.cpp, and the share of the pitch in
# shade where its exposure rule starts. Below that the hint would do nothing, so it is not written.
DAY_SUN_FORWARD = (
    math.cos(math.radians(46.0)) * math.cos(math.radians(32.0)),
    math.cos(math.radians(46.0)) * math.sin(math.radians(32.0)),
    -math.sin(math.radians(46.0)),
)
MIN_PITCH_DAY_SHADE = 0.55
# Share of the sky light the centre spot gets past the stadium. Over 385 models the closed roofs measure 0 to 0.002 and
# the next one 0.26; counting glass as open, the two unglazed halls are at 0 and 0.14 and the next model at 0.26.
MAX_CLOSED_ROOF_OPEN_SKY = 0.05
MAX_INDOOR_DAYLIGHT = 0.20
SKY_VIEW_CELLS = 300
SKY_VIEW_EXTENT = 4.0  # tangent of the angle from straight up: 76 degrees, below that are the stands
SKY_VIEW_MIN_Z_CM = 300.0
# Every stadium.json key the geometry analysis owns: written when it applies, removed when it does not.
PHASE3_HINT_KEYS = (
    "roof_cutaway_y_cm", "roof_cutaway_min_z_cm", "pitch_day_shade", "roof_closed", "indoor_lighting",
)
PHASE3_HIGH_CUTAWAY_Z_CM = 4350.0
PHASE3_MAX_REASONABLE_COORD_CM = 2_000_000.0  # 20 km keeps 5-15 km mountain backdrops, catches 100 km+ stray meshes
PHASE3_MIN_SEAT_AREA_M2 = 150.0
PHASE3_MAX_CROWD_SPECTATORS = 60_000
PHASE3_SQM_PER_SPECTATOR = 0.48
PHASE3_MIN_BLOCKER_AREA_CM2 = 15_000.0  # 1.5 m^2 ignores stray fixtures/flags
PHASE3_SEAT_EXCLUDED_MATS = (
    "roof", "clng", "cover", "stfr", "iron", "glas",
    "sgbd", "elbd", "bandera", "ad_", "bill_",
)
PHASE3_SEAT_EXCLUDED_NAMES = (
    "roof", "wall", "fascia", "tower", "dugout", "apron",
    "flood", "pylon", "bank", "adboard", "pitch", "glass",
    "truss", "light",
)
PHASE3_SCREEN_TOKENS = ("elbd", "scoreboard", "jumbotron")
PHASE3_ADBOARD_MAT_TOKENS = ("sgbd", "adboar")
PHASE3_ADBOARD_NAME_TOKENS = ("ad_st", "ad_banner")


def _bounds(renderer: dict) -> np.ndarray:
    bounds = np.asarray(renderer["source_world_bounds_ue_cm"], dtype=float)
    if bounds.shape != (2, 3) or not np.isfinite(bounds).all() or (bounds[1] < bounds[0]).any():
        raise ValueError(f"Invalid source bounds for {renderer['mesh']!r}")
    return bounds


def _box_points(bounds: np.ndarray) -> np.ndarray:
    return bounds[0] + BOX_CORNERS * (bounds[1] - bounds[0])


def _source_pitch_role_matches(renderer: dict, role: str, canonical_node: str, texture: str) -> bool:
    if renderer.get("pitch_role") != role:
        return False
    evidence = renderer.get("pitch_role_evidence")
    if evidence == "canonical_node":
        return renderer.get("node") == canonical_node
    if evidence == "canonical_mesh":
        return renderer["mesh"] == canonical_node
    textures = renderer.get("source_pitch_textures")
    return evidence == "material" and isinstance(textures, list) and texture in textures


def _is_source_duplicate_turf(renderer: dict, points: np.ndarray) -> bool:
    materials = renderer.get("source_turf_materials")
    if (
        renderer.get("pitch_role") != "duplicate_turf" or renderer.get("pitch_role_evidence") != "turf_material"
        or renderer.get("covers_playable_pitch") is not True or renderer["triangles"] <= 0
        or not isinstance(materials, list) or not materials
        or not all(isinstance(name, str) and SOURCE_TURF_MATERIAL_NAME.fullmatch(name) for name in materials)
    ):
        return False
    low, high = points.min(axis=0), points.max(axis=0)
    half_pitch = np.array([PITCH_HALF_X, PITCH_HALF_Y])
    return bool(
        (low[:2] <= -half_pitch).all() and (high[:2] >= half_pitch).all()
        and (np.abs(points[:, :2]).max(axis=0) <= [7750, 5700]).all()
        and -0.22 <= low[2] <= high[2] <= 0 and high[2] - low[2] <= 0.02
    )


def _extra_turf_exclusions(renderers: list[dict], source_pitch: dict, yaw: np.ndarray, offset: np.ndarray) -> list[str]:
    extra_exclusions = []
    for renderer in renderers:
        name = renderer["mesh"]
        if not renderer["excluded"] or name in source_pitch:
            continue
        points = (_box_points(_bounds(renderer)) + offset) @ yaw.T
        # Braga's redundant turf sheet was independently checked against
        # the native Plane's 150 x 106 m footprint.
        braga_sheet = (
            name == "center1_grass.001" and np.abs(points[:, 0]).max() <= 7500
            and np.abs(points[:, 1]).max() <= 5300 and np.abs(points[:, 2]).max() <= 2
        )
        if not braga_sheet:
            raise ValueError(f"Unverified extra source mesh exclusion {name!r}")
        extra_exclusions.append(name)
    return extra_exclusions


def _corner_flag_quadrant(name: str, bounds: np.ndarray) -> tuple[float, float] | None:
    if not name.casefold().startswith(CORNER_FLAG_NAMES):
        return None
    low, high = bounds
    side = np.copysign(np.ones(2), bounds[:, :2].mean(axis=0))
    corner = side * [PITCH_HALF_X, PITCH_HALF_Y]
    if (
        (np.abs(bounds[:, :2] - corner) <= 125).all()
        and (high[:2] - low[:2] <= 60).all() and low[2] >= -10 and 40 <= high[2] <= 200
    ):
        return tuple(side)
    return None


def _verify_centered_corner_flags(renderers: list[dict], rotation: tuple, offset: np.ndarray) -> None:
    if rotation != (0, 0, 0) or offset.any():
        raise ValueError("Centered corner flags require zero stadium root offset and rotation")
    if any(
        SOURCE_PITCH_NAME.fullmatch(renderer["mesh"]) or SOURCE_PITCH_NAME.fullmatch(renderer.get("node", ""))
        or renderer.get("pitch_role") in {"grass", "markings"}
        for renderer in renderers
    ):
        raise ValueError("Centered corner flags require a shell without source pitch and markings")
    quadrants = []
    flags = [renderer for renderer in renderers if renderer["mesh"].casefold().startswith(CORNER_FLAG_NAMES)]
    for flag in flags:
        bounds = _bounds(flag)
        quadrant = _corner_flag_quadrant(flag["mesh"], bounds)
        if not flag["excluded"] and flag["triangles"] > 0 and quadrant and -5 <= bounds[0, 2] <= 20:
            quadrants.append(quadrant)
    if len(flags) != 4 or len(set(quadrants)) != 4:
        raise ValueError("Centered shell requires one verified ground-level flag at each native pitch corner")


def _field_spec(conversion: dict) -> tuple[dict, np.ndarray, dict]:
    spec = dict(conversion["spec"])
    if conversion["center_on"] != ANCHOR:
        raise ValueError(f"Expected a verified {ANCHOR!r} centering anchor")
    if spec["file"] != "stadium.glb" or spec["hide_default_stadium"] is not True:
        raise ValueError("Expected stadium.glb and a spec that hides the default stadium shell")
    if spec["hide_default_pitch"] is not False or spec["hide_default_goals"] is not False:
        raise ValueError("Native UE pitch and goals must be retained")
    scale = spec["scale"]
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale != 1:
        raise ValueError("Only the converter's unit root scale can be verified")
    rotation = tuple(spec["rotation_deg"])
    if rotation not in {(0, 0, 0), (0, 0, 90)}:
        raise ValueError(f"Unverified stadium root rotation {rotation}")
    offset = np.asarray(spec["offset_cm"], dtype=float)
    if offset.shape != (3,) or not np.isfinite(offset).all():
        raise ValueError("Invalid stadium root offset")
    if rotation[2]:
        offset = YAW_90.T @ offset

    renderers = conversion["renderers"]
    reference = conversion.get("pitch_reference")
    if isinstance(reference, dict) and reference.get("mode") == "centered_corner_flags":
        _verify_centered_corner_flags(renderers, rotation, offset)
        yaw = np.eye(3)
        return spec, yaw, {
            "root_yaw_deg": 0,
            "excluded_extra_turf_layers": _extra_turf_exclusions(renderers, {}, yaw, offset),
            "pitch_reference": dict(reference),
        }

    anchor_name, marking_name = ANCHOR, MARKINGS
    if "pitch_reference" in conversion:
        if not isinstance(reference, dict) or reference.get("mode") != "source_meshes":
            raise ValueError("Unverified source pitch reference mode")
        anchor_name, marking_name = reference.get("anchor_mesh"), reference.get("markings_mesh")
        if (
            not all(isinstance(name, str) and name for name in (anchor_name, marking_name))
            or anchor_name == marking_name or (anchor_name, marking_name) == (ANCHOR, MARKINGS)
        ):
            raise ValueError("Expected two distinct source pitch meshes for the alternate pitch reference")

    pitch = {}
    for name, role, node, texture in (
        (anchor_name, "grass", ANCHOR, "FootballField_albedo"),
        (marking_name, "markings", MARKINGS, "line_alp"),
    ):
        matches = [renderer for renderer in renderers if renderer["mesh"] == name]
        if len(matches) > 1 and all(m["excluded"] and m["triangles"] > 0 for m in matches):
            matches = [max(matches, key=lambda m: (
                (m["source_world_bounds_ue_cm"][1][0] - m["source_world_bounds_ue_cm"][0][0])
                * (m["source_world_bounds_ue_cm"][1][1] - m["source_world_bounds_ue_cm"][0][1])
            ))]
        if len(matches) != 1 or not matches[0]["excluded"] or matches[0]["triangles"] <= 0:
            raise ValueError(f"Expected one nonempty excluded {name!r} mesh, found {len(matches)} matches")
        if reference is not None and not _source_pitch_role_matches(matches[0], role, node, texture):
            raise ValueError(f"Unverified {role} role for source pitch mesh {name!r}")
        pitch[name] = _bounds(matches[0]) + offset

    anchor = pitch[anchor_name]
    markings = pitch[marking_name]
    anchor_span = anchor[1] - anchor[0]
    marking_span = markings[1] - markings[0]
    anchor_ok = np.max(np.abs(anchor.mean(axis=0))) <= 0.2 and anchor_span[2] <= 10
    markings_ok = (np.abs(markings.mean(axis=0)[:2]) <= 75).all() and markings[0, 2] >= -5 and markings[1, 2] <= 10
    if not anchor_ok:
        if not (markings_ok and anchor_span[2] <= 10 and anchor[0, 2] >= -5 and anchor[1, 2] <= 10):
            raise ValueError(f"Source pitch anchor is off center or nonplanar: {anchor.round(2).tolist()}")
    if not markings_ok:
        raise ValueError(f"Source pitch markings are off center or ungrounded: {markings.round(2).tolist()}")

    long_axis = int(marking_span[1] > marking_span[0])
    order = [long_axis, 1 - long_axis]
    if (np.abs(marking_span[order] - MARKING_SPAN_CM) > MARKING_SPAN_TOLERANCE_CM).any():
        raise ValueError(f"Unverified source pitch dimensions or yaw: {marking_span[:2].round(2).tolist()} cm")
    if (
        anchor_span[order[0]] <= anchor_span[order[1]]
        or (anchor[0, :2] > markings[0, :2] + 20).any()
        or (anchor[1, :2] < markings[1, :2] - 20).any()
    ):
        raise ValueError("Source pitch anchor and markings disagree on axis or footprint")
    if rotation[2] and not long_axis:
        raise ValueError("Configured quarter-turn disagrees with the source pitch axis")

    yaw = YAW_90 if long_axis else np.eye(3)
    yaw_degrees = 90 if long_axis else 0
    spec["offset_cm"] = (yaw @ offset).tolist()
    spec["rotation_deg"] = [0, 0, yaw_degrees]
    evidence = {
        "anchor_span_cm": anchor_span[order].round(2).tolist(),
        "markings_span_cm": marking_span[order].round(2).tolist(),
        "source_long_axis": "Y" if long_axis else "X",
        "root_yaw_deg": yaw_degrees,
        "excluded_extra_turf_layers": _extra_turf_exclusions(renderers, pitch, yaw, offset),
    }
    if reference is not None:
        evidence["pitch_reference"] = dict(reference)
    return spec, yaw, evidence


def _local_transform(node: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if "matrix" in node:
        raise ValueError("Converter GLB contains an unsupported matrix node")

    x, y, z, w = node.get("rotation", (0, 0, 0, 1))
    if not math.isclose(x*x + y*y + z*z + w*w, 1, rel_tol=1e-6):
        raise ValueError("GLB node rotation is not unit length")
    cross = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    rotation = np.eye(3) + 2 * w * cross + 2 * (cross @ cross)
    scale = np.asarray(node.get("scale", (1, 1, 1)), dtype=float)
    translation = np.asarray(node.get("translation", (0, 0, 0)), dtype=float)
    if scale.shape != (3,) or translation.shape != (3,) or (scale <= 0).any():
        raise ValueError("GLB node has malformed TRS or unverified nonpositive scale")
    return rotation, scale, translation


def _item(index: int, items: list, label: str):
    if type(index) is not int or not 0 <= index < len(items):
        raise ValueError(f"Invalid GLB {label} index {index!r}")
    return items[index]


class _GlbGeometry:
    """Read the converter's tightly packed positions and indices on demand."""

    def __init__(self, data: mmap.mmap, expected_size: int, glb_path: Path):
        magic, version, size, json_length, json_kind = struct.unpack_from("<4sIII4s", data)
        if (magic, version, size, json_kind) != (b"glTF", 2, expected_size, b"JSON") or size != len(data):
            raise ValueError("GLB header, version or length disagrees with the converter report")
        if not 0 < json_length <= min(size - 28, MAX_GLB_JSON_BYTES) or json_length % 4:
            raise ValueError(f"Invalid or oversized GLB JSON chunk in {glb_path}: {json_length} bytes")
        binary_length, binary_kind = struct.unpack_from("<I4s", data, 20 + json_length)
        self.start = 28 + json_length
        if binary_kind != b"BIN\0" or binary_length % 4 or self.start + binary_length != size:
            raise ValueError("GLB binary chunk has an invalid type or length")
        self.data = data
        self.doc = json.loads(data[20:20 + json_length])
        buffer, = self.doc["buffers"]
        self.buffer_length = buffer["byteLength"]
        if (type(self.buffer_length) is not int or self.buffer_length <= 0 or "uri" in buffer
                or not 0 <= binary_length - self.buffer_length <= 3
                or any(data[self.start + self.buffer_length:size])):
            raise ValueError(f"Declared GLB buffer length or padding disagrees with BIN in {glb_path}")
        scene = _item(self.doc["scene"], self.doc["scenes"], "scene")
        self.transforms: dict[int, np.ndarray] = {}
        self.node_names: dict[int, str] = {}
        self.nodes = self.doc["nodes"]
        for node in scene["nodes"]:
            self._visit_node(node, np.eye(4), np.eye(4), np.ones(3), set())

    def _visit_node(self, index: int, parent: np.ndarray, parent_rigid: np.ndarray, parent_scale: np.ndarray, parents: set[int]) -> None:
        node = _item(index, self.nodes, "node")
        if index in parents:
            raise ValueError("GLB node graph contains a cycle")
        rotation, scale, translation = _local_transform(node)
        local = np.eye(4)
        local[:3, :3] = rotation * scale
        local[:3, 3] = translation
        matrix = parent @ local

        # UE attaches a component per GLB node. For positive scale,
        # FTransform multiplies rotations and scales independently.
        rigid = np.eye(4)
        rigid[:3, :3] = parent_rigid[:3, :3] @ rotation
        rigid[:3, 3] = parent_rigid[:3, :3] @ (parent_scale * translation) + parent_rigid[:3, 3]
        combined_scale = parent_scale * scale
        runtime = rigid.copy()
        runtime[:3, :3] *= combined_scale
        if not np.isfinite(matrix).all() or not np.isfinite(runtime).all():
            raise ValueError("GLB node has a nonfinite transform")

        if "mesh" in node:
            mesh = node["mesh"]
            _item(mesh, self.doc["meshes"], "mesh")
            if mesh in self.transforms:
                raise ValueError(f"GLB mesh {mesh} has multiple scene instances")
            if (not np.allclose(matrix[:3, :3], runtime[:3, :3], rtol=1e-8, atol=1e-9)
                    or not np.allclose(matrix[:3, 3], runtime[:3, 3], rtol=0, atol=0.001)):
                raise ValueError(f"GLB mesh {mesh} changes under UE FTransform scale composition")
            self.transforms[mesh] = runtime
            self.node_names[mesh] = str(node.get("name") or self.doc["meshes"][mesh].get("name") or "")
        for child in node.get("children", ()):
            self._visit_node(child, matrix, rigid, combined_scale, parents | {index})

    def _accessor(self, index: int, kind: str, type_map: dict[int, str], width: int) -> np.ndarray:
        accessor = _item(index, self.doc["accessors"], kind)
        view = _item(accessor["bufferView"], self.doc["bufferViews"], "buffer view")
        dtype = np.dtype(type_map[accessor["componentType"]])
        count = accessor["count"]
        row_bytes = dtype.itemsize * width
        relative = accessor.get("byteOffset", 0)
        offset = view.get("byteOffset", 0)
        if (
            accessor["type"] != kind or "sparse" in accessor or count <= 0
            or view["buffer"] != 0 or view.get("byteStride", row_bytes) != row_bytes
            or min(relative, offset) < 0 or relative + count * row_bytes > view["byteLength"]
            or offset + view["byteLength"] > self.buffer_length
        ):
            raise ValueError(f"GLB accessor {index} has unsupported bounds or layout")
        shape = (count, width) if width > 1 else (count,)
        return np.ndarray(shape, dtype, buffer=self.data, offset=self.start + offset + relative)

    def _primitives(self, index: int):
        mesh = self.doc["meshes"][index]
        for primitive in mesh["primitives"]:
            if primitive.get("mode", 4) != 4:
                raise ValueError(f"GLB mesh {index} has a nontriangle primitive")
            _item(primitive["material"], self.doc["materials"], "material")
            position_accessor = primitive["attributes"]["POSITION"]
            local = self._accessor(position_accessor, "VEC3", {5126: "<f4"}, 3)
            indices = self._accessor(primitive["indices"], "SCALAR", {5121: "u1", 5123: "<u2", 5125: "<u4"}, 1)
            yield position_accessor, local, indices.reshape(-1, 3)

    def _ue_transform(self, index: int, yaw: np.ndarray, offset: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        transform = yaw @ GLTF_TO_UE_CM @ self.transforms[index][:3]
        return transform[:, :3], transform[:, 3] + offset

    def mesh_bounds(self, index: int, yaw: np.ndarray, offset: np.ndarray) -> tuple[np.ndarray, int]:
        basis, position = self._ue_transform(index, yaw, offset)
        low, high = np.full(3, np.inf), np.full(3, -np.inf)
        measured = set()
        triangle_count = 0
        for position_accessor, local, indices in self._primitives(index):
            triangle_count += len(indices)
            for start in range(0, len(indices), TRIANGLE_BATCH):
                if indices[start:start + TRIANGLE_BATCH].max() >= len(local):
                    raise ValueError(f"GLB mesh {index} has an out-of-range triangle index")
            if position_accessor in measured:
                continue
            measured.add(position_accessor)
            for start in range(0, len(local), TRIANGLE_BATCH):
                points = local[start:start + TRIANGLE_BATCH] @ basis.T + position
                if not np.isfinite(points).all():
                    raise ValueError(f"GLB mesh {index} has nonfinite geometry")
                low = np.minimum(low, points.min(axis=0))
                high = np.maximum(high, points.max(axis=0))
        if not triangle_count:
            raise ValueError(f"GLB mesh {index} has no triangles")
        return np.stack([low, high]), triangle_count

    def mesh_material_names(self, index: int) -> list[str]:
        materials = self.doc.get("materials", ())
        names: list[str] = []
        for primitive in self.doc["meshes"][index].get("primitives", ()):
            mat_idx = primitive.get("material")
            if isinstance(mat_idx, int) and 0 <= mat_idx < len(materials):
                names.append(str(materials[mat_idx].get("name") or ""))
        return names

    def triangles(self, index: int, yaw: np.ndarray, offset: np.ndarray):
        basis, position = self._ue_transform(index, yaw, offset)
        for _position_accessor, local, indices in self._primitives(index):
            for start in range(0, len(indices), TRIANGLE_BATCH):
                yield local[indices[start:start + TRIANGLE_BATCH]] @ basis.T + position


def _is_crowd_seat_node_name(name: str) -> bool:
    lower = name.lower()
    if lower.startswith(("c_front", "c_back", "c_left", "c_right")):
        return True
    if lower.startswith("c_") and ("home" in lower or "away" in lower or "_c" in lower):
        return True
    return False


def _rotation_z_matrix(yaw_deg: float) -> np.ndarray:
    rad = math.radians(float(yaw_deg))
    c, s = math.cos(rad), math.sin(rad)
    if abs(c) < 1e-12:
        c = 0.0
    if abs(s) < 1e-12:
        s = 0.0
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)


def _spec_transform(spec: dict) -> tuple[np.ndarray, np.ndarray]:
    rot = spec.get("rotation_deg", [0.0, 0.0, 0.0])
    yaw_deg = float(rot[2]) if isinstance(rot, (list, tuple)) and len(rot) == 3 else 0.0
    scale = float(spec.get("scale", 1.0))
    if not math.isfinite(scale) or scale <= 0.0:
        raise ValueError(f"Invalid stadium scale {scale!r}")
    offset = np.asarray(spec.get("offset_cm", [0.0, 0.0, 0.0]), dtype=float)
    if offset.shape != (3,) or not np.isfinite(offset).all():
        raise ValueError(f"Invalid stadium offset_cm {spec.get('offset_cm')!r}")
    return _rotation_z_matrix(yaw_deg) * scale, offset


def _round_up_50(value: float) -> float:
    return float(math.ceil(value / 50.0) * 50.0)


def _round_down_50(value: float) -> float:
    return float(math.floor(value / 50.0) * 50.0)


def _weighted_quantile(values: np.ndarray, weights: np.ndarray, q: float) -> float:
    order = np.argsort(values)
    v = values[order]
    w = weights[order]
    cum = np.cumsum(w)
    total = float(cum[-1])
    if total <= 0.0:
        return float(v[0])
    idx = int(np.searchsorted(cum, q * total, side="left"))
    return float(v[min(idx, len(v) - 1)])


def pitch_day_shade(glb: _GlbGeometry, yaw: np.ndarray, offset: np.ndarray) -> float:
    """Share of the pitch (1 m cells) in the stadium's shade under the Day Clear sun.

    Glass (alphaMode BLEND) casts no shadow in the renderer and is skipped. Open truss work counts as solid.
    """
    width, depth = 2 * PITCH_HALF_X // 100, 2 * PITCH_HALF_Y // 100
    shaded = np.zeros((depth, width), dtype=bool)
    centre_x, centre_y = np.meshgrid(np.arange(width) + 0.5, np.arange(depth) + 0.5)
    slope = np.array(DAY_SUN_FORWARD[:2]) / -DAY_SUN_FORWARD[2]
    materials = glb.doc.get("materials", ())
    for mesh_index in glb.transforms:
        basis, position = glb._ue_transform(mesh_index, yaw, offset)
        primitives = glb.doc["meshes"][mesh_index]["primitives"]
        for primitive, (_accessor, local, indices) in zip(primitives, glb._primitives(mesh_index)):
            if materials[primitive["material"]].get("alphaMode") == "BLEND":
                continue
            points = local @ basis.T + position
            if np.abs(points).max() > PHASE3_MAX_REASONABLE_COORD_CM:
                continue
            # Where each corner's shadow lands, in pitch cells
            cells = (points[:, :2] + slope * points[:, 2:] + (PITCH_HALF_X, PITCH_HALF_Y)) / 100.0
            above = points[:, 2][indices].mean(axis=1) > 200.0
            tris = cells[indices[above]]
            low, high = tris.min(axis=1), tris.max(axis=1)
            tris = tris[(high > 0.0).all(axis=1) & (low < (width, depth)).all(axis=1)]
            span = (tris.max(axis=1) - tris.min(axis=1)).max(axis=1)
            # Sample each triangle about twice per cell; steps per side grow with its size
            for min_span, max_span, steps in ((-1.0, 0.5, 1), (0.5, 2.0, 4), (2.0, 8.0, 14), (8.0, np.inf, 160)):
                group = tris[(span > min_span) & (span <= max_span)]
                i, j = np.meshgrid(np.arange(steps + 1), np.arange(steps + 1))
                inside = i + j <= steps
                u, v = i[inside] / steps, j[inside] / steps
                weights = np.stack([1.0 - u - v, u, v], axis=1)
                batch = max(1, 2_000_000 // len(weights))
                for start in range(0, len(group), batch):
                    spots = np.einsum("kv,tvc->tkc", weights, group[start:start + batch]).reshape(-1, 2)
                    x, y = np.floor(spots[:, 0]).astype(int), np.floor(spots[:, 1]).astype(int)
                    on_pitch = (x >= 0) & (x < width) & (y >= 0) & (y < depth)
                    shaded[y[on_pitch], x[on_pitch]] = True
            # Above 80 m the samples are more than a cell apart, so test the cell centres against the triangle too
            for a, b, c in tris[span > 80.0]:
                sides = [
                    (q[0] - p[0]) * (centre_y - p[1]) - (q[1] - p[1]) * (centre_x - p[0])
                    for p, q in ((a, b), (b, c), (c, a))
                ]
                shaded |= np.all([s >= 0.0 for s in sides], axis=0) | np.all([s <= 0.0 for s in sides], axis=0)
    return float(shaded.mean())


def _clip_above(tris: np.ndarray, min_z: float) -> np.ndarray:
    """Cut triangles (n, 3, 3) at a height and keep the part above it."""
    above = tris[..., 2] > min_z
    count = above.sum(axis=1)
    parts = [tris[count == 3]]

    def cut(p: np.ndarray, q: np.ndarray) -> np.ndarray:
        t = (min_z - p[:, 2:]) / (q[:, 2:] - p[:, 2:])
        return p + t * (q - p)

    for wanted, odd in ((1, above), (2, ~above)):  # odd: the one corner on its own side of the cut
        group = tris[count == wanted]
        if not len(group):
            continue
        lone = odd[count == wanted].argmax(axis=1)
        rows = np.arange(len(group))
        a, b, c = (group[rows, (lone + step) % 3] for step in range(3))
        ab, ac = cut(a, b), cut(a, c)
        if wanted == 1:
            parts.append(np.stack([a, ab, ac], axis=1))
        else:
            parts.append(np.stack([ab, b, c], axis=1))
            parts.append(np.stack([ab, c, ac], axis=1))
    return np.concatenate(parts)


def _fill_cells(grid: np.ndarray, tris: np.ndarray) -> None:
    """Mark the cells of a square grid whose centre lies inside a triangle (n, 3, 2), in cell units."""
    size = len(grid)
    low = np.clip(np.ceil(tris.min(axis=1) - 0.5), 0, size).astype(int)
    high = np.clip(np.floor(tris.max(axis=1) - 0.5) + 1, 0, size).astype(int)
    keep = (high > low).all(axis=1)
    tris, low, span = tris[keep], low[keep], (high - low)[keep]
    cells = span.prod(axis=1)
    batches = np.cumsum(cells) // 2_000_000
    for batch in np.unique(batches):
        chosen = batches == batch
        counts = cells[chosen]
        owner = np.repeat(np.arange(len(counts)), counts)
        step = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts)
        width = span[chosen][owner, 0]
        x, y = low[chosen][owner, 0] + step % width, low[chosen][owner, 1] + step // width
        corners = tris[chosen][owner]
        sides = []
        for k in range(3):
            p, q = corners[:, k], corners[:, (k + 1) % 3]
            sides.append((q[:, 0] - p[:, 0]) * (y + 0.5 - p[:, 1]) - (q[:, 1] - p[:, 1]) * (x + 0.5 - p[:, 0]))
        inside = np.all([s >= 0.0 for s in sides], axis=0) | np.all([s <= 0.0 for s in sides], axis=0)
        grid[y[inside], x[inside]] = True


def pitch_open_sky(glb: _GlbGeometry, yaw: np.ndarray, offset: np.ndarray) -> tuple[float, float]:
    """Share of the sky light that reaches the centre spot: (through open air only, through open air or glass).

    The model is projected onto a level plane above the spot (x/z, y/z), so a thin cable hides only its own width.
    Glass is alphaMode BLEND; cut-out textures count as solid.
    """
    solid = np.zeros((SKY_VIEW_CELLS, SKY_VIEW_CELLS), dtype=bool)
    glass = np.zeros_like(solid)
    materials = glb.doc.get("materials", ())
    for mesh_index in glb.transforms:
        basis, position = glb._ue_transform(mesh_index, yaw, offset)
        primitives = glb.doc["meshes"][mesh_index]["primitives"]
        for primitive, (_accessor, local, indices) in zip(primitives, glb._primitives(mesh_index)):
            points = local @ basis.T + position
            # Written as "not within" so that broken (NaN) vertices are skipped too
            if not np.abs(points).max() <= PHASE3_MAX_REASONABLE_COORD_CM or points[:, 2].max() <= SKY_VIEW_MIN_Z_CM:
                continue
            tris = _clip_above(points[indices], SKY_VIEW_MIN_Z_CM)
            view = tris[..., :2] / tris[..., 2:]
            view = view[(view.max(axis=1) > -SKY_VIEW_EXTENT).all(axis=1) & (view.min(axis=1) < SKY_VIEW_EXTENT).all(axis=1)]
            is_glass = materials[primitive["material"]].get("alphaMode") == "BLEND"
            _fill_cells(glass if is_glass else solid, (view + SKY_VIEW_EXTENT) * (SKY_VIEW_CELLS / (2 * SKY_VIEW_EXTENT)))
    centres = (np.arange(SKY_VIEW_CELLS) + 0.5) * (2 * SKY_VIEW_EXTENT / SKY_VIEW_CELLS) - SKY_VIEW_EXTENT
    weight = 1.0 / (1.0 + centres[None] ** 2 + centres[:, None] ** 2) ** 2  # light on the level pitch per cell
    total = weight.sum()
    return float(weight[~(solid | glass)].sum() / total), float(weight[~solid].sum() / total)


def analyze_phase3_geometry(
    glb: _GlbGeometry,
    yaw: np.ndarray,
    offset: np.ndarray,
    *,
    scale: float = 1.0,
) -> tuple[dict, dict]:
    """Deterministically measure Phase 3 crowd, roof-cutaway, screen, and bounds metrics.

    Mirrors FM27LiveBridgeActor.cpp rules 1:1 with zero human or LLM input.
    Returns (spec_hints, report_dict), where spec_hints only includes non-default
    roof_cutaway_y_cm / roof_cutaway_min_z_cm overrides when required by geometry,
    pitch_day_shade where the stadium shades enough of the pitch to change the exposure,
    roof_closed where no rain or snow can fall on the pitch, and indoor_lighting where
    too little daylight comes in to light it.
    """
    scaled_yaw = np.asarray(yaw, dtype=float) * float(scale)
    offset_arr = np.asarray(offset, dtype=float)

    outlier_meshes: list[dict] = []
    max_abs_coord_cm = 0.0
    priority_seat_meshes: list[tuple[int, str]] = []
    fallback_seat_meshes: list[tuple[int, str]] = []
    roof_candidate_meshes: list[tuple[int, str, np.ndarray]] = []
    has_away_section = False
    glb_screen_meshes = 0
    glb_pitchside_adboard_meshes = 0

    for mesh_index in sorted(glb.transforms):
        mesh_name = str(glb.doc["meshes"][mesh_index].get("name") or "")
        node_name = glb.node_names.get(mesh_index, mesh_name)
        tag = node_name or mesh_name
        lower_tag = tag.lower()
        lower_mesh = mesh_name.lower()
        mat_names = glb.mesh_material_names(mesh_index)
        lower_mats = [m.lower() for m in mat_names]

        bounds, _tri_count = glb.mesh_bounds(mesh_index, scaled_yaw, offset_arr)
        mesh_max_abs = float(np.abs(bounds).max())
        if mesh_max_abs > max_abs_coord_cm:
            max_abs_coord_cm = mesh_max_abs
        if not np.isfinite(bounds).all() or mesh_max_abs > PHASE3_MAX_REASONABLE_COORD_CM:
            outlier_meshes.append({
                "mesh": tag,
                "max_abs_coord_cm": round(mesh_max_abs, 2),
                "world_bounds_cm": bounds.round(2).tolist(),
            })
            continue

        # Screen & low pitchside adboard detection (mirrors SyncStadiumAdboardsAndScreens)
        is_screen = (
            any(tok in lower_tag or tok in lower_mesh for tok in PHASE3_SCREEN_TOKENS)
            or any(tok in m for m in lower_mats for tok in PHASE3_SCREEN_TOKENS)
        )
        if is_screen and float(bounds[1, 2]) > 450.0:
            glb_screen_meshes += 1

        is_adboard = (
            lower_tag.startswith("adboard_")
            or any(tok in lower_tag or tok in lower_mesh for tok in PHASE3_ADBOARD_NAME_TOKENS)
            or any(
                any(tok in m for tok in PHASE3_ADBOARD_MAT_TOKENS) or m.startswith("ads")
                for m in lower_mats
            )
        )
        near_pitch_perimeter = (
            float(bounds[0, 2]) < 150.0 and float(bounds[1, 2]) < 210.0
            and float(bounds[1, 0]) > -6050.0 and float(bounds[0, 0]) < 6050.0
            and float(bounds[1, 1]) > -4250.0 and float(bounds[0, 1]) < 4250.0
        )
        if is_adboard and near_pitch_perimeter:
            glb_pitchside_adboard_meshes += 1

        # Seat-tier classification (mirrors RebuildStadiumCrowds)
        has_audi_seat = any("audi_seat" in m for m in lower_mats)
        is_priority_seat = (
            _is_crowd_seat_node_name(tag)
            or _is_crowd_seat_node_name(mesh_name)
            or has_audi_seat
        )
        if is_priority_seat:
            priority_seat_meshes.append((mesh_index, tag))
            if "away" in lower_tag or "away" in lower_mesh:
                has_away_section = True
        else:
            excluded_mat = any(
                tok in m for m in lower_mats for tok in PHASE3_SEAT_EXCLUDED_MATS
            )
            excluded_name = any(
                tok in lower_tag or tok in lower_mesh for tok in PHASE3_SEAT_EXCLUDED_NAMES
            )
            if not excluded_mat and not excluded_name:
                fallback_seat_meshes.append((mesh_index, tag))

        # South TV-gantry overhead blocker candidates (exclude seating bowls & low adboards)
        if not is_priority_seat and not (is_adboard and near_pitch_perimeter):
            if (
                float(bounds[1, 0]) >= -5800.0 and float(bounds[0, 0]) <= 5800.0
                and float(bounds[1, 1]) >= -6250.0 and float(bounds[0, 1]) <= -1400.0
                and float(bounds[1, 2]) >= 520.0 and float(bounds[0, 2]) <= PHASE3_HIGH_CUTAWAY_Z_CM
            ):
                roof_candidate_meshes.append((mesh_index, tag, bounds))

    # 1. Measure usable seat area & estimated spectator capacity (mirrors RebuildStadiumCrowds)
    used_c_section = len(priority_seat_meshes) > 0
    selected_seat_meshes = priority_seat_meshes if used_c_section else fallback_seat_meshes
    usable_seat_area_cm2 = 0.0
    vertical_ribbon_area_cm2 = 0.0
    for mesh_index, _tag in selected_seat_meshes:
        for tris in glb.triangles(mesh_index, scaled_yaw, offset_arr):
            v0, v1, v2 = tris[:, 0], tris[:, 1], tris[:, 2]
            centroids = (v0 + v1 + v2) * (1.0 / 3.0)
            in_bowl = (
                (np.abs(centroids[:, 0]) <= 15200.0)
                & (np.abs(centroids[:, 1]) <= 13200.0)
                & (centroids[:, 2] >= 8.0)
                & (centroids[:, 2] <= 5400.0)
                & ((np.abs(centroids[:, 0]) > 5320.0) | (np.abs(centroids[:, 1]) > 3520.0))
            )
            if not in_bowl.any():
                continue
            sub_v0, sub_v1, sub_v2 = v0[in_bowl], v1[in_bowl], v2[in_bowl]
            sub_c = centroids[in_bowl]
            cross = np.cross(sub_v1 - sub_v0, sub_v2 - sub_v0)
            twice_area = np.linalg.norm(cross, axis=1)
            valid_area = twice_area > 40.0
            if not valid_area.any():
                continue
            vcross = cross[valid_area]
            vta = twice_area[valid_area]
            # Orient normals upward (N.Z >= 0), matching FM27LiveBridgeActor.cpp:7406-7410
            normals = vcross / vta[:, None]
            flip = normals[:, 2] < 0.0
            if flip.any():
                normals[flip] = -normals[flip]
            nz = normals[:, 2]
            if used_c_section:
                good = nz >= 0.55
                if good.any():
                    usable_seat_area_cm2 += float(0.5 * vta[good].sum())
                vert = nz < 0.25
                if vert.any():
                    vv0 = sub_v0[valid_area][vert]
                    vv1 = sub_v1[valid_area][vert]
                    vv2 = sub_v2[valid_area][vert]
                    e01 = np.hypot(vv1[:, 0] - vv0[:, 0], vv1[:, 1] - vv0[:, 1])
                    e12 = np.hypot(vv2[:, 0] - vv1[:, 0], vv2[:, 1] - vv1[:, 1])
                    e20 = np.hypot(vv0[:, 0] - vv2[:, 0], vv0[:, 1] - vv2[:, 1])
                    span_cm = np.maximum(np.maximum(e01, e12), e20)
                    # Vertical PES crowd ribbon quad (SpanCm >= 25.0, matching FM27LiveBridgeActor.cpp:7420)
                    valid_span = span_cm >= 25.0
                    if valid_span.any():
                        vertical_ribbon_area_cm2 += float((span_cm[valid_span] * 42.5).sum())
            else:
                good = (nz >= 0.55) & (nz <= 0.985)
                if good.any():
                    # Match C++ pitch-facing horizontal normal filter (DotProduct(HorizN, ToPitch) >= 0.45)
                    gc = sub_c[valid_area][good]
                    gn = normals[good]
                    tp_x = np.clip(gc[:, 0], -3200.0, 3200.0) - gc[:, 0]
                    tp_y = -gc[:, 1]
                    tp_len = np.hypot(tp_x, tp_y)
                    hn_len = np.hypot(gn[:, 0], gn[:, 1])
                    valid_dir = (tp_len > 1e-6) & (hn_len > 1e-6)
                    if valid_dir.any():
                        dot = (
                            (gn[valid_dir, 0] / hn_len[valid_dir]) * (tp_x[valid_dir] / tp_len[valid_dir])
                            + (gn[valid_dir, 1] / hn_len[valid_dir]) * (tp_y[valid_dir] / tp_len[valid_dir])
                        )
                        facing = dot >= 0.45
                        if facing.any():
                            usable_seat_area_cm2 += float(0.5 * vta[good][valid_dir][facing].sum())

    seat_mode = "c_section" if used_c_section else "fallback_stand"
    if used_c_section and usable_seat_area_cm2 < 10_000.0 and vertical_ribbon_area_cm2 >= 10_000.0:
        usable_seat_area_cm2 = vertical_ribbon_area_cm2
        seat_mode = "c_section_vertical_ribbon"

    usable_seat_area_m2 = usable_seat_area_cm2 / 10_000.0
    estimated_spectators = min(
        PHASE3_MAX_CROWD_SPECTATORS,
        int(round(usable_seat_area_m2 / PHASE3_SQM_PER_SPECTATOR)),
    )

    # 2. Measure South TV-gantry overhead sightline blockers for automatic roof cutaway hints
    overhang_y_vals: list[np.ndarray] = []
    overhang_y_areas: list[np.ndarray] = []
    low_z_vals: list[np.ndarray] = []
    low_z_areas: list[np.ndarray] = []
    low_z_ys: list[np.ndarray] = []
    total_south_blocker_area_cm2 = 0.0

    for mesh_index, _tag, _bounds in roof_candidate_meshes:
        for tris in glb.triangles(mesh_index, scaled_yaw, offset_arr):
            v0, v1, v2 = tris[:, 0], tris[:, 1], tris[:, 2]
            c = (v0 + v1 + v2) * (1.0 / 3.0)
            cx, cy, cz = c[:, 0], c[:, 1], c[:, 2]
            in_box = (
                (np.abs(cx) <= 5800.0)
                & (cy >= -6250.0)
                & (cy <= -1400.0)
                & (cz >= 520.0)
                & (cz <= 3100.0)
            )
            if not in_box.any():
                continue
            sub_tris = tris[in_box]
            sub_cx = cx[in_box]
            sub_cy = cy[in_box]
            sub_cz = cz[in_box]
            # Vertical broadcast TV gantry frustum envelope from Cam=(-5850..-6250, 2250):
            # - lower ray to near South touchline (-3400, 0)
            # - upper ray (+6.8 deg max elevation over far stands) keeps closed dome roofs (>=28m) untouched.
            z_lower = np.maximum(520.0, 2250.0 * np.maximum(0.0, -3400.0 - sub_cy) / 2850.0)
            z_upper = 2450.0 + np.maximum(0.0, sub_cy + 5850.0) * 0.12
            blocks_ray = (sub_cz >= (z_lower - 50.0)) & (sub_cz <= z_upper)
            if not blocks_ray.any():
                continue
            b_tris = sub_tris[blocks_ray]
            b_cx = sub_cx[blocks_ray]
            b_cy = sub_cy[blocks_ray]
            b_cz = sub_cz[blocks_ray]
            cross = np.cross(b_tris[:, 1] - b_tris[:, 0], b_tris[:, 2] - b_tris[:, 0])
            areas = 0.5 * np.linalg.norm(cross, axis=1)
            nz_area = areas > 1.0
            if not nz_area.any():
                continue
            b_tris = b_tris[nz_area]
            b_cx = b_cx[nz_area]
            b_cy = b_cy[nz_area]
            b_cz = b_cz[nz_area]
            areas = areas[nz_area]
            total_south_blocker_area_cm2 += float(areas.sum())

            # Deep South overhang jutting North past default -3350 cm strictly inside pitch width (|X|<=5150)
            # so West/East goal-end stand roofs behind the goal lines never trigger South Y overhang cuts.
            overhang_mask = (
                (np.abs(b_cx) <= 5150.0)
                & (b_cy > PHASE3_DEFAULT_ROOF_CUTAWAY_Y_CM)
                & (b_cz >= 650.0)
            )
            if overhang_mask.any():
                overhang_y_vals.append(b_tris[overhang_mask, :, 1].max(axis=1))
                overhang_y_areas.append(areas[overhang_mask])

            # Low South roof / fascia hanging below default 1150 cm cutoff (+50 cm margin)
            low_mask = b_cz < (PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM + 50.0)
            if low_mask.any():
                low_z_vals.append(b_tris[low_mask, :, 2].min(axis=1))
                low_z_areas.append(areas[low_mask])
                low_z_ys.append(b_cy[low_mask])

    cutaway_y = PHASE3_DEFAULT_ROOF_CUTAWAY_Y_CM
    overhang_area_cm2 = float(sum(a.sum() for a in overhang_y_areas)) if overhang_y_areas else 0.0
    if overhang_area_cm2 >= PHASE3_MIN_BLOCKER_AREA_CM2:
        all_oy = np.concatenate(overhang_y_vals)
        all_oa = np.concatenate(overhang_y_areas)
        y98 = _weighted_quantile(all_oy, all_oa, 0.98)
        cutaway_y = min(
            -1400.0,
            max(PHASE3_DEFAULT_ROOF_CUTAWAY_Y_CM, _round_up_50(y98 + 150.0)),
        )

    cutaway_min_z = PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM
    low_area_cm2 = 0.0
    if low_z_vals:
        all_lz = np.concatenate(low_z_vals)
        all_la = np.concatenate(low_z_areas)
        all_ly = np.concatenate(low_z_ys)
        in_cut_y = all_ly <= cutaway_y
        if in_cut_y.any():
            low_area_cm2 = float(all_la[in_cut_y].sum())
            if low_area_cm2 >= PHASE3_MIN_BLOCKER_AREA_CM2:
                z02 = _weighted_quantile(all_lz[in_cut_y], all_la[in_cut_y], 0.02)
                if z02 < PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM + 20.0:
                    cutaway_min_z = max(
                        500.0,
                        min(PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM, _round_down_50(z02 - 100.0)),
                    )

    # Clamp to C++ FM27LiveBridgeActor.cpp bounds
    cutaway_y = float(np.clip(cutaway_y, *PHASE3_ROOF_CUTAWAY_Y_RANGE_CM))
    cutaway_min_z = float(np.clip(cutaway_min_z, *PHASE3_ROOF_CUTAWAY_MIN_Z_RANGE_CM))

    hints: dict = {}
    if cutaway_y != PHASE3_DEFAULT_ROOF_CUTAWAY_Y_CM:
        hints["roof_cutaway_y_cm"] = cutaway_y
    if cutaway_min_z != PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM:
        hints["roof_cutaway_min_z_cm"] = cutaway_min_z
    uses_custom_roof_cutaway = bool(hints)

    day_shade = pitch_day_shade(glb, scaled_yaw, offset_arr)
    if day_shade >= MIN_PITCH_DAY_SHADE:
        hints["pitch_day_shade"] = round(day_shade, 2)
    open_sky, open_or_glass = pitch_open_sky(glb, scaled_yaw, offset_arr)
    if open_sky <= MAX_CLOSED_ROOF_OPEN_SKY:
        hints["roof_closed"] = True
        if open_or_glass <= MAX_INDOOR_DAYLIGHT:
            hints["indoor_lighting"] = True

    # 3. Material PBR texture coverage summary
    materials = glb.doc.get("materials", ())
    mat_total = len(materials)
    mat_with_normal = sum(1 for m in materials if "normalTexture" in m)
    mat_with_mr = sum(
        1 for m in materials
        if "metallicRoughnessTexture" in (m.get("pbrMetallicRoughness") or {})
    )

    report = {
        "bounds_ok": len(outlier_meshes) == 0,
        "max_abs_coord_cm": round(max_abs_coord_cm, 2),
        "outlier_bounds_meshes": outlier_meshes,
        "seat_mode": seat_mode,
        "seat_mesh_count": len(selected_seat_meshes),
        "usable_seat_area_m2": round(usable_seat_area_m2, 1),
        "estimated_spectators": estimated_spectators,
        "has_away_section": has_away_section,
        "seat_coverage_ok": usable_seat_area_m2 >= PHASE3_MIN_SEAT_AREA_M2,
        "south_blocker_area_m2": round(total_south_blocker_area_cm2 / 10_000.0, 1),
        "south_overhang_area_m2": round(overhang_area_cm2 / 10_000.0, 1),
        "south_low_roof_area_m2": round(low_area_cm2 / 10_000.0, 1),
        "roof_cutaway_y_cm": cutaway_y,
        "roof_cutaway_min_z_cm": cutaway_min_z,
        "uses_custom_roof_cutaway": uses_custom_roof_cutaway,
        "pitch_day_shade": round(day_shade, 3),
        "pitch_open_sky": round(open_sky, 3),
        "pitch_open_sky_or_glass": round(open_or_glass, 3),
        "glb_screen_meshes": glb_screen_meshes,
        "glb_pitchside_adboard_meshes": glb_pitchside_adboard_meshes,
        "uses_fascia_fallback_scoreboard": glb_screen_meshes == 0,
        "material_count": mat_total,
        "materials_with_normal_map": mat_with_normal,
        "materials_with_mr_map": mat_with_mr,
    }
    return hints, report


def analyze_stadium_phase3(glb_path: Path, spec: dict) -> tuple[dict, dict]:
    """Run deterministic Phase 3 geometry analysis on a standalone stadium.glb + stadium.json."""
    yaw_scaled, offset = _spec_transform(spec)
    try:
        with glb_path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            glb = _GlbGeometry(data, len(data), glb_path)
            return analyze_phase3_geometry(glb, yaw_scaled, offset, scale=1.0)
    except OSError as exc:
        raise ValueError(f"Could not read stadium GLB {glb_path.name!r}: {exc}") from exc
    except (KeyError, IndexError, OverflowError, RecursionError, TypeError, struct.error) as exc:
        raise ValueError(f"Invalid GLB structure for {glb_path}: {exc}") from exc


def _prism(half_x: float, half_y: float, min_z: float, max_z: float) -> np.ndarray:
    return np.array([
        [1, 0, 0, half_x], [-1, 0, 0, half_x], [0, 1, 0, half_y],
        [0, -1, 0, half_y], [0, 0, 1, -min_z], [0, 0, -1, max_z],
    ], dtype=float)


def _sightline_volume(distance: float, height: float) -> np.ndarray:
    camera_z = BROADCAST_BASE_Z + height
    camera_min_y = BROADCAST_BASE_Y - BROADCAST_PAN_Y - distance
    camera_max_y = BROADCAST_BASE_Y + BROADCAST_PAN_Y - distance
    target_to_camera_x = PITCH_HALF_X - BROADCAST_HALF_X
    target_to_camera_near_y = -PITCH_HALF_Y - camera_min_y

    # X and far Y are widest on rays to the top of the player prism.
    # Near Y is widest on rays from the rear of the rail to the turf.
    x_slope = target_to_camera_x / (camera_z - PLAYER_TOP_CM)
    far_slope = (PITCH_HALF_Y - camera_max_y) / (camera_z - PLAYER_TOP_CM)
    near_slope = target_to_camera_near_y / (camera_z - PITCH_RAY_FLOOR_CM)

    # A point behind the touchline requires a minimum camera interpolation
    # weight set by its Y. That same weight also limits its X extent.
    corner_slope = target_to_camera_x / target_to_camera_near_y
    return np.array([
        [0, 0, 1, -PITCH_RAY_FLOOR_CM], [0, 0, -1, camera_z],
        [1, 0, 0, PITCH_HALF_X], [-1, 0, 0, PITCH_HALF_X],
        [1, 0, -x_slope, PITCH_HALF_X + x_slope * PLAYER_TOP_CM],
        [-1, 0, -x_slope, PITCH_HALF_X + x_slope * PLAYER_TOP_CM],
        [0, -1, 0, PITCH_HALF_Y],
        [0, -1, -far_slope, PITCH_HALF_Y + far_slope * PLAYER_TOP_CM],
        [0, 1, near_slope, PITCH_HALF_Y - near_slope * PITCH_RAY_FLOOR_CM],
        [1, corner_slope, 0, PITCH_HALF_X + corner_slope * PITCH_HALF_Y],
        [-1, corner_slope, 0, PITCH_HALF_X + corner_slope * PITCH_HALF_Y],
    ])


def _clip_triangle(triangle: np.ndarray, planes: np.ndarray) -> list[np.ndarray]:
    """Clip a triangle to a convex visibility volume."""
    polygon = list(triangle)
    for plane in planes:
        clipped = []
        for a, b in zip(polygon, polygon[1:] + polygon[:1]):
            da = a @ plane[:3] + plane[3]
            db = b @ plane[:3] + plane[3]
            if da >= 0:
                clipped.append(a)
            if (da >= 0) != (db >= 0):
                clipped.append(a + (b - a) * (da / (da - db)))
        if len(clipped) < 3:
            return []
        polygon = clipped
    return polygon


def _field_geometry_exception(name: str, bounds: np.ndarray) -> str | None:
    low, high = bounds
    half_pitch = np.array([PITCH_HALF_X, PITCH_HALF_Y])
    # The UE bridge renders native turf below the playable plane. Keep a
    # measurable gap below the rendered turf, including on large turf sheets.
    if (
        (low[:2] <= -half_pitch).all() and (high[:2] >= half_pitch).all()
        and -NATIVE_TURF_COPLANAR_TOLERANCE_CM <= low[2] <= high[2] <= NATIVE_TURF_VISUAL_Z_CM - 0.025
        and high[2] - low[2] <= 0.025
    ):
        return "subsurface_pitch_plane"
    if _corner_flag_quadrant(name, bounds) is not None:
        return "corner_flag"
    return None


def _is_low_boundary_detail(triangle: np.ndarray, polygon: np.ndarray) -> bool:
    heights = triangle[:, 2]
    if heights.min() < -NATIVE_TURF_COPLANAR_TOLERANCE_CM or heights.max() > BOUNDARY_DETAIL_MAX_Z_CM + 0.0001:
        return False
    normal = np.cross(triangle[1] - triangle[0], triangle[2] - triangle[0])
    if abs(normal[2]) < 0.95 * np.linalg.norm(normal):
        return False
    # A clipped overlap must fit one edge strip. Testing only each vertex's
    # closest edge could miss the middle of a polygon crossing a corner.
    edges = np.array([[-PITCH_HALF_X, -PITCH_HALF_Y], [PITCH_HALF_X, PITCH_HALF_Y]])
    distances = np.abs(polygon[:, None, :2] - edges)
    return bool((distances <= BOUNDARY_DETAIL_DEPTH_CM).all(axis=0).any())


def _first_overlap(glb, renderers, yaw, offset, volumes, *, ignore_small_sliver_cm2: float = 0.0) -> tuple[dict | None, int, int, list[str]]:
    candidates = [
        (index, name, volumes_for_box)
        for index, name, box in renderers
        if (volumes_for_box := [
            planes for planes in volumes
            if ((box @ planes[:, :3].T + planes[:, 3]).max(axis=0) >= -0.2).all()
        ])
    ]
    tested = 0
    boundary_details = set()
    for index, name, volume in candidates:
        detail_area = 0.0
        sliver_area = 0.0
        for triangles in glb.triangles(index, yaw, offset):
            tested += len(triangles)
            for planes in volume:
                distances = triangles @ planes[:, :3].T + planes[:, 3]
                for triangle in triangles[(distances.max(axis=1) >= 0).all(axis=1)]:
                    clipped = _clip_triangle(triangle, planes)
                    if clipped:
                        points = np.array(clipped)
                        area = np.cross(points[1:-1] - points[0], points[2:] - points[0])
                        tri_area = float(np.linalg.norm(area, axis=1).sum() / 2)
                        if tri_area <= 1e-6:
                            continue
                        if _is_low_boundary_detail(triangle, points):
                            detail_area += np.abs(area[:, 2]).sum() / 2
                            if detail_area <= BOUNDARY_DETAIL_MAX_OVERLAP_CM2:
                                boundary_details.add(name)
                                continue
                        if ignore_small_sliver_cm2 > 0.0:
                            sliver_area += tri_area
                            if sliver_area <= ignore_small_sliver_cm2:
                                continue
                        bounds = [points.min(axis=0), points.max(axis=0)]
                        overlap = {"mesh": name, "world_bounds_cm": np.array(bounds).round(2).tolist()}
                        return overlap, len(candidates), tested, sorted(boundary_details)
    return None, len(candidates), tested, sorted(boundary_details)


def _coplanar_apron(glb, renderers, yaw, offset) -> list[dict]:
    # The native Plane is larger than the playing lines. Record planar deck
    # and road surfaces on its apron for visual sampling. These are allowed
    # outside play in the verified Braga port.
    tolerance = NATIVE_TURF_COPLANAR_TOLERANCE_CM
    slab = _prism(7500, 5300, -tolerance, tolerance)
    overlaps = []
    for index, name, box in renderers:
        if not ((box @ slab[:, :3].T + slab[:, 3]).max(axis=0) >= 0).all():
            continue
        area_cm2 = 0.0
        for triangles in glb.triangles(index, yaw, offset):
            z = triangles[:, :, 2]
            # Ignore vertical contacts such as legs and fence posts.
            for triangle in triangles[(np.abs(z) <= tolerance).all(axis=1)]:
                clipped = _clip_triangle(triangle, slab)
                if clipped:
                    x, y = np.array(clipped)[:, :2].T
                    area_cm2 += abs(x @ np.roll(y, -1) - y @ np.roll(x, -1)) / 2
        if area_cm2 >= 10000:
            overlaps.append({"mesh": name, "projected_near_plane_triangle_area_m2": round(float(area_cm2) / 10000, 2)})
    return sorted(overlaps, key=lambda overlap: (-overlap["projected_near_plane_triangle_area_m2"], overlap["mesh"]))


def _minimum_ball_margin(distance: float, height: float) -> float:
    # The C++ rig tracks the ball with a fixed 35 mm starting focal length.
    track_x = np.r_[np.linspace(-PITCH_HALF_X, PITCH_HALF_X, 9), -BROADCAST_HALF_X / 0.78,
                    BROADCAST_HALF_X / 0.78, -5000, 5000]
    track_y = np.r_[np.linspace(-PITCH_HALF_Y, PITCH_HALF_Y, 9), -BROADCAST_PAN_Y / 0.25, BROADCAST_PAN_Y / 0.25]
    tracks = np.array([[x, y, PITCH_RAY_FLOOR_CM] for x in track_x for y in track_y])
    x, y = tracks[:, :2].T
    camera = np.column_stack((
        np.clip(x * 0.78, -BROADCAST_HALF_X, BROADCAST_HALF_X),
        BROADCAST_BASE_Y + np.clip(y * 0.25, -BROADCAST_PAN_Y, BROADCAST_PAN_Y) - distance,
        np.full(len(tracks), BROADCAST_BASE_Z + height),
    ))
    look = np.column_stack((np.clip(x * 0.92, -4600, 4600), np.clip(y * 0.75, -2600, 2600), np.full(len(tracks), 100)))
    forward = look - camera
    forward /= np.linalg.norm(forward, axis=1)[:, None]
    right = np.column_stack((-forward[:, 1], forward[:, 0], np.zeros(len(tracks))))
    right /= np.linalg.norm(right, axis=1)[:, None]
    up = np.cross(forward, right)
    direction = tracks - camera
    depth = np.sum(direction * forward, axis=1)
    if (depth <= 0).any():
        return -1
    half_width = 36 / (2 * 35)
    projected = np.column_stack((np.sum(direction * right, axis=1), np.sum(direction * up, axis=1)))
    projected /= depth[:, None] * [half_width, half_width * 9 / 16]
    return float(1 - np.abs(projected).max())


def _assess(data: mmap.mmap, conversion: dict, glb_path: Path, *, allow_best_effort_camera: bool = False) -> tuple[dict, dict]:
    spec, yaw, pitch = _field_spec(conversion)
    glb = _GlbGeometry(data, conversion["glb_bytes"], glb_path)
    offset = np.asarray(spec["offset_cm"])
    source_renderers = [renderer for renderer in conversion["renderers"] if not renderer["excluded"]]
    if (not source_renderers or len(source_renderers) != len(glb.transforms)
            or {r["gltf_mesh_index"] for r in source_renderers} != set(glb.transforms)):
        raise ValueError("Exported renderer list disagrees with the GLB's active meshes")
    renderers = []
    checked_renderers = []
    field_exceptions = []
    for renderer in source_renderers:
        index, name = renderer["gltf_mesh_index"], renderer["mesh"]
        if glb.doc["meshes"][index]["name"] != name:
            raise ValueError(f"Exported renderer {name!r} disagrees with GLB mesh {index}")
        measured, triangle_count = glb.mesh_bounds(index, yaw, offset)
        reported = _bounds(renderer)
        reported_points = _box_points(reported) @ yaw.T + offset
        if "turf_lowering_cm" in renderer:
            lowering = renderer["turf_lowering_cm"]
            if (not isinstance(lowering, (int, float)) or isinstance(lowering, bool)
                    or not -0.51 <= lowering <= -0.27
                    or not _is_source_duplicate_turf(renderer, reported_points)
                    or not -0.501 <= reported_points[:, 2].max() + lowering <= -0.499
                    or measured[:, 2].max() >= NATIVE_TURF_VISUAL_Z_CM - 0.025):
                raise ValueError(f"Unverified lowering of duplicate turf mesh {name!r}")
            reported_points[:, 2] += lowering
            field_exceptions.append({
                "mesh": name, "rule": "lowered_duplicate_pitch_plane",
                "turf_lowering_cm": lowering, "world_bounds_cm": measured.round(2).tolist(),
            })
        expected = np.stack([reported_points.min(axis=0), reported_points.max(axis=0)])
        # The exported positions are float32 and may have been centered
        # hundreds of meters from their source coordinates.
        tolerance = 0.2 + 2 * np.finfo(np.float32).eps * np.abs(reported).max()
        if not np.allclose(measured, expected, rtol=0, atol=tolerance):
            raise ValueError(f"GLB mesh {name!r} world bounds disagree with the source renderer report")
        if triangle_count != renderer["triangles"]:
            raise ValueError(f"GLB mesh {name!r} triangle count disagrees with the source renderer report")
        geometry = index, name, _box_points(measured)
        renderers.append(geometry)
        exception = _field_geometry_exception(name, measured)
        if exception:
            field_exceptions.append({"mesh": name, "rule": exception, "world_bounds_cm": measured.round(2).tolist()})
        else:
            checked_renderers.append(geometry)

    # Allow shell triangles fully below the native turf's coplanarity band.
    # The usual field prism is still inset 10 cm from the playing lines.
    field = _prism(PITCH_HALF_X - 10, PITCH_HALF_Y - 10, -NATIVE_TURF_COPLANAR_TOLERANCE_CM, PLAYER_TOP_CM)
    overlap, candidates, triangles, details = _first_overlap(glb, checked_renderers, yaw, offset, (field,))
    if overlap:
        raise ValueError(f"Unverified playable-field overlap: {overlap['mesh']!r} at {overlap['world_bounds_cm']} cm")
    pitch["overlap_candidate_meshes"] = candidates
    pitch["overlap_triangles_checked"] = triangles
    if field_exceptions:
        pitch["retained_geometry_exceptions"] = field_exceptions
    if details:
        pitch["low_boundary_detail_meshes"] = details
    pitch["coplanar_native_apron"] = _coplanar_apron(glb, renderers, yaw, offset)

    # Deterministic Phase 3C offline geometry audit & South roof cutaway hints
    # Recompute post-rotation so 90-degree rotated grounds never carry stale pre-rotation hints.
    phase3_hints, phase3_report = analyze_phase3_geometry(
        glb, yaw, offset, scale=float(spec.get("scale", 1.0)),
    )
    for key in PHASE3_HINT_KEYS:
        spec.pop(key, None)
    spec.update(phase3_hints)

    dkey, hkey = "broadcast_distance_offset_cm", "broadcast_height_offset_cm"
    preferred = (spec.get(dkey, 0), spec.get(hkey, 0))
    if not (-2200 <= preferred[0] <= 3500 and -1850 <= preferred[1] <= 2750):
        raise ValueError(f"Existing broadcast offsets outside the UE limits: {preferred} cm")
    attempts = []
    for distance, height in dict.fromkeys((preferred, (0, 0), *ROLL_OUT_OFFSETS)):
        margin = _minimum_ball_margin(distance, height)
        attempt = {
            "distance_offset_cm": distance,
            "height_offset_cm": height,
            "minimum_steady_state_ball_margin_ndc": round(margin, 4),
        }
        attempts.append(attempt)
        if margin < 0.06:
            attempt["status"] = "tracked_ball_frame_margin"
            continue
        blocker, candidates, triangles, details = _first_overlap(
            glb, checked_renderers, yaw, offset, (_sightline_volume(distance, height),),
            ignore_small_sliver_cm2=500.0,
        )
        attempt.update(candidate_meshes=candidates, triangles_checked=triangles)
        if details:
            attempt["low_boundary_detail_meshes"] = details
        if blocker:
            attempt["status"] = "potential_sightline_obstruction"
            attempt["blocker"] = blocker
            continue

        attempt["status"] = "clear"
        if distance or dkey in spec:
            spec[dkey] = distance
        if height or hkey in spec:
            spec[hkey] = height
        return spec, {
            "pitch": pitch,
            "camera": {
                "clearance": "continuous_swept_pitch_sightlines",
                "target_height_range_cm": [PITCH_RAY_FLOOR_CM, PLAYER_TOP_CM],
                "framing_probe": "Steady-state 9x9 ball positions plus tracking clamp transitions at 35 mm and 16:9",
                "candidate_attempts": attempts,
            },
            "phase3": phase3_report,
        }

    if allow_best_effort_camera:
        valid = [a for a in attempts if a.get("status") == "potential_sightline_obstruction"]
        if valid:
            # Prefer close/under-roof presets that keep the highest ball framing margin.
            best = max(valid, key=lambda a: (
                a["minimum_steady_state_ball_margin_ndc"],
                -abs(a["distance_offset_cm"] + 1700),
                -abs(a["height_offset_cm"] - 100),
            ))
            best["status"] = "best_effort"
            distance = best["distance_offset_cm"]
            height = best["height_offset_cm"]
            if distance or dkey in spec:
                spec[dkey] = distance
            if height or hkey in spec:
                spec[hkey] = height
            return spec, {
                "pitch": pitch,
                "camera": {
                    "clearance": "best_effort_minimum_obstruction",
                    "target_height_range_cm": [PITCH_RAY_FLOOR_CM, PLAYER_TOP_CM],
                    "framing_probe": "Steady-state 9x9 ball positions plus tracking clamp transitions at 35 mm and 16:9",
                    "candidate_attempts": attempts,
                },
                "phase3": phase3_report,
            }

    blockers = {attempt["blocker"]["mesh"]: attempt["blocker"]["world_bounds_cm"]
                for attempt in attempts if "blocker" in attempt}
    details = "; ".join(f"{name!r} at {bounds}" for name, bounds in sorted(blockers.items()))
    raise ValueError(f"No clear broadcast preset in {len(attempts)} attempts. Potential stadium obstructions (cm): {details}")


def assess_stadium(glb_path: Path, conversion: dict, *, allow_best_effort_camera: bool = False) -> tuple[dict, dict]:
    """Return the promotable spec and numeric evidence without changing either input."""
    try:
        with glb_path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return _assess(data, conversion, glb_path, allow_best_effort_camera=allow_best_effort_camera)
    except OSError as exc:
        raise ValueError(f"Could not read stadium GLB {glb_path.name!r}: {exc}") from exc
    except (KeyError, IndexError, OverflowError, RecursionError, TypeError, struct.error) as exc:
        raise ValueError(f"Invalid converter report or GLB structure for {glb_path}: {exc}") from exc
