"""Rigs a fused character mesh (one textured shell with no skeleton, as image-to-3D generators make) into a GLB for convert.py.

Pass the job as JSON after "--": {"source", "target", "height", "keep_skeleton", "cull", "triangles", "reduce", "max_edge", "atlas", "atlas_margin", "detach", "proxy_skip", "joints", "limits", "chains"}.
The source is a GLB or FBX. With "keep_skeleton" the source's own armature and skin weights are kept (an auto-rigged
export, such as a Mixamo-named skeleton) and only the chains are added; "joints" then does not apply.
The mesh must stand in a T- or A-pose facing -Y. It is scaled to "height" and stood on the ground at the origin. "cull"
({"directions", "rings", "see_through": [material names]}, or true for the defaults) first removes faces no ray from them
escapes in any of "directions" directions, keeping "rings" rings of faces around every visible one; faces of "see_through"
materials (parts that swing away, such as hair) hide nothing, so the body under them stays. The mesh is then reduced toward
"triangles", collapsing only faces of the "reduce" materials when that list is given, after which edges longer than "max_edge" metres are split so limbs can bend. "atlas" ({material: pixels}) gives each named material
its own square textures of that size, laid out afresh with "atlas_margin" (UV units) between islands and its colour,
roughness and other textures baked across, so one part's colour no longer bleeds into the next at a distance. Faces of the "detach" materials are cut loose from the faces around them, so
a strand fused to an arm swings free; they and the "proxy_skip" materials (an inner copy of a surface, such as a head
core) are left out of the voxel copy that body weights are solved on. Joints are estimated from the mesh; "joints" ({bone: [x, y, z]}, in metres after
scaling) overrides any of them; an arm whose four joints or a leg whose five joints are all given is not searched for, and a given "head" or
"neck_01" also spaces the spine and collarbones.
Each "limits" entry ({"region", "falloff", "bones", "nearest", "connected", "colour", "strongest", "joint_blend", "smooth"}) lets only the listed bones move the body
vertices inside the region (with "connected", only those joined to that point through the region; with "colour", only those
of that texture colour, as for chains; with "strongest", only those the bones it lists move by more than half), softened over "falloff" metres, for places bone heat spreads a bone too far (an arm into the chest under a wide
sleeve); with "nearest" the vertices there follow the listed bones nearest them, ignoring bone heat. With "joint_blend"
(metres) the two listed bones, a parent and its child, share the vertices by how far past the child's head each lies,
blending over that distance either side, for a joint whose source weights blend so widely it bends as an arc. With
"smooth" (metres, and no "bones") each vertex in the region takes the mean weights of every vertex within that distance,
so stacked layers of clothing move together. "strongest" fades a vertex in as the listed bones' share of it rises from
half to four fifths. Later entries apply over earlier ones.
Bones are named as in mpfb_bones.json. Each chain is {"name", "parent", "bones", "region", "falloff", "colour", "material", "connected", "exclude", "points"}:
"region" is {"box": [min, max]}, {"sphere": [centre, radius]} or {"capsule": [a, b, radius]}, softened over "falloff" metres;
"colour" ([[r, g, b], distance]) keeps only vertices whose texture colour lies within that distance; "material" ([names])
keeps only vertices whose faces mostly use one of those materials; "connected" ([x, y, z]) keeps only vertices joined
through the region's own edges to the region vertex nearest that point, so a body part the region also covers stays
with the body when the strand only touches it; "exclude" ([regions]) drops vertices inside any of those regions, each softened
over its own "falloff" (default 0.02) and, with its own "connected" point, only those joined to it, so a ribbon chain
leaves the leg skin it hangs against alone; the bones run through
"points" when given, otherwise along the region from its end nearest the parent. Chain bones are named <name>_01, <name>_02, ...
and own the region's vertices, blending into the parent over the first half of the first bone. A "rigid" chain gives every
one of its vertices wholly to its first bone, so a separate piece (a halo, a floating crystal) turns about that bone's head.
"""
import json
import math
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

job = json.loads(sys.argv[sys.argv.index("--") + 1])
keep_skeleton = job.get("keep_skeleton", False)

for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
if job["source"].lower().endswith(".fbx"):
    bpy.ops.import_scene.fbx(filepath=job["source"])
else:
    bpy.ops.import_scene.gltf(filepath=job["source"])
armature = max((o for o in bpy.data.objects if o.type == "ARMATURE"), key=lambda o: len(o.data.bones)) if keep_skeleton else None
meshes = [o for o in bpy.data.objects if o.type == "MESH"]
if armature:
    # Only meshes the armature deforms are the body; the glTF importer also adds bone display shapes.
    meshes = [o for o in meshes if any(m.type == "ARMATURE" and m.object == armature for m in o.modifiers)]
    for pose_bone in armature.pose.bones:
        pose_bone.custom_shape = None
    for obj in bpy.data.objects:
        if obj.animation_data:
            obj.animation_data_clear()
    for pose_bone in armature.pose.bones:
        pose_bone.matrix_basis.identity()
    armature.data.pose_position = "REST"
# Parents about to be removed would take their transforms with them, so every kept object is unparented in place first.
for obj in meshes + ([armature] if armature else []):
    world = obj.matrix_world.copy()
    obj.parent = None
    obj.matrix_world = world
for obj in list(bpy.data.objects):
    if obj not in meshes and obj != armature:
        bpy.data.objects.remove(obj, do_unlink=True)
bpy.ops.object.select_all(action="DESELECT")
for obj in meshes:
    obj.select_set(True)
bpy.context.view_layer.objects.active = meshes[0]
if len(meshes) > 1:
    bpy.ops.object.join()
body = bpy.context.view_layer.objects.active
body.name = "Body"
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
if armature:
    bpy.ops.object.select_all(action="DESELECT")
    armature.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)


def vertices(obj):
    co = np.empty(len(obj.data.vertices) * 3, dtype=np.float64)
    obj.data.vertices.foreach_get("co", co)
    return co.reshape(-1, 3)


points = vertices(body)
low, high = points.min(0), points.max(0)
scale = job["height"] / (high[2] - low[2])
# The body is centred on the ground without its "detach" parts, so long hair swept back does not move it off the origin.
detach_indices = [i for i, m in enumerate(body.data.materials) if m and m.name in job.get("detach", [])]
fixed = np.ones(len(points), dtype=bool)
for polygon in body.data.polygons:
    if polygon.material_index in detach_indices:
        fixed[list(polygon.vertices)] = False
centre_low, centre_high = points[fixed].min(0), points[fixed].max(0)
offset = np.array([(centre_low[0] + centre_high[0]) / 2, (centre_low[1] + centre_high[1]) / 2, low[2]])
placement = np.diag([scale, scale, scale, 1.0]) @ np.block([[np.eye(3), -offset[:, None]], [np.zeros((1, 3)), np.ones((1, 1))]])
body.data.transform(Matrix(placement.tolist()), shape_keys=True)
body.data.update()
if armature:
    armature.matrix_world = Matrix(placement.tolist())
    bpy.ops.object.select_all(action="DESELECT")
    armature.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

culled = 0
# Weights are solved on a solid voxel copy, which needs the whole closed shell, so it is made from the mesh before culling.
whole = body.data.copy()
if job.get("cull"):
    cull = job["cull"] if isinstance(job["cull"], dict) else {}
    count = cull.get("directions", 48)
    index = np.arange(count) + 0.5
    polar, turn = np.arccos(1 - 2 * index / count), np.pi * (1 + 5 ** 0.5) * index
    directions = [Vector(d) for d in np.stack([np.cos(turn) * np.sin(polar), np.sin(turn) * np.sin(polar), np.cos(polar)], 1)]
    see_through = {i for i, m in enumerate(body.data.materials) if m and m.name in cull.get("see_through", [])}
    shell = bmesh.new()
    shell.from_mesh(body.data)
    shell.faces.ensure_lookup_table()
    everything = BVHTree.FromBMesh(shell)
    solid = bmesh.new()
    solid.from_mesh(body.data)
    bmesh.ops.delete(solid, geom=[f for f in solid.faces if f.material_index in see_through], context="FACES_ONLY")
    without_see_through = BVHTree.FromBMesh(solid)
    solid.free()
    visible = np.zeros(len(shell.faces), dtype=bool)
    for face in shell.faces:
        tree = everything if face.material_index in see_through else without_see_through
        middle, normal = face.calc_center_median(), face.normal
        visible[face.index] = any(tree.ray_cast(middle + d * 0.0005, d, 3.0)[0] is None
                                  for d in sorted(directions, key=lambda d: -abs(d.dot(normal))))
    # A face whose centre is hidden can still show at its edges.
    for _ in range(cull.get("rings", 2)):
        grown = visible.copy()
        for face in shell.faces:
            if not visible[face.index] and any(visible[other.index] for vertex in face.verts for other in vertex.link_faces):
                grown[face.index] = True
        visible = grown
    hidden = [face for face in shell.faces if not visible[face.index]]
    culled = len(hidden)
    bmesh.ops.delete(shell, geom=hidden, context="FACES_ONLY")
    shell.to_mesh(body.data)
    shell.free()
    body.data.update()

triangles = job.get("triangles")
if triangles and len(body.data.polygons) > triangles:
    decimate = body.modifiers.new("Decimate", "DECIMATE")
    decimate.ratio = triangles / len(body.data.polygons)
    decimate.use_collapse_triangulate = True
    if "reduce" in job:
        # Only the listed materials are collapsed; layered clothing tears when reduced, so it can be left whole.
        reduced = [i for i, m in enumerate(body.data.materials) if m and m.name in job["reduce"]]
        group = body.vertex_groups.new(name="_reduce")
        group.add(sorted({v for p in body.data.polygons if p.material_index in reduced for v in p.vertices}), 1.0, "REPLACE")
        decimate.vertex_group = group.name
    with bpy.context.temp_override(object=body, active_object=body):
        bpy.ops.object.modifier_apply(modifier=decimate.name)
    if "_reduce" in body.vertex_groups:
        body.vertex_groups.remove(body.vertex_groups["_reduce"])
    # Collapsing stretches smooth limbs into long slivers that cannot bend, so long edges are split again.
    longest = job.get("max_edge", 0.03 * job["height"] / 1.65)
    split = bmesh.new()
    split.from_mesh(body.data)
    for _ in range(6):
        long_edges = [e for e in split.edges if e.calc_length() > longest]
        if not long_edges:
            break
        bmesh.ops.subdivide_edges(split, edges=long_edges, cuts=1, use_grid_fill=False)
        bmesh.ops.triangulate(split, faces=[f for f in split.faces if len(f.verts) > 3])
    split.to_mesh(body.data)
    split.free()
    body.data.validate()
    # The source's custom normals no longer match the reduced surface.
    bpy.ops.object.select_all(action="DESELECT")
    body.select_set(True)
    bpy.context.view_layer.objects.active = body
    bpy.ops.mesh.customdata_custom_splitnormals_clear()
    body.data.shade_smooth()
    # Texture islands are separate pieces, so copies of a vertex at one position share their averaged normal and the
    # shading runs across island borders instead of breaking into facets.
    _, same_place = np.unique(np.round(vertices(body), 5), axis=0, return_inverse=True)
    same_place = same_place.ravel()
    normals = np.empty(len(body.data.vertices) * 3)
    body.data.vertices.foreach_get("normal", normals)
    shared = np.zeros((same_place.max() + 1, 3))
    np.add.at(shared, same_place, normals.reshape(-1, 3))
    shared = shared[same_place]
    body.data.normals_split_custom_set_from_vertices(shared / np.maximum(np.linalg.norm(shared, axis=1, keepdims=True), 1e-9))


def base_colour_node(material):
    bsdf = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    links = bsdf.inputs["Base Color"].links if bsdf else []
    return bsdf, (links[0].from_node if links and links[0].from_node.type == "TEX_IMAGE" else None)


def fill_gaps(image):
    """Paints the texels a bake left empty (alpha 0) with the colour of the painted texels nearest them, by averaging
    down a pyramid of halved copies and filling back up, so the gaps between islands match their islands at every
    mip level instead of bleeding black into them."""
    width, height = image.size
    pixels = np.array(image.pixels[:], dtype=np.float32).reshape(height, width, 4)
    levels = [(pixels[..., :3] * (pixels[..., 3:] > 0.5), (pixels[..., 3] > 0.5).astype(np.float32))]
    while min(levels[-1][1].shape) > 1:
        colour, weight = levels[-1]
        h, w = weight.shape[0] // 2 * 2, weight.shape[1] // 2 * 2
        colour = colour[:h, :w].reshape(h // 2, 2, w // 2, 2, 3).sum((1, 3))
        weight = weight[:h, :w].reshape(h // 2, 2, w // 2, 2).sum((1, 3))
        levels.append((colour, weight))
    filled = levels[-1][0] / np.maximum(levels[-1][1], 1e-6)[..., None]
    for colour, weight in reversed(levels[:-1]):
        up = np.repeat(np.repeat(filled, 2, 0), 2, 1)
        up = np.pad(up, ((0, weight.shape[0] - up.shape[0]), (0, weight.shape[1] - up.shape[1]), (0, 0)), mode="edge")
        filled = np.where(weight[..., None] > 0, colour / np.maximum(weight, 1e-6)[..., None], up)
    pixels[..., :3] = np.where(pixels[..., 3:] > 0.5, pixels[..., :3], filled)
    pixels[..., 3] = 1.0
    image.pixels = pixels.ravel()


def bsdf_textures(material):
    """The image nodes the material's BSDF reads directly or through a Separate Color node, its base colour first."""
    bsdf, colour_node = base_colour_node(material)
    found = [colour_node]
    for socket in bsdf.inputs:
        if not socket.links:
            continue
        node = socket.links[0].from_node
        if node.type == "SEPARATE_COLOR" and node.inputs[0].links:
            node = node.inputs[0].links[0].from_node
        if node.type == "TEX_IMAGE" and node.image and node not in found:
            found.append(node)
    return found


if job.get("atlas"):
    # Generated textures pack islands edge to edge, so at a distance (smaller mip levels) one part's colour bleeds into
    # the next: hair red into clothes. Each listed material gets its own images, laid out afresh with gaps between
    # islands, and its old colour, roughness and other textures are baked across.
    sizes = job["atlas"]
    mesh = body.data
    # Every triangle of a generated mesh is its own loose piece, which would lay out as tens of thousands of tiny
    # islands, mostly gap. Copies of a vertex at one position are merged first so neighbouring faces form real islands.
    # Merging recomputes the normals, so custom ones are put back afterwards.
    custom_normals = None
    if mesh.has_custom_normals:
        custom_normals = np.empty(len(mesh.loops) * 3, dtype=np.float32)
        mesh.corner_normals.foreach_get("vector", custom_normals)
    # Copies whose skin weights differ, such as a strand cut loose where it rests on the body, stay apart.
    welded = bmesh.new()
    welded.from_mesh(mesh)
    named = [i for i, m in enumerate(mesh.materials) if m and m.name in sizes]
    deform = welded.verts.layers.deform.active
    doubles = bmesh.ops.find_doubles(welded, verts=list({v for f in welded.faces if f.material_index in named for v in f.verts}), dist=0.00001)["targetmap"]
    if deform is not None:
        doubles = {v: target for v, target in doubles.items()
                   if set(v[deform].keys()) == set(target[deform].keys()) and all(abs(v[deform][g] - target[deform][g]) < 0.01 for g in v[deform].keys())}
    bmesh.ops.weld_verts(welded, targetmap=doubles)
    welded.to_mesh(mesh)
    welded.free()
    # Welding drops triangles whose corners land on one point, so the saved normals only fit while no face was lost;
    # otherwise the welded copies already share one vertex and its averaged normal shades across the old seams.
    if custom_normals is not None and len(custom_normals) == len(mesh.loops) * 3:
        mesh.normals_split_custom_set(custom_normals.reshape(-1, 3))
    elif custom_normals is not None:
        vertex_normals = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("normal", vertex_normals)
        mesh.normals_split_custom_set_from_vertices(vertex_normals.reshape(-1, 3))
        print(f"atlas weld dropped {len(custom_normals) // 3 - len(mesh.loops)} corners; normals taken from the welded vertices")
    source_uv = mesh.uv_layers[0].name
    target_uv = mesh.uv_layers.new(name="_atlas")
    old_uv = np.empty(len(mesh.loops) * 2, dtype=np.float32)
    mesh.uv_layers[source_uv].data.foreach_get("uv", old_uv)
    target_uv.data.foreach_set("uv", old_uv)
    mesh.uv_layers.active = target_uv
    polygon_material = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("material_index", polygon_material)
    listed = [i for i, m in enumerate(mesh.materials) if m and m.name in sizes and base_colour_node(m)[1]]
    bpy.ops.object.select_all(action="DESELECT")
    body.select_set(True)
    bpy.context.view_layer.objects.active = body
    for index in listed:
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_mode(type="FACE")
        bpy.ops.mesh.select_all(action="DESELECT")
        body.active_material_index = index
        bpy.ops.object.material_slot_select()
        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=job.get("atlas_margin", 0.004), scale_to_bounds=True)
        bpy.ops.object.mode_set(mode="OBJECT")
    originals = list(mesh.materials)
    textures = {index: bsdf_textures(originals[index]) for index in listed}
    baked = {index: [] for index in listed}
    scene = bpy.context.scene
    engine = scene.render.engine
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    scene.render.bake.margin = job.get("atlas_bleed", 8)
    # One bake per texture slot: the base colours first, then each material's next texture.
    for layer in range(max(len(found) for found in textures.values())):
        for index, material in enumerate(originals):
            bake_material = bpy.data.materials.new("_atlas_bake")
            bake_material.use_nodes = True
            nodes, links = bake_material.node_tree.nodes, bake_material.node_tree.links
            nodes.clear()
            emission = nodes.new("ShaderNodeEmission")
            links.new(emission.outputs["Emission"], nodes.new("ShaderNodeOutputMaterial").inputs["Surface"])
            target = nodes.new("ShaderNodeTexImage")
            if index in listed and layer < len(textures[index]):
                source = nodes.new("ShaderNodeTexImage")
                source.image = textures[index][layer].image
                coordinates = nodes.new("ShaderNodeUVMap")
                coordinates.uv_map = source_uv
                links.new(coordinates.outputs["UV"], source.inputs["Vector"])
                links.new(source.outputs["Color"], emission.inputs["Color"])
                size = sizes[material.name]
                image = bpy.data.images.new(f"{material.name}_atlas_{layer}", size, size, alpha=True)
                image.colorspace_settings.name = source.image.colorspace_settings.name
                image.generated_color = (0.0, 0.0, 0.0, 0.0)
                baked[index].append(image)
                target.image = image
            else:
                target.image = bpy.data.images.new("_atlas_throwaway", 16, 16)
            nodes.active = target
            mesh.materials[index] = bake_material
        bpy.ops.object.bake(type="EMIT")
    scene.render.engine = engine
    for index, material in enumerate(originals):
        mesh.materials[index] = material
    for index in listed:
        for node, image in zip(textures[index], baked[index]):
            fill_gaps(image)
            node.image = image
    # The listed faces' new layout replaces their old one, so the mesh keeps a single UV map.
    new_uv = np.empty(len(mesh.loops) * 2, dtype=np.float32)
    # Edit mode reallocates UV layers, so the layer is looked up again rather than kept from before.
    mesh.uv_layers["_atlas"].data.foreach_get("uv", new_uv)
    loop_total = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("loop_total", loop_total)
    moved = np.repeat(np.isin(polygon_material, listed), loop_total)
    merged_uv = np.where(np.repeat(moved, 2), new_uv, old_uv)
    mesh.uv_layers[source_uv].data.foreach_set("uv", merged_uv)
    mesh.uv_layers.remove(mesh.uv_layers["_atlas"])
    mesh.uv_layers.active = mesh.uv_layers[source_uv]

detached = [i for i, m in enumerate(body.data.materials) if m and m.name in job.get("detach", [])]
if detached:
    # Each detached material is cut loose from the faces around it, so a strand fused to an arm swings with its chain
    # instead of stretching between the two.
    loose = bmesh.new()
    loose.from_mesh(body.data)
    for material_index in detached:
        bmesh.ops.split(loose, geom=[f for f in loose.faces if f.material_index == material_index], use_only_faces=True)
    loose.to_mesh(body.data)
    loose.free()
    body.data.update()

V = vertices(body)
H = job["height"]


def slice_at(z, half=0.005, mask=None):
    keep = np.abs(V[:, 2] - z) < half
    return V[keep if mask is None else keep & mask]


def crotch_height():
    """Highest point where a ray from the front at x = 0 passes between the legs instead of hitting the pelvis."""
    tree = BVHTree.FromObject(body, bpy.context.evaluated_depsgraph_get())
    pelvis_front = slice_at(0.55 * H, 0.01, mask=np.abs(V[:, 0]) < 0.05 * H)[:, 1].min(initial=0.0)
    for z in np.arange(0.6 * H, 0.3 * H, -0.003):
        hit = tree.ray_cast(Vector((0.0, -2.0, z)), Vector((0.0, 1.0, 0.0)))[0]
        if hit is None or hit.y > pelvis_front + 0.06 * H:
            return z
    return 0.47 * H


def arm_axis(side):
    arm = V[(side * V[:, 0] > 0.22 * H) & (V[:, 2] > 0.5 * H)]
    centre = arm.mean(0)
    direction = np.linalg.svd(arm - centre, full_matrices=False)[2][0]
    if direction[0] * side < 0:
        direction = -direction
    return arm, centre, direction


def centre_near(pts, origin, direction, distance, width=0.01):
    along = (pts - origin) @ direction
    near = pts[np.abs(along - distance) < width]
    return near.mean(0) if len(near) else origin + direction * distance


def estimate_leg(side, tag, crotch, hip_z, knee_z, ankle_z, joints):
    """Places one standing leg's joints from slices of the mesh on its side of the body."""
    leg = (side * V[:, 0] > 0.005) & (side * V[:, 0] < 0.16 * H)
    thigh_slice = slice_at((crotch + knee_z) / 2, 0.01, mask=leg)
    hip = np.array([np.median(thigh_slice[:, 0]), np.median(thigh_slice[:, 1]), hip_z])
    knee = np.median(slice_at(knee_z, 0.01, mask=leg), 0)
    ankle = np.median(slice_at(ankle_z, 0.01, mask=leg), 0)
    foot = V[leg & (V[:, 2] < 0.04 * H)]
    toe = foot[np.argmin(foot[:, 1])]
    toe = np.array([ankle[0], toe[1], 0.015 * H])
    ball = ankle + 0.72 * (toe - ankle)
    ball[2] = 0.015 * H
    joints[f"thigh_{tag}"], joints[f"calf_{tag}"], joints[f"foot_{tag}"] = hip, knee, ankle
    joints[f"ball_{tag}"], joints[f"toe_{tag}"] = ball, toe


def estimate():
    joints = {}
    crotch = crotch_height()
    hip_z = crotch + 0.05 * H
    ankle_z = 0.048 * H
    knee_z = ankle_z + 0.5 * (hip_z - ankle_z)
    for side, tag in ((1, "l"), (-1, "r")):
        # A leg the job places itself is not searched for, so legs that are bent, crossed or hidden under cloth still rig.
        leg_joints = [f"{bone}_{tag}" for bone in ("thigh", "calf", "foot", "ball", "toe")]
        if all(name in job.get("joints", {}) for name in leg_joints):
            for name in leg_joints:
                joints[name] = np.array(job["joints"][name], dtype=float)
        else:
            estimate_leg(side, tag, crotch, hip_z, knee_z, ankle_z, joints)

        # An arm the job places itself is not searched for, so arms held too close to the body to be found still rig.
        arm_joints = [f"{bone}_{tag}" for bone in ("upperarm", "lowerarm", "hand", "fingertip")]
        if all(name in job.get("joints", {}) for name in arm_joints):
            for name in arm_joints:
                joints[name] = np.array(job["joints"][name], dtype=float)
            continue
        arm, centre, direction = arm_axis(side)
        reach = (arm - centre) @ direction
        tip = centre + direction * reach.max()
        shoulder_along = (side * 0.1 * H - centre[0]) / direction[0]
        shoulder = centre + direction * shoulder_along
        wrist_along = reach.max() - 0.105 * H
        elbow_along = shoulder_along + 0.56 * (wrist_along - shoulder_along)
        joints[f"upperarm_{tag}"] = shoulder
        joints[f"lowerarm_{tag}"] = centre_near(arm, centre, direction, elbow_along)
        joints[f"hand_{tag}"] = centre_near(arm, centre, direction, wrist_along)
        joints[f"fingertip_{tag}"] = tip - direction * 0.01 * H

    pelvis = (joints["thigh_l"] + joints["thigh_r"]) / 2
    shoulders = (joints["upperarm_l"] + joints["upperarm_r"]) / 2
    profile = V[np.abs(V[:, 0]) < 0.015 * H]
    heights = np.arange(shoulders[2] - 0.02 * H, shoulders[2] + 0.15 * H, 0.004)
    front = np.array([profile[np.abs(profile[:, 2] - z) < 0.004, 1].min(initial=np.inf) for z in heights])
    searched = np.where((heights < shoulders[2] + 0.06 * H) & np.isfinite(front), front, -np.inf)
    neck_index = int(np.argmax(searched))
    chin_index = next((i for i in range(neck_index, len(heights)) if front[i] < front[neck_index] - 0.02 * H), neck_index)
    head = np.array([0.0, shoulders[1] + 0.01 * H, heights[chin_index] - 0.005 * H])
    neck = np.array([0.0, shoulders[1], min(shoulders[2], head[2] - 0.04 * H)])
    # A head or neck the job places itself also places the spine and collarbones spaced from it.
    head = np.array(job.get("joints", {}).get("head", head), dtype=float)
    neck = np.array(job.get("joints", {}).get("neck_01", neck), dtype=float)
    top = np.array([0.0, head[1], V[np.abs(V[:, 0]) < 0.05 * H, 2].max()])
    joints["pelvis"] = np.array([0.0, pelvis[1], pelvis[2]])
    for index, name in enumerate(("spine_01", "spine_02", "spine_03")):
        t = (index + 1) / 4
        joints[name] = joints["pelvis"] * (1 - t) + neck * t
    joints["neck_01"], joints["head"], joints["head_top"] = neck, head, top
    for side, tag in ((1, "l"), (-1, "r")):
        joints[f"clavicle_{tag}"] = np.array([side * 0.015 * H, neck[1], neck[2] - 0.01 * H])
    return joints


WEIGHT_VOXEL_STEPS = (1.0, 1.25, 1.6, 2.0, 2.5, 3.2)
weight_voxel = None

if keep_skeleton:
    joints = {}
    names = [group.name for group in body.vertex_groups]
    weights = np.zeros((len(V), len(names)))
    for vertex in body.data.vertices:
        for element in vertex.groups:
            weights[vertex.index, element.group] = element.weight
else:
    joints = estimate()
    for name, position in job.get("joints", {}).items():
        joints[name] = np.array(position, dtype=float)

    BONES = [("pelvis", "pelvis", "spine_01", None), ("spine_01", "spine_01", "spine_02", "pelvis"), ("spine_02", "spine_02", "spine_03", "spine_01"),
             ("spine_03", "spine_03", "neck_01", "spine_02"), ("neck_01", "neck_01", "head", "spine_03"), ("head", "head", "head_top", "neck_01")]
    for tag in ("l", "r"):
        BONES += [(f"clavicle_{tag}", f"clavicle_{tag}", f"upperarm_{tag}", "spine_03"), (f"upperarm_{tag}", f"upperarm_{tag}", f"lowerarm_{tag}", f"clavicle_{tag}"),
                  (f"lowerarm_{tag}", f"lowerarm_{tag}", f"hand_{tag}", f"upperarm_{tag}"), (f"hand_{tag}", f"hand_{tag}", f"fingertip_{tag}", f"lowerarm_{tag}"),
                  (f"thigh_{tag}", f"thigh_{tag}", f"calf_{tag}", "pelvis"), (f"calf_{tag}", f"calf_{tag}", f"foot_{tag}", f"thigh_{tag}"),
                  (f"foot_{tag}", f"foot_{tag}", f"ball_{tag}", f"calf_{tag}"), (f"ball_{tag}", f"ball_{tag}", f"toe_{tag}", f"foot_{tag}")]

    armature = bpy.data.objects.new("Armature", bpy.data.armatures.new("Armature"))
    bpy.context.scene.collection.objects.link(armature)
    bpy.ops.object.select_all(action="DESELECT")
    armature.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    edit = armature.data.edit_bones
    for name, head, tail, parent in BONES:
        bone = edit.new(name)
        bone.head, bone.tail = Vector(joints[head]), Vector(joints[tail])
        bone.roll = 0.0
    for name, head, tail, parent in BONES:
        if parent:
            edit[name].parent = edit[parent]
    bpy.ops.object.mode_set(mode="OBJECT")

    # Bone heat finds no solution on open, self-intersecting shells or on loose pieces, so weights are solved on the largest
    # piece of a watertight voxel copy and transferred to every vertex by proximity.
    # Blender applies no modifier to a mesh with shape keys, so the body's expressions are set aside until its weights are in.
    shape_keys = []
    if body.data.shape_keys:
        for key in body.data.shape_keys.key_blocks:
            co = np.empty(len(body.data.vertices) * 3, dtype=np.float32)
            key.data.foreach_get("co", co)
            shape_keys.append((key.name, co))
        body.shape_key_clear()
    # Bone heat succeeds or fails on small changes to the voxel copy, so a solve that leaves a bone without weights is
    # tried again on coarser copies, and the finest copy that leaves the fewest bones without weights is kept.
    best = None
    for coarseness in WEIGHT_VOXEL_STEPS:
        proxy = body.copy()
        proxy.data = whole.copy()
        proxy.name = "WeightProxy"
        bpy.context.scene.collection.objects.link(proxy)
        if proxy.data.shape_keys:
            proxy.shape_key_clear()
        # Detached pieces float apart from the body and get their weights from their chains, and a "proxy_skip" material (an
        # inner copy of a surface) takes its weights from the surface around it; inside the voxel copy either makes bone heat
        # fail for every bone.
        floating = [i for i, m in enumerate(proxy.data.materials) if m and m.name in job.get("detach", []) + job.get("proxy_skip", [])]
        if floating:
            trimmed = bmesh.new()
            trimmed.from_mesh(proxy.data)
            bmesh.ops.delete(trimmed, geom=[f for f in trimmed.faces if f.material_index in floating], context="FACES")
            trimmed.to_mesh(proxy.data)
            trimmed.free()
        remesh = proxy.modifiers.new("Remesh", "REMESH")
        remesh.mode = "VOXEL"
        remesh.voxel_size = 0.008 * H / 1.65 * coarseness
        bpy.ops.object.select_all(action="DESELECT")
        proxy.select_set(True)
        bpy.context.view_layer.objects.active = proxy
        bpy.ops.object.modifier_apply(modifier=remesh.name)
        pieces = bmesh.new()
        pieces.from_mesh(proxy.data)
        pieces.verts.ensure_lookup_table()
        label = np.full(len(pieces.verts), -1)
        for start in pieces.verts:
            if label[start.index] >= 0:
                continue
            label[start.index] = start.index
            stack = [start]
            while stack:
                vertex = stack.pop()
                for edge in vertex.link_edges:
                    other = edge.other_vert(vertex)
                    if label[other.index] < 0:
                        label[other.index] = start.index
                        stack.append(other)
        largest = np.bincount(label).argmax()
        bmesh.ops.delete(pieces, geom=[v for v in pieces.verts if label[v.index] != largest], context="VERTS")
        pieces.to_mesh(proxy.data)
        pieces.free()
        armature.select_set(True)
        bpy.context.view_layer.objects.active = armature
        bpy.ops.object.parent_set(type="ARMATURE_AUTO")
        weighted = {element.group for vertex in proxy.data.vertices for element in vertex.groups if element.weight > 0.01}
        unweighted_bones = [group.name for group in proxy.vertex_groups if group.index not in weighted]
        if best is None or len(unweighted_bones) < len(best[1]):
            if best is not None:
                bpy.data.objects.remove(best[0], do_unlink=True)
            best = (proxy, unweighted_bones, round(0.008 * H / 1.65 * coarseness, 4))
        else:
            bpy.data.objects.remove(proxy, do_unlink=True)
        if not unweighted_bones:
            break
    proxy, unweighted_bones, weight_voxel = best
    for name, *_ in BONES:
        body.vertex_groups.new(name=name)
    transfer = body.modifiers.new("Weights", "DATA_TRANSFER")
    transfer.object = proxy
    transfer.use_vert_data = True
    transfer.data_types_verts = {"VGROUP_WEIGHTS"}
    transfer.vert_mapping = "POLYINTERP_NEAREST"
    transfer.layers_vgroup_select_src = "ALL"
    transfer.layers_vgroup_select_dst = "NAME"
    bpy.ops.object.select_all(action="DESELECT")
    body.select_set(True)
    bpy.context.view_layer.objects.active = body
    bpy.ops.object.modifier_apply(modifier=transfer.name)
    bpy.data.objects.remove(proxy, do_unlink=True)
    for name, co in shape_keys:
        body.shape_key_add(name=name, from_mix=False).data.foreach_set("co", co)

    names = [name for name, *_ in BONES]
    column_of_group = {body.vertex_groups[name].index: column for column, name in enumerate(names)}
    weights = np.zeros((len(V), len(names)))
    for vertex in body.data.vertices:
        for element in vertex.groups:
            weights[vertex.index, column_of_group[element.group]] = element.weight


def vertex_colours():
    mesh = body.data
    loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("vertex_index", loop_vertex)
    uv = np.empty(len(mesh.loops) * 2)
    mesh.uv_layers.active.data.foreach_get("uv", uv)
    uv = uv.reshape(-1, 2)
    loop_material = np.repeat([p.material_index for p in mesh.polygons], [p.loop_total for p in mesh.polygons])
    total, count = np.zeros((len(V), 3)), np.zeros(len(V))
    for index, material in enumerate(mesh.materials):
        bsdf = next((n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None) if material and material.node_tree else None
        link = bsdf.inputs["Base Color"].links if bsdf else []
        if not link or link[0].from_node.type != "TEX_IMAGE":
            continue
        image = link[0].from_node.image
        w, h = image.size
        pixels = np.array(image.pixels[:], dtype=np.float32).reshape(h, w, -1)[..., :3]
        loops = np.nonzero(loop_material == index)[0]
        u = (np.mod(uv[loops, 0], 1) * (w - 1)).astype(int)
        v = (np.mod(uv[loops, 1], 1) * (h - 1)).astype(int)
        np.add.at(total, loop_vertex[loops], pixels[v, u])
        np.add.at(count, loop_vertex[loops], 1)
    return total / np.maximum(count, 1)[:, None]


def region_weight(region, falloff):
    if "box" in region:
        lo, hi = np.array(region["box"][0]), np.array(region["box"][1])
        inside = np.minimum(V - lo, hi - V).min(1)
    elif "sphere" in region:
        centre, radius = np.array(region["sphere"][0]), region["sphere"][1]
        inside = radius - np.linalg.norm(V - centre, axis=1)
    else:
        a, b, radius = np.array(region["capsule"][0]), np.array(region["capsule"][1]), region["capsule"][2]
        t = np.clip((V - a) @ (b - a) / ((b - a) @ (b - a)), 0, 1)
        inside = radius - np.linalg.norm(V - (a + t[:, None] * (b - a)), axis=1)
    return np.clip(inside / max(falloff, 1e-6), 0, 1)


colours = vertex_colours() if any("colour" in c for c in job.get("chains", []) + job.get("limits", [])) else None
# Vertices are split along texture seams; copies at one position must get one decision or the seams crack open.
_, weld = np.unique(np.round(V, 5), axis=0, return_inverse=True)
weld = weld.ravel()
weld_count = np.bincount(weld)
edges = np.empty(len(body.data.edges) * 2, dtype=np.int64)
body.data.edges.foreach_get("vertices", edges)
welded_edges = weld[edges.reshape(-1, 2)]
welded_degree = np.bincount(welded_edges.ravel(), minlength=len(weld_count))


def joined_to(inside, point):
    """Which vertices of the inside set are joined through its own edges to the inside vertex nearest point."""
    inside_welded = np.bincount(weld, inside, minlength=len(weld_count)) > 0
    distance = np.where(inside, np.linalg.norm(V - np.array(point), axis=1), np.inf)
    reached = np.zeros(len(weld_count), dtype=bool)
    reached[weld[np.argmin(distance)]] = True
    joined = welded_edges[inside_welded[welded_edges[:, 0]] & inside_welded[welded_edges[:, 1]]]
    while True:
        grown = reached.copy()
        grown[joined[reached[joined[:, 0]], 1]] = True
        grown[joined[reached[joined[:, 1]], 0]] = True
        if grown.sum() == reached.sum():
            break
        reached = grown
    return reached[weld]


def colour_match(colour):
    """How far each vertex matches a [[r, g, b], distance] texture colour, from 0 to 1."""
    target, distance = np.array(colour[0]), colour[1]
    matching = np.bincount(weld, np.linalg.norm(colours - target, axis=1) <= distance) / weld_count
    # Painted strands and shadows inside the hair miss the colour: growing the match over neighbours and shrinking it
    # back by as much fills those gaps without spreading onto the clothes around the hair.
    for grow in [np.maximum] * 6 + [np.minimum] * 6:
        total = np.zeros(len(matching))
        np.add.at(total, welded_edges[:, 0], matching[welded_edges[:, 1]])
        np.add.at(total, welded_edges[:, 1], matching[welded_edges[:, 0]])
        matching = grow(matching, total / np.maximum(welded_degree, 1))
    return np.clip(matching[weld] * 2 - 0.5, 0, 1)


chain_report = []
chain_parts = []
bpy.ops.object.select_all(action="DESELECT")
armature.select_set(True)
bpy.context.view_layer.objects.active = armature
def segment_distance(name):
    head, tail = np.array(armature.data.bones[name].head_local), np.array(armature.data.bones[name].tail_local)
    t = np.clip((V - head) @ (tail - head) / max((tail - head) @ (tail - head), 1e-9), 0, 1)
    return np.linalg.norm(V - (head + t[:, None] * (tail - head)), axis=1)


# Each "limits" entry lets only its listed bones move the vertices inside its region. Weights from other bones are dropped
# and the rest rescaled; where little of a vertex's weight was on listed bones, or everywhere with "nearest", it blends
# towards the listed bones nearest it. Later entries apply over earlier ones.
for limit in job.get("limits", []):
    inside = region_weight(limit["region"], limit.get("falloff", 0.02))
    if "connected" in limit:
        inside *= joined_to(inside > 0, limit["connected"])
    if "colour" in limit:
        inside *= colour_match(limit["colour"])
    if "strongest" in limit:
        # Vertices the listed bones move by more than half come in, fully by four fifths, so the region has no hard edge.
        owned = weights[:, [names.index(name) for name in limit["strongest"]]].sum(1) / np.maximum(weights.sum(1), 1e-9)
        inside *= np.clip((owned - 0.5) / 0.3, 0, 1)
    allowed = [names.index(name) for name in limit.get("bones", [])]
    limited = np.zeros_like(weights)
    if "smooth" in limit:
        # Every vertex takes the mean weights of all vertices within "smooth" metres, whatever surface they are on, so
        # stacked layers of clothing carry the same weights and move together.
        # Only the region's own vertices are averaged, so its filters ("strongest", "colour") keep hair or skin of other
        # parts out of the mean.
        from mathutils.kdtree import KDTree
        members = np.nonzero(inside > 0)[0]
        kd = KDTree(len(members))
        for i, index in enumerate(members):
            kd.insert(V[index], i)
        kd.balance()
        limited = weights.copy()
        for index in members:
            limited[index] = weights[members[[found for _, found, _ in kd.find_range(V[index], limit["smooth"])]]].mean(0)
    elif "joint_blend" in limit:
        # The two bones meet at the second one's head; each vertex goes to the second by how far past that joint it lies
        # along the two bones' mean direction, from none to all over "joint_blend" metres either side.
        upper, lower = (armature.data.bones[name] for name in limit["bones"])
        joint = np.array(lower.head_local)
        direction = np.array(upper.tail_local - upper.head_local).ravel() / upper.length + np.array(lower.tail_local - lower.head_local).ravel() / lower.length
        past = (V - joint) @ (direction / np.linalg.norm(direction))
        t = np.clip((past + limit["joint_blend"]) / (2 * limit["joint_blend"]), 0, 1)
        share = t * t * (3 - 2 * t)
        limited[:, allowed[0]], limited[:, allowed[1]] = 1 - share, share
    else:
        kept = weights[:, allowed]
        total = kept.sum(1)
        closeness = 1 / np.maximum(np.stack([segment_distance(name) for name in limit["bones"]], 1), 0.005) ** 4
        nearby = closeness / closeness.sum(1, keepdims=True)
        trust = np.zeros((len(V), 1)) if limit.get("nearest") else np.clip(total / 0.3, 0, 1)[:, None]
        limited[:, allowed] = kept / np.maximum(total, 1e-9)[:, None] * trust + nearby * (1 - trust)
    weights = weights * (1 - inside)[:, None] + limited * inside[:, None]


for chain in job.get("chains", []):
    share = region_weight(chain["region"], chain.get("falloff", 0.02))
    if "colour" in chain:
        share *= colour_match(chain["colour"])
    if "material" in chain:
        wanted = [i for i, m in enumerate(body.data.materials) if m and m.name in chain["material"]]
        polygon_material = np.empty(len(body.data.polygons), dtype=np.int64)
        body.data.polygons.foreach_get("material_index", polygon_material)
        loop_total = np.empty(len(body.data.polygons), dtype=np.int64)
        body.data.polygons.foreach_get("loop_total", loop_total)
        loop_vertex = np.empty(len(body.data.loops), dtype=np.int64)
        body.data.loops.foreach_get("vertex_index", loop_vertex)
        in_material = np.isin(np.repeat(polygon_material, loop_total), wanted)
        # A vertex on the material's border follows the material most of its faces belong to. Copies at one position on
        # the same side of that border decide together, so texture seams stay closed while detached parts decide apart.
        matching = np.bincount(loop_vertex, in_material, minlength=len(V)) / np.maximum(np.bincount(loop_vertex, minlength=len(V)), 1)
        _, side_weld = np.unique(np.column_stack([np.round(V, 5), matching >= 0.5]), axis=0, return_inverse=True)
        side_weld = side_weld.ravel()
        matching = (np.bincount(side_weld, matching) / np.bincount(side_weld))[side_weld]
        share *= np.clip(matching * 2 - 0.5, 0, 1)
    if "connected" in chain:
        share *= joined_to(share > 0, chain["connected"])
    for region in chain.get("exclude", []):
        excluded = region_weight(region, region.get("falloff", 0.02))
        if "connected" in region:
            excluded *= joined_to(excluded > 0, region["connected"])
        share *= 1 - excluded
    members = share > 0
    parent_head = np.array(armature.data.bones[chain["parent"]].head_local)
    if "points" in chain:
        path = np.array(chain["points"], dtype=float)
    else:
        pts = V[members]
        centre = pts.mean(0)
        axis = np.linalg.svd(pts - centre, full_matrices=False)[2][0]
        along = (pts - centre) @ axis
        ends = centre + np.outer([along.min(), along.max()], axis)
        if np.linalg.norm(ends[0] - parent_head) > np.linalg.norm(ends[1] - parent_head):
            axis, along = -axis, -along
        stops = np.linspace(along.min(), along.max(), chain["bones"] + 1)
        reach = max(0.01, (stops[1] - stops[0]) / 2)
        # A stop with no vertices near it (a gap in sparse hair) sits on the region's axis.
        path = np.array([pts[np.abs(along - s) < reach].mean(0) if (np.abs(along - s) < reach).any() else centre + axis * s for s in stops])
    lengths = np.linalg.norm(np.diff(path, axis=0), axis=1)
    knots = np.concatenate([[0], np.cumsum(lengths)])
    count = len(path) - 1
    bpy.ops.object.mode_set(mode="EDIT")
    edit = armature.data.edit_bones
    chain_names = [f"{chain['name']}_{i + 1:02d}" for i in range(count)]
    previous = edit[chain["parent"]]
    for i, name in enumerate(chain_names):
        bone = edit.new(name)
        bone.head, bone.tail, bone.parent = Vector(path[i]), Vector(path[i + 1]), previous
        previous = bone
    # A VRM spring's last joint only marks where the chain ends, so an unweighted end bone lets the real last bone swing.
    end = edit.new(f"{chain['name']}_{count + 1:02d}")
    end.head = Vector(path[-1])
    end.tail = Vector(path[-1] + (path[-1] - path[-2]) * 0.25)
    end.parent = previous
    bpy.ops.object.mode_set(mode="OBJECT")

    # Arc-length position of each member vertex along the chain, from its nearest segment.
    pts = V[members]
    best = np.full(len(pts), np.inf)
    position = np.zeros(len(pts))
    for i in range(count):
        a, b = path[i], path[i + 1]
        t = np.clip((pts - a) @ (b - a) / max((b - a) @ (b - a), 1e-9), 0, 1)
        d = np.linalg.norm(pts - (a + t[:, None] * (b - a)), axis=1)
        closer = d < best
        best[closer], position[closer] = d[closer], knots[i] + t[closer] * lengths[i]
    segment = np.interp(position, knots, np.arange(count + 1)) - 0.5
    chain_weights = np.zeros((len(pts), count))
    lower = np.clip(np.floor(segment).astype(int), 0, count - 1)
    upper = np.clip(lower + 1, 0, count - 1)
    frac = np.clip(segment - np.floor(segment), 0, 1)
    chain_weights[np.arange(len(pts)), lower] += 1 - frac
    chain_weights[np.arange(len(pts)), upper] += frac
    root = np.clip(position / max(knots[1] * 0.5, 1e-6), 0, 1)
    if chain.get("rigid"):
        chain_weights[:] = 0.0
        chain_weights[:, 0] = 1.0
        root[:] = 1.0
    chain_parts.append((chain["parent"], chain_names, np.nonzero(members)[0], share[members], root, chain_weights))
    chain_report.append({"name": chain["name"], "bones": chain_names, "vertices": int(members.sum()), "length": round(float(knots[-1]), 3)})

# Overlapping chains split a vertex between them; the body keeps whatever share no chain claims.
claimed = np.zeros(len(V))
for _, _, members, share, _, _ in chain_parts:
    claimed[members] += share
over = np.maximum(claimed, 1.0)
weights *= (1 - np.minimum(claimed, 1.0))[:, None]
for parent, chain_names, members, share, root, chain_weights in chain_parts:
    s = share / over[members]
    weights[members, names.index(parent)] += s * (1 - root)
    weights = np.hstack([weights, np.zeros((len(V), len(chain_names)))])
    weights[np.ix_(members, range(len(names), len(names) + len(chain_names)))] = chain_weights * (s * root)[:, None]
    names += chain_names

weakest = np.argsort(weights, axis=1)[:, :-4]
np.put_along_axis(weights, weakest, 0.0, axis=1)
totals = weights.sum(1, keepdims=True)
weights = np.where(totals > 0, weights / np.maximum(totals, 1e-9), 0)
for group in list(body.vertex_groups):
    body.vertex_groups.remove(group)
for column, name in enumerate(names):
    group = body.vertex_groups.new(name=name)
    for vertex_index in np.nonzero(weights[:, column] > 0.001)[0]:
        group.add([int(vertex_index)], float(weights[vertex_index, column]), "REPLACE")

body.parent = armature
modifier = next((m for m in body.modifiers if m.type == "ARMATURE"), None) or body.modifiers.new("Armature", "ARMATURE")
modifier.object = armature
bpy.ops.object.select_all(action="DESELECT")
body.select_set(True)
armature.select_set(True)
bpy.context.view_layer.objects.active = armature
bpy.ops.export_scene.gltf(filepath=job["target"], use_selection=True, export_format="GLB", export_skins=True, export_animations=False)
result = {"triangles": len(body.data.polygons), "culled": culled, "bones": [b.name for b in armature.data.bones], "unweighted": int((totals[:, 0] == 0).sum()), "unweighted_bones": unweighted_bones if not keep_skeleton else [], "weight_voxel": weight_voxel,
          "joints": {k: [round(float(c), 3) for c in v] for k, v in joints.items()}, "chains": chain_report}
print("RESULT", json.dumps(result))
