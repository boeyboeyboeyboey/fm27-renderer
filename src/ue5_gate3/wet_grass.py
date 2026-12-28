"""Wet grass. Water between and on the blades swallows light, so in match photos a soaked pitch is darker than a dry one and mostly olive (red against
green 0.41 to 0.75 in six photos, dry 0.50), and it does not gleam from the match camera, only as glints on single blades close by. Ours mirrored the
floodlights like a pale film over everything. Used by the grass and by the tufts near the ball. The plugin sets WetGrass (0 = as before), see
r.FM27.WetGrass."""
import unreal

# How soaked the grass is: nothing up to the damp of a snowy day (0.20), everything from steady rain on (0.65).
SOAKED = "(WetGrass * smoothstep(0.20, 0.65, saturate(Wetness)))"
DARK = 0.57             # brightness of the blades when soaked, on top of the 0.22 * Wetness they always lost
OLIVE = 1.28            # red against green when soaked, times the dry one. Squared below: by day the grass in rain has nearly enough of it already.
BLUE = 1.20             # the same for blue, which the mirrored lamps gave before
SHINE_FAR = 0.25        # share of the Specular that is left from the match camera
GLINT = 0.55            # Specular of the few blades close by that catch a lamp
PUDDLE = 0.55           # how much of the old shine the blades keep that stand in a puddle


def colour(col: str, share: str) -> str:
    """HLSL factor for the colour of a blade. col: that colour. share: how much of the place is living grass, not mud or plastic. Worn yellow grass gets
    darker too, but no more red, otherwise a bad pitch turns brown."""
    green = f"saturate(({col}.g - {col}.r) / max({col}.g, 0.0001) * 2.5)"
    tint = f"lerp(float3(1.0, 1.0, 1.0), float3({OLIVE}, 1.0, {BLUE}), {SOAKED} * {SOAKED} * {green} * ({share}))"
    return f"(lerp(1.0, {DARK}, {SOAKED} * ({share})) * {tint})"


def shine(scene: dict, mat, spec, colour_node, wetness, amount, surface, blade_fine, calm, masks, x: int, y: int):
    """Returns the node for Specular. blade_fine, calm, masks: (node, pin) of the grass in layers, None for the tufts. Only green blades lose their
    shine: lines, mud and snow are not green and keep it, blades in puddles keep part of it."""
    mel = unreal.MaterialEditingLibrary
    inputs = {"Spec": (spec, ""), "Col": (colour_node, ""), "Wetness": (wetness, ""), "WetGrass": (amount, ""), "SurfType": (surface, "")}
    green = "saturate(((Col.g - Col.r) / max(Col.g, 0.0001) - 0.08) * 6.0)"
    soaked = f"{SOAKED} * {green} * (1.0 - 0.7 * step(1.5, SurfType) * step(SurfType, 3.5))"
    near = f"{SHINE_FAR} * Spec"
    if blade_fine:
        inputs |= {"BladeFine": blade_fine, "Calm": calm, "Masks": masks}
        near = f"lerp({near}, {GLINT}, smoothstep(0.66, 0.84, BladeFine.b) * (1.0 - Calm.x))"
        soaked += f" * (1.0 - {PUDDLE} * smoothstep(0.45, 0.80, Masks.x))"
    n = scene["make_custom_node"](mat, x, y, unreal.CustomMaterialOutputType.CMOT_FLOAT1, list(inputs), f"return lerp(Spec, {near}, {soaked});", "WetGrassShine")
    for pin, (source, out) in inputs.items():
        if not mel.connect_material_expressions(source, out, n, pin):
            raise RuntimeError(f"WetGrassShine: {pin} was not connected")
    return n
