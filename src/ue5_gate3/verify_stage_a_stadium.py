"""Verify OFI Crete through the live map's R reload callback without match metadata."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import struct
import traceback
import zlib

import unreal


ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
QA_DIR = ROOT / "recordings" / "ue5" / "qa_stage_a"
STADIUM = ROOT / "stadiums" / "687597"
WIDTH, HEIGHT = 1280, 720


def xyz(vector):
    return vector.x, vector.y, vector.z


def bounds_close(actual, expected, tolerance):
    return all(abs(a - b) <= tolerance for left, right in zip(actual, expected) for a, b in zip(left, right))


def actor_tree(root):
    return [root, *root.get_attached_actors(reset_array=True, recursively_include_attached_actors=True)]


def assert_visibility(actors, hidden):
    for actor in actors:
        root = actor.get_editor_property("root_component")
        if bool(actor.get_editor_property("hidden")) != hidden or (root and root.is_visible() == hidden):
            raise RuntimeError(f"Incorrect visibility for {actor.get_actor_label()}: expected hidden={hidden}")


def check_camera(camera, location, focal_mm=35.0):
    position = xyz(camera.get_actor_location())
    focal = camera.get_cine_camera_component().get_editor_property("current_focal_length")
    if any(abs(a - b) > 0.1 for a, b in zip(position, location)) or abs(focal - focal_mm) > 0.01:
        raise RuntimeError(f"Camera at {position}, {focal} mm, expected {location}, {focal_mm} mm")
    return {"location_cm": position, "focal_length_mm": focal}


def expected_bindings(glb_path):
    raw = glb_path.read_bytes()
    length, chunk_type = struct.unpack_from("<I4s", raw, 12)
    if chunk_type != b"JSON" or raw[24 + length:28 + length] != b"BIN\0":
        raise RuntimeError("Unexpected GLB chunks")
    gltf = json.loads(raw[20:20 + length])
    binary_start = 28 + length

    def info(texture, srgb):
        source = gltf["textures"][texture["index"]]["source"]
        image = gltf["images"][source]
        start = binary_start + gltf["bufferViews"][image["bufferView"]]["byteOffset"]
        if raw[start:start + 8] != b"\x89PNG\r\n\x1a\n":
            raise RuntimeError(f"Missing PNG header for {image['name']}")
        return (*struct.unpack_from(">II", raw, start + 16), srgb)

    by_mesh = []
    for mesh in gltf["meshes"]:
        bindings = []
        for primitive in mesh["primitives"]:
            material = gltf["materials"][primitive["material"]]
            pbr = material["pbrMetallicRoughness"]
            specular = material.get("extensions", {}).get("KHR_materials_specular", {})
            textures = {
                parameter: info(source[parameter], srgb)
                for source, parameter, srgb in (
                    (pbr, "baseColorTexture", True), (pbr, "metallicRoughnessTexture", False),
                    (material, "normalTexture", False), (specular, "specularTexture", False),
                )
                if parameter in source
            }
            sidedness = "TwoSided" if material["doubleSided"] else ""
            blend = {"OPAQUE": "", "BLEND": "Translucent", "MASK": "Masked"}[material["alphaMode"]]
            variant = sidedness + blend
            parent = f"M_glTFRuntime{variant}_Inst" if variant else "M_glTFRuntimeBase"
            bindings.append((material["name"], parent, textures))
        by_mesh.append(bindings)
    return by_mesh


def verify_components(custom, conversion):
    expected = [entry for entry in conversion["renderers"] if not entry["excluded"]]
    bindings = expected_bindings(STADIUM / "stadium.glb")
    components = custom.get_components_by_class(unreal.StaticMeshComponent)
    if len(components) != len(expected) or len(components) != len(bindings):
        raise RuntimeError(f"Loaded {len(components)} mesh components, expected {len(expected)}")

    offset = conversion["spec"]["offset_cm"]
    counts = Counter()
    report = []
    for component in components:
        static_mesh = component.get_editor_property("static_mesh")
        if not static_mesh or not component.is_visible():
            raise RuntimeError(f"Missing or hidden mesh on {component.get_path_name()}")
        local = tuple(xyz(v) for v in component.get_local_bounds())
        center, extent, _ = unreal.SystemLibrary.get_component_bounds(component)
        world = xyz(center - extent), xyz(center + extent)
        match = None
        for entry in expected:
            source_local = [(z * 100, x * 100, y * 100) for x, y, z in entry["source_local_bounds_m"]]
            source_world = [tuple(v + d for v, d in zip(point, offset)) for point in entry["source_world_bounds_ue_cm"]]
            if bounds_close(local, source_local, 0.1) and bounds_close(world, source_world, 2.0):
                match = entry
                break
        if match is None:
            raise RuntimeError(f"UE component bounds do not match a source mesh: local={local}, world={world}")
        expected.remove(match)

        slots = bindings[match["gltf_mesh_index"]]
        if component.get_num_materials() != len(slots) or static_mesh.get_num_sections(0) != len(slots):
            raise RuntimeError(f"Wrong material/section count: {match['mesh']}")
        material_report = []
        for index, (name, parent_name, textures) in enumerate(slots):
            material = component.get_material(index)
            if not isinstance(material, unreal.MaterialInstanceDynamic):
                raise RuntimeError(f"Missing runtime material {name} on {match['mesh']}")
            parent = material.get_editor_property("parent")
            if parent.get_name() != parent_name:
                raise RuntimeError(f"Unexpected UE blend mode for {name}: {parent.get_path_name()}")
            loaded_textures = {}
            for parameter, texture_signature in textures.items():
                texture = material.get_texture_parameter_value(parameter)
                if not isinstance(texture, unreal.Texture2D):
                    raise RuntimeError(f"Missing {parameter} on {match['mesh']} / {name}")
                signature = texture.blueprint_get_size_x(), texture.blueprint_get_size_y(), texture.get_editor_property("srgb")
                if signature != texture_signature:
                    raise RuntimeError(f"Wrong {parameter} on {match['mesh']} / {name}: {signature} != {texture_signature}")
                loaded_textures[parameter] = signature
                counts[parameter] += 1
            material_report.append({"name": name, "parent": parent.get_path_name(), "textures": loaded_textures})
        report.append({"mesh": match["mesh"], "world_bounds_cm": world, "materials": material_report})
    return report, dict(counts)


def save_capture(world, target, filename):
    path = QA_DIR / filename
    pixels = unreal.RenderingLibrary.read_render_target(world, target, normalize=False)
    if len(pixels) != WIDTH * HEIGHT:
        raise RuntimeError(f"Could not read {filename} from scene capture")
    raw = bytearray()
    for y in range(HEIGHT):
        raw.append(0)
        for pixel in pixels[y * WIDTH:(y + 1) * WIDTH]:
            raw.extend((pixel.r, pixel.g, pixel.b))

    def chunk(tag, payload):
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    if len(png) < 10_000:
        raise RuntimeError(f"Render is unexpectedly empty: {filename} ({len(png)} bytes)")
    path.write_bytes(png)
    unreal.log(f"Stage A capture {filename}: {len(png)} bytes")


def main():
    QA_DIR.mkdir(parents=True, exist_ok=True)
    route = QA_DIR / "route"
    route.mkdir(exist_ok=True)
    route_config = route / "config.json"
    route_config.write_text(json.dumps({"default": str(STADIUM)}), encoding="utf-8")
    conversion = json.loads((QA_DIR / "conversion.json").read_text(encoding="utf-8"))

    level = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level.get_current_level().get_world()
    actors = {actor.get_actor_label(): actor for actor in actor_sub.get_all_level_actors()}
    bridge = actors["FM27LiveBridge"]
    camera = actors["BroadcastCamera"]
    default = actor_tree(actors["DefaultStadiumRoot"])
    retained = actor_tree(actors["Pitch_Surface"]) + actor_tree(actors["GoalsRoot"])
    if not bridge.initialize_live_rig():
        raise RuntimeError("Could not initialize the bridge rig")
    assert_visibility(default + retained, False)
    bridge.set_lighting_preset(1)
    bridge.reset_broadcast_camera()
    default_camera = (0, -5400, 2450)
    camera_states = {"default": check_camera(camera, default_camera)}
    spec = conversion["spec"]
    stadium_camera = (0, -5400 - spec["broadcast_distance_offset_cm"], 2450 + spec["broadcast_height_offset_cm"])
    bridge.set_editor_property("stadiums_directory", str(route))
    if not bridge.reload_drop_in_stadium() or bridge.get_active_stadium_label() != STADIUM.name:
        raise RuntimeError("R reload callback did not select 687597 through the isolated default route")
    camera_states["after_reload"] = check_camera(camera, stadium_camera)
    assert_visibility(default, True)
    assert_visibility(retained, False)
    label = f"CustomStadium_{STADIUM.name}"
    custom = next(actor for actor in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor) if actor.get_actor_label() == label)
    target = unreal.RenderingLibrary.create_render_target2d(world, WIDTH, HEIGHT, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB)
    capture = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(), unreal.Rotator())
    capture_component = capture.capture_component2d
    capture_component.set_editor_property("texture_target", target)
    capture_component.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    capture_component.set_editor_property("capture_every_frame", False)
    capture_component.set_editor_property("capture_on_movement", False)

    def snap(filename, location, rotation, fov):
        capture.set_actor_location_and_rotation(location, rotation, False, False)
        capture_component.set_editor_property("fov_angle", fov)
        capture_component.capture_scene()
        save_capture(world, target, filename)

    fov = float(camera.get_cine_camera_component().get_horizontal_field_of_view())
    snap("ofi_broadcast.png", camera.get_actor_location(), camera.get_actor_rotation(), fov)
    close = unreal.Vector(320, -2300, 625)
    look = unreal.Vector(0, -4150, 440)
    rotation = unreal.MathLibrary.find_look_at_rotation(close, look)
    snap("ofi_close.png", close, rotation, 65.0)
    components, bindings = verify_components(custom, conversion)

    bridge.toggle_camera_mode()
    if bridge.get_camera_mode() != 1:
        raise RuntimeError("Could not switch to the FM27 Live camera")
    camera_states["fm27_live_no_metadata"] = check_camera(camera, default_camera)
    bridge.toggle_camera_mode()
    if bridge.get_camera_mode() != 2:
        raise RuntimeError("Could not switch to the Free-Fly camera")
    camera_states["free_fly"] = check_camera(camera, default_camera)
    bridge.toggle_camera_mode()
    if bridge.get_camera_mode() != 0:
        raise RuntimeError("Could not return to the Broadcast TV camera")
    bridge.adjust_broadcast_camera(0.0, 10000.0, -10000.0)
    camera_states["custom_at_travel_limits"] = check_camera(camera, (0, -3200, 5200))
    bridge.adjust_broadcast_camera(0.0, -100.0, 0.0)
    camera_states["custom_height_reversal"] = check_camera(camera, (0, -3200, 5100))
    bridge.adjust_broadcast_camera(0.0, 0.0, 100.0)
    camera_states["custom_distance_reversal"] = check_camera(camera, (0, -3300, 5100))
    bridge.reset_broadcast_camera()
    bridge.adjust_broadcast_camera(2.0, 100.0, 100.0)
    tuned_camera = (0, stadium_camera[1] - 100, stadium_camera[2] + 100)
    camera_states["custom_plus_user_tuning"] = check_camera(camera, tuned_camera, 37.0)
    bridge.reset_broadcast_camera()
    camera_states["custom_after_reset"] = check_camera(camera, stadium_camera)
    bridge.adjust_broadcast_camera(2.0, 100.0, 100.0)
    bridge.set_editor_property("stadiums_directory", str(QA_DIR / "missing_stadiums"))
    if bridge.reload_drop_in_stadium() or bridge.get_active_stadium_label() != "Default":
        raise RuntimeError("R reload callback did not fall back to the default stadium")
    camera_states["default_plus_preserved_user_tuning"] = check_camera(camera, (0, -5500, 2550), 37.0)
    bridge.reset_broadcast_camera()
    camera_states["default_after_reset"] = check_camera(camera, default_camera)
    assert_visibility(default + retained, False)
    if any(actor.get_actor_label() == label for actor in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)):
        raise RuntimeError("Custom actor remained after restoring the default stadium")

    sample = ROOT / "stadiums" / "_test_sample"
    route_config.write_text(json.dumps({"default": str(sample)}), encoding="utf-8")
    bridge.set_editor_property("stadiums_directory", str(route))
    if not bridge.reload_drop_in_stadium() or bridge.get_active_stadium_label() != sample.name:
        raise RuntimeError("R reload callback did not load the existing sample without camera fields")
    camera_states["legacy_sample"] = check_camera(camera, default_camera)
    bridge.restore_default_stadium()
    assert_visibility(default + retained, False)

    report = {
        "map": MAP_PATH, "team_directory": STADIUM.name, "route": "R callback with isolated config default, no live metadata",
        "loaded_components": len(components), "bindings": bindings, "components": components,
        "default_hidden_and_restored": len(default), "native_pitch_and_goal_actors_retained": len(retained),
        "broadcast_camera_states": camera_states, "broadcast_horizontal_fov_deg": fov,
        "close_location_cm": xyz(close), "close_target_cm": xyz(look),
    }
    (QA_DIR / "runtime.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    unreal.log(f"Stage A VERIFY COMPLETE: {len(components)} components, {bindings}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        unreal.log_error(traceback.format_exc())
        raise
