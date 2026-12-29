"""Renders one region of a posed character from several sides, for a close look at a joint or a fold.

usage: blender -b --python closeup.py -- out.png posed.glb height_fraction width view[,view...] [--texture]

The camera aims at the middle of the posed body's bounds, at height_fraction of their height, with an orthographic
width of width metres. Views are front, back, left, right, below, above, fl, fr, bl and br (front-left and so on). The
views are written side by side into out.png, in untextured grey unless --texture is given.
"""
import os
import sys

import bpy
import numpy as np
from mathutils import Vector

args = sys.argv[sys.argv.index("--") + 1:]
out, glb, fz, size, views = args[0], args[1], float(args[2]), float(args[3]), args[4].split(",")
textured = "--texture" in args
DIRS = {"front": (0, -1, 0), "back": (0, 1, 0), "left": (1, 0, 0), "right": (-1, 0, 0), "below": (0, -0.3, -1),
        "fl": (0.7, -0.7, 0), "fr": (-0.7, -0.7, 0), "bl": (0.7, 0.7, 0), "br": (-0.7, 0.7, 0), "above": (0, -0.3, 1)}
scene = bpy.context.scene
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
bpy.ops.import_scene.gltf(filepath=glb)
scene.render.engine = "BLENDER_WORKBENCH"
scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "TEXTURE" if textured else "SINGLE"
scene.view_settings.view_transform = "Standard"
TILE = 700
scene.render.resolution_x = scene.render.resolution_y = TILE
camera = bpy.data.objects.new("_cam", bpy.data.cameras.new("_cam"))
scene.collection.objects.link(camera)
scene.camera = camera
camera.data.type = "ORTHO"
camera.data.ortho_scale = size
corners = np.array([o.matrix_world @ Vector(c) for o in scene.objects if o.type == "MESH" for c in o.bound_box])
low, high = corners.min(0), corners.max(0)
target = Vector(((low[0] + high[0]) / 2, (low[1] + high[1]) / 2, low[2] + fz * (high[2] - low[2])))
tiles = []
for view in views:
    direction = Vector(DIRS[view]).normalized()
    camera.location = target + direction * 5
    camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    path = out + f".{view}.png"
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(path)
    tiles.append(np.array(image.pixels[:], dtype=np.float32).reshape(TILE, TILE, 4))
    bpy.data.images.remove(image)
    os.remove(path)
sheet = np.concatenate(tiles, 1)
image = bpy.data.images.new("sheet", sheet.shape[1], sheet.shape[0], alpha=True)
image.pixels = sheet.ravel()
image.filepath_raw = out
image.file_format = "PNG"
image.save()
print("CLOSEUP", out)
