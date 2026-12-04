"""Fits a separately generated garment with sleeves onto a rigged body in the same pose and makes it ready to join it.

usage: blender -b --python fit_garment.py -- '{"garment", "body", "output", "wrists", "cuff_gap", "merge", "fit", "spread", "lining", "triangles", "clearance", "shrink", "frames", "settle", "quality", "fabric", "stiffness", "internal_springs", "internal_reach", "self_collision", "self_distance", "gravity", "anchors", "anchor_stiffness", "anchor_fade", "ignore", "bones", "limits", "weight_blend", "material"}'

"garment" is an image-to-3D garment (GLB or FBX, colour texture on its first material) with both sleeves held out in
the body's T- or A-pose, facing -Y, and "body" the rigged GLB it goes on, standing on the ground facing -Y.

1. The garment's points closer than "merge" metres (0.0001 by default) merge, so the pieces an export splits along
   texture seams become one connected cloth.
2. It is scaled evenly and moved so its sleeve ends (the centres of the vertices within 1% of its width from each side)
   land on the body's wrists less "cuff_gap" metres up each arm (0.01 by default). "wrists" names the body's two wrist
   bones (["mixamorig:LeftHand", "mixamorig:RightHand"] by default), whose heads are the wrists. The garment is reduced toward
   "triangles" (30000 by default).
3. "fit" picks how the garment is fitted to the body: "cloth" (the default) or "push".
   With "push" the garment keeps its modelled shape. It is first centred on the body: the torso moves front to back
   until the body sits midway between the garment's front and back, and each stretch of sleeve moves onto the arm bone
   inside it, the two blending at the shoulders. The torso is then widened where the body is larger: at each height it is
   scaled across and front to back until it encloses the body there, and never narrowed. Each point inside the body, or closer to it than "clearance" metres
   (0.004 by default), then moves out to that distance, carrying the garment around it along over about "spread"
   metres (0.03 by default), so panels stay smooth.
   With "cloth" a cloth simulation fits it: the body is a collider that starts drawn in toward its bones (each body point at
   "shrink" of its distance from the line through its strongest bone, 0.3 by default, so it moves square to the bone) and grows back to full size over "frames" frames
   (30 by default), then holds for "settle" frames (10 by default). The body pushes the cloth out and the cloth stretches
   around it, staying "clearance" metres off its surface (0.004 by default). "quality" is the solver's steps per frame (10
   by default). "fabric" sets how stiff and heavy the cloth is: the name of one of Blender's cloth presets ("Silk",
   "Cotton", "Denim", "Leather", "Rubber"; "Cotton" by default) or its own values ({"mass", "tension", "compression",
   "shear", "bending"}, unnamed ones staying at Blender's defaults). "stiffness" ({"tension", "compression", "shear",
   "bending", "mass"}) overrides single values on top. Bending stiffness sets how thick the cloth acts: low folds into
   small wrinkles, high keeps panels in smooth curves. "internal_springs" (false by default) ties opposite faces of the
   garment's thickness together, so a lining keeps its distance from the shell over it, reaching at most
   "internal_reach" metres across (Blender's default when absent). "self_collision" keeps the garment's own layers apart (true by default)
   at "self_distance" metres (0.002 by default). "gravity" scales the scene's gravity on the cloth (1.0 by default), so the
   garment hangs from the shoulders and the body holds it up. Faces of the body's "ignore" materials (["Hair"] by default)
   do not collide. "anchors" ({"box": [[x, y, z], [x, y, z]], "weight"}, later over earlier) hold the garment where it
   rests on the body, such as the shoulders and a fitted waist: points inside a box are pulled back toward their
   starting place with "weight" (0 to 1), fading to none over "anchor_fade" metres outside the box (0.03 by default),
   at "anchor_stiffness" (1.0 by default). Below a weight of 1 the body can still push them out.
4. With "lining" (true, or {"triangles", "offset", "colour", "material"}), a hollow single-sheet garment gets an inside:
   a copy of the simulated sheet reduced toward "triangles" (10000 by default), moved "offset" metres inward along its
   normals (0.004 by default, deep enough that the coarser copy stays under the sheet) and turned to face the body, on
   its own material named "material" ("Lining" by default) in flat "colour" ([0.02, 0.02, 0.025] by default). Each
   lining point takes the skin weights of the nearest sheet point, so the two move together.
5. Each garment vertex takes the skin weights of the nearest point on the body's surface (the "ignore" materials left
   out). With "bones" only those bones move the garment, and with "limits" ({"box", "bones"}, later over earlier) only
   the listed bones move the vertices inside each box: other weights are dropped and a vertex left with none follows the
   nearest allowed bone, so a collar stays on the chest when the head turns or the arms lower. Each vertex then takes
   the mean weights of the garment within "weight_blend" metres (0 by default), so a shell and its lining move as one,
   and keeps its four strongest bones.

Writes "output" as a GLB with the garment, on one material named "material" ("Garment" by default) that keeps the colour
texture, skinned to the body's armature; the body's preparation script joins it to the body. Prints RESULT with the
fit, including how many garment vertices end more than 2 mm inside the body ("inside_2mm"), how far the "push" fit
moved the torso along Y ("torso_move"), the largest scales its widening used along X and Y ("widened") and how many points it left closer than the clearance ("unmoved").
"""
import ast
import json
import math
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree


def load(path):
    """Imports a GLB or FBX and returns the objects it added."""
    before = set(bpy.data.objects)
    if path.lower().endswith(".fbx"):
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        bpy.ops.import_scene.gltf(filepath=path)
    return [o for o in bpy.data.objects if o not in before]


def read_body(path, ignore):
    """Loads the rigged body at rest and returns its armature, surface points, the triangles outside the `ignore`
    materials, and each point's skin weights ({bone: weight}); the body's meshes are removed. Only meshes skinned to
    the armature count as the body, which leaves out the bone display shape the glTF importer adds."""
    objects = load(path)
    armature = next(o for o in objects if o.type == "ARMATURE")
    for pose_bone in armature.pose.bones:
        pose_bone.matrix_basis.identity()
    bpy.context.view_layer.update()
    points, triangles, weights = [], [], []
    for obj in objects:
        if obj.type != "MESH" or not any(m.type == "ARMATURE" for m in obj.modifiers):
            continue
        depsgraph = bpy.context.evaluated_depsgraph_get()
        evaluated = obj.evaluated_get(depsgraph).to_mesh()
        evaluated.calc_loop_triangles()
        offset = sum(len(p) for p in points)
        names = [m.name if m else "" for m in obj.data.materials]
        triangles.extend([i + offset for i in t.vertices] for t in evaluated.loop_triangles
                         if not names or names[t.material_index] not in ignore)
        groups = {g.index: g.name for g in obj.vertex_groups}
        weights.extend({groups[g.group]: g.weight for g in v.groups if g.weight > 0 and g.group in groups}
                       for v in obj.data.vertices)
        points.append(np.array([obj.matrix_world @ v.co for v in evaluated.vertices]))
        obj.evaluated_get(depsgraph).to_mesh_clear()
    for obj in objects:
        if obj != armature:
            bpy.data.objects.remove(obj, do_unlink=True)
    return armature, np.concatenate(points), np.array(triangles), weights


def bone_segment(armature, name):
    """The world-space head and tail of the armature's bone `name`."""
    bone = armature.data.bones[name]
    return (np.array(armature.matrix_world @ bone.head_local), np.array(armature.matrix_world @ bone.tail_local))


def nearest_on_segment(point, head, tail):
    """The point on the segment from `head` to `tail` closest to `point`."""
    t = np.clip((point - head) @ (tail - head) / max((tail - head) @ (tail - head), 1e-12), 0, 1)
    return head + t * (tail - head)


def load_garment(path, armature):
    """Loads the garment's mesh with its transform applied and removes everything else but the armature."""
    garment = next(o for o in load(path) if o.type == "MESH")
    for obj in [o for o in bpy.data.objects if o not in (garment, armature)]:
        bpy.data.objects.remove(obj, do_unlink=True)
    world = garment.matrix_world.copy()
    garment.parent = None
    garment.matrix_world = world
    bpy.ops.object.select_all(action="DESELECT")
    garment.select_set(True)
    bpy.context.view_layer.objects.active = garment
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return garment


def merge_points(mesh, distance):
    """Merges the mesh's points closer than `distance` metres; returns how many merged away."""
    before = len(mesh.vertices)
    work = bmesh.new()
    work.from_mesh(mesh)
    bmesh.ops.remove_doubles(work, verts=work.verts, dist=distance)
    work.to_mesh(mesh)
    work.free()
    mesh.update()
    return before - len(mesh.vertices)


def add_lining(garment, sheet_points, sheet_weights, names, triangles, offset, colour, name):
    """Joins to the garment a copy of it reduced toward `triangles`, moved `offset` metres inward along its normals and
    turned to face the body, on a new material `name` in flat `colour`. Each copy point takes the weights of the nearest
    of `sheet_points` (rows of `sheet_weights`, columns `names`). Returns the copy's triangle count."""
    lining = garment.copy()
    lining.data = garment.data.copy()
    lining.vertex_groups.clear()
    lining.modifiers.clear()
    bpy.context.scene.collection.objects.link(lining)
    bpy.ops.object.select_all(action="DESELECT")
    lining.select_set(True)
    bpy.context.view_layer.objects.active = lining
    reduce(lining, triangles)
    mesh = lining.data
    mesh.update()
    for vertex in mesh.vertices:
        vertex.co -= vertex.normal * offset
    mesh.flip_normals()
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    bsdf = next(n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (*colour, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.8
    mesh.materials.clear()
    mesh.materials.append(material)
    for polygon in mesh.polygons:
        polygon.material_index = 0
    tree = KDTree(len(sheet_points))
    for i, point in enumerate(sheet_points):
        tree.insert(Vector(point), i)
    tree.balance()
    nearest = np.array([tree.find(vertex.co)[1] for vertex in mesh.vertices])
    lining_triangles = len(mesh.polygons)
    write_weights(lining, sheet_weights[nearest], names)
    bpy.ops.object.select_all(action="DESELECT")
    garment.select_set(True)
    lining.select_set(True)
    bpy.context.view_layer.objects.active = garment
    bpy.ops.object.join()
    return lining_triangles


def reduce(garment, triangles):
    """Decimates the garment toward `triangles` triangles."""
    count = sum(len(p.vertices) - 2 for p in garment.data.polygons)
    decimate = garment.modifiers.new("Decimate", "DECIMATE")
    decimate.ratio = min(1.0, triangles / count)
    decimate.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=decimate.name)


def inside_body(point, surface):
    """Whether `point` lies inside the body: rays in three directions each cross its surface an odd number of times,
    by majority."""
    votes = 0
    for direction in INSIDE_RAYS:
        origin, crossings = Vector(point), 0
        for _ in range(60):
            hit = surface.ray_cast(origin, direction)[0]
            if hit is None:
                break
            crossings += 1
            origin = hit + direction * 1e-5
        votes += crossings % 2
    return votes >= 2


INSIDE_RAYS = [Vector(d).normalized() for d in ((1, 0.3, 0.2), (0.2, -1, 0.3), (-0.3, 0.2, -1))]


def centre_on_body(mesh, armature, wrist_names, body_points, slice_width=0.02):
    """Centres the garment on the body. The torso (between the shoulder joints) moves along Y by the median, over
    horizontal slices, of the distance between the body's and the garment's front-to-back middles. Each slice of sleeve
    along X (outside the shoulder joints and less than half the torso's height tall) moves in Y and Z so the middle of
    its bounds lands on the arm bones; taller slices there are the torso's sides and move with the torso. The moves are averaged over five
    slices along X. Returns the torso's move in metres."""
    co = np.array([v.co for v in mesh.vertices])
    arms = []
    for name in wrist_names:
        fore = armature.data.bones[name].parent
        arms.append([bone_segment(armature, fore.parent.name)[0], bone_segment(armature, fore.name)[0],
                     bone_segment(armature, name)[0]])
    shoulder_x = min(abs(arm[0][0]) for arm in arms)
    top = min(arm[0][2] for arm in arms)
    band = shoulder_x * 0.8
    torso = co[np.abs(co[:, 0]) < band]
    trunk = body_points[np.abs(body_points[:, 0]) < band]
    moves = []
    for low in np.arange(torso[:, 2].min(), top, slice_width):
        cloth = torso[(torso[:, 2] >= low) & (torso[:, 2] < low + slice_width), 1]
        flesh = trunk[(trunk[:, 2] >= low) & (trunk[:, 2] < low + slice_width), 1]
        if len(cloth) > 10 and len(flesh) > 10:
            moves.append((flesh.min() + flesh.max()) / 2 - (cloth.min() + cloth.max()) / 2)
    torso_move = float(np.median(moves)) if moves else 0.0
    torso_height = torso[:, 2].max() - torso[:, 2].min()

    centres = np.arange(co[:, 0].min(), co[:, 0].max() + slice_width, slice_width)
    offsets = np.full((len(centres), 2), np.nan)
    for k, x in enumerate(centres):
        if abs(x) <= shoulder_x:
            offsets[k] = (torso_move, 0.0)
            continue
        inside = co[np.abs(co[:, 0] - x) < slice_width / 2]
        if len(inside) < 10:
            continue
        if inside[:, 2].max() - inside[:, 2].min() > torso_height / 2:
            offsets[k] = (torso_move, 0.0)
            continue
        arm = next(a for a in arms if (a[0][0] > 0) == (x > 0))
        along = sorted(arm, key=lambda joint: joint[0])
        target = [np.interp(x, [j[0] for j in along], [j[axis] for j in along]) for axis in (1, 2)]
        middle = (inside[:, 1:].min(0) + inside[:, 1:].max(0)) / 2
        offsets[k] = np.array(target) - middle
    known = ~np.isnan(offsets[:, 0])
    for axis in (0, 1):
        offsets[:, axis] = np.interp(centres, centres[known], offsets[known, axis])
        padded = np.pad(offsets[:, axis], 2, mode="edge")
        offsets[:, axis] = np.convolve(padded, np.ones(5) / 5, mode="valid")
    co[:, 1] += np.interp(co[:, 0], centres, offsets[:, 0])
    co[:, 2] += np.interp(co[:, 0], centres, offsets[:, 1])
    mesh.vertices.foreach_set("co", co.ravel())
    mesh.update()
    return torso_move


def widen_to_body(mesh, armature, wrist_names, body_points, body_weights, clearance, slice_width=0.02):
    """Widens the garment's torso where the body is larger. In each horizontal slice the garment is scaled along X and
    along Y about the middle of its bounds until its bounds reach `clearance` metres past the body's (the body's points
    that follow no arm bone); it is never narrowed, and only below the shoulder joints, so a collar keeps its size. The scales are averaged over five slices along Z and fade out over
    0.05 m past the shoulder joints, so the sleeves keep their size. Returns the largest X and Y scales."""
    co = np.array([v.co for v in mesh.vertices])
    arm_bones, shoulder_x, top = set(), np.inf, np.inf
    for name in wrist_names:
        upper = armature.data.bones[name].parent.parent
        arm_bones.update([upper.name] + [b.name for b in upper.children_recursive])
        joint = bone_segment(armature, upper.name)[0]
        shoulder_x, top = min(shoulder_x, abs(joint[0])), min(top, joint[2])
    trunk = body_points[[bool(w) and max(w, key=w.get) not in arm_bones for w in body_weights]]
    lows = np.arange(co[:, 2].min(), co[:, 2].max(), slice_width)
    scales, middles, halves = np.ones((len(lows), 2)), np.full((len(lows), 2), np.nan), np.zeros((len(lows), 2))
    slices = []
    for k, low in enumerate(lows):
        cloth = co[(co[:, 2] >= low) & (co[:, 2] < low + slice_width) & (np.abs(co[:, 0]) < shoulder_x + 0.05)]
        flesh = trunk[(trunk[:, 2] >= low) & (trunk[:, 2] < low + slice_width)]
        if len(cloth) < 10:
            continue
        middles[k] = (cloth[:, :2].min(0) + cloth[:, :2].max(0)) / 2
        halves[k] = (cloth[:, :2].max(0) - cloth[:, :2].min(0)) / 2
        if len(flesh) >= 10 and low + slice_width <= top:
            slices.append((k, flesh))
    # A slice through only a hanging detail, such as a zipper pull, is much narrower than the torso and is left out.
    whole = (halves >= 0.6 * np.median(halves[halves[:, 0] > 0], axis=0)).all(1)
    middles[~whole] = np.nan
    for k, flesh in slices:
        if whole[k]:
            scales[k] = np.maximum(1.0, (np.abs(flesh[:, :2] - middles[k]).max(0) + clearance) / halves[k])
    known = ~np.isnan(middles[:, 0])
    for axis in (0, 1):
        middles[:, axis] = np.interp(lows, lows[known], middles[known, axis])
    for axis in (0, 1):
        padded = np.pad(scales[:, axis], 2, mode="edge")
        scales[:, axis] = np.convolve(padded, np.ones(5) / 5, mode="valid")
    heights_ = lows + slice_width / 2
    share = np.clip(1 - (np.abs(co[:, 0]) - shoulder_x) / 0.05, 0, 1)
    for axis in (0, 1):
        scale = 1 + (np.interp(co[:, 2], heights_, scales[:, axis]) - 1) * share
        middle = np.interp(co[:, 2], heights_, middles[:, axis])
        co[:, axis] = middle + (co[:, axis] - middle) * scale
    mesh.vertices.foreach_set("co", co.ravel())
    mesh.update()
    return scales.max(0).round(3).tolist()


def push_out(mesh, surface, clearance, spread, rounds=12):
    """Moves the garment's points that are inside the body, or closer to it than `clearance` metres, out to that
    distance. Each round the moves spread to the connected points over about `spread` metres, by averaging across the
    mesh's edges with the moved points held. Returns the final points and how many points still needed moving after
    the last round."""
    co = np.array([v.co for v in mesh.vertices])
    edges = np.array([e.vertices for e in mesh.edges])
    degree = np.maximum(np.bincount(edges.ravel(), minlength=len(co)), 1)[:, None]
    edge_length = np.linalg.norm(co[edges[:, 0]] - co[edges[:, 1]], axis=1).mean()
    steps = max(1, int(math.ceil((spread / edge_length) ** 2)))
    left = 0
    for round_index in range(rounds + 1):
        need = np.zeros_like(co)
        for i, point in enumerate(co):
            nearest, normal, _, distance = surface.find_nearest(Vector(point))
            if nearest is None:
                continue
            nearest, normal = np.array(nearest), np.array(normal)
            if (point - nearest) @ normal < 0 and inside_body(point, surface):
                need[i] = nearest + normal * clearance - point
            elif 1e-9 < distance < clearance - 0.0005:
                need[i] = nearest + (point - nearest) / distance * clearance - point
        held = np.abs(need).sum(1) > 0
        left = int(held.sum())
        if not left or round_index == rounds:
            break
        move = need.copy()
        for _ in range(steps):
            total = np.zeros_like(move)
            np.add.at(total, edges[:, 0], move[edges[:, 1]])
            np.add.at(total, edges[:, 1], move[edges[:, 0]])
            move = total / degree
            move[held] = need[held]
        co += move
    return co, left


def fit_to_wrists(mesh, wrists, elbows, cuff_gap):
    """Scales and moves the mesh evenly so its sleeve ends land on the wrists, `cuff_gap` metres up each arm; returns
    the scale."""
    co = np.array([v.co for v in mesh.vertices])
    span = co[:, 0].max() - co[:, 0].min()
    ends = []
    for side in (1, -1):
        edge = co[:, 0].max() if side > 0 else co[:, 0].min()
        ends.append(co[np.abs(co[:, 0] - edge) < span * 0.01].mean(0))
    targets = []
    for wrist, elbow in zip(wrists, elbows):
        up_arm = (elbow - wrist) / np.linalg.norm(elbow - wrist)
        targets.append(wrist + up_arm * cuff_gap)
    if (targets[0][0] > 0) != (ends[0][0] > 0):
        targets.reverse()
    scale = np.linalg.norm(targets[0] - targets[1]) / np.linalg.norm(ends[0] - ends[1])
    middle = (ends[0] + ends[1]) / 2
    mesh.transform(Matrix.Translation(tuple((targets[0] + targets[1]) / 2)) @ Matrix.Scale(scale, 4)
                   @ Matrix.Translation(tuple(-middle)))
    return scale


def nearest_on_line(point, head, tail):
    """The point on the line through `head` and `tail` closest to `point`."""
    return head + ((point - head) @ (tail - head)) / max((tail - head) @ (tail - head), 1e-12) * (tail - head)


def make_collider(armature, points, triangles, weights, shrink, frames):
    """A collider of the body's surface whose points start at `shrink` of their distance from the line through their
    strongest bone and reach full size at frame `frames`."""
    segments = {}
    drawn_in = points.copy()
    for i, (point, bones) in enumerate(zip(points, weights)):
        if not bones:
            continue
        name = max(bones, key=bones.get)
        if name not in armature.data.bones:
            continue
        if name not in segments:
            segments[name] = bone_segment(armature, name)
        centre = nearest_on_line(point, *segments[name])
        drawn_in[i] = centre + (point - centre) * shrink
    mesh = bpy.data.meshes.new("Collider")
    mesh.from_pydata(drawn_in.tolist(), [], triangles.tolist())
    collider = bpy.data.objects.new("Collider", mesh)
    bpy.context.scene.collection.objects.link(collider)
    collider.shape_key_add(name="Basis")
    full = collider.shape_key_add(name="Full")
    full.data.foreach_set("co", points.ravel())
    bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
    full.value = 0.0
    full.keyframe_insert("value", frame=1)
    full.value = 1.0
    full.keyframe_insert("value", frame=frames)
    collider.modifiers.new("Collision", "COLLISION")
    collider.collision.thickness_outer = 0.001
    collider.collision.thickness_inner = 0.02
    return collider


def anchor_group(garment, anchors, fade, name="Anchors"):
    """A vertex group on the garment holding each anchor box's weight for the points inside it, fading to none over
    `fade` metres outside it; later boxes override earlier ones. Returns the group, or None without anchors."""
    if not anchors:
        return None
    co = np.array([v.co for v in garment.data.vertices])
    weights = np.zeros(len(co))
    for anchor in anchors:
        low, high = np.array(anchor["box"][0]), np.array(anchor["box"][1])
        outside = np.linalg.norm(np.maximum(low - co, 0) + np.maximum(co - high, 0), axis=1)
        share = np.clip(1 - outside / max(fade, 1e-6), 0, 1)
        reached = share > 0
        weights[reached] = anchor["weight"] * share[reached]
    group = garment.vertex_groups.new(name=name)
    for i in np.where(weights > 0)[0]:
        group.add([int(i)], float(weights[i]), "REPLACE")
    return group


FABRIC_SETTINGS = {"mass": "mass", "tension": "tension_stiffness", "compression": "compression_stiffness",
                   "shear": "shear_stiffness", "bending": "bending_stiffness"}


def fabric_values(fabric):
    """The cloth settings ({setting: value}) of `fabric`: the name of one of Blender's cloth presets, read from its
    preset file, or a dict of FABRIC_SETTINGS keys."""
    if isinstance(fabric, dict):
        return {FABRIC_SETTINGS[key]: value for key, value in fabric.items()}
    for folder in bpy.utils.preset_paths("cloth"):
        path = f"{folder}/{fabric}.py"
        try:
            lines = open(path).read().splitlines()
        except FileNotFoundError:
            continue
        values = {}
        for line in lines:
            if line.startswith("bpy.context.cloth.settings.") and "=" in line:
                name, value = line[len("bpy.context.cloth.settings."):].split("=", 1)
                values[name.strip()] = ast.literal_eval(value.strip())
        return values
    raise ValueError(f"no cloth preset named {fabric}")


def simulate_cloth(garment, frames, settle, clearance, quality, fabric, self_collision, self_distance, gravity,
                   anchors=None, anchor_stiffness=1.0, internal_springs=False, internal_reach=None):
    """Runs the garment as cloth against the collider for `frames` + `settle` frames and returns its final points.
    `fabric` is the cloth's settings ({setting: value}), `anchors` a vertex group of the points held toward their
    starting place at `anchor_stiffness`, and `internal_springs` ties opposite faces of the cloth's thickness together,
    at most `internal_reach` metres apart."""
    scene = bpy.context.scene
    end = frames + settle
    scene.frame_start, scene.frame_end = 1, end
    cloth = garment.modifiers.new("Cloth", "CLOTH")
    settings = cloth.settings
    settings.quality = quality
    settings.effector_weights.gravity = gravity
    for name, value in fabric.items():
        setattr(settings, name, value)
    settings.use_internal_springs = internal_springs
    if internal_springs and internal_reach is not None:
        settings.internal_spring_max_length = internal_reach
    if anchors is not None:
        settings.vertex_group_mass = anchors.name
        settings.pin_stiffness = anchor_stiffness
    cloth.point_cache.frame_start, cloth.point_cache.frame_end = 1, end
    collision = cloth.collision_settings
    collision.use_collision = True
    collision.distance_min = clearance
    collision.use_self_collision = self_collision
    collision.self_distance_min = self_distance
    for frame in range(1, end + 1):
        scene.frame_set(frame)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = garment.evaluated_get(depsgraph).to_mesh()
    points = np.array([v.co for v in evaluated.vertices])
    garment.evaluated_get(depsgraph).to_mesh_clear()
    garment.modifiers.remove(cloth)
    if anchors is not None:
        garment.vertex_groups.remove(anchors)
    return points


def heights(points, surface):
    """Each point's signed distance above the body's surface along the nearest point's normal."""
    result = np.zeros(len(points))
    for i, point in enumerate(points):
        nearest, normal, _, _ = surface.find_nearest(Vector(point))
        if nearest is not None:
            result[i] = float(np.dot(point - np.array(nearest), np.array(normal)))
    return result


def prepare_material(mesh, name):
    """Names the garment's material `name` (renaming another material that has it) and keeps only its colour
    texture."""
    material = mesh.materials[0]
    taken = bpy.data.materials.get(name)
    if taken is not None and taken != material:
        taken.name = "_body_" + taken.name
    material.name = name
    nodes = material.node_tree.nodes
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    colour = bsdf.inputs["Base Color"].links[0].from_node
    for node in [n for n in nodes if n not in (bsdf, colour) and n.type != "OUTPUT_MATERIAL"]:
        nodes.remove(node)
    bsdf.inputs["Metallic"].default_value = 0.0
    bsdf.inputs["Roughness"].default_value = 0.7
    mesh.shade_smooth()
    mesh.set_sharp_from_angle(angle=math.radians(50))


def surface_weights(co, surface, body_points, body_triangles, body_weights, names):
    """Each point's skin weights from the nearest point on the body's surface, blended across that face's corners."""
    column = {name: k for k, name in enumerate(names)}
    weights = np.zeros((len(co), len(names)))
    for i, point in enumerate(co):
        nearest, _, face, _ = surface.find_nearest(Vector(point))
        if nearest is None:
            continue
        a, b, c = body_points[body_triangles[face]]
        v0, v1, v2 = b - a, c - a, np.array(nearest) - a
        d00, d01, d11, d20, d21 = v0 @ v0, v0 @ v1, v1 @ v1, v2 @ v0, v2 @ v1
        denominator = d00 * d11 - d01 * d01
        if abs(denominator) < 1e-12:
            share = np.array([1.0, 0.0, 0.0])
        else:
            w1 = (d11 * d20 - d01 * d21) / denominator
            w2 = (d00 * d21 - d01 * d20) / denominator
            share = np.clip([1 - w1 - w2, w1, w2], 0, 1)
        for corner, amount in zip(body_triangles[face], share):
            for name, weight in body_weights[corner].items():
                weights[i, column[name]] += amount * weight
    return weights


def keep_only(weights, co, rows, bones, names, armature):
    """Drops the weights of bones outside `bones` on `rows`; a row left with none follows the nearest allowed bone."""
    allowed_columns = np.array([name in bones for name in names])
    weights[np.ix_(rows, ~allowed_columns)] = 0.0
    segments = [(names.index(name), *bone_segment(armature, name)) for name in bones
                if name in armature.data.bones and name in names]
    for i in rows[weights[rows].sum(1) <= 1e-9]:
        distances = [(np.linalg.norm(co[i] - nearest_on_segment(co[i], head, tail)), k) for k, head, tail in segments]
        weights[i, min(distances)[1]] = 1.0


def blend_weights(weights, co, radius):
    """Each point's mean weights over the garment within `radius` metres."""
    tree = KDTree(len(co))
    for i, point in enumerate(co):
        tree.insert(Vector(point), i)
    tree.balance()
    blended = np.empty_like(weights)
    for i, point in enumerate(co):
        blended[i] = weights[[index for _, index, _ in tree.find_range(Vector(point), radius)]].mean(0)
    return blended


def write_weights(garment, weights, names, most=4):
    """Keeps each point's `most` strongest bones, normalised, as the garment's vertex groups."""
    strongest = np.argsort(-weights, axis=1)[:, :most]
    kept = np.zeros_like(weights)
    np.put_along_axis(kept, strongest, np.take_along_axis(weights, strongest, 1), 1)
    kept /= np.maximum(kept.sum(1, keepdims=True), 1e-9)
    for k, name in enumerate(names):
        chosen = np.where(kept[:, k] > 1e-4)[0]
        if len(chosen):
            group = garment.vertex_groups.new(name=name)
            for i in chosen:
                group.add([int(i)], float(kept[i, k]), "REPLACE")


def main(job):
    clearance = job.get("clearance", 0.004)
    frames = job.get("frames", 30)
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)

    armature, body_points, body_triangles, body_weights = read_body(job["body"], set(job.get("ignore", ["Hair"])))
    surface = BVHTree.FromPolygons([Vector(p) for p in body_points], body_triangles.tolist())
    wrist_names = job.get("wrists", ["mixamorig:LeftHand", "mixamorig:RightHand"])
    wrists = [bone_segment(armature, name)[0] for name in wrist_names]
    elbows = [bone_segment(armature, armature.data.bones[name].parent.name)[0] for name in wrist_names]

    garment = load_garment(job["garment"], armature)
    mesh = garment.data
    merged = merge_points(mesh, job.get("merge", 0.0001))
    scale = fit_to_wrists(mesh, wrists, elbows, job.get("cuff_gap", 0.01))
    reduce(garment, job.get("triangles", 30000))
    torso_move, unmoved, widened = 0.0, 0, [1.0, 1.0]
    if job.get("fit", "cloth") == "push":
        torso_move = centre_on_body(mesh, armature, wrist_names, body_points[np.unique(body_triangles)])
        used = np.unique(body_triangles)
        widened = widen_to_body(mesh, armature, wrist_names, body_points[used], [body_weights[i] for i in used],
                                clearance)
        co, unmoved = push_out(mesh, surface, clearance, job.get("spread", 0.03))
    else:
        collider = make_collider(armature, body_points, body_triangles, body_weights, job.get("shrink", 0.3), frames)
        anchors = anchor_group(garment, job.get("anchors", []), job.get("anchor_fade", 0.03))
        co = simulate_cloth(garment, frames, job.get("settle", 10), clearance, job.get("quality", 10),
                            {**fabric_values(job.get("fabric", "Cotton")), **fabric_values(job.get("stiffness", {}))},
                            job.get("self_collision", True), job.get("self_distance", 0.002), job.get("gravity", 1.0),
                            anchors, job.get("anchor_stiffness", 1.0), job.get("internal_springs", False),
                            job.get("internal_reach"))
        bpy.data.objects.remove(collider, do_unlink=True)
        bpy.context.scene.frame_set(1)
    mesh.vertices.foreach_set("co", co.ravel())
    mesh.update()

    prepare_material(mesh, job.get("material", "Garment"))

    names = sorted({name for weights in body_weights for name in weights})
    weights = surface_weights(co, surface, body_points, body_triangles, body_weights, names)
    if job.get("bones"):
        keep_only(weights, co, np.arange(len(co)), job["bones"], names, armature)
    for limit in job.get("limits", []):
        low, high = np.array(limit["box"][0]), np.array(limit["box"][1])
        inside = np.where(((co >= low) & (co <= high)).all(1))[0]
        if len(inside):
            keep_only(weights, co, inside, limit["bones"], names, armature)
    if job.get("weight_blend", 0.0) > 0:
        weights = blend_weights(weights, co, job["weight_blend"])
    write_weights(garment, weights, names)
    sheet_triangles = len(mesh.polygons)
    lining_triangles = 0
    lining = {} if job.get("lining") is True else job.get("lining")
    if lining is not None and lining is not False:
        lining_triangles = add_lining(garment, co, weights, names, lining.get("triangles", 10000),
                                      lining.get("offset", 0.004), lining.get("colour", [0.02, 0.02, 0.025]),
                                      lining.get("material", "Lining"))
        mesh = garment.data
    garment.parent = armature
    garment.modifiers.new("Armature", "ARMATURE").object = armature
    bpy.ops.object.select_all(action="DESELECT")
    garment.select_set(True)
    armature.select_set(True)

    above = heights(co, surface)
    inside = [i for i in np.where(above < -0.002)[0] if inside_body(co[i], surface)]
    result = {"scale": round(float(scale), 5), "merged": merged, "triangles": sheet_triangles,
              "lining_triangles": lining_triangles, "torso_move": round(torso_move, 4), "widened": widened, "unmoved": unmoved,
              "inside_2mm": len(inside), "deepest_cm": round(float(-above[inside].min()) * 100, 1) if inside else 0.0,
              "bounds": [co.min(0).round(3).tolist(), co.max(0).round(3).tolist()]}
    print("RESULT", json.dumps(result))
    bpy.ops.export_scene.gltf(filepath=job["output"], use_selection=True, export_format="GLB")


main(json.loads(sys.argv[sys.argv.index("--") + 1]))
