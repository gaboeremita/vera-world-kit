"""Fits a separately generated hair mesh onto a body's head and makes it ready to join that body.

usage: blender -b --python fit_hair.py -- '{"hair", "body", "output", "triangles", "cap", "skull", "skin", "face_clear", "drop", "min_piece", "mannequin", "fill_below_saturation", "fill_rounds", "material"}'

"hair" is an image-to-3D hair model (GLB or FBX, colour texture on its first material) generated on a plain mannequin head,
and "body" the GLB of the body it goes on, standing on the ground facing -Y; the hair must face -Y as well. The mannequin
is found by texture colour ("mannequin": [[r, g, b], distance], near white by default) and its largest connected piece is
taken, so pale strands in the hair stay. The scale makes the widest part of the mannequin's skull top match the body's
("skull" metres down from the top of the body's head, 0.12 by default), and the position moves the mannequin's cap ("cap"
metres, 0.09 by default, which stays above the brows) onto the body's head by nearest points. Hair faces lying on the
mannequin's surface ("skin" metres, 0.0015 by default) are cut-off bits of its skin and go with it, and so are hair faces
on or inside the front of the body's head below the cap ("face_clear" metres, 0.003 by default). The hair follows that
fit, the mannequin is deleted, and the hair is reduced toward "triangles" (40000 by default). "drop" lists boxes
([[x, y, z], [x, y, z]] in the body's metres) whose hair faces are removed, such as locks the model lays over the front of
the shoulders, and pieces of fewer than "min_piece" triangles are removed. Texels of the mannequin's
colour, which Meshy paints onto strands that face the mannequin, are filled from the hair colour around them, and so are
texels less saturated than "fill_below_saturation" when given (for strongly coloured hair, whose pale and grey texels all
come from the mannequin); the texture is saved next to "output" as a PNG. Writes "output" as a GLB with the hair alone, on
one material named "material" ("Hair" by default) that keeps the colour texture. Prints RESULT with the fit and the
triangle count.
"""
import json
import sys

import bpy
import numpy as np
from mathutils import Matrix
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

job = json.loads(sys.argv[sys.argv.index("--") + 1])
cap_depth = job.get("cap", 0.09)
mannequin_colour = job.get("mannequin", [[1.0, 1.0, 1.0], 0.5])


def load(path):
    before = set(bpy.data.objects)
    if path.lower().endswith(".fbx"):
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        bpy.ops.import_scene.gltf(filepath=path)
    added = [o for o in bpy.data.objects if o not in before]
    for obj in added:
        world = obj.matrix_world.copy()
        obj.parent = None
        obj.matrix_world = world
    return added


def positions(obj):
    co = np.empty(len(obj.data.vertices) * 3)
    obj.data.vertices.foreach_get("co", co)
    matrix = np.array(obj.matrix_world)
    return co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]


def tree(points):
    result = KDTree(len(points))
    for index, point in enumerate(points):
        result.insert(point, index)
    result.balance()
    return result


for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)

# Only the body's skinned or plain meshes count; importers also add bone display shapes with no faces worth measuring.
body_meshes = [o for o in load(job["body"]) if o.type == "MESH" and len(o.data.polygons) > 1000]
body_points = np.concatenate([positions(o) for o in body_meshes])
body_vertices, body_faces = [], []
for obj in body_meshes:
    first = sum(len(v) for v in body_vertices)
    body_vertices.append(positions(obj))
    body_faces += [[first + i for i in p.vertices] for p in obj.data.polygons]
body_surface = BVHTree.FromPolygons(np.concatenate(body_vertices).tolist(), body_faces)
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
body_top = body_points[:, 2].max()
head = body_points[body_points[:, 2] > body_top - 0.35]
head = head[np.abs(head[:, 0] - head[head[:, 2] > body_top - 0.02][:, 0].mean()) < 0.15]
body_cap = head[head[:, 2] > body_top - cap_depth]
body_tree = tree(body_cap)

hair = next(o for o in load(job["hair"]) if o.type == "MESH")
for obj in list(bpy.data.objects):
    if obj != hair:
        bpy.data.objects.remove(obj, do_unlink=True)
bpy.ops.object.select_all(action="DESELECT")
hair.select_set(True)
bpy.context.view_layer.objects.active = hair
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
mesh = hair.data

# Texture colour per vertex, averaged over its loops.
material = mesh.materials[0]
texture = next(n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED").inputs["Base Color"].links[0].from_node
width, height = texture.image.size
pixels = np.empty(width * height * 4, dtype=np.float32)
texture.image.pixels.foreach_get(pixels)
pixels = pixels.reshape(height, width, 4)[:, :, :3]
uv = np.empty(len(mesh.loops) * 2)
mesh.uv_layers.active.data.foreach_get("uv", uv)
uv = uv.reshape(-1, 2)
loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
mesh.loops.foreach_get("vertex_index", loop_vertex)
sampled = pixels[np.clip((uv[:, 1] * height).astype(int), 0, height - 1), np.clip((uv[:, 0] * width).astype(int), 0, width - 1)]
colours = np.zeros((len(mesh.vertices), 3))
np.add.at(colours, loop_vertex, sampled)
colours /= np.maximum(np.bincount(loop_vertex, minlength=len(mesh.vertices)), 1)[:, None]
pale = np.linalg.norm(colours - np.array(mannequin_colour[0]), axis=1) <= mannequin_colour[1]

# The mannequin is the largest connected piece of pale faces.
loop_total = np.empty(len(mesh.polygons), dtype=np.int64)
mesh.polygons.foreach_get("loop_total", loop_total)
face_pale = np.add.reduceat(pale[loop_vertex].astype(int), np.concatenate([[0], np.cumsum(loop_total)[:-1]])) == loop_total
vertex_selected = np.zeros(len(mesh.vertices), dtype=bool)
vertex_selected[loop_vertex[np.repeat(face_pale, loop_total)]] = True
mesh.vertices.foreach_set("select", vertex_selected)
edge_vertices = np.empty(len(mesh.edges) * 2, dtype=np.int64)
mesh.edges.foreach_get("vertices", edge_vertices)
mesh.edges.foreach_set("select", vertex_selected[edge_vertices.reshape(-1, 2)].all(1))
mesh.polygons.foreach_set("select", face_pale)
bpy.context.scene.tool_settings.mesh_select_mode = (False, False, True)
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.separate(type="SELECTED")
bpy.ops.object.mode_set(mode="OBJECT")
pieces = [o for o in bpy.data.objects if o != hair and o.type == "MESH"]
bpy.ops.object.select_all(action="DESELECT")
for obj in pieces:
    obj.select_set(True)
bpy.context.view_layer.objects.active = pieces[0]
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.mesh.separate(type="LOOSE")
bpy.ops.object.mode_set(mode="OBJECT")
pieces = [o for o in bpy.data.objects if o != hair and o.type == "MESH"]
mannequin = max(pieces, key=lambda o: len(o.data.vertices))
# The other pale pieces are strands; they go back into the hair.
strands = [o for o in pieces if o != mannequin]
if strands:
    bpy.ops.object.select_all(action="DESELECT")
    for obj in strands:
        obj.select_set(True)
    hair.select_set(True)
    bpy.context.view_layer.objects.active = hair
    bpy.ops.object.join()
mannequin_points = positions(mannequin)

def widest(points, top, depth):
    """The widest left-to-right extent of thin slices through the points from top down to depth below it."""
    widths = [np.ptp(points[np.abs(points[:, 2] - z) < depth / 60][:, 0]) for z in np.linspace(top, top - depth, 30)
              if (np.abs(points[:, 2] - z) < depth / 60).sum() > 3]
    return max(widths)


# The mannequin's back of head is usually buried under the hair, so only its face, top and sides are found. The scale comes
# from the widest part of the skull top ("skull" metres of the body's head, measured over the same share of the
# mannequin's), and the position from matching the found mannequin points onto the body's head one way only.
mannequin_top = mannequin_points[:, 2].max()
skull = job.get("skull", 0.12)
scale = 0.5
for _ in range(10):
    scale = widest(head, body_top, skull) / widest(mannequin_points, mannequin_top, skull / scale)
mannequin_cap = mannequin_points[mannequin_points[:, 2] > mannequin_top - cap_depth / scale]
head_tree = tree(head)
offset = np.array([body_cap[:, 0].mean(), 0.0, body_top]) - scale * np.array([mannequin_cap[:, 0].mean(), 0.0, mannequin_top])
offset[1] = body_cap[:, 1].min() - scale * mannequin_cap[:, 1].min()
sample = mannequin_cap[:: max(1, len(mannequin_cap) // 4000)] * scale
for _ in range(60):
    nearest = np.array([head_tree.find(p + offset)[0] for p in sample])
    step = (nearest - (sample + offset)).mean(0)
    offset = offset + step
    if np.linalg.norm(step) < 1e-5:
        break
gap = np.array([head_tree.find(p + offset)[2] for p in sample])

# Bits of the mannequin's skin cut off from its largest piece, or tinted by the hair's colour at their edges, stay in the
# hair; every hair face lying on the mannequin's surface ("skin" metres, 0.0015 by default) goes with the mannequin.
skin = job.get("skin", 0.0015) / scale
surface = BVHTree.FromObject(mannequin, bpy.context.evaluated_depsgraph_get())
hair_points = positions(hair)
on_skin = np.array([surface.find_nearest(p, skin)[0] is not None for p in hair_points])
loop_total = np.empty(len(mesh.polygons), dtype=np.int64)
mesh.polygons.foreach_get("loop_total", loop_total)
loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
mesh.loops.foreach_get("vertex_index", loop_vertex)
face_on_skin = np.add.reduceat(on_skin[loop_vertex].astype(int), np.concatenate([[0], np.cumsum(loop_total)[:-1]])) == loop_total
bpy.data.objects.remove(mannequin, do_unlink=True)
mesh.vertices.foreach_set("select", np.zeros(len(mesh.vertices), dtype=bool))
mesh.edges.foreach_set("select", np.zeros(len(mesh.edges), dtype=bool))
mesh.polygons.foreach_set("select", face_on_skin)
bpy.context.view_layer.objects.active = hair
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.delete(type="FACE")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.mesh.delete_loose()
bpy.ops.object.mode_set(mode="OBJECT")

mesh.transform(Matrix.Translation(offset) @ Matrix.Scale(scale, 4))

# Below the brows, nothing of the hair lies on the front of the face; faces there within "face_clear" metres of the body
# (0.003 by default) or inside it are more cut-off mannequin skin.
face_clear = job.get("face_clear", 0.003)
head_centre_y = head[:, 1].mean()
hair_points = positions(hair)
in_face = (hair_points[:, 1] < head_centre_y) & (hair_points[:, 2] < body_top - cap_depth) & (hair_points[:, 2] > body_top - 0.35)
on_face = np.zeros(len(hair_points), dtype=bool)
for index in np.nonzero(in_face)[0]:
    location, normal, _, distance = body_surface.find_nearest(hair_points[index], 0.05)
    if location is not None and (distance < face_clear or (hair_points[index] - np.array(location)) @ np.array(normal) < 0):
        on_face[index] = True
loop_total = np.empty(len(mesh.polygons), dtype=np.int64)
mesh.polygons.foreach_get("loop_total", loop_total)
loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
mesh.loops.foreach_get("vertex_index", loop_vertex)
face_on_face = np.add.reduceat(on_face[loop_vertex].astype(int), np.concatenate([[0], np.cumsum(loop_total)[:-1]])) == loop_total
mesh.vertices.foreach_set("select", np.zeros(len(mesh.vertices), dtype=bool))
mesh.edges.foreach_set("select", np.zeros(len(mesh.edges), dtype=bool))
mesh.polygons.foreach_set("select", face_on_face)
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.delete(type="FACE")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.mesh.delete_loose()
bpy.ops.object.mode_set(mode="OBJECT")
for obj in list(bpy.data.objects):
    if obj != hair:
        bpy.data.objects.remove(obj, do_unlink=True)

bpy.ops.object.select_all(action="DESELECT")
hair.select_set(True)
bpy.context.view_layer.objects.active = hair
target = job.get("triangles", 40000)
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.mesh.quads_convert_to_tris()
bpy.ops.object.mode_set(mode="OBJECT")
if len(mesh.polygons) > target:
    decimate = hair.modifiers.new("Decimate", "DECIMATE")
    decimate.ratio = target / len(mesh.polygons)
    decimate.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=decimate.name)

# "drop" boxes ([[low], [high]] in the body's metres) remove the hair faces inside them, such as locks a model lays over the
# front of the shoulders. Image-to-3D hair is one fused piece, so whole strands can't be picked out.
dropped_faces = 0
if job.get("drop"):
    points = positions(hair)
    inside = np.zeros(len(points), dtype=bool)
    for low, high in job["drop"]:
        inside |= np.all((points > np.array(low)) & (points < np.array(high)), axis=1)
    loop_total = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("loop_total", loop_total)
    loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("vertex_index", loop_vertex)
    face_inside = np.add.reduceat(inside[loop_vertex].astype(int), np.concatenate([[0], np.cumsum(loop_total)[:-1]])) > 0
    dropped_faces = int(face_inside.sum())
    mesh.vertices.foreach_set("select", np.zeros(len(mesh.vertices), dtype=bool))
    mesh.edges.foreach_set("select", np.zeros(len(mesh.edges), dtype=bool))
    mesh.polygons.foreach_set("select", face_inside)
    bpy.context.scene.tool_settings.mesh_select_mode = (False, False, True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.delete(type="FACE")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.delete_loose()
    bpy.ops.object.mode_set(mode="OBJECT")

# Pieces of fewer than "min_piece" triangles (joined through shared positions, since texture seams split vertices) are
# removed: fragments the reduction leaves floating, which no spring chain can move sensibly.
small_faces = 0
if job.get("min_piece"):
    _, place = np.unique(np.round(positions(hair), 5), axis=0, return_inverse=True)
    place = place.ravel()
    parent = np.arange(place.max() + 1)

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("vertex_index", loop_vertex)
    loop_start = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("loop_start", loop_start)
    for a, b, c in place[loop_vertex].reshape(-1, 3):
        root = find(a)
        for other in (b, c):
            other_root = find(other)
            if other_root != root:
                parent[other_root] = root
    face_piece = np.array([find(place[loop_vertex[start]]) for start in loop_start])
    pieces, piece_of_face, piece_size = np.unique(face_piece, return_inverse=True, return_counts=True)
    small = piece_size[piece_of_face] < job["min_piece"]
    small_faces = int(small.sum())
    mesh.vertices.foreach_set("select", np.zeros(len(mesh.vertices), dtype=bool))
    mesh.edges.foreach_set("select", np.zeros(len(mesh.edges), dtype=bool))
    mesh.polygons.foreach_set("select", small)
    bpy.context.scene.tool_settings.mesh_select_mode = (False, False, True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.delete(type="FACE")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.delete_loose()
    bpy.ops.object.mode_set(mode="OBJECT")
# Meshy paints the mannequin's colour onto the undersides of strands that face it; those texels take the colour of the hair
# around them, spread inward a texel per round, and any still unreached take the hair's median colour.
fill = np.linalg.norm(pixels - np.array(mannequin_colour[0]), axis=2) <= mannequin_colour[1]
if "fill_below_saturation" in job:
    brightest = pixels.max(2)
    fill |= (brightest - pixels.min(2)) / np.maximum(brightest, 1e-6) < job["fill_below_saturation"]
filled = pixels.copy()
known = ~fill
for _ in range(job.get("fill_rounds", 48)):
    total = np.zeros_like(filled)
    count = np.zeros(known.shape)
    for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        total += np.roll(filled * known[:, :, None], (dy, dx), axis=(0, 1))
        count += np.roll(known, (dy, dx), axis=(0, 1))
    reached = ~known & (count > 0)
    if not reached.any():
        break
    filled[reached] = total[reached] / count[reached][:, None]
    known = known | reached
filled[~known] = np.median(pixels[~fill], axis=0)
rgba = np.concatenate([filled, np.ones(filled.shape[:2] + (1,), dtype=np.float32)], axis=2)
# The importer packs the source texture, so the filled one is a new image saved beside the output.
image = bpy.data.images.new(material.name + "_filled", width, height)
image.pixels.foreach_set(rgba.ravel())
image.filepath_raw = job["output"].rsplit(".", 1)[0] + ".png"
image.file_format = "PNG"
image.save()
texture.image = image
mesh.materials.clear()
mesh.materials.append(material)
material.name = job.get("material", "Hair")
nodes = material.node_tree.nodes
bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
colour = bsdf.inputs["Base Color"].links[0].from_node
for node in [n for n in nodes if n not in (bsdf, colour) and n.type != "OUTPUT_MATERIAL"]:
    nodes.remove(node)
bsdf.inputs["Metallic"].default_value = 0.0
bsdf.inputs["Roughness"].default_value = 0.8
mesh.shade_smooth()

bpy.ops.export_scene.gltf(filepath=job["output"], use_selection=True, export_format="GLB")
low, high = positions(hair).min(0), positions(hair).max(0)
print("RESULT " + json.dumps({"skin_faces": int(face_on_skin.sum()), "filled_texels": int(fill.sum()), "face_faces": int(face_on_face.sum()), "dropped_faces": dropped_faces, "small_faces": small_faces, "scale": round(float(scale), 5), "offset": [round(float(v), 4) for v in offset], "cap_gap_mm": {"mean": round(float(gap.mean() * 1000), 1), "p95": round(float(np.percentile(gap, 95) * 1000), 1)}, "triangles": len(mesh.polygons), "bounds": [low.round(3).tolist(), high.round(3).tolist()]}))
