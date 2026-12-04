"""Fits a separately generated pair of glasses onto a body's face and makes them ready to join that body.

usage: blender -b --python fit_glasses.py -- '{"glasses", "output", "eyes", "width", "gap", "tilt", "triangles", "lens", "lens_front", "lens_colour", "material", "lens_material", "body", "seat_gap", "ignore", "front_squash"}'

"glasses" is an image-to-3D glasses model (GLB or FBX, colour texture on its first material) facing -Y with the temples
running back along +Y. The lenses are found by texture colour: faces less saturated than "lens"[0] and brighter than
"lens"[1] ([0.35, 0.4] by default) within "lens_front" metres of the frame's front after fitting (0.03 by default, which
leaves out grey hinges on the temples), plus front faces most of whose neighbours are lenses, such as printing on them.
The glasses are scaled so the frame is "width" metres wide, tilted "tilt" degrees about X (positive tips the lower rims
toward the face), and moved so the lenses' centre lies on "eyes" ([x, y, z] in the body's metres: the point between the
pupils on the face's surface) less "gap" metres toward the front (0.012 by default). The lens texels, and the pale
texels next to them, are repainted in "lens_colour" ([r, g, b], [0.25, 0.45, 0.95] by default) keeping their light and
shade; the texture is saved next to "output" as a PNG. The glasses are reduced toward "triangles" (8000 by default).
Writes "output" as a GLB with the glasses alone, the frame on a material named "material" ("Glasses" by default) and
the lenses on "lens_material" ("Lens" by default), both on the repainted texture, for a body's MToon settings to make
the lenses see-through. With "body" (the GLB the glasses go on) they then slide straight back until the nearest part
of the frame's front, usually the nose pads, is "seat_gap" metres from the face (0.002 by default; faces of the body's
"ignore" materials, ["Hair"] by default, left out), and RESULT reports the slide and each lens's distance from the face
behind its centre. Prints RESULT with the fit.
"""
import json
import math
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

job = json.loads(sys.argv[sys.argv.index("--") + 1])
lens_saturation, lens_brightness = job.get("lens", [0.35, 0.4])
lens_front = job.get("lens_front", 0.03)
lens_colour = np.array(job.get("lens_colour", [0.25, 0.45, 0.95]))
gap = job.get("gap", 0.012)
eyes = np.array(job["eyes"])
LENS_GROW = 16

for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
if job["glasses"].lower().endswith(".fbx"):
    bpy.ops.import_scene.fbx(filepath=job["glasses"])
else:
    bpy.ops.import_scene.gltf(filepath=job["glasses"])
glasses = next(o for o in bpy.data.objects if o.type == "MESH")
for obj in [o for o in bpy.data.objects if o != glasses]:
    bpy.data.objects.remove(obj, do_unlink=True)
world = glasses.matrix_world.copy()
glasses.parent = None
glasses.matrix_world = world
bpy.ops.object.select_all(action="DESELECT")
glasses.select_set(True)
bpy.context.view_layer.objects.active = glasses
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
mesh = glasses.data
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.mesh.quads_convert_to_tris()
bpy.ops.object.mode_set(mode="OBJECT")

co = np.array([v.co for v in mesh.vertices])
low, high = co.min(0), co.max(0)
scale = job["width"] / (high[0] - low[0])
mesh.transform(Matrix.Scale(scale, 4) @ Matrix.Translation(-(low + high) / 2))
mesh.transform(Matrix.Rotation(math.radians(job.get("tilt", 0.0)), 4, "X"))

material = mesh.materials[0]
nodes = material.node_tree.nodes
bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
colour_node = bsdf.inputs["Base Color"].links[0].from_node
for node in [n for n in nodes if n not in (bsdf, colour_node) and n.type != "OUTPUT_MATERIAL"]:
    nodes.remove(node)
bsdf.inputs["Metallic"].default_value = 0.0
bsdf.inputs["Roughness"].default_value = 0.5
image = colour_node.image
width, height = image.size
pixels = np.array(image.pixels[:], dtype=np.float32).reshape(height, width, -1)

count = len(mesh.polygons)
loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
mesh.loops.foreach_get("vertex_index", loop_vertex)
corners = loop_vertex.reshape(-1, 3)
uv = np.empty(len(mesh.loops) * 2, dtype=np.float32)
mesh.uv_layers[0].data.foreach_get("uv", uv)
uv = uv.reshape(-1, 3, 2)
co = np.array([v.co for v in mesh.vertices])
centre = co[corners].mean(1)
sample = uv.mean(1)
rows = (np.clip(sample[:, 1], 0, 1) * (height - 1)).astype(int)
columns = (np.clip(sample[:, 0], 0, 1) * (width - 1)).astype(int)
face_colour = pixels[rows, columns, :3]
brightest = face_colour.max(1)
saturation = (brightest - face_colour.min(1)) / np.maximum(brightest, 1e-6)
front = centre[:, 1] < co[:, 1].min() + lens_front
lens = front & (saturation < lens_saturation) & (brightest > lens_brightness)
# Faces among lens faces are lens too, such as those on printing over the lens: each face takes the share of lens faces
# around it (sharing a vertex), five times over, and the front faces with more than half are lenses.
vertex_count = np.maximum(np.bincount(corners.ravel(), minlength=len(co)), 1)
share = lens.astype(float)
for _ in range(5):
    per_vertex = np.bincount(corners.ravel(), np.repeat(share, 3), minlength=len(co)) / vertex_count
    share = per_vertex[corners].mean(1)
lens = front & (lens | (share > 0.5))
# Image-to-3D frames come out deep, the lenses held well off the face by long nose pads. With "front_squash" the front
# (the "lens_front" metres from the frame's front back, pads included) is pressed to that share of its depth and the
# temples move up behind it, so the lenses sit closer to the eyes.
squash = job.get("front_squash", 1.0)
if squash < 1.0:
    forward = co[:, 1].min()
    inside = co[:, 1] < forward + lens_front
    co[:, 1] = np.where(inside, forward + (co[:, 1] - forward) * squash, co[:, 1] - lens_front * (1 - squash))
    mesh.vertices.foreach_set("co", co.ravel())
    mesh.update()
    centre = co[corners].mean(1)
lens_centre = centre[lens].mean(0)
mesh.transform(Matrix.Translation(tuple(eyes - lens_centre - np.array([0.0, gap, 0.0]))))

# Lens texels: every texel inside a lens face's UV triangle, rasterised on a grid of the texture's size.
mask = np.zeros((height, width), dtype=bool)
for triangle in uv[lens]:
    points = triangle * np.array([width - 1, height - 1])
    left, bottom = np.floor(points.min(0)).astype(int)
    right, top = np.ceil(points.max(0)).astype(int)
    xs, ys = np.meshgrid(np.arange(left, right + 1), np.arange(bottom, top + 1))
    grid = np.stack([xs.ravel(), ys.ravel()], 1).astype(float)
    a, b, c = points
    denominator = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
    if abs(denominator) < 1e-9:
        continue
    w1 = ((b[1] - c[1]) * (grid[:, 0] - c[0]) + (c[0] - b[0]) * (grid[:, 1] - c[1])) / denominator
    w2 = ((c[1] - a[1]) * (grid[:, 0] - c[0]) + (a[0] - c[0]) * (grid[:, 1] - c[1])) / denominator
    inside = (w1 >= -0.02) & (w2 >= -0.02) & (1 - w1 - w2 >= -0.02)
    chosen = grid[inside].astype(int)
    chosen = chosen[(chosen[:, 0] >= 0) & (chosen[:, 0] < width) & (chosen[:, 1] >= 0) & (chosen[:, 1] < height)]
    mask[chosen[:, 1], chosen[:, 0]] = True
# Pale texels next to the lens faces' texels are lens too, so collapsing faces later cannot bring unpainted texels in.
grown = mask.copy()
for _ in range(LENS_GROW):
    step = grown.copy()
    step[1:] |= grown[:-1]
    step[:-1] |= grown[1:]
    step[:, 1:] |= grown[:, :-1]
    step[:, :-1] |= grown[:, 1:]
    grown = step
texel_brightest = pixels[..., :3].max(2)
texel_saturation = (texel_brightest - pixels[..., :3].min(2)) / np.maximum(texel_brightest, 1e-6)
mask |= grown & (texel_saturation < lens_saturation) & (texel_brightest > lens_brightness)
brightness = pixels[..., :3] @ np.array([0.3, 0.59, 0.11])
shade = brightness / max(np.median(brightness[mask]), 1e-6)
pixels[mask, :3] = np.clip(lens_colour[None, :] * shade[mask][:, None], 0.0, 1.0)
# A new image: the export writes a packed image's original bytes, not its edited pixels.
repainted = bpy.data.images.new(job.get("material", "Glasses"), width, height, alpha=True)
if pixels.shape[2] == 3:
    pixels = np.concatenate([pixels, np.ones((height, width, 1), dtype=np.float32)], 2)
repainted.pixels = np.ascontiguousarray(pixels).ravel()
repainted.filepath_raw = job["output"].rsplit(".", 1)[0] + ".png"
repainted.file_format = "PNG"
repainted.save()
colour_node.image = repainted

material.name = job.get("material", "Glasses")
lens_material = material.copy()
lens_material.name = job.get("lens_material", "Lens")
mesh.materials.append(lens_material)
mesh.polygons.foreach_set("material_index", lens.astype(np.int64))
mesh.update()

decimate = glasses.modifiers.new("Decimate", "DECIMATE")
decimate.ratio = min(1.0, job.get("triangles", 8000) / count)
decimate.use_collapse_triangulate = True
bpy.ops.object.modifier_apply(modifier=decimate.name)
mesh.shade_smooth()
mesh.set_sharp_from_angle(angle=math.radians(40))

# Seating: with "body" given, the glasses slide straight back until the nearest part of the frame's front (the nose
# pads, or a rim on a cheek) is "seat_gap" metres from the body's surface, so they rest on the face. Faces of the
# body's "ignore" materials (["Hair"] by default) are left out, so bangs over the brow do not hold them off.
seated = {}
if job.get("body"):
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=job["body"])
    body_objects = [o for o in bpy.data.objects if o not in before]
    ignore = set(job.get("ignore", ["Hair"]))
    points, triangles = [], []
    for obj in body_objects:
        if obj.type != "MESH":
            continue
        names = [m.name if m else "" for m in obj.data.materials]
        obj.data.calc_loop_triangles()
        offset = len(points)
        points.extend(obj.matrix_world @ v.co for v in obj.data.vertices)
        triangles.extend([i + offset for i in t.vertices] for t in obj.data.loop_triangles
                         if not names or names[t.material_index] not in ignore)
    face_tree = BVHTree.FromPolygons(points, triangles)
    co = np.array([v.co for v in mesh.vertices])
    front_part = co[co[:, 1] < co[:, 1].min() + lens_front]
    reaches = [face_tree.ray_cast(Vector(p), Vector((0.0, 1.0, 0.0)), 0.1)[3] for p in front_part]
    reaches = [r for r in reaches if r is not None]
    if reaches:
        slide = min(reaches) - job.get("seat_gap", 0.002)
        mesh.transform(Matrix.Translation((0.0, slide, 0.0)))
        seated["slide"] = round(slide, 4)
    co = np.array([v.co for v in mesh.vertices])
    material_index = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("material_index", material_index)
    lens_points = np.array([p.center for p in mesh.polygons])[material_index == 1]
    middle_x = (co[:, 0].min() + co[:, 0].max()) / 2
    sides = (("lens_to_face_left", lens_points[:, 0] > middle_x), ("lens_to_face_right", lens_points[:, 0] <= middle_x))
    for side, chosen in sides:
        centre = lens_points[chosen].mean(0)
        hit = face_tree.ray_cast(Vector(centre), Vector((0.0, 1.0, 0.0)), 0.2)[3]
        seated[side] = None if hit is None else round(hit, 4)
    for obj in body_objects:
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.ops.object.select_all(action="DESELECT")
    glasses.select_set(True)

fitted = np.array([v.co for v in mesh.vertices])
result = {"scale": round(float(scale), 5), "triangles": len(mesh.polygons), "lens_faces": int(lens.sum()),
          "lens_texels": int(mask.sum()), "bounds": [fitted.min(0).round(3).tolist(), fitted.max(0).round(3).tolist()],
          **seated}
print("RESULT", json.dumps(result))
bpy.ops.export_scene.gltf(filepath=job["output"], use_selection=True, export_format="GLB")
