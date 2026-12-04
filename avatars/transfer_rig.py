"""Gives an unrigged character mesh the skeleton and skin weights of a rigged one of the same build, for rig.py's
"keep_skeleton" mode.

usage: blender -b --python transfer_rig.py -- '{"donor", "target", "output", "fit", "detach"}'

"donor" is a rigged GLB or FBX (such as an earlier export of the same character) and "target" the unrigged GLB or FBX;
both stand on the ground facing -Y. The donor is scaled to the target's height and centred on it, bounds to bounds.
"fit" ({bone: {"move": [x, y, z], "scale": s, "rotate": [x, y, z]}}, in metres at the target's size) moves a bone and
everything below it, scales that part about the bone's head and turns it about the head by "rotate" degrees around the
world axes (X, then Y, then Z), so a hand or foot lands in the target's, or a T-posed arm hangs as the target's does; the
donor's mesh follows its bones.
Each target vertex then takes the weights of the nearest point on the donor's surface, at most four, normalised.
"detach" ([bone name prefixes], such as the donor's hair chains) cuts the mesh where faces mostly weighted to those bones
meet faces of any other bone but the chain's own parent, so strands fused to the body where they rest on it swing free.
Thin faces next to a chain's own ("detach_thickness" metres through, 0.015 by default) join it up to "detach_rings"
rings deep (6), so strand tips that lie against the body go with their strands.
Writes "output" as a GLB with the donor's armature and the target's meshes, materials and shape keys.
"""
import json
import math
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree

job = json.loads(sys.argv[sys.argv.index("--") + 1])


def load(path):
    """Imports a file and returns the objects it added, with their parents dropped and transforms applied."""
    before = set(bpy.data.objects)
    if path.lower().endswith(".fbx"):
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        bpy.ops.import_scene.gltf(filepath=path)
    added = [o for o in bpy.data.objects if o not in before]
    for obj in added:
        if obj.animation_data:
            obj.animation_data_clear()
        world = obj.matrix_world.copy()
        obj.parent = None
        obj.matrix_world = world
    return added


def apply_transforms(objects):
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)


def bounds(meshes):
    points = np.concatenate([np.array([obj.matrix_world @ v.co for v in obj.data.vertices]) for obj in meshes])
    return points.min(0), points.max(0)


for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)

donor_objects = load(job["donor"])
armature = max((o for o in donor_objects if o.type == "ARMATURE"), key=lambda o: len(o.data.bones))
# Only meshes the armature deforms are the donor's body; importers also add bone display shapes.
donor_meshes = [o for o in donor_objects if o.type == "MESH" and any(m.type == "ARMATURE" and m.object == armature for m in o.modifiers)]
for obj in donor_objects:
    if obj not in donor_meshes and obj != armature:
        bpy.data.objects.remove(obj, do_unlink=True)
# The target's materials keep their names, which a donor of the same character may share.
for material in {m for obj in donor_meshes for m in obj.data.materials if m}:
    material.name = "_donor " + material.name
for pose_bone in armature.pose.bones:
    pose_bone.custom_shape = None
    pose_bone.matrix_basis.identity()
apply_transforms(donor_meshes + [armature])

target_objects = load(job["target"])
target_meshes = [o for o in target_objects if o.type == "MESH"]
for obj in target_objects:
    if obj not in target_meshes:
        bpy.data.objects.remove(obj, do_unlink=True)
apply_transforms(target_meshes)

donor_low, donor_high = bounds(donor_meshes)
target_low, target_high = bounds(target_meshes)
scale = (target_high[2] - target_low[2]) / (donor_high[2] - donor_low[2])
donor_anchor = np.array([(donor_low[0] + donor_high[0]) / 2, (donor_low[1] + donor_high[1]) / 2, donor_low[2]])
target_anchor = np.array([(target_low[0] + target_high[0]) / 2, (target_low[1] + target_high[1]) / 2, target_low[2]])
placement = Matrix.Translation(Vector(target_anchor)) @ Matrix.Scale(scale, 4) @ Matrix.Translation(Vector(-donor_anchor))
for obj in donor_meshes + [armature]:
    obj.matrix_world = placement @ obj.matrix_world
apply_transforms(donor_meshes + [armature])

# Fitting poses the donor, then keeps that pose as its rest, with the donor's mesh deformed to match.
bpy.context.view_layer.objects.active = armature
bpy.ops.object.mode_set(mode="POSE")
depth = {bone.name: len(bone.parent_recursive) for bone in armature.data.bones}
for name in sorted(job.get("fit", {}), key=lambda n: depth[n]):
    fit = job["fit"][name]
    pose_bone = armature.pose.bones[name]
    head = pose_bone.head.copy()
    turn = Euler([math.radians(v) for v in fit.get("rotate", (0, 0, 0))], "XYZ").to_matrix().to_4x4()
    change = (Matrix.Translation(Vector(fit.get("move", (0, 0, 0)))) @ Matrix.Translation(head)
              @ turn @ Matrix.Scale(fit.get("scale", 1.0), 4) @ Matrix.Translation(-head))
    pose_bone.matrix = change @ pose_bone.matrix
    bpy.context.view_layer.update()
bpy.ops.object.mode_set(mode="OBJECT")
for obj in donor_meshes:
    # The donor's mesh only lends its weights, so its own shape keys go before its pose is applied.
    if obj.data.shape_keys:
        obj.shape_key_clear()
    bpy.context.view_layer.objects.active = obj
    modifier = next(m for m in obj.modifiers if m.type == "ARMATURE" and m.object == armature)
    bpy.ops.object.modifier_apply(modifier=modifier.name)
bpy.context.view_layer.objects.active = armature
bpy.ops.object.mode_set(mode="POSE")
bpy.ops.pose.armature_apply(selected=False)
bpy.ops.object.mode_set(mode="OBJECT")

bpy.ops.object.select_all(action="DESELECT")
for obj in donor_meshes:
    obj.select_set(True)
bpy.context.view_layer.objects.active = donor_meshes[0]
if len(donor_meshes) > 1:
    bpy.ops.object.join()
donor = bpy.context.view_layer.objects.active


def detach(obj):
    """Cuts the mesh where faces of the "detach" bones meet faces of any other bone but their chain's own parent, so a
    strand resting on the body swings free of it. Each cut vertex keeps only its own side's weights. Returns the edge count."""
    prefixes = tuple(job["detach"])
    names = {group.index: group.name for group in obj.vertex_groups}
    loose = {index for index, name in names.items() if name.startswith(prefixes)}
    roots = [bone for bone in armature.data.bones if bone.name.startswith(prefixes) and not (bone.parent and bone.parent.name.startswith(prefixes))]
    held = {index for index, name in names.items() if name in {root.parent.name for root in roots if root.parent}}
    starts = [(root.head_local.copy(), root.length * 1.5) for root in roots]

    def near_root(vertex):
        return any((vertex.co - head).length < reach for head, reach in starts)

    shell = bmesh.new()
    shell.from_mesh(obj.data)
    bmesh.ops.remove_doubles(shell, verts=shell.verts, dist=0.000001)
    shell.faces.ensure_lookup_table()
    deform = shell.verts.layers.deform.verify()

    def share(vertex):
        return sum(weight for group, weight in vertex[deform].items() if group in loose)

    def owner(face):
        totals = {}
        for vertex in face.verts:
            for group, weight in vertex[deform].items():
                if group not in loose:
                    totals[group] = totals.get(group, 0.0) + weight
        return max(totals, key=totals.get) if totals else None

    on_strand = {face: np.mean([share(v) for v in face.verts]) >= 0.5 for face in shell.faces}
    # A strand's tip can lie nearer the donor's body than its strands; thin faces next to the strands join them, a few
    # rings deep, while thick parts (a thigh, the torso) stop the growth.
    tree = BVHTree.FromBMesh(shell)

    def thin(face):
        normal = face.normal
        hit = tree.ray_cast(face.calc_center_median() - normal * 0.0005, -normal, job.get("detach_thickness", 0.015))
        return hit[0] is not None

    # So do faces following the chain's parent well below that bone, as where a strand presses against the shoulders.
    lowest = min((armature.data.bones[names[g]].head_local.z for g in held), default=-np.inf) - 0.03

    def below_parent(face):
        return owner(face) in held and face.calc_center_median().z < lowest

    frontier = [face for face, strand in on_strand.items() if strand]
    for _ in range(job.get("detach_rings", 6)):
        grown = {other for face in frontier for edge in face.edges for other in edge.link_faces
                 if not on_strand[other] and (thin(other) or below_parent(other))}
        for face in grown:
            on_strand[face] = True
        frontier = grown
    edges = [edge for edge in shell.edges if len(edge.link_faces) == 2 and on_strand[edge.link_faces[0]] != on_strand[edge.link_faces[1]]
             and owner(next(f for f in edge.link_faces if not on_strand[f])) not in held]
    split = bmesh.ops.split_edges(shell, edges=edges)
    cut = {v for edge in split["edges"] for v in edge.verts}
    # Besides the cut, a vertex whose faces all lie on one side keeps only that side's weights, unless it hangs mostly
    # from the chain's parent near the chain's start, where the strands join it.
    # Repeated, so weights reach tips several rings from the strand.
    for _ in range(job.get("detach_rings", 6) + 2):
        for vertex in shell.verts:
            faces = vertex.link_faces
            if not faces:
                continue
            sides = {on_strand.get(face, False) for face in faces}
            weights = vertex[deform]
            own = max((g for g in weights.keys() if g not in loose), key=lambda g: weights[g], default=None)
            if vertex not in cut and (len(sides) > 1 or (own in held and near_root(vertex))):
                continue
            strand_side = np.mean([on_strand.get(face, False) for face in faces]) >= 0.5
            keep = {g: w for g, w in vertex[deform].items() if (g in loose) == strand_side}
            if not keep:
                # A corner with none of its side's weights takes its neighbours' on that side.
                for other in {v for face in faces for v in face.verts if v is not vertex}:
                    for g, w in other[deform].items():
                        if (g in loose) == strand_side:
                            keep[g] = keep.get(g, 0.0) + w
            total = sum(keep.values())
            if total <= 0:
                continue
            for group in list(vertex[deform].keys()):
                del vertex[deform][group]
            for group, weight in keep.items():
                vertex[deform][group] = weight / total
    shell.to_mesh(obj.data)
    shell.free()
    obj.data.update()
    return len(edges)


report = {}
for obj in target_meshes:
    for group in list(obj.vertex_groups):
        obj.vertex_groups.remove(group)
    for group in donor.vertex_groups:
        obj.vertex_groups.new(name=group.name)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    donor.select_set(True)
    bpy.context.view_layer.objects.active = donor
    bpy.ops.object.data_transfer(data_type="VGROUP_WEIGHTS", vert_mapping="POLYINTERP_NEAREST", layers_select_src="ALL", layers_select_dst="NAME")
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.vertex_group_limit_total(group_select_mode="ALL", limit=4)
    bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
    for group in list(obj.vertex_groups):
        if not any(group.index in (e.group for e in v.groups) for v in obj.data.vertices):
            obj.vertex_groups.remove(group)
    cut = detach(obj) if job.get("detach") else 0
    unweighted =sum(1 for v in obj.data.vertices if not any(e.weight > 0 for e in v.groups))
    modifier = obj.modifiers.new("Armature", "ARMATURE")
    modifier.object = armature
    obj.parent = armature
    report[obj.name] = {"vertices": len(obj.data.vertices), "groups": len(obj.vertex_groups), "unweighted": unweighted, "detached_edges": cut}
bpy.data.objects.remove(donor, do_unlink=True)

bpy.ops.object.select_all(action="DESELECT")
for obj in target_meshes + [armature]:
    obj.select_set(True)
bpy.context.view_layer.objects.active = armature
bpy.ops.export_scene.gltf(filepath=job["output"], use_selection=True, export_format="GLB", export_skins=True, export_animations=False)
print("RESULT", json.dumps({"scale": round(float(scale), 4), "bones": len(armature.data.bones), "meshes": report}))
