"""Check the pitch and default Broadcast TV sightlines for a pack export."""

from __future__ import annotations

import json
import math
import mmap
from pathlib import Path
import struct

import numpy as np


PITCH_HALF_X = 5250
PITCH_HALF_Y = 3400
NATIVE_TURF_COPLANAR_TOLERANCE_CM = 0.2
PITCH_RAY_FLOOR_CM = 2
PLAYER_TOP_CM = 250
BROADCAST_HALF_X = 3600
BROADCAST_BASE_Y = -5400
BROADCAST_BASE_Z = 2450
BROADCAST_PAN_Y = 700
ANCHOR = "st081_pitch_0"
MARKINGS = "st081_pitch_1"
ROLL_OUT_OFFSETS = (
    (0, 250), (0, 500), (-500, 200), (-750, 350), (-1000, 500),
    (-1250, 200), (-1500, 100), (-1250, 600), (-1500, 500),
    (-1500, 950), (-1700, 500), (-1700, 1100), (-1900, 500),
    (-1950, 600), (-2050, 1000), (-2150, 1500), (-2200, 2200),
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


def _bounds(renderer: dict) -> np.ndarray:
    bounds = np.asarray(renderer["source_world_bounds_ue_cm"], dtype=float)
    if bounds.shape != (2, 3) or not np.isfinite(bounds).all() or (bounds[1] < bounds[0]).any():
        raise ValueError(f"Invalid source bounds for {renderer['mesh']!r}")
    return bounds


def _box_points(bounds: np.ndarray) -> np.ndarray:
    return bounds[0] + BOX_CORNERS * (bounds[1] - bounds[0])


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

    pitch = {}
    for name in (ANCHOR, MARKINGS):
        matches = [renderer for renderer in conversion["renderers"] if renderer["mesh"] == name]
        if len(matches) != 1 or not matches[0]["excluded"] or matches[0]["triangles"] <= 0:
            raise ValueError(f"Expected one nonempty excluded {name!r} mesh, found {len(matches)} matches")
        pitch[name] = _bounds(matches[0]) + offset

    anchor = pitch[ANCHOR]
    markings = pitch[MARKINGS]
    anchor_span = anchor[1] - anchor[0]
    marking_span = markings[1] - markings[0]
    if np.max(np.abs(anchor.mean(axis=0))) > 0.2 or anchor_span[2] > 10:
        raise ValueError(f"Source pitch anchor is off center or nonplanar: {anchor.round(2).tolist()}")
    if (np.abs(markings.mean(axis=0)[:2]) > 75).any() or markings[0, 2] < -5 or markings[1, 2] > 10:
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
    extra_exclusions = []
    for renderer in conversion["renderers"]:
        name = renderer["mesh"]
        if not renderer["excluded"] or name in pitch:
            continue
        points = (_box_points(_bounds(renderer)) + offset) @ yaw.T
        # Braga's redundant turf sheet was independently checked against
        # the native Plane's 150 x 106 m footprint.
        if (
            name != "center1_grass.001" or np.abs(points[:, 0]).max() > 7500
            or np.abs(points[:, 1]).max() > 5300 or np.abs(points[:, 2]).max() > 2
        ):
            raise ValueError(f"Unverified extra source mesh exclusion {name!r}")
        extra_exclusions.append(name)

    evidence = {
        "anchor_span_cm": anchor_span[order].round(2).tolist(),
        "markings_span_cm": marking_span[order].round(2).tolist(),
        "source_long_axis": "Y" if long_axis else "X",
        "root_yaw_deg": yaw_degrees,
        "excluded_extra_turf_layers": extra_exclusions,
    }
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

    def triangles(self, index: int, yaw: np.ndarray, offset: np.ndarray):
        basis, position = self._ue_transform(index, yaw, offset)
        for _position_accessor, local, indices in self._primitives(index):
            for start in range(0, len(indices), TRIANGLE_BATCH):
                yield local[indices[start:start + TRIANGLE_BATCH]] @ basis.T + position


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


def _first_overlap(glb, renderers, yaw, offset, volumes) -> tuple[dict | None, int, int]:
    candidates = [
        (index, name, volumes_for_box)
        for index, name, box in renderers
        if (volumes_for_box := [
            planes for planes in volumes
            if ((box @ planes[:, :3].T + planes[:, 3]).max(axis=0) >= -0.2).all()
        ])
    ]
    tested = 0
    for index, name, volume in candidates:
        for triangles in glb.triangles(index, yaw, offset):
            tested += len(triangles)
            for planes in volume:
                distances = triangles @ planes[:, :3].T + planes[:, 3]
                for triangle in triangles[(distances.max(axis=1) >= 0).all(axis=1)]:
                    clipped = _clip_triangle(triangle, planes)
                    if clipped:
                        points = np.array(clipped)
                        area = np.cross(points[1:-1] - points[0], points[2:] - points[0])
                        if not (np.linalg.norm(area, axis=1) > 1e-6).any():
                            continue
                        bounds = [points.min(axis=0), points.max(axis=0)]
                        return {"mesh": name, "world_bounds_cm": np.array(bounds).round(2).tolist()}, len(candidates), tested
    return None, len(candidates), tested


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


def _assess(data: mmap.mmap, conversion: dict, glb_path: Path) -> tuple[dict, dict]:
    spec, yaw, pitch = _field_spec(conversion)
    glb = _GlbGeometry(data, conversion["glb_bytes"], glb_path)
    offset = np.asarray(spec["offset_cm"])
    source_renderers = [renderer for renderer in conversion["renderers"] if not renderer["excluded"]]
    if (not source_renderers or len(source_renderers) != len(glb.transforms)
            or {r["gltf_mesh_index"] for r in source_renderers} != set(glb.transforms)):
        raise ValueError("Exported renderer list disagrees with the GLB's active meshes")
    renderers = []
    for renderer in source_renderers:
        index, name = renderer["gltf_mesh_index"], renderer["mesh"]
        if glb.doc["meshes"][index]["name"] != name:
            raise ValueError(f"Exported renderer {name!r} disagrees with GLB mesh {index}")
        measured, triangle_count = glb.mesh_bounds(index, yaw, offset)
        reported = _bounds(renderer)
        reported_points = _box_points(reported) @ yaw.T + offset
        expected = np.stack([reported_points.min(axis=0), reported_points.max(axis=0)])
        # The exported positions are float32 and may have been centered
        # hundreds of meters from their source coordinates.
        tolerance = 0.2 + 2 * np.finfo(np.float32).eps * np.abs(reported).max()
        if not np.allclose(measured, expected, rtol=0, atol=tolerance):
            raise ValueError(f"GLB mesh {name!r} world bounds disagree with the source renderer report")
        if triangle_count != renderer["triangles"]:
            raise ValueError(f"GLB mesh {name!r} triangle count disagrees with the source renderer report")
        renderers.append((index, name, _box_points(measured)))

    # The opaque native turf is at Z=0. Allow shell triangles fully below
    # the coplanarity band and retain the inset for narrow boundary detail.
    field = _prism(PITCH_HALF_X - 10, PITCH_HALF_Y - 10, -NATIVE_TURF_COPLANAR_TOLERANCE_CM, PLAYER_TOP_CM)
    overlap, candidates, triangles = _first_overlap(glb, renderers, yaw, offset, (field,))
    if overlap:
        raise ValueError(f"Unverified playable-field overlap: {overlap['mesh']!r} at {overlap['world_bounds_cm']} cm")
    pitch["overlap_candidate_meshes"] = candidates
    pitch["overlap_triangles_checked"] = triangles
    pitch["coplanar_native_apron"] = _coplanar_apron(glb, renderers, yaw, offset)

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
        blocker, candidates, triangles = _first_overlap(glb, renderers, yaw, offset, (_sightline_volume(distance, height),))
        attempt.update(candidate_meshes=candidates, triangles_checked=triangles)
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
        }

    blockers = {attempt["blocker"]["mesh"]: attempt["blocker"]["world_bounds_cm"]
                for attempt in attempts if "blocker" in attempt}
    details = "; ".join(f"{name!r} at {bounds}" for name, bounds in sorted(blockers.items()))
    raise ValueError(f"No clear broadcast preset in {len(attempts)} attempts. Potential stadium obstructions (cm): {details}")


def assess_stadium(glb_path: Path, conversion: dict) -> tuple[dict, dict]:
    """Return the promotable spec and numeric evidence without changing either input."""
    try:
        with glb_path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return _assess(data, conversion, glb_path)
    except OSError as exc:
        raise ValueError(f"Could not read stadium GLB {glb_path.name!r}: {exc}") from exc
    except (KeyError, IndexError, OverflowError, RecursionError, TypeError, struct.error) as exc:
        raise ValueError(f"Invalid converter report or GLB structure for {glb_path}: {exc}") from exc
