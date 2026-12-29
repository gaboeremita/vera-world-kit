"""Renders a character from fixed views under even light, for checking a repair or a rig by eye.

usage: blender -b [file.blend] --python shots.py -- out_dir shot[,shot...] [--solid | --app-light] [--load file.glb|file.vrm]

Without --load it renders the scene as it is, so it can follow other scripts on the same command line. Views are sized
from the tallest visible mesh, standing on the ground facing -Y: front, back, side, threeq, face, faceside,
faceprofile, torso, hips, hipsback, legs. --solid renders untextured grey, which shows the geometry under the paint.
--app-light lights it as the app's world scene does (no reflections, no cast shadows), so surfaces look as they will there.
Each shot is written as <out_dir>/<shot>.png.
"""
import math
import os
import sys

import bpy
from mathutils import Vector

# (camera position, target, orthographic width), as fractions of the character's height; then (width, height) pixels.
SHOTS = {
    "front": ((0, -4, 0.5), (0, 0, 0.5), 1.08, (700, 1100)),
    "back": ((0, 4, 0.5), (0, 0, 0.5), 1.08, (700, 1100)),
    "side": ((4, 0, 0.5), (0, 0, 0.5), 1.08, (700, 1100)),
    "threeq": ((2.8, -2.8, 0.5), (0, 0, 0.5), 1.08, (700, 1100)),
    "face": ((0, -1, 0.905), (0, 0, 0.905), 0.16, (900, 900)),
    "faceside": ((0.75, -0.75, 0.905), (0, 0, 0.905), 0.16, (900, 900)),
    "faceprofile": ((1, 0, 0.905), (0, 0, 0.905), 0.16, (900, 900)),
    "torso": ((0, -2, 0.7), (0, 0, 0.7), 0.4, (900, 900)),
    "hips": ((0, -2, 0.45), (0, 0, 0.45), 0.3, (1000, 800)),
    "hipsback": ((0, 2, 0.45), (0, 0, 0.45), 0.3, (1000, 800)),
    "legs": ((0, -2, 0.27), (0, 0, 0.27), 0.55, (700, 1000)),
}

args = sys.argv[sys.argv.index("--") + 1:]
out_dir, shots = args[0], args[1].split(",")
solid = "--solid" in args
app_light = "--app-light" in args
os.makedirs(out_dir, exist_ok=True)
scene = bpy.context.scene

if "--load" in args:
    path = args[args.index("--load") + 1]
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    if path.lower().endswith(".vrm"):
        bpy.ops.import_scene.vrm(filepath=path)
    else:
        bpy.ops.import_scene.gltf(filepath=path)
    bpy.context.view_layer.update()

meshes = [o for o in scene.objects if o.type == "MESH" and o.visible_get()]
height = max((o.matrix_world @ Vector(corner)).z for o in meshes for corner in o.bound_box)

if solid:
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "SINGLE"
elif app_light:
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 64
else:
    for engine in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        try:
            scene.render.engine = engine
            break
        except TypeError:
            pass
scene.world = scene.world or bpy.data.worlds.new("World")
scene.world.use_nodes = True
background = next(n for n in scene.world.node_tree.nodes if n.type == "BACKGROUND")
background.inputs[0].default_value = (0.55, 0.55, 0.57, 1)
background.inputs[1].default_value = 0.9
scene.view_settings.view_transform = "Standard"
lights = (("_shot_key", (55, 0, -30), 3.0), ("_shot_fill", (60, 0, 150), 1.2))
if app_light:
    # The world scene's light: an ambient light of 0.7, which only lights diffuse surfaces (there is no environment map
    # to reflect), and a directional light of 2 from three's (4, 8, 4); then ACES tone mapping, as react-three-fiber does.
    background.inputs[0].default_value = (1, 1, 1, 1)
    background.inputs[1].default_value = 0.7 / math.pi
    scene.world.cycles_visibility.glossy = False
    lights = (("_shot_key", (math.degrees(math.atan2(math.hypot(4, 4), 8)), 0, 45), 2.0),)
    for transform in ("ACES 1.3", "ACES 2.0", "Filmic"):
        try:
            scene.view_settings.view_transform = transform
            break
        except TypeError:
            pass

for obj in [o for o in scene.objects if o.name.startswith("_shot")]:
    bpy.data.objects.remove(obj, do_unlink=True)
for name, rotation, energy in lights:
    light = bpy.data.objects.new(name, bpy.data.lights.new(name, "SUN"))
    light.data.energy = energy
    light.data.use_shadow = not app_light
    light.rotation_euler = [math.radians(a) for a in rotation]
    scene.collection.objects.link(light)
camera = bpy.data.objects.new("_shot_camera", bpy.data.cameras.new("_shot_camera"))
scene.collection.objects.link(camera)
scene.camera = camera
camera.data.type = "ORTHO"

for shot in shots:
    position, target, width, (pixels_x, pixels_y) = SHOTS[shot]
    position, target = Vector(position) * height, Vector(target) * height
    camera.location = position
    camera.rotation_euler = (target - position).to_track_quat("-Z", "Y").to_euler()
    camera.data.ortho_scale = width * height
    scene.render.resolution_x, scene.render.resolution_y = pixels_x, pixels_y
    scene.render.filepath = os.path.join(out_dir, f"{shot}.png")
    bpy.ops.render.render(write_still=True)
    print("SHOT", scene.render.filepath)
