"""Works out how much light reaches each point of the kit and stores it in the mesh, as the vertex colour "Shade" (1 = open, 0 = closed in).

Shorts are dark between the legs and a shirt is darker under the arms. The renderer has no such soft shade at match distance, so it is measured
here once per body, from the body's own shape, and the kit material (M_KitCloth) darkens the cloth with it.
"""
import bpy
import numpy as np

LAYER = "Shade"
REACH = 0.22      # metres, cloth and legs farther away than this take no light


def bake_kit_shade(obj, metres: float = 1.0, samples: int = 96) -> dict:
    """metres = how long one unit of the mesh is"""
    scene = bpy.context.scene
    me = obj.data
    old = me.color_attributes.get(LAYER)
    if old:
        me.color_attributes.remove(old)
    layer = me.color_attributes.new(name=LAYER, type="BYTE_COLOR", domain="CORNER")
    me.color_attributes.active_color = layer
    if scene.world is None:
        scene.world = bpy.data.worlds.new("World")
    engine = scene.render.engine
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.world.light_settings.distance = REACH / metres
    scene.render.bake.target = "VERTEX_COLORS"
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.bake(type="AO")
    scene.render.engine = engine

    color = np.empty(len(me.loops) * 4)
    layer.data.foreach_get("color", color)       # linear
    shade = color.reshape(-1, 4)[:, 0]
    # the noise of the sampling: every point takes the mean of its own corners
    corner = np.empty(len(me.loops), int)
    me.loops.foreach_get("vertex_index", corner)
    slot = np.empty(len(me.polygons), int)
    me.polygons.foreach_get("material_index", slot)
    kit = {i for i, s in enumerate(obj.material_slots) if s.name.split(".")[0] == "KitCloth"}
    if not kit:
        raise RuntimeError(f"{obj.name} has no material KitCloth")
    on_kit = np.zeros(len(me.loops), bool)
    for p in me.polygons:
        if p.material_index in kit:
            on_kit[p.loop_start:p.loop_start + p.loop_total] = True
    out = np.ones(len(me.loops))
    mean = np.bincount(corner[on_kit], shade[on_kit], len(me.vertices)) / np.maximum(np.bincount(corner[on_kit], minlength=len(me.vertices)), 1)
    out[on_kit] = mean[corner[on_kit]]
    rgba = np.ones((len(me.loops), 4))
    rgba[:, :3] = out[:, None]
    layer.data.foreach_set("color", rgba.ravel())
    info = {"kit_share_below_half": float((out[on_kit] < 0.5).mean()), "median": float(np.median(out[on_kit]))}
    print("[shade]", info)
    return info
