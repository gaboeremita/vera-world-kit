"""Renders a sheet of a character in motion, for checking every clip of a body by eye.

usage: blender -b --python audit.py -- out_dir name posed.glb [posed.glb ...]

Each GLB is a frame posed by pose.mjs. Writes <out_dir>/<name>-full.png and <out_dir>/<name>-upper.png, one row per GLB:
front, side and back views in untextured grey, which shows how the surface bends, and a three-quarter textured view.
The full sheet frames the whole posed body; the upper sheet frames the top half of a standing or sitting body (a lying
one keeps the full frame) from the front, both sides and a textured front three-quarter.
"""
import os
import sys

import bpy
import numpy as np
from mathutils import Vector

args = sys.argv[sys.argv.index("--") + 1:]
out_dir, clip_name, glbs = args[0], args[1], args[2:]
os.makedirs(out_dir, exist_ok=True)
scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.view_settings.view_transform = "Standard"
scene.render.film_transparent = False
TILE = 400
camera = bpy.data.objects.new("_cam", bpy.data.cameras.new("_cam"))
scene.collection.objects.link(camera)
scene.camera = camera
camera.data.type = "ORTHO"
scene.render.resolution_x = scene.render.resolution_y = TILE

# (direction from target to camera, textured)
FULL = [((0, -1, 0), False), ((1, 0, 0), False), ((0, 1, 0), False), ((0.7, -0.7, 0), True)]
UPPER = [((0, -1, 0), False), ((1, 0, 0), False), ((-1, 0, 0), False), ((-0.7, -0.7, 0), True)]


def render(target, direction, size, textured):
    direction = Vector(direction).normalized()
    camera.location = target + direction * 5
    camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    camera.data.ortho_scale = size
    scene.display.shading.color_type = "TEXTURE" if textured else "SINGLE"
    path = os.path.join(out_dir, f"_tile-{clip_name}.png")
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(path)
    pixels = np.array(image.pixels[:], dtype=np.float32).reshape(TILE, TILE, 4)
    bpy.data.images.remove(image)
    return pixels


rows = {"full": [], "upper": []}
for glb in glbs:
    for obj in [o for o in bpy.data.objects if o != camera]:
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.ops.import_scene.gltf(filepath=glb)
    bpy.context.view_layer.update()
    corners = np.array([o.matrix_world @ Vector(c) for o in scene.objects if o.type == "MESH" for c in o.bound_box])
    low, high = corners.min(0), corners.max(0)
    centre = Vector((low + high) / 2)
    extent = float((high - low).max())
    rows["full"].append(np.concatenate([render(centre, d, extent * 1.05, t) for d, t in FULL], 1))
    # Upper body: the top 55% of a standing body; a lying one keeps the full frame.
    height = high[2] - low[2]
    upper = Vector((centre.x, centre.y, high[2] - 0.27 * height)) if height > 1.0 else centre
    size = 0.52 * height if height > 1.0 else extent * 1.05
    rows["upper"].append(np.concatenate([render(upper, d, size, t) for d, t in UPPER], 1))

for kind, tiles in rows.items():
    sheet = np.concatenate(tiles[::-1], 0)
    image = bpy.data.images.new(f"{clip_name}-{kind}", sheet.shape[1], sheet.shape[0], alpha=True)
    image.pixels = sheet.ravel()
    image.filepath_raw = os.path.join(out_dir, f"{clip_name}-{kind}.png")
    image.file_format = "PNG"
    image.save()
    print("SHEET", image.filepath_raw)
