# vera-world-kit

Generic Blender and Node pipeline that builds VERA region GLBs and resident avatars from content kept outside the repo.

Each tool reads its input from a content folder you point it at: a region folder, or an avatar recipe.

## Requirements

- Blender 5.2, with the MPFB extension (MakeHuman) and the VRM add-on
- Node (tested on 26), with `npm install` run in this repo
- `basisu` on the PATH, for KTX2 texture compression
- A checkout of the VERA app with `npm install` done, named by `VERA_APP`: the nav tools run its own collision, navigation and layout code, and the Node tools load `three` and `@pixiv/three-vrm` from its `node_modules`

## Layout

```
blender/   region builder: geometry helpers, pixel-font signs, painted lighting, chunked export, pipeline runner
nav/       layout parse and navigation check on a region GLB, plus debugging probes
avatars/   MakeHuman build, fused-mesh repair and rigging with spring bones, GLB to VRM conversion, scaling, tinting, KTX2 compression, low-detail bodies, contact sheets, check renders, recipe runner
tools/     GLB fingerprinting for comparing builds, swapping a rebuilt GLB into an app region, lining up an FBX clip's hips with another clip
```

## Regions

A region is a folder in the content folder with a `region.py` config module and the region's own build scripts. The build scripts import `lib`, `kit` and `signs` from `blender/`.

`region.py` provides:

| Name | Meaning |
|---|---|
| `OUT` | Path of the GLB to write |
| `TEXTURES` | Folder for generated textures and sign images |
| `BUILD` | The region's scripts, run in order |
| `DEFAULT_COLLECTION` | Collection geometry goes into when none is named |
| `LIT_COLLECTIONS` | Collections the lighting paints |
| `EXPORT_COLLECTIONS` | Collections the export includes |
| `INTERIOR_COLLECTION` | Collection whose contents split into per-building chunks |
| `STOREY` | Floor-to-floor height, for indoor light |
| `SKY_BOX` | `(x0, y0, x1, y1, top)` of the sky walls |
| `BRICK_COLOURS` | Wall colours that get the brick texture |
| `TEXTURE_RULES` | `(material name substring, texture kind or None)` pairs |
| `EMISSIVE` | Material name substrings that stay unlit |
| `BACKDROP_CARDS` | Name prefixes of flat cards that neither subdivide nor cast shadows |
| `BACKDROP_NAMES` | Name prefixes exported as the always-drawn backdrop |
| `LANDMARKS` | Name prefixes kept with the street even inside a building |
| `inside_rects()` | `(x0, y0, x1, y1, top)` boxes lit as indoors, the first match winning; an optional sixth item sets that room's light colour |
| `enterable()` | `{building: (x0, y0, x1, y1, roof)}` for interior chunks |

Optional: `SUN`, `SUN_COLOR`, `SKY_COLOR`, `INSIDE_COLOR`, `SKY_BANDS`, `CELL`, `STREET_DRAW_DISTANCE`, `INTERIOR_DRAW_DISTANCE`, `LOW_DETAIL_MIN_SIZE`.

Printed artwork (logos, menus, screens, posters, patterns) is painted on a `signs.Canvas` in texels and shown with `signs.printed_material` on a `lib.picture`, which can face any way and be round. The look keeps a printed image's UVs and colours, and the export packs it into the sign atlas. The pixel font has lowercase and accented letters: `Canvas.text` keeps the case it is given, while sign text is printed in capitals unless `keep_case=True` is passed. A material made with `alpha` below 1 exports as unlit and alpha-blended, for glass. `lib.octahedron` makes hanging decor (lanterns, lamps) whose faces are too steep for the navigation grid to stand on.

Build, light and export in the open Blender file:

```python
KIT = "/path/to/vera-world-kit/blender"
REGION = "/path/to/content/regions/<region>"
exec(open(KIT + "/pipeline.py").read(), {"KIT": KIT, "REGION": REGION})
```

Pass `"STEPS": ("export",)` to run only some of `build`, `look` and `export`. The run is logged to `<region>/pipeline.log`.

Check the result:

```bash
VERA_APP=/path/to/app nav/region-check.sh /path/to/region.glb
```

It writes `layout.json` and floor maps next to the GLB, and reports zones, spots, long routes and blockers. Set `BLOCKERS` to a comma-separated list of the region's blocking object ids to check their seals; without it the Undercroft's blockers are checked.

Put a rebuilt GLB into a region that already exists in the app:

```bash
VERA_APP=/path/to/app tools/region-swap.sh <region id> /path/to/region.glb [backup folder]
```

It does what the app's region update does (parse the layout, store the file beside the region's current GLB, update the region, drop passage links whose passage is gone), refuses when the layout parser warns, and copies the previous GLB into the backup folder (default: the GLB's folder) before deleting it.

## Avatars

A recipe JSON lists the bodies to build. Paths are relative to the recipe.

```json
{
  "author": "VRM author field",
  "bones": "mpfb",
  "ktx": "ktx-folder",
  "bodies": [
    {"key": "a", "name": "A", "height": 1.7, "makehuman": {"macro": {}, "skin": "", "hair": "", "clothes": []}, "tint": {}},
    {"key": "b", "source": "sources/b.vrm", "tint": {"name": "B", "tints": [["material regex", [1, 1, 1]]]}}
  ]
}
```

1. MakeHuman bodies: in Blender, run `avatars/mpfb_build.py` with `RECIPE` and `OUT` set, and optionally `ONLY`. It writes `mpfb-<key>.glb`.
2. All bodies: `node avatars/bodies.mjs <recipe.json> [key ...]` converts or copies each body to `body-<key>.vrm` (a source body with `"height"` is scaled to that height, measured over the whole mesh including hair), tints it, and writes a KTX2-compressed copy to the `ktx` folder. Colour textures are compressed as ETC1S, the smallest; a body's `"uastc"` list of material names (such as `["Body"]` for a face that must stay sharp) encodes those materials' colour textures as UASTC instead, several times larger but true to fine detail. Bodies marked `"unused"` are skipped unless named. Set `BLENDER` when Blender isn't at the macOS default path.

### Fused meshes

A body generated as one textured shell with no skeleton (image-to-3D output) is rigged by `avatars/rig.py` from a `"rig"` entry:

```json
{"key": "c", "name": "C", "height": 1.65,
 "rig": {"source": "sources/c.glb", "triangles": 60000, "joints": {}, "chains": [
   {"name": "hair_l", "parent": "head", "bones": 5, "falloff": 0.03, "colour": [[0.15, 0.28, 0.42], 0.2], "region": {"box": [[0.0, -0.05, 0.84], [0.3, 0.35, 1.47]]}},
   {"name": "strap", "parent": "pelvis", "falloff": 0.015, "region": {"box": [[-0.13, -0.26, 0.72], [-0.05, -0.18, 0.95]]}, "points": [[-0.09, -0.19, 0.95], [-0.08, -0.23, 0.72]]}]},
 "springs": {"hair": {"chains": ["hair_l"], "stiffness": 0.9, "gravity": 0.3, "drag": 0.4, "radius": 0.03, "colliders": ["head", "spine_03", "upperarm_l"]}}}
```

The source must stand in a T- or A-pose facing -Y. `rig.py` scales it to `height`, reduces it toward `triangles` while keeping edges short enough to bend, places the joints from the mesh (`joints` overrides any of them, in metres; an arm whose four joints are all given is not searched for, which rigs arms held too close to the body to be found, and a given `head` or `neck_01` also spaces the spine and collarbones, for when hair in front of the neck misleads the chin search) and weights the body. Each chain adds bones through `points`, or along its region when `points` is left out, and takes over the region's vertices: `region` is a box, sphere or capsule softened over `falloff` metres, `colour` keeps vertices whose texture colour is within the given distance, which separates hair from the clothes it is fused to, and `material` keeps vertices whose faces mostly use one of the named materials, for parts whose colours match what lies under them. Neighbouring regions should overlap by twice their `falloff`, or the vertices along the border fall back to the nearest body bone.

Image-to-3D shells are layered: a whole body sits under the clothes and hair lies in many buried sheets. These rig options keep such a mesh light without tearing it:

```json
"rig": {"source": "c.glb", "cull": {"see_through": ["Hair", "Flannel"]}, "triangles": 90000, "reduce": ["Hair"], "atlas": {"Body": 2048, "Flannel": 1024}, "detach": ["Hair"], "chains": []}
```

`cull` removes faces that no ray from them escapes in any of 48 directions, keeping two rings of faces around every visible one so no holes open at their edges; faces of `see_through` materials hide nothing, so the body under swinging hair or cloth stays. `reduce` collapses only the named materials toward `triangles`, because collapsing layered clothing pushes it through the body under it. `atlas` gives each named material its own texture of the given size, laid out afresh with gaps between islands (`atlas_margin`, in UV units) and its colour baked across, the gaps filled with their islands' colours: generated textures pack every part edge to edge, so at a distance one part's colour bleeds into the next, such as hair red into clothes. A material whose faces are too small for any texture to give each a pixel, such as layered hair, is better left on the old texture. `detach` cuts the named materials loose from the faces around them, so a strand fused to an arm swings with its chain instead of stretching between the two. `bodies.mjs` writes `rigged-<key>.glb`, then `convert.py` adds one VRM spring per chain and a capsule collider on each bone in a spring group's `colliders`. `node avatars/vrmcheck.mjs` reports the spring joints and colliders the app loads.

A leg whose five joints (`thigh`, `calf`, `foot`, `ball`, `toe`) are all given in `joints` is not searched for, like an arm with all four, so bent, crossed or cloth-covered legs still rig. A chain with `"rigid": true` gives all its vertices to its first bone, whose head is the chain's first point, so a separate piece such as a halo or a floating crystal turns about that point. Parent such a piece to a spine bone or the head: the VRM export stores arm bones in an estimated T-pose that three-vrm replaces with the bind pose, so a bone hung from an arm or hand lands away from it. A chain's `"exclude"` lists regions whose vertices it leaves alone, each softened over its own `"falloff"`; with a `"connected"` point an excluded region drops only the vertices joined to it, such as the leg skin under a ribbon chain, and leaves loose cloth near the leg in the chain. Body weights are solved with bone heat on a voxel copy of the mesh that leaves out the `"detach"` materials and any `"proxy_skip"` materials (an inner copy of a surface, such as a head core); a solve that leaves a bone without weights is retried on coarser copies, and the build prints any bone still without skin weights. A body's `"limits"` list regions where only the listed bones may move the body (`{"region", "falloff", "bones", "nearest", "connected", "colour", "strongest", "joint_blend", "smooth"}`, later entries over earlier ones; `"colour"` keeps only vertices of that texture colour, as for chains, such as a leather pouch on cloth; `"strongest"` keeps only vertices the bones it lists move by more than half, fading them in up to four fifths, such as the arm in a region that also reaches the torso); with `"nearest"` the region's vertices follow the listed bones nearest them, ignoring bone heat, so stacked layers of clothing move together. With `"joint_blend"` (metres) the two listed bones, a parent and its child, share the region's vertices by how far past the child's head each lies, blending over that distance either side: an auto-rig that blends an elbow over several centimetres bends it as an arc with no point. With `"smooth"` (metres, and no `"bones"`) each vertex in the region takes the mean weights of every vertex within that distance, whatever surface it is on, so stacked layers of clothing that got different weights from an auto-rig move together instead of crossing. `holdpose.mjs in.vrm out.vrma` writes a VRM animation that holds a body in the pose its mesh was skinned in, for an idle that keeps a model's own pose; `pose.mjs --clip` plays `.vrma` files as well as Mixamo FBX.

With `"keep_skeleton": true` a source that already has a skeleton (an auto-rig, or `transfer_rig.py` output) keeps its armature and skin weights. `bodies.mjs` maps its humanoid bones by the names in `mixamo_bones.json` (Mixamo, `mixamorig:` prefix) or `meshy_bones.json` (Meshy's own auto-rig, unprefixed, no finger bones).

When `convert.py`'s bone map names the hips and head bones, a body whose file leaves it lying down (an exporter's up axis written into its nodes) is stood up, hips to head along +Z, before it is written as a VRM.

`avatars/fit_hair.py` fits a separately generated hair model (generated on a plain mannequin head) onto a body's head and makes it ready to join that body: `blender -b --python fit_hair.py -- '{"hair": "hair.fbx", "body": "body.glb", "output": "hair.glb"}'`. It finds the mannequin by texture colour, scales the hair so the mannequin's skull matches the body's, moves the mannequin's cap onto the body's head, removes the hair faces lying on the mannequin or on the body's face, reduces the hair toward `triangles`, removes the faces in any `drop` boxes and the loose pieces of fewer than `min_piece` triangles, and refills the texels Meshy painted in the mannequin's colour from the hair around them. The output is the hair alone on one material named `Hair`; the body's own preparation script joins it to the rigged body, weighted to the head, before `rig.py` adds the hair chains.

`avatars/fit_glasses.py` fits a separately generated pair of glasses onto a body's face: `blender -b --python fit_glasses.py -- '{"glasses": "glasses.fbx", "output": "glasses.glb", "eyes": [x, y, z], "width": 0.155}'`. `eyes` is the point between the pupils on the face's surface and `width` the frame's width, both in the body's metres. It scales the glasses to `width`, centres the lenses on `eyes` `gap` metres in front of the face, finds the lenses by their pale texture colour at the front of the frame, repaints them in `lens_colour` and reduces the glasses toward `triangles`. The output is the glasses alone, the frame on a `Glasses` material and the lenses on `Lens`; the body's preparation script joins them weighted to the head, and the body's `mtoon` settings give `Lens` an `alpha` below 1 so the lenses are see-through in the VRM.

`avatars/fit_garment.py` fits a separately generated garment with sleeves, such as a jacket, onto a rigged body in the same T- or A-pose: `blender -b --python fit_garment.py -- '{"garment": "jacket.glb", "body": "body.glb", "output": "jacket-fitted.glb", "material": "Jacket"}'`. It reduces the garment toward `triangles`, scales it evenly so the sleeve ends land on the body's wrist bones (`wrists`, less `cuff_gap`), pushes garment vertices inside or within `clearance` of the body back outside it (each push spreading over `spread` metres so stacked layers keep their order), and gives each vertex the skin weights of the nearest point on the body. Body faces of the `ignore` materials (hair, glasses) neither push nor lend weights. The output is the garment skinned to the body's armature; the body's preparation script joins it, and a `cull` in the body's rig entry removes the skin hidden under it.

A body's `"mtoon"` maps a material name to MToon settings for `convert.py`: `alpha` (below 1 blends), `colour` (multiplies the texture), `shade`, `emissive` and `emissive_texture` (glows through the colour texture), `rim`, `rim_fresnel`, `rim_lift`, `rim_mix`, `double_sided`, `z_write` and `queue` (transparent draw order offset).

### Repairing a fused mesh

Image-to-3D output usually needs fixing before it is rigged: a smudged face, light and stains painted into the texture, colours that drifted from the reference. `avatars/retexture.py` holds the generic steps; a character's own script imports it (`sys.path.insert(0, "<kit>/avatars")`) and supplies its numbers and colour rules, then exports the source GLB the rig entry names. The mesh must be triangulated and face -Y.

| Function | Does |
|---|---|
| `Faces(obj, image)` | Snapshot of the faces in world space: corners, centres, materials and texture colour at each corner and centre; `smooth` averages a per-face value over neighbours, `visible_from_front` keeps the faces a ray from the front reaches first, `layers_toward` counts the surfaces between a face and a point, which tells a garment tied over trousers from the trousers over the body |
| `polyline`, `outline` | Distance to a chain of joints (less a radius), and a front-view superellipse such as a face's outline |
| `cut_in_front` | Deletes faces lying in front of a surface, such as a hair lock over an eye, and the loose pieces it leaves |
| `rebuild_around` | Replaces a holed, folded head and neck with one clean surface sampled around a vertical axis, deleting the old faces inside it; the returned `Surface` gives points for painting its texture (`at`) and adds a band such as a choker (`ring`) |
| `nearest_colour` | The texture colour of the nearest face at each point, so new geometry carries on the colour of what it meets |
| `project_reference` | The colour a front-view reference puts on each point, for painting a rebuilt surface's texture |
| `mirror_patch` | Replaces a broken area with a mirror image of the other side, overlapping its edges |
| `project_front` | Paints a reference image onto faces from the front in a material of their own, lined up on one anchor pixel |
| `bake` | Per-face colours, or world positions, baked into texture space |
| `repaint` | Paints a colour over a texture mask, keeping the texture's shading clamped near its median, which flattens stains |
| `plaid` | A check pattern drawn by surface position, wrapping round the garment without a seam |
| `split_material` | Moves faces onto a copy of their material, for a chain's `material` filter |
| `read_image`, `write_image`, `crop`, `grow`, `fill`, `mirror_block` | Reference clean-up: cut out the face, paint hair strands out of skin from the skin around them, mirror a brow the hair hides |

`avatars/shots.py` renders the character from fixed views under even light to check each step by eye: `blender -b [file.blend] --python shots.py -- <out_dir> front,face,threeq [--solid] [--load file.glb|file.vrm]`. It follows other scripts on one command line, so a repair or pose script can run first. Views are front, back, side, threeq, face, faceside, faceprofile, torso, hips, hipsback and legs, sized from the character's height; `--solid` renders untextured geometry. `avatars/audit.py` lays frames posed by `pose.mjs` out as sheets (`blender -b --python audit.py -- <out_dir> <name> posed.glb ...`): one row per frame, front, side and back in untextured grey and a textured three-quarter view, as a full-body sheet and an upper-body sheet, for checking every clip of a body at several moments. `avatars/closeup.py` renders one region of a posed frame from several sides (`blender -b --python closeup.py -- out.png posed.glb <height_fraction> <width> front,left,back,below [--texture]`), for a close look at a joint or a fold.

### Low-detail bodies

```bash
npm install
node avatars/lod.mjs in.vrm out.vrm [--triangles 12000] [--error 0.005] [--max 256]
```

Makes the body the app shows beyond 18 m. Each mesh is simplified toward the triangle budget until it would drift more than `--error` (a fraction of the mesh's size) from its shape. Morph targets and the expression binds that use them are removed, and textures are shrunk to `--max` px as KTX2. The skeleton, skinning, humanoid mapping, materials and metadata are kept, so the same poses and animations play on it. Input textures may be PNG, JPEG or KTX2.

`tint.mjs` also works on its own: `node avatars/tint.mjs list a.vrm` lists material names, and `node avatars/tint.mjs in.vrm out.vrm '<json>'` applies `name`, `tints` and `alpha` rules.

## Contact sheets

```bash
blender -b --python avatars/render.py -- sheet.png a.vrm b.glb ...
```

Renders each file front-on into one tile of a PNG contact sheet, six tiles to a row, in the order given. Each skeleton is shown in its rest pose: animations stored in a file are ignored. Blender's glTF import cannot read KTX2 textures, so render the PNG copies `lod.mjs --png` writes, or the bodies `bodies.mjs` writes before their KTX2 copies.

## Comparing builds

```bash
node tools/glb-fingerprint.mjs a.glb --hashes > a.txt
node tools/glb-fingerprint.mjs b.glb --hashes > b.txt
diff a.txt b.txt
```

## Lining up pose clips

A pose clip recorded away from the origin of the other clips for its posture plays away from where the resident sits or lies. `tools/fbx-align-hips.py` moves the source clip's hips track by one fixed amount, so its first frame lands on the reference clip's first frame (usually the posture's default clip). It writes the rest of the file back unchanged:

```bash
python3 tools/fbx-align-hips.py "Sitting Drinking.fbx" Sitting.fbx out.fbx [bone, default mixamorig:Hips]
```
