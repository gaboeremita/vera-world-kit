"""Turns a rigged GLB character into a VRM 1.0 avatar: cleans the import, sizes it, maps the humanoid bones and exports.

Pass the job as JSON after "--": {"source", "target", "name", "author", "height", "tint": {material substring: [r, g, b]}, "bones",
"springs", "detach", "rest_action"}. The body is scaled to "height" and centred on the ground at the origin, leaving the "detach" materials
(parts that swing away, such as hair) out of the centring. "springs" maps a spring group name to {"chains", "stiffness", "gravity", "drag", "radius", "colliders", "collider_radius", "center"}: every bone named
<chain>_NN for each listed chain becomes a joint of one spring per chain, and each bone in "colliders" gets a capsule along it,
sized from the mesh it moves unless "collider_radius" ({bone: metres}) gives its radius, for a bone that sits off-centre in
the part it moves, such as a collarbone below the top of the shoulder. A collider can instead be a shape of its own,
{"name", "bone", "capsule": [a, b, radius]} or {"name", "bone", "sphere": [centre, radius]}, in the source's metres at
rest and moving with "bone", for a part one capsule fits badly, such as a jaw under a skull. "radius" is the joints' collision radius in metres. "stiffness", "gravity", "drag" and
"radius" each take one value or a list from the chain's first joint down (the last value repeats), so a lock can be stiff
at the scalp and loose at the tips, and its lower joints can keep thick inner strands off the body. "center" names the
bone the springs move relative to, such as the hips, so turning or carrying the whole body does not leave them behind. A shape key named after a VRM expression preset ("blink", "happy", "blinkLeft", ...) is
bound to that expression. "mtoon" maps a material name to MToon settings: {"alpha", "colour", "shade", "emissive",
"emissive_texture", "rim", "rim_fresnel", "rim_lift", "rim_mix", "double_sided", "z_write", "queue"}. An "alpha" below 1
blends the material; "colour" multiplies its texture; "emissive" ([r, g, b]) glows, through its colour texture when
"emissive_texture" is true; "rim" lights its edges, "rim_fresnel" narrowing the band and "rim_lift" widening it; "queue"
offsets its place in the transparent draw order. "eye_height" (metres above the feet) records where the eyes are as the
VRM's look-at offset from the head bone, for a body with no eye bones; readers such as the app's portrait frame on it.
"""
import bpy
from mathutils import Matrix, Vector

import contextlib
import json
import math
import sys

job = json.loads(sys.argv[sys.argv.index("--") + 1])


def override():
    return contextlib.nullcontext()


for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)

with override():
    if job["source"].endswith(".vrm"):
        bpy.ops.import_scene.vrm(filepath=job["source"])
    else:
        bpy.ops.import_scene.gltf(filepath=job["source"])

armature = max((o for o in bpy.data.objects if o.type == "ARMATURE"), key=lambda o: len(o.data.bones))


def hanging_bone(obj):
    """The armature bone a mesh hangs from through other objects, such as glasses under an empty on the head bone."""
    while obj.parent is not None and obj.parent != armature:
        obj = obj.parent
        if obj.parent == armature and obj.parent_type == "BONE":
            return obj.parent_bone
    return None


# A mesh hanging from a bone through other objects is skinned to that bone at rest, so it survives the clean-up and
# still follows the bone.
armature.data.pose_position = "REST"
bpy.context.view_layer.update()
for obj in [o for o in bpy.data.objects if o.type == "MESH" and not any(m.type == "ARMATURE" for m in o.modifiers)]:
    bone = hanging_bone(obj)
    if bone is not None:
        world = obj.matrix_world.copy()
        obj.parent = armature
        obj.parent_type = "OBJECT"
        obj.matrix_world = world
        obj.vertex_groups.clear()
        obj.vertex_groups.new(name=bone).add(range(len(obj.data.vertices)), 1.0, "REPLACE")
        obj.modifiers.new("Armature", "ARMATURE").object = armature

# "rest_action" names an action whose first frame becomes the rest pose, for a source whose bind pose is broken (lying
# down, limbs stretched) and which only stands right with that action applied.
if job.get("rest_action"):
    action = bpy.data.actions[job["rest_action"]]
    if armature.animation_data is None:
        armature.animation_data_create()
    armature.animation_data.action = action
    if armature.animation_data.action_slot is None and len(action.slots):
        armature.animation_data.action_slot = action.slots[0]
    armature.data.pose_position = "POSE"
    bpy.context.scene.frame_set(int(action.frame_range[0]))
    for obj in [o for o in bpy.data.objects if o.type == "MESH"]:
        modifiers = [m for m in obj.modifiers if m.type == "ARMATURE" and m.object == armature]
        if not modifiers:
            continue
        assert not obj.data.shape_keys, f"{obj.name} has shape keys, which an armature cannot be applied over"
        with bpy.context.temp_override(object=obj, active_object=obj):
            for modifier in modifiers:
                bpy.ops.object.modifier_apply(modifier=modifier.name)
        obj.modifiers.new("Armature", "ARMATURE").object = armature
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="POSE")
    bpy.ops.pose.armature_apply(selected=False)
    bpy.ops.object.mode_set(mode="OBJECT")

for action in list(bpy.data.actions):
    bpy.data.actions.remove(action)
for obj in bpy.data.objects:
    if obj.animation_data:
        obj.animation_data_clear()
# Removing the actions leaves their last pose on the bones; clearing it keeps bones the humanoid map leaves out at rest.
for pose_bone in armature.pose.bones:
    pose_bone.matrix_basis = Matrix()
armature.data.pose_position = "REST"
import re
for bone in ([] if job.get("bones") else armature.data.bones):
    clean = re.sub(r"^(GLTF_created_\d+_|mixamorig\d*:|[A-Za-z0-9]+:)", "", bone.name)
    clean = re.sub(r"_\d+$", "", clean)
    if clean and clean != bone.name and clean not in armature.data.bones:
        bone.name = clean


def skinned_to(obj):
    return any(m.type == "ARMATURE" and m.object == armature for m in obj.modifiers) or (obj.parent == armature and obj.parent_type == "BONE")


for obj in list(bpy.data.objects):
    if obj.type == "MESH" and not skinned_to(obj):
        bpy.data.objects.remove(obj, do_unlink=True)
    elif obj.type not in ("MESH", "ARMATURE"):
        if obj != armature and not any(c.type == "MESH" for c in obj.children_recursive):
            bpy.data.objects.remove(obj, do_unlink=True)

# Flatten the hierarchy so the armature is a root, then bake every transform into the data.
for obj in list(bpy.data.objects):
    if obj.type == "MESH" and obj.parent not in (None, armature):
        world = obj.matrix_world.copy()
        obj.parent = armature
        obj.matrix_world = world
if armature.parent is not None:
    world = armature.matrix_world.copy()
    armature.parent = None
    armature.matrix_world = world
for obj in list(bpy.data.objects):
    if obj.type == "EMPTY" and not obj.children:
        bpy.data.objects.remove(obj, do_unlink=True)

with override():
    bpy.ops.object.select_all(action="DESELECT")
    for obj in bpy.data.objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

# A body whose file leaves it lying down (an exporter's up axis in its nodes) is stood up, hips to head along +Z.
bone_map = job.get("bones") or {}
if bone_map.get("hips") in armature.data.bones and bone_map.get("head") in armature.data.bones:
    upward = armature.data.bones[bone_map["head"]].head_local - armature.data.bones[bone_map["hips"]].head_local
    if upward.normalized().z < 0.9:
        armature.matrix_world = upward.rotation_difference(Vector((0, 0, 1))).to_matrix().to_4x4() @ armature.matrix_world
        with override():
            bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

meshes = [o for o in bpy.data.objects if o.type == "MESH"]
bpy.context.view_layer.update()
points = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
low = Vector([min(p[i] for p in points) for i in range(3)])
high = Vector([max(p[i] for p in points) for i in range(3)])
scale = job["height"] / (high.z - low.z)
# The body is centred without its "detach" parts, as rig.py places it, so long hair swept back does not move it off the origin.
fixed = [o.matrix_world @ o.data.vertices[i].co for o in meshes for p in o.data.polygons
         if not (o.data.materials and o.data.materials[p.material_index] and o.data.materials[p.material_index].name in job.get("detach", []))
         for i in p.vertices]
centre_low = Vector([min(p[i] for p in fixed) for i in range(3)]) if fixed else low
centre_high = Vector([max(p[i] for p in fixed) for i in range(3)]) if fixed else high
offset = Vector(((centre_low.x + centre_high.x) / 2, (centre_low.y + centre_high.y) / 2, low.z))
armature.location = -offset * scale
armature.scale = (scale, scale, scale)
with override():
    bpy.ops.object.select_all(action="DESELECT")
    for obj in bpy.data.objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

for substring, colour in job.get("tint", {}).items():
    for mat in bpy.data.materials:
        if substring.lower() in mat.name.lower() and mat.node_tree:
            bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if bsdf is None:
                continue
            base = bsdf.inputs["Base Color"]
            if base.is_linked:
                mix = mat.node_tree.nodes.new("ShaderNodeMix")
                mix.data_type = "RGBA"
                mix.blend_type = "MULTIPLY"
                mix.inputs["Factor"].default_value = 1.0
                mix.inputs["B"].default_value = (*colour, 1.0)
                mat.node_tree.links.new(base.links[0].from_socket, mix.inputs["A"])
                mat.node_tree.links.new(mix.outputs["Result"], base)
            else:
                base.default_value = (*colour, 1.0)

for name, settings in job.get("mtoon", {}).items():
    mat = bpy.data.materials.get(name)
    assert mat is not None, f"no material {name}"
    bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    linked = bsdf.inputs["Base Color"].links if bsdf else []
    image = next((n.image for n in mat.node_tree.nodes if n.type == "TEX_IMAGE" and n.image), None)
    if linked and linked[0].from_node.type == "TEX_IMAGE":
        image = linked[0].from_node.image
    mtoon = mat.vrm_addon_extension.mtoon1
    mtoon.enabled = True
    alpha = settings.get("alpha", 1.0)
    mtoon.alpha_mode = "BLEND" if alpha < 1.0 else "OPAQUE"
    mtoon.double_sided = settings.get("double_sided", False)
    mtoon.pbr_metallic_roughness.base_color_factor = (*settings.get("colour", (1.0, 1.0, 1.0)), alpha)
    if image is not None:
        mtoon.pbr_metallic_roughness.base_color_texture.index.source = image
    mtoon_extension = mtoon.extensions.vrmc_materials_mtoon
    mtoon_extension.shade_color_factor = settings.get("shade", settings.get("colour", (1.0, 1.0, 1.0)))
    if image is not None:
        mtoon_extension.shade_multiply_texture.index.source = image
    mtoon.emissive_factor = settings.get("emissive", (0.0, 0.0, 0.0))
    if settings.get("emissive_texture") and image is not None:
        mtoon.emissive_texture.index.source = image
    mtoon_extension.parametric_rim_color_factor = settings.get("rim", (0.0, 0.0, 0.0))
    mtoon_extension.parametric_rim_fresnel_power_factor = settings.get("rim_fresnel", 5.0)
    mtoon_extension.parametric_rim_lift_factor = settings.get("rim_lift", 0.0)
    mtoon_extension.rim_lighting_mix_factor = settings.get("rim_mix", 1.0)
    mtoon_extension.transparent_with_z_write = settings.get("z_write", False)
    mtoon_extension.render_queue_offset_number = settings.get("queue", 0)

armature.data.vrm_addon_extension.spec_version = "1.0"
meta = armature.data.vrm_addon_extension.vrm1.meta
meta.vrm_name = job["name"]
if len(meta.authors) == 0:
    meta.authors.add()
meta.authors[0].value = job.get("author", "")
with override():
    bpy.context.view_layer.objects.active = armature
    bpy.ops.vrm.assign_vrm1_humanoid_human_bones_automatically(armature_object_name=armature.name)
    if job.get("bones"):
        human_bones = armature.data.vrm_addon_extension.vrm1.humanoid.human_bones
        for vrm_bone in dir(human_bones):
            prop = getattr(human_bones, vrm_bone, None)
            if hasattr(prop, "node") and vrm_bone not in job["bones"]:
                prop.node.bone_name = ""
        for vrm_bone, bone_name in job["bones"].items():
            assert bone_name in armature.data.bones, f"no bone {bone_name}"
            getattr(human_bones, vrm_bone).node.bone_name = bone_name
    # A VRM faces -Y in Blender, with its left arm towards +X. A body built facing the other way is turned around.
    human = armature.data.vrm_addon_extension.vrm1.humanoid.human_bones
    left, right = human.left_upper_arm.node.bone_name, human.right_upper_arm.node.bone_name
    turn = Matrix.Identity(4)
    if left and right and armature.data.bones[left].head_local.x < armature.data.bones[right].head_local.x:
        turn = Matrix.Rotation(math.pi, 4, "Z")
        armature.matrix_world = turn @ armature.matrix_world
        bpy.ops.object.select_all(action="DESELECT")
        for obj in bpy.data.objects:
            obj.select_set(True)
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bpy.ops.vrm.make_estimated_humanoid_t_pose(armature_object_name=armature.name)
    bpy.ops.vrm.assign_vrm1_expressions_automatically(armature_object_name=armature.name)

# A shape key named after a VRM expression ("blink", "happy", "blinkLeft", ...) drives that expression. An emotion that
# moves the eyelids blends the app's idle blink out while it shows, so the two never close the eyes twice over.
presets = armature.data.vrm_addon_extension.vrm1.expressions.preset
for obj in meshes:
    for key in (obj.data.shape_keys.key_blocks[1:] if obj.data.shape_keys else []):
        expression = getattr(presets, re.sub(r"[A-Z]", lambda m: "_" + m.group(0).lower(), key.name), None)
        if expression is None or not hasattr(expression, "morph_target_binds"):
            continue
        if not any(b.index == key.name and b.node.mesh_object_name == obj.name for b in expression.morph_target_binds):
            bind = expression.morph_target_binds.add()
            bind.node.mesh_object_name = obj.name
            bind.index = key.name
            bind.weight = 1.0
        if key.name in ("happy", "angry", "sad", "relaxed", "surprised"):
            expression.override_blink = "blend"


def collider_radius(bone_name):
    """Median distance from the bone to the vertices it moves most, pulled in so hair rests on the surface."""
    bone = armature.data.bones[bone_name]
    a, b = Vector(bone.head_local), Vector(bone.tail_local)
    distances = []
    for obj in meshes:
        group = obj.vertex_groups.get(bone_name)
        if group is None:
            continue
        for vertex in obj.data.vertices:
            strongest = max(vertex.groups, key=lambda g: g.weight, default=None)
            if strongest is not None and strongest.group == group.index:
                point = vertex.co
                t = max(0.0, min(1.0, (point - a).dot(b - a) / max((b - a).length_squared, 1e-9)))
                distances.append((point - (a + (b - a) * t)).length)
    distances.sort()
    return max(0.02, min(0.2, 0.85 * distances[len(distances) // 2])) if distances else 0.05


spring_report = []
springs = job.get("springs") or {}
if springs:
    spring_bone = armature.data.vrm_addon_extension.spring_bone1
    colliders = {}
    given = {name: r for group in springs.values() for name, r in group.get("collider_radius", {}).items()}
    shaped = {entry["name"]: entry for group in springs.values() for entry in group.get("colliders", [])
              if isinstance(entry, dict)}
    for name, entry in sorted(shaped.items()):
        bone = armature.data.bones[entry["bone"]]
        to_bone = bone.matrix_local.inverted()
        collider = spring_bone.add_collider(bpy.context, armature)
        collider.node.bone_name = entry["bone"]
        if "sphere" in entry:
            centre, radius = entry["sphere"]
            collider.shape_type = "Sphere"
            collider.shape.sphere.offset = to_bone @ (turn @ ((Vector(centre) - offset) * scale))
            collider.shape.sphere.radius = radius * scale
        else:
            start, end, radius = entry["capsule"]
            collider.shape_type = "Capsule"
            collider.shape.capsule.offset = to_bone @ (turn @ ((Vector(start) - offset) * scale))
            collider.shape.capsule.tail = to_bone @ (turn @ ((Vector(end) - offset) * scale))
            collider.shape.capsule.radius = radius * scale
        colliders[name] = collider.uuid
    for name in sorted({bone for group in springs.values() for bone in group.get("colliders", [])
                        if isinstance(bone, str)}):
        bone = armature.data.bones[name]
        collider = spring_bone.add_collider(bpy.context, armature)
        collider.node.bone_name = name
        collider.shape_type = "Capsule"
        collider.shape.capsule.offset = (0.0, 0.0, 0.0)
        collider.shape.capsule.tail = (0.0, bone.length, 0.0)
        collider.shape.capsule.radius = given.get(name) or collider_radius(name)
        # Adding to a collection invalidates Python handles to its earlier items, so keep the uuid.
        colliders[name] = collider.uuid
    for group_name, settings in springs.items():
        group_uuid = None
        if settings.get("colliders"):
            collider_group = spring_bone.add_collider_group()
            collider_group.vrm_name = group_name
            group_uuid = collider_group.uuid
            for entry in settings["colliders"]:
                name = entry["name"] if isinstance(entry, dict) else entry
                collider_group.add_collider().collider_uuid = colliders[name]
        for chain in settings["chains"]:
            bones = sorted(b.name for b in armature.data.bones if re.fullmatch(re.escape(chain) + r"_\d+", b.name))
            spring = spring_bone.add_spring()
            spring.vrm_name = chain
            if settings.get("center"):
                spring.center.bone_name = settings["center"]
            def per_joint(key, default, level):
                value = settings.get(key, default)
                return value[min(level, len(value) - 1)] if isinstance(value, list) else value

            for level, name in enumerate(bones):
                joint = spring.add_joint()
                joint.node.bone_name = name
                joint.stiffness = per_joint("stiffness", 1.0, level)
                joint.gravity_power = per_joint("gravity", 0.0, level)
                joint.gravity_dir = (0.0, 0.0, -1.0)
                joint.drag_force = per_joint("drag", 0.5, level)
                joint.hit_radius = per_joint("radius", 0.02, level)
            if group_uuid is not None:
                spring.add_collider_group().collider_group_uuid = group_uuid
            spring_report.append({"spring": chain, "joints": len(bones)})

human = armature.data.vrm_addon_extension.vrm1.humanoid.human_bones
if job.get("eye_height") is not None and human.head.node.bone_name:
    head_height = (armature.matrix_world @ armature.data.bones[human.head.node.bone_name].head_local).z
    armature.data.vrm_addon_extension.vrm1.look_at.offset_from_head_bone = (0.0, job["eye_height"] - head_height, 0.0)
required =["hips", "spine", "head", "left_upper_arm", "right_upper_arm", "left_upper_leg", "right_upper_leg", "left_lower_leg", "right_lower_leg", "left_foot", "right_foot"]
missing = [b for b in required if not getattr(human, b).node.bone_name]
result = {"assigned": sum(1 for name in dir(human) if hasattr(getattr(human, name), "node") and getattr(human, name).node.bone_name), "height": round(high.z - low.z, 3), "scale": round(scale, 4), "missing": missing, "meshes": len(meshes),
          "tris": sum(len(o.data.polygons) for o in meshes), "springs": spring_report}
if not missing:
    with override():
        bpy.ops.export_scene.vrm(filepath=job["target"], armature_object_name=armature.name, ignore_warning=True)
print("RESULT", json.dumps(result))
