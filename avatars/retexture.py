"""Helpers for repairing a fused character mesh (image-to-3D output) and its texture before rig.py: reading each face's
texture colour, cutting and patching geometry seen from the front, projecting a reference face, baking per-face masks
into texture space and repainting through them, plus image clean-up for the reference.

A character's own script imports it: sys.path.insert(0, "<kit>/avatars"); import retexture. The mesh must be
triangulated (image-to-3D output is) and stand facing -Y, so "the front" is seen looking along +Y.

Texture arrays are as Blender's image.pixels gives them (bottom row first); reference-image arrays from read_image are
top row first, so pixel boxes read as in an image viewer.
"""
import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

BRIGHTNESS = np.array([0.3, 0.59, 0.11])
FRONT = Vector((0.0, 1.0, 0.0))


class Faces:
    """A snapshot of a triangulated mesh's faces in world space. Take a new one after changing the geometry."""

    def __init__(self, obj, image=None):
        mesh = obj.data
        totals = np.empty(len(mesh.polygons), dtype=np.int64)
        mesh.polygons.foreach_get("loop_total", totals)
        if (totals != 3).any():
            raise ValueError(f"{obj.name} has faces that are not triangles")
        self.obj = obj
        starts = np.empty(len(mesh.polygons), dtype=np.int64)
        mesh.polygons.foreach_get("loop_start", starts)
        self.corners = starts[:, None] + np.arange(3)
        self.loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
        mesh.loops.foreach_get("vertex_index", self.loop_vertex)
        self.vertices = self.loop_vertex[self.corners]
        uv = np.empty(len(mesh.loops) * 2, dtype=np.float32)
        mesh.uv_layers[0].data.foreach_get("uv", uv)
        self.uv = uv.reshape(-1, 2)
        co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", co)
        matrix = np.array(obj.matrix_world)
        self.world = co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
        self.centre = self.world[self.vertices].mean(1)
        self.material = np.empty(len(mesh.polygons), dtype=np.int64)
        mesh.polygons.foreach_get("material_index", self.material)
        self.texels = self.sample(image) if image else None

    def __len__(self):
        return len(self.centre)

    def sample(self, image):
        """The image's colour at each face's three corners and its centre, by the first UV map: (faces, 4, 3)."""
        image = bpy.data.images[image] if isinstance(image, str) else image
        width, height = image.size
        pixels = np.array(image.pixels[:], dtype=np.float32).reshape(height, width, -1)
        points = np.concatenate([self.uv[self.corners], self.uv[self.corners].mean(1, keepdims=True)], 1)
        rows = (np.clip(points[..., 1], 0, 1) * (height - 1)).astype(int)
        columns = (np.clip(points[..., 0], 0, 1) * (width - 1)).astype(int)
        return pixels[rows, columns, :3]

    def tree(self, mask=None):
        """A BVH of all faces, or of the faces in `mask`; its hit indices count within that subset."""
        chosen = self.vertices if mask is None else self.vertices[mask]
        return BVHTree.FromPolygons([Vector(v) for v in self.world], [list(t) for t in chosen])

    def visible_from_front(self, indices, tolerance=0.0015, tree=None):
        """Those of `indices` that a ray from the front reaches first (or within `tolerance` metres of the first hit)."""
        tree = tree or self.tree()
        seen = []
        for i in indices:
            c = self.centre[i]
            location, _, index, _ = tree.ray_cast(Vector((c[0], -1.0, c[2])), FRONT)
            if index == i or (location is not None and abs(location.y - c[1]) < tolerance):
                seen.append(i)
        return np.array(seen, dtype=np.int64)

    def smooth(self, value, rounds=3):
        """Averages a per-face value over the faces sharing its vertices, `rounds` times."""
        flat = self.vertices.ravel()
        count = np.maximum(np.bincount(flat, minlength=len(self.world)), 1)
        for _ in range(rounds):
            per_vertex = np.bincount(flat, np.repeat(value, 3), minlength=len(self.world)) / count
            value = per_vertex[self.vertices].mean(1)
        return value

    def layers_toward(self, indices, targets, reach=0.85, start=0.003, step=0.0015):
        """How many surfaces lie between each face in `indices` and its target point, looking `reach` of the way there.
        A face with two or more is an outer layer, such as a shirt tied over trousers over the body inside them."""
        tree = self.tree()
        counts = np.zeros(len(indices), dtype=np.int64)
        for row, (i, target) in enumerate(zip(indices, targets)):
            centre = self.centre[i]
            towards = target - centre
            length = np.linalg.norm(towards)
            if length < 1e-6:
                continue
            direction = Vector(towards / length)
            origin, travelled = Vector(centre) + direction * start, start
            while True:
                hit = tree.ray_cast(origin, direction, float(length * reach - travelled))[0]
                if hit is None:
                    break
                counts[row] += 1
                moved = (hit - origin).length + step
                travelled += moved
                origin = origin + direction * moved
        return counts


def polyline(points, joints, radii=None):
    """Distance from each point to a chain of joints (less the radius there, when `radii` are given) and the nearest point."""
    joints = np.asarray(joints, dtype=float)
    radii = np.zeros(len(joints)) if radii is None else np.asarray(radii, dtype=float)
    best = np.full(len(points), np.inf)
    radius = np.zeros(len(points))
    nearest = np.zeros((len(points), 3))
    for a, b, ra, rb in zip(joints[:-1], joints[1:], radii[:-1], radii[1:]):
        t = np.clip((points - a) @ (b - a) / ((b - a) @ (b - a)), 0, 1)
        foot = a + t[:, None] * (b - a)
        distance = np.linalg.norm(points - foot, axis=1)
        closer = distance < best
        best[closer], radius[closer], nearest[closer] = distance[closer], (ra + t * (rb - ra))[closer], foot[closer]
    return best - radius, nearest


def outline(points, centre, radii, upper_power=3.0, lower_power=2.0):
    """Which points (x, z read from 3D points) fall inside a front-view outline: a superellipse, squarer above its
    centre (power 3 keeps the eye corners) and rounder below (power 2 follows the jaw)."""
    power = np.where(points[:, 2] > centre[1], upper_power, lower_power)
    return np.abs((points[:, 0] - centre[0]) / radii[0]) ** power + np.abs((points[:, 2] - centre[1]) / radii[1]) ** power < 1


def cut_in_front(obj, faces, candidates, surface, gap=0.0005, loose=None, loose_limit=150, linked=None):
    """Deletes the `candidates` faces lying more than `gap` metres in front of the `surface` faces, seen from the front,
    such as a hair lock hanging over an eye. Then pieces of `linked` faces left inside `loose` with at most
    `loose_limit` faces are deleted too. All four are boolean masks over `faces`. Returns (cut, loose) counts."""
    tree = faces.tree(surface)
    dead = set()
    for i in np.nonzero(candidates)[0]:
        c = faces.centre[i]
        hit = tree.ray_cast(Vector((c[0], -1.0, c[2])), FRONT)[0]
        if hit is not None and c[1] < hit.y - gap:
            dead.add(int(i))
    cut = len(dead)
    mesh = bmesh.new()
    mesh.from_mesh(obj.data)
    mesh.faces.ensure_lookup_table()
    removed_loose = 0
    if loose is not None:
        linked = candidates if linked is None else linked
        seen = set()
        for start in np.nonzero(loose)[0]:
            if start in seen or start in dead:
                continue
            island, stack = [], [mesh.faces[start]]
            seen.add(start)
            while stack and len(island) <= loose_limit:
                face = stack.pop()
                island.append(face.index)
                for edge in face.edges:
                    for other in edge.link_faces:
                        if other.index not in seen and other.index not in dead and linked[other.index]:
                            seen.add(other.index)
                            stack.append(other)
            if len(island) <= loose_limit and all(loose[i] for i in island):
                dead.update(island)
                removed_loose += len(island)
    bmesh.ops.delete(mesh, geom=[mesh.faces[i] for i in sorted(dead)], context="FACES_ONLY")
    mesh.to_mesh(obj.data)
    mesh.free()
    return cut, removed_loose


def mirror_patch(obj, faces, hole, source, overlap=0.005, depth=0.03, nudge=0.0006):
    """Replaces a broken front area with a mirror image (across x = 0) of the same area on the other side.
    `hole` is (x0, x1, z0, z1): faces wholly inside it and within `depth` metres behind the front surface are deleted.
    The `source` faces (a mask, such as skin) visible from the front in the mirrored box grown by `overlap` are copied
    across `nudge` metres forward, so the copy covers the hole's edges. Returns (deleted, copied) counts."""
    tree = faces.tree()
    x0, x1, z0, z1 = hole
    corners = faces.world[faces.vertices]
    inside = np.all((corners[..., 0] > x0) & (corners[..., 0] < x1) & (corners[..., 2] > z0) & (corners[..., 2] < z1), axis=1)
    doomed = []
    for i in np.nonzero(inside)[0]:
        front = tree.ray_cast(Vector((faces.centre[i, 0], -1.0, faces.centre[i, 2])), FRONT)[0]
        if front is not None and faces.centre[i, 1] < front.y + depth:
            doomed.append(int(i))
    c = faces.centre
    mirrored = source & (c[:, 0] > -x1 - overlap) & (c[:, 0] < -x0 + overlap) & (c[:, 2] > z0 - overlap) & (c[:, 2] < z1 + overlap)
    copied = faces.visible_from_front(np.nonzero(mirrored)[0], tree=tree)
    mesh = bmesh.new()
    mesh.from_mesh(obj.data)
    mesh.faces.ensure_lookup_table()
    uv_layer = mesh.loops.layers.uv[0]
    inverse = obj.matrix_world.inverted()
    copies = []
    for i in copied:
        face = mesh.faces[i]
        corners = []
        # Mirroring flips the winding, so the corners go in reverse to keep the face pointing outward.
        for loop in reversed(face.loops):
            w = obj.matrix_world @ loop.vert.co
            corners.append((inverse @ Vector((-w.x, w.y - nudge, w.z)), loop[uv_layer].uv.copy()))
        copies.append((corners, face.material_index))
    bmesh.ops.delete(mesh, geom=[mesh.faces[i] for i in doomed], context="FACES_ONLY")
    for corners, material_index in copies:
        face = mesh.faces.new([mesh.verts.new(co) for co, _ in corners])
        face.material_index = material_index
        for loop, (_, uv) in zip(face.loops, corners):
            loop[uv_layer].uv = uv
    mesh.to_mesh(obj.data)
    mesh.free()
    obj.data.update()
    return len(doomed), len(copied)


def median3(values):
    """3 x 3 median of a 2D array, with edge cells repeated past the border."""
    padded = np.pad(values, 1, mode="edge")
    rows, columns = values.shape
    return np.median(np.stack([padded[i:i + rows, j:j + columns] for i in range(3) for j in range(3)]), 0)


class Surface:
    """A clean surface rebuilt around a vertical axis: radius per (angle, height) on a grid, joined into the mesh with its
    own material and blank texture. Angle 0 faces -Y; positive angles turn toward +X."""

    def __init__(self, axis, angles, heights, radius, material_index, image):
        self.axis, self.angles, self.heights, self.radius = np.asarray(axis, dtype=float), angles, heights, radius
        self.material_index, self.image = material_index, image

    def at(self, u, v):
        """World points and angles at texture coordinates u (around) and v (up), by bilinear radius."""
        rows, columns = self.radius.shape
        x, y = np.clip(u, 0, 1) * (columns - 1), np.clip(v, 0, 1) * (rows - 1)
        j0, i0 = np.minimum(x.astype(int), columns - 2), np.minimum(y.astype(int), rows - 2)
        fx, fy = x - j0, y - i0
        r = (self.radius[i0, j0] * (1 - fx) * (1 - fy) + self.radius[i0, j0 + 1] * fx * (1 - fy)
             + self.radius[i0 + 1, j0] * (1 - fx) * fy + self.radius[i0 + 1, j0 + 1] * fx * fy)
        angle = self.angles[0] + np.clip(u, 0, 1) * (self.angles[1] - self.angles[0])
        z = self.heights[0] + np.clip(v, 0, 1) * (self.heights[1] - self.heights[0])
        points = np.stack([self.axis[0] + r * np.sin(angle), self.axis[1] - r * np.cos(angle), z], -1)
        return points, angle

    def ring(self, obj, low, high, offset=0.003, name="Band", colour=(0.03, 0.03, 0.035), roughness=0.35, steps=6):
        """Adds a band hugging the surface between heights `low` and `high`, `offset` metres proud of it with its top and
        bottom edges turned back in, in a plain material: a choker, a collar, a headband."""
        a0, a1 = self.angles
        z0, z1 = self.heights
        columns = self.radius.shape[1]
        u = np.linspace(0, 1, columns)
        levels = np.linspace(low, high, steps)
        rings = []
        for z, lift in [(low, 0.0)] + [(z, offset) for z in levels] + [(high, 0.0)]:
            points, _ = self.at(u, np.full(columns, (z - z0) / (z1 - z0)))
            outward = np.stack([np.sin(a0 + u * (a1 - a0)), -np.cos(a0 + u * (a1 - a0)), np.zeros(columns)], -1)
            rings.append(points + outward * lift)
        local = np.array(obj.matrix_world.inverted())
        material = bpy.data.materials.new(name)
        material.use_nodes = True
        bsdf = next(n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        bsdf.inputs["Base Color"].default_value = (*colour, 1)
        bsdf.inputs["Roughness"].default_value = roughness
        bsdf.inputs["Metallic"].default_value = 0.0
        obj.data.materials.append(material)
        index = len(obj.data.materials) - 1
        mesh = bmesh.new()
        mesh.from_mesh(obj.data)
        uv_layer = mesh.loops.layers.uv[0]
        verts = [[mesh.verts.new(p @ local[:3, :3].T + local[:3, 3]) for p in ring] for ring in rings]
        for lower, upper in zip(verts[:-1], verts[1:]):
            for j in range(columns - 1):
                for corners in ((lower[j], lower[j + 1], upper[j + 1]), (lower[j], upper[j + 1], upper[j])):
                    face = mesh.faces.new(corners)
                    face.material_index = index
                    face.smooth = True
                    for loop in face.loops:
                        loop[uv_layer].uv = (0.5, 0.5)
        mesh.to_mesh(obj.data)
        mesh.free()
        obj.data.update()
        return index


def rebuild_around(obj, faces, axis, angles, heights, surface, keep, step=0.002, clearance=0.003, surface_clearance=0.015,
                   surface_window=0.012, tuck=0.002, overlap_below=0.01, remove=None, mirror_from=None, name="Face",
                   texture_size=1024, roughness=0.7):
    """Replaces a broken head and neck (holes, folded eyes, shards) with one clean surface sampled around a vertical axis.

    Rays from outside toward the (x, y) `axis` find the outermost `surface` face (a mask, such as skin without hair) at
    each angle in `angles` (radians, 0 facing -Y) and height in `heights`, every `step` metres; misses are filled from
    around them and spikes and folds smoothed out. Every face inside that shell, or within `clearance` metres outside it
    (`surface_clearance` for the `surface` faces, whose sharp bits stick out past the smoothed shell, measured from its
    widest point within `surface_window` metres above or below), is deleted unless
    `keep` (a mask) holds it; hair hanging in front stays. Faces in `remove` (a mask, such as a crude choker to be
    replaced with Surface.ring) go wherever they are in the rebuilt area. `mirror_from` (-1 or 1, with `angles`
    symmetric about 0) gives both sides the shape of the -X or +X side, when the other is too broken to trust.
    The new surface is joined in with its top
    and sides tucked `tuck` metres in under the faces around it (hair there hides the line). Its lowest
    `overlap_below` metres instead lie just over the faces they meet, which are kept, so a straight edge shows there
    rather than their jagged one. It gets material `name` with a blank
    `texture_size` image mapped around (u) and up (v) for the caller to paint. Returns a Surface."""
    a0, a1 = angles
    z0, z1 = heights
    columns = int(round((a1 - a0) * 0.08 / step)) + 1
    rows = int(round((z1 - z0) / step)) + 1
    angle = np.linspace(a0, a1, columns)
    height = np.linspace(z0, z1, rows)
    tree = faces.tree(surface)
    reach = 0.3
    radius = np.full((rows, columns), np.nan)
    for i, z in enumerate(height):
        for j, a in enumerate(angle):
            outward = Vector((np.sin(a), -np.cos(a), 0.0))
            origin = Vector((axis[0], axis[1], z)) + outward * reach
            hit = tree.ray_cast(origin, -outward, reach)[0]
            if hit is not None and reach - (hit - origin).length > 0.02:
                radius[i, j] = reach - (hit - origin).length
    missing = np.isnan(radius)
    radius = fill(np.repeat(np.nan_to_num(radius)[..., None], 3, -1), missing, radii=(2, 4, 8, 16), passes=2)[..., 0]
    radius = blur(median3(median3(radius)), 1)
    if mirror_from:
        if not np.isclose(a0, -a1):
            raise ValueError("mirror_from needs angles symmetric about 0")
        kept = angle * mirror_from > 0
        radius = np.where(kept[None, :], radius, radius[:, ::-1])
    shell = Surface(axis, angles, heights, radius, None, None)

    # Delete what lies inside the new shell (or just outside it), except what is kept.
    relative = faces.centre[:, :2] - np.asarray(axis)
    face_angle = np.arctan2(relative[:, 0], -relative[:, 1])
    face_radius = np.linalg.norm(relative, axis=1)
    within = (face_angle > a0) & (face_angle < a1) & (faces.centre[:, 2] > z0 + overlap_below) & (faces.centre[:, 2] < z1) & ~keep
    def shell_radius(dz=0.0):
        v = (faces.centre[:, 2] + dz - z0) / (z1 - z0)
        return np.linalg.norm(shell.at((face_angle - a0) / (a1 - a0), v)[0][:, :2] - np.asarray(axis), axis=1)
    # Old surface faces are measured against the shell's widest point within `surface_window` above or below them,
    # which catches pieces hanging under an overhang such as the chin.
    widest = np.max([shell_radius(dz) for dz in np.linspace(-surface_window, surface_window, 7)], 0)
    removed = np.zeros(len(faces), dtype=bool) if remove is None else remove
    doomed = np.nonzero(within & ((face_radius < np.where(surface, widest + surface_clearance, shell_radius() + clearance)) | removed))[0]

    border = np.zeros((rows, columns), dtype=bool)
    border[-1, :] = border[:, [0, -1]] = True
    over = (height < z0 + overlap_below)[:, None] & ~border
    tucked = np.where(border, radius - tuck, np.where(over, radius + 0.0007, radius))
    world = np.stack([axis[0] + tucked * np.sin(angle)[None, :], axis[1] - tucked * np.cos(angle)[None, :],
                      np.broadcast_to(height[:, None], (rows, columns))], -1).reshape(-1, 3)
    local = np.array(obj.matrix_world.inverted())
    world = world @ local[:3, :3].T + local[:3, 3]
    mesh = bmesh.new()
    mesh.from_mesh(obj.data)
    mesh.faces.ensure_lookup_table()
    bmesh.ops.delete(mesh, geom=[mesh.faces[i] for i in doomed], context="FACES_ONLY")
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    bsdf = next(n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Metallic"].default_value = 0.0
    texture = material.node_tree.nodes.new("ShaderNodeTexImage")
    texture.image = bpy.data.images.new(name, texture_size, texture_size, alpha=True)
    material.node_tree.links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
    obj.data.materials.append(material)
    material_index = len(obj.data.materials) - 1
    uv_layer = mesh.loops.layers.uv[0]
    verts = [mesh.verts.new(p) for p in world]
    uv = lambda i, j: (j / (columns - 1), i / (rows - 1))
    for i in range(rows - 1):
        for j in range(columns - 1):
            # Corners go around then up, so the faces point outward.
            for corners in (((i, j), (i, j + 1), (i + 1, j + 1)), ((i, j), (i + 1, j + 1), (i + 1, j))):
                face = mesh.faces.new([verts[a * columns + b] for a, b in corners])
                face.material_index = material_index
                face.smooth = True
                for loop, (a, b) in zip(face.loops, corners):
                    loop[uv_layer].uv = uv(a, b)
    mesh.to_mesh(obj.data)
    mesh.free()
    obj.data.update()
    print("REBUILT", {"grid": [rows, columns], "missed": int(missing.sum()), "deleted": len(doomed)})
    return Surface(axis, angles, heights, radius, material_index, texture.image)


def nearest_colour(faces, mask, points, pixels):
    """The texture colour (from `pixels`, bottom row first as image.pixels gives) of the nearest `mask` face at each
    world point, read at the nearest spot on that face through its UVs. Lets new geometry carry on the colour of the
    old surface it meets."""
    subset = np.nonzero(mask)[0]
    tree = faces.tree(mask)
    height, width = pixels.shape[:2]
    flat = points.reshape(-1, 3)
    colours = np.zeros((len(flat), 3))
    for row, point in enumerate(flat):
        location, _, index, _ = tree.find_nearest(Vector(point))
        if location is None:
            continue
        face = subset[index]
        a, b, c = faces.world[faces.vertices[face]]
        v0, v1, v2 = b - a, c - a, np.array(location) - a
        d00, d01, d11, d20, d21 = v0 @ v0, v0 @ v1, v1 @ v1, v2 @ v0, v2 @ v1
        denominator = d00 * d11 - d01 * d01
        if abs(denominator) < 1e-18:
            weights = np.array([1.0, 0.0, 0.0])
        else:
            w1 = (d11 * d20 - d01 * d21) / denominator
            w2 = (d00 * d21 - d01 * d20) / denominator
            weights = np.array([1 - w1 - w2, w1, w2])
        uv = weights @ faces.uv[faces.corners[face]]
        colours[row] = pixels[int(np.clip(uv[1], 0, 1) * (height - 1)), int(np.clip(uv[0], 0, 1) * (width - 1)), :3]
    return colours.reshape(points.shape)


def project_reference(points, reference, anchor, crop):
    """The colour a front-view reference (a top-row-first array of its `crop` box, as from read_image) puts on each
    world point, lined up as in project_front, and whether the point falls inside the reference."""
    height, width = reference.shape[:2]
    x0, y0, x1, y1 = crop
    pixel_x = anchor["pixel"][0] + points[..., 0] / anchor["metres_per_pixel"]
    pixel_y = anchor["pixel"][1] - (points[..., 2] - anchor["z"]) / anchor["metres_per_pixel"]
    column = (pixel_x - x0) / (x1 - x0) * (width - 1)
    row = (pixel_y - y0) / (y1 - y0) * (height - 1)
    inside = (column >= 0) & (column <= width - 1) & (row >= 0) & (row <= height - 1)
    column, row = np.clip(column, 0, width - 1.001), np.clip(row, 0, height - 1.001)
    c0, r0 = column.astype(int), row.astype(int)
    fc, fr = (column - c0)[..., None], (row - r0)[..., None]
    rgb = reference[..., :3]
    colour = (rgb[r0, c0] * (1 - fc) * (1 - fr) + rgb[r0, c0 + 1] * fc * (1 - fr)
              + rgb[r0 + 1, c0] * (1 - fc) * fr + rgb[r0 + 1, c0 + 1] * fc * fr)
    return colour, inside


def project_front(obj, faces, indices, image_path, anchor, crop, name="Face", roughness=0.7):
    """Paints a reference image onto `indices` faces from the front, in a new material of their own.
    `anchor` is {"pixel": [x, y], "z": metres, "metres_per_pixel": m}: the reference pixel that lands on x = 0 at that
    height, such as the midpoint between the eyes. `crop` is the (x0, y0, x1, y1) box of the reference the image file
    holds, in reference pixels, top row first. Returns the new material's index."""
    mesh = obj.data
    loops = faces.corners[indices].ravel()
    points = faces.world[faces.loop_vertex[loops]]
    pixel_x = anchor["pixel"][0] + points[:, 0] / anchor["metres_per_pixel"]
    pixel_y = anchor["pixel"][1] - (points[:, 2] - anchor["z"]) / anchor["metres_per_pixel"]
    x0, y0, x1, y1 = crop
    uv = faces.uv.copy()
    uv[loops, 0] = (pixel_x - x0) / (x1 - x0)
    uv[loops, 1] = 1 - (pixel_y - y0) / (y1 - y0)
    mesh.uv_layers[0].data.foreach_set("uv", uv.ravel())
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    bsdf = next(n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Metallic"].default_value = 0.0
    texture = material.node_tree.nodes.new("ShaderNodeTexImage")
    texture.image = bpy.data.images.load(image_path, check_existing=True)
    material.node_tree.links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
    mesh.materials.append(material)
    index = len(mesh.materials) - 1
    assigned = faces.material.copy()
    assigned[indices] = index
    mesh.polygons.foreach_set("material_index", assigned)
    mesh.update()
    return index


def soften_normals(obj, amount, rounds=10, centre=None, radii=None):
    """Blends each vertex normal toward a smoother one by `amount` (0..1 per vertex) and stores the result as custom
    normals. The smoother normal comes from a copy of the mesh whose positions are averaged over their neighbours
    `rounds` times, or, with `centre` and `radii` (world space, metres), from the ellipsoid they describe, which shades a
    low-poly face as one rounded surface instead of lighting each facet on its own. Vertices at one position share a
    normal, so texture seams stay invisible."""
    mesh = obj.data
    matrix = np.array(obj.matrix_world)
    co = np.empty(len(mesh.vertices) * 3)
    mesh.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    _, same = np.unique(np.round(co, 5), axis=0, return_inverse=True)
    same = same.ravel()
    totals = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("loop_total", totals)
    if (totals != 3).any():
        raise ValueError(f"{obj.name} has faces that are not triangles")
    loops = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("vertex_index", loops)
    triangles = same[loops.reshape(-1, 3)]
    count = same.max() + 1
    points = np.zeros((count, 3))
    points[same] = co

    def vertex_normals(p):
        face = np.cross(p[triangles[:, 1]] - p[triangles[:, 0]], p[triangles[:, 2]] - p[triangles[:, 0]])
        summed = np.zeros((count, 3))
        for corner in range(3):
            np.add.at(summed, triangles[:, corner], face)
        return summed / np.maximum(np.linalg.norm(summed, axis=1, keepdims=True), 1e-12)

    original = vertex_normals(points)
    if centre is not None:
        world = points @ matrix[:3, :3].T + matrix[:3, 3]
        smooth_world = (world - np.asarray(centre)) / np.asarray(radii, dtype=float) ** 2
        smooth = smooth_world @ matrix[:3, :3]
        smooth /= np.maximum(np.linalg.norm(smooth, axis=1, keepdims=True), 1e-12)
    else:
        edges = np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]])
        degree = np.bincount(edges.ravel(), minlength=count)
        smoothed = points.copy()
        for _ in range(rounds):
            total = np.zeros((count, 3))
            np.add.at(total, edges[:, 0], smoothed[edges[:, 1]])
            np.add.at(total, edges[:, 1], smoothed[edges[:, 0]])
            smoothed = np.where(degree[:, None] > 0, total / np.maximum(degree, 1)[:, None], smoothed)
        smooth = vertex_normals(smoothed)
    weight = np.bincount(same, np.broadcast_to(np.asarray(amount, dtype=float), len(co))) / np.bincount(same)
    blended = original * (1 - weight[:, None]) + smooth * weight[:, None]
    blended /= np.maximum(np.linalg.norm(blended, axis=1, keepdims=True), 1e-12)
    mesh.normals_split_custom_set_from_vertices(blended[same])
    mesh.update()


def eyelid_offsets(points, centre_x, half_width, levels, targets, arch=0.0, fade=0.35, slant=0.0):
    """World offsets for a shape key that move one painted eye's lids: each point within `half_width` of `centre_x` has
    its height remapped piecewise-linearly from `levels` (bottom to top, such as cheek, lower lash, upper lash and the
    skin under the brow, which stay where they are at the ends) to `targets`, so the painted upper lash can be laid on
    the lower one. The levels sit `arch` metres lower at the ends of the eye than across its middle. The move is whole
    over the middle of the eye and fades out over its last `fade` of the width on each side; `slant` (-1..1) closes the
    +X end more than the -X end, or the reverse when negative."""
    across = (points[:, 0] - centre_x) / half_width
    drop = arch * np.clip(across, -1, 1) ** 2
    z = points[:, 2] + drop
    moved = np.interp(z, levels, targets)
    weight = np.clip((1 - np.abs(across)) / fade, 0, 1) * np.clip(1 + slant * across, 0, 1)
    offsets = np.zeros_like(points)
    offsets[:, 2] = np.where((z >= levels[0]) & (z <= levels[-1]), (moved - z) * weight, 0.0)
    return offsets


def nudge(points, centre, radius, offset):
    """World offsets for a shape key that move the points near `centre` by `offset`, easing to nothing at `radius`."""
    distance = np.clip(1 - np.linalg.norm(points - np.asarray(centre), axis=1) / radius, 0, 1)
    return (distance * distance * (3 - 2 * distance))[:, None] * np.asarray(offset, dtype=float)


def add_shape_key(obj, name, offsets):
    """Adds a shape key that moves each vertex by its world offset (vertices x 3), adding the basis key first if needed."""
    if obj.data.shape_keys is None:
        obj.shape_key_add(name="Basis", from_mix=False)
    key = obj.shape_key_add(name=name, from_mix=False)
    local = np.asarray(offsets) @ np.linalg.inv(np.array(obj.matrix_world)[:3, :3]).T
    co = np.empty(len(obj.data.vertices) * 3, dtype=np.float32)
    obj.data.shape_keys.key_blocks["Basis"].data.foreach_get("co", co)
    key.data.foreach_set("co", (co.reshape(-1, 3) + local).ravel().astype(np.float32))
    return key


def split_material(obj, name, mask, source=0):
    """Moves the faces in `mask` that use material `source` onto a copy of it named `name`. Returns the copy's index."""
    mesh = obj.data
    copy = mesh.materials[source].copy()
    copy.name = name
    mesh.materials.append(copy)
    index = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("material_index", index)
    index[mask & (index == source)] = len(mesh.materials) - 1
    mesh.polygons.foreach_set("material_index", index)
    mesh.update()
    return len(mesh.materials) - 1


def bake(obj, face_colours=None, size=2048, skip=()):
    """Bakes per-face RGB colours (faces x 3), or with None each texel's world position, into texture space by the first
    UV map: (size, size, 3), bottom row first like image.pixels. Faces of the `skip` materials, whose UVs point into
    another image, bake into a throwaway image instead."""
    mesh = obj.data
    count = len(mesh.polygons)
    material = bpy.data.materials.new("_bake")
    material.use_nodes = True
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    emission = nodes.new("ShaderNodeEmission")
    output = nodes.new("ShaderNodeOutputMaterial")
    links.new(emission.outputs["Emission"], output.inputs["Surface"])
    attribute_name = "_bake_colour"
    if face_colours is None:
        # Positions are shifted by 2 m so no channel is negative while baking.
        geometry = nodes.new("ShaderNodeNewGeometry")
        shift = nodes.new("ShaderNodeVectorMath")
        shift.operation = "ADD"
        shift.inputs[1].default_value = (2.0, 2.0, 2.0)
        links.new(geometry.outputs["Position"], shift.inputs[0])
        links.new(shift.outputs["Vector"], emission.inputs["Color"])
    else:
        attribute = mesh.attributes.new(attribute_name, "FLOAT_COLOR", "FACE")
        rgba = np.ones((count, 4), dtype=np.float32)
        rgba[:, :3] = face_colours
        attribute.data.foreach_set("color", rgba.ravel())
        source = nodes.new("ShaderNodeAttribute")
        source.attribute_name = attribute_name
        links.new(source.outputs["Color"], emission.inputs["Color"])
    image = bpy.data.images.new("_baked", size, size, float_buffer=True)
    target = nodes.new("ShaderNodeTexImage")
    target.image = image
    nodes.active = target
    throwaway = material.copy()
    throwaway.node_tree.nodes.active.image = bpy.data.images.new("_throwaway", 64, 64)
    materials = list(mesh.materials)
    indices = np.empty(count, dtype=np.int64)
    mesh.polygons.foreach_get("material_index", indices)
    mesh.materials.clear()
    mesh.materials.append(material)
    mesh.materials.append(throwaway)
    mesh.polygons.foreach_set("material_index", np.isin(indices, list(skip)).astype(np.int64))
    scene = bpy.context.scene
    engine = scene.render.engine
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    scene.render.bake.margin = 3
    for other in bpy.context.view_layer.objects:
        other.select_set(other == obj)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.bake(type="EMIT")
    scene.render.engine = engine
    mesh.materials.clear()
    for m in materials:
        mesh.materials.append(m)
    mesh.polygons.foreach_set("material_index", indices)
    if face_colours is not None:
        mesh.attributes.remove(mesh.attributes[attribute_name])
    pixels = np.array(image.pixels[:], dtype=np.float32).reshape(size, size, 4)[..., :3]
    bpy.data.images.remove(throwaway.node_tree.nodes.active.image)
    bpy.data.images.remove(image)
    bpy.data.materials.remove(throwaway)
    bpy.data.materials.remove(material)
    return pixels - 2.0 if face_colours is None else pixels


def repaint(rgb, mask, colour, low, high, reference=None, shade=None):
    """Paints `colour` (one colour, or one per texel) over `mask` (0..1 per texel), keeping the texture's own light and
    shade but clamped to between `low` and `high` times its median over the mask (or over `reference`), which flattens
    stains and painted-in light. `shade` is the brightness to keep, when several repaints should all keep the original's."""
    brightness = rgb @ BRIGHTNESS if shade is None else shade
    median = np.median(brightness[(mask > 0.9) if reference is None else reference])
    shaded = np.asarray(colour) * np.clip(brightness / median, low, high)[..., None]
    return rgb * (1 - mask[..., None]) + shaded * mask[..., None]


def band(f, width, soft):
    """1 inside [0, width) of a repeating 0..1 coordinate, easing out over `soft` at both edges so thin texels do not alias."""
    distance = np.minimum(np.abs(f - width / 2), 1 - np.abs(f - width / 2))
    return np.clip((width / 2 - distance) / soft + 0.5, 0, 1)


def plaid(position, worn, period, base, band_colour, crossing, thread, thread_weight=0.45, band_width=0.45, thread_at=0.69):
    """A check pattern drawn by surface position (from bake(obj)): bands of `band_colour` run around the garment and
    down the body over `base`, `crossing` where both meet, with a thin `thread` line in each repeat. The bands go round
    the centre of the `worn` texels (a mask of the garment) with a whole number of repeats, so they meet without a seam.
    Returns (rgb, repeats around)."""
    garment = position[worn]
    low, high = np.percentile(garment, 2, 0), np.percentile(garment, 98, 0)
    centre, half = (low + high) / 2, (high - low) / 2
    repeats = round(np.pi * (half[0] + half[1]) / period)
    around = np.arctan2((position[..., 0] - centre[0]) / half[0], -(position[..., 1] - centre[1]) / half[1]) * (repeats * period / (2 * np.pi))
    fu, fv = np.mod(around / period, 1), np.mod(position[..., 2] / period, 1)
    bu, bv = band(fu, band_width, 0.07), band(fv, band_width, 0.07)
    both, either = bu * bv, np.clip(bu + bv - bu * bv, 0, 1)
    line = np.maximum(band(np.mod(fu - thread_at, 1), 0.06, 0.04), band(np.mod(fv - thread_at, 1), 0.06, 0.04)) * (1 - both)
    pattern = (np.asarray(base) * (1 - either)[..., None] + np.asarray(band_colour) * (either - both)[..., None]
               + np.asarray(crossing) * both[..., None])
    return pattern * (1 - thread_weight * line[..., None]) + np.asarray(thread) * (thread_weight * line[..., None]), repeats


def read_image(path):
    """An image file's RGBA as floats, top row first."""
    image = bpy.data.images.load(path)
    width, height = image.size
    pixels = np.array(image.pixels[:], dtype=np.float32).reshape(height, width, 4)[::-1].copy()
    bpy.data.images.remove(image)
    return pixels


def write_image(pixels, path):
    """Saves a top-row-first RGBA float array as a PNG."""
    height, width = pixels.shape[:2]
    image = bpy.data.images.new("_written", width, height, alpha=True)
    image.pixels = np.ascontiguousarray(pixels[::-1]).ravel()
    image.filepath_raw = path
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def save_texture(pixels, name, path):
    """Saves a bottom-row-first RGBA array (as image.pixels gives) as a PNG and returns it as a Blender image."""
    height, width = pixels.shape[:2]
    image = bpy.data.images.get(name) or bpy.data.images.new(name, width, height, alpha=True)
    image.pixels = np.ascontiguousarray(pixels).ravel()
    image.filepath_raw = path
    image.file_format = "PNG"
    image.save()
    return image


def crop(source, target, box, scale=1.0):
    """Saves the (x0, y0, x1, y1) box of an image (top row first) as a PNG, resized by `scale`."""
    x0, y0, x1, y1 = box
    pixels = read_image(source)[y0:y1, x0:x1]
    image = bpy.data.images.new("_crop", x1 - x0, y1 - y0, alpha=True)
    image.pixels = np.ascontiguousarray(pixels[::-1]).ravel()
    image.scale(int((x1 - x0) * scale), int((y1 - y0) * scale))
    image.filepath_raw = target
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def grow(mask, steps):
    """Widens a boolean image mask by `steps` pixels (4-connected)."""
    for _ in range(steps):
        grown = mask.copy()
        grown[1:] |= mask[:-1]
        grown[:-1] |= mask[1:]
        grown[:, 1:] |= mask[:, :-1]
        grown[:, :-1] |= mask[:, 1:]
        mask = grown
    return mask


def blur(values, radius):
    """A box blur of `radius` pixels over the first two axes, with edge pixels repeated past the border."""
    for axis in (0, 1):
        padding = [(radius + 1, radius) if i == axis else (0, 0) for i in range(values.ndim)]
        summed = np.cumsum(np.pad(values, padding, mode="edge"), axis=axis)
        size = summed.shape[axis]
        values = (np.take(summed, range(2 * radius + 1, size), axis=axis) - np.take(summed, range(0, size - 2 * radius - 1), axis=axis)) / (2 * radius + 1)
    return values


def fill(rgb, mask, radii=(6, 12, 24, 48), passes=3):
    """Repaints the `mask` pixels from the pixels around them: each is the blurred average of the unmasked pixels within
    the smallest radius that reaches enough of them, so a strand across a cheek becomes the cheek's skin."""
    known = (~mask).astype(np.float32)
    filled = np.zeros_like(rgb)
    done = np.zeros(mask.shape, dtype=bool)
    for radius in radii:
        total, weight = rgb * known[..., None], known
        for _ in range(passes):
            total, weight = blur(total, radius), blur(weight, radius)
        reached = (weight > 0.05) & ~done
        filled[reached] = total[reached] / weight[reached][:, None]
        done |= reached
    return np.where(mask[..., None], filled, rgb)


def mirror_block(rgb, box, axis_x, fade=(20, 30)):
    """Copies the (x0, y0, x1, y1) block (top row first) mirrored across the column `axis_x`, blending it in over
    `fade` (rows, columns) pixels at its edges, such as one eyebrow onto the side where hair hides the other."""
    x0, y0, x1, y1 = box
    block = rgb[y0:y1, x0:x1][:, ::-1]
    rows, columns = np.arange(y1 - y0), np.arange(x1 - x0)
    weight = np.clip(np.minimum(np.minimum(rows, rows[::-1])[:, None] / fade[0], np.minimum(columns, columns[::-1])[None, :] / fade[1]), 0, 1)
    left = 2 * axis_x - x1
    result = rgb.copy()
    target = result[y0:y1, left:left + (x1 - x0)]
    result[y0:y1, left:left + (x1 - x0)] = target * (1 - weight[..., None]) + block * weight[..., None]
    return result
