"""Grass when somebody looks over it towards a low sun. A lawn is no smooth surface: its blades shade each other's shine and let light through, so in photos
it stays green (red against green 0.85 to 1.02). Our blades have normals that point straight up and mirrored a low sun like a film of straw (1.3).
Only pictures towards the sun change. The match camera, with the sun behind it, keeps its look. Used by the grass and by the tufts near the ball.
The plugin sets SunDir (towards the sun) and SunGrass (0 = as before), see r.FM27.GrassLowSun."""
import unreal

SHINE = 0.015           # Specular towards the sun
THROUGH = 3.0           # times as much light through the blades towards the sun
THROUGH_TUFTS = 5.0     # the tufts let less through at the same number, they have another shading model
TINT = "float3(1.15, 1.0, 0.8)"      # light that has gone through a leaf is yellower than what it throws back


def apply(scene: dict, mat, cam_vec, through_col, shine_before: float, through: float, x: int, y: int):
    """Returns the nodes for Specular and SubsurfaceColor. scene: globals() of build_gate3_live_scene.py. Unreal can run that file without making it a
    module, so sys.modules would not find its helpers."""
    mel = unreal.MaterialEditingLibrary
    kind = unreal.CustomMaterialOutputType

    def node(output, inputs: dict, code: str, name: str, dx: int, dy: int):
        n = scene["make_custom_node"](mat, x + dx, y + dy, output, list(inputs), code, name)
        for pin, (source, out) in inputs.items():
            if not mel.connect_material_expressions(source, out, n, pin):
                raise RuntimeError(f"{name}: {pin} was not connected")
        return n

    towards = node(kind.CMOT_FLOAT1, {
        "CamVecWS": (cam_vec, ""),
        "SunDir": (scene["make_vector_param"](mat, "SunDir", (0.0, 0.0, 1.0, 0.0), x - 700, y), "RGB"),
        "SunGrass": (scene["make_scalar_param"](mat, "SunGrass", 0.0, x - 700, y + 200), ""),
    }, "return SunGrass * smoothstep(0.10, 0.70, dot(-CamVecWS, SunDir));", "GrassTowardsSun", -400, 0)
    shine = node(kind.CMOT_FLOAT1, {"Towards": (towards, "")}, f"return lerp({shine_before}, {SHINE}, Towards);", "GrassShine", 0, 0)
    glow = node(kind.CMOT_FLOAT3, {"Towards": (towards, ""), "Col": (through_col, "")}, f"return Col * lerp(1.0, {through} * {TINT}, Towards);", "GrassThrough", 0, 200)
    return shine, glow
