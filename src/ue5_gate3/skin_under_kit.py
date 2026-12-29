"""Arms that go on inside the sleeves, for the skin material (build_gate3_live_scene.py) and the bodies of Players8 (--longer-skin)."""
import unreal

# under: 0 at the edge of the sleeve, 1 from 4 cm further in.
# Shoulder and direction of the upper arm at rest are the same for all bodies (cm).
HLSL = """
float3 q = float3(abs(LPos.x), LPos.yz);
float along = dot(q - float3(19.01, -2.557, 143.584), float3(0.576, 0.0234, -0.8171));   // the sleeve ends at 16.5
float inSleeve = smoothstep(14.0, 16.0, q.x) * step(100.0, q.z);
float under = saturate((15.5 - along) / 3.0) * inSleeve;
"""


def push_away(mat, make_custom_hlsl, local_position, hidden_skin) -> None:
    """Moves skin inside the sleeves hidden_skin cm away from the camera, so that cloth wins. Under a raised arm the sleeve lies inside the arm,
    and the longer skin would come through."""
    mel = unreal.MaterialEditingLibrary
    at = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -820, 1700)
    at.set_editor_property("world_position_shader_offset", unreal.WorldPositionIncludedOffsets.WPT_EXCLUDE_ALL_SHADER_OFFSETS)
    camera = mel.create_material_expression(mat, unreal.MaterialExpressionCameraPositionWS, -820, 1820)
    away = mel.create_material_expression(mat, unreal.MaterialExpressionSubtract, -640, 1740)
    mel.connect_material_expressions(at, "", away, "A")
    mel.connect_material_expressions(camera, "", away, "B")
    push = make_custom_hlsl(mat, "HiddenSkinAway", HLSL + """
return Away / max(length(Away), 1.0) * HiddenSkin * under * under * (3.0 - 2.0 * under);
""", [("LPos", local_position, ""), ("Away", away, ""), ("HiddenSkin", hidden_skin, "")], unreal.CustomMaterialOutputType.CMOT_FLOAT3, -360, 1700)
    mel.connect_material_property(push, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)
