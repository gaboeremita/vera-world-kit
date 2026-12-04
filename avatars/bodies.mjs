// Builds resident bodies from a recipe: MakeHuman exports become VRMs (convert.py), fused meshes are rigged (rig.py) into
// rigged-<key>.glb (keeping a source's Mixamo-named skeleton when the rig asks to) and then converted with their "springs", source VRMs are copied,
// scaled to "height" (scale.mjs, whole mesh including hair) when given, then each is tinted (tint.mjs) into body-<key>.vrm, has its expressions stored sparsely (sparse.mjs) and is compressed (compress.mjs) into the recipe's ktx folder,
// with the colour textures of the body's "uastc" materials encoded as UASTC.
// usage: node bodies.mjs <recipe.json> [key ...]
// Recipe paths are relative to the recipe. A "makehuman" body needs mpfb-<key>.glb next to the recipe first:
// run mpfb_build.py in Blender with RECIPE and OUT set. A "rig" body is rig.py's job with its "source" relative to the recipe.
// Bodies marked "unused" are skipped unless named.
// Set BLENDER to the Blender binary when it isn't at the macOS default.
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const blender = process.env.BLENDER ?? '/Applications/Blender.app/Contents/MacOS/Blender';
const [recipePath, ...only] = process.argv.slice(2);
const folder = path.dirname(path.resolve(recipePath));
const recipe = JSON.parse(fs.readFileSync(recipePath, 'utf8'));
const mpfbBones = JSON.parse(fs.readFileSync(path.join(here, 'mpfb_bones.json'), 'utf8'));
const mixamoBones = JSON.parse(fs.readFileSync(path.join(here, 'mixamo_bones.json'), 'utf8'));
const meshyBones = JSON.parse(fs.readFileSync(path.join(here, 'meshy_bones.json'), 'utf8'));
const bones = recipe.bones === 'mpfb' ? mpfbBones : recipe.bones;

function blenderResult(script, job, key) {
	const output = execFileSync(blender, ['-b', '-noaudio', '--python', path.join(here, script), '--', JSON.stringify(job)], { encoding: 'utf8', maxBuffer: 1 << 26 });
	const line = output.split('\n').find((text) => text.startsWith('RESULT '));
	if (!line) throw new Error(`${key}: ${script} failed\n${output.slice(-2000)}`);
	return JSON.parse(line.slice('RESULT '.length));
}
const ktx = path.join(folder, recipe.ktx ?? 'ktx');
fs.mkdirSync(ktx, { recursive: true });

for (const body of recipe.bodies) {
	if (only.length > 0 ? !only.includes(body.key) : body.unused) continue;
	const target = path.join(folder, `body-${body.key}.vrm`);
	if (body.makehuman) {
		const job = { source: path.join(folder, `mpfb-${body.key}.glb`), target, name: body.name ?? body.key, height: body.height, author: recipe.author ?? '', bones };
		const output = execFileSync(blender, ['-b', '-noaudio', '--python', path.join(here, 'convert.py'), '--', JSON.stringify(job)], { encoding: 'utf8', maxBuffer: 1 << 26 });
		if (!output.includes('RESULT')) throw new Error(`${body.key}: conversion failed\n${output.slice(-2000)}`);
	} else if (body.rig) {
		const rigged = path.join(folder, `rigged-${body.key}.glb`);
		const rig = blenderResult('rig.py', { ...body.rig, source: path.join(folder, body.rig.source), target: rigged, height: body.height }, body.key);
		// A rig keeps either rig.py's own bones or the source's Mixamo- or Meshy-named ones, so only one map's bones are present.
		const rigBones = Object.fromEntries([...Object.entries(mpfbBones), ...Object.entries(mixamoBones), ...Object.entries(meshyBones)].filter(([, bone]) => rig.bones.includes(bone)));
		const converted = blenderResult('convert.py', { source: rigged, target, name: body.name ?? body.key, height: body.height, author: recipe.author ?? '', bones: rigBones, springs: body.springs, mtoon: body.mtoon, eye_height: body.eye_height, detach: body.rig.detach }, body.key);
		if (converted.missing.length > 0) throw new Error(`${body.key}: missing humanoid bones ${converted.missing.join(', ')}`);
		console.log(body.key, `${rig.triangles} triangles,`, converted.springs.map((spring) => `${spring.spring} ${spring.joints}`).join(', '));
		if (rig.unweighted_bones.length > 0) console.log(body.key, `bones without skin weights: ${rig.unweighted_bones.join(', ')}`);
	} else if (body.height) {
		execFileSync('node', [path.join(here, 'scale.mjs'), path.join(folder, body.source), target, String(body.height)], { stdio: 'inherit' });
	} else {
		fs.copyFileSync(path.join(folder, body.source), target);
	}
	if (body.tint) execFileSync('node', [path.join(here, 'tint.mjs'), target, target, JSON.stringify(body.tint)], { stdio: 'inherit' });
	execFileSync('node', [path.join(here, 'sparse.mjs'), target, target], { stdio: 'inherit' });
	const uastc = body.uastc ? ['--uastc', body.uastc.join(',')] : [];
	execFileSync('node', [path.join(here, 'compress.mjs'), target, path.join(ktx, `body-${body.key}.vrm`), ...uastc], { stdio: 'inherit' });
	console.log('built', body.key);
}
