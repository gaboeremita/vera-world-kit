// Makes a region's posed figures: each avatar is reduced with lod.mjs, then posed with pose.mjs into a static GLB that
// lib.posed_figure places in the scene.
// usage: VERA_APP=<app checkout> node figures.mjs figures.json [key ...]
// figures.json: {"out", "avatars", "clips": {name: file}, "lod": {"triangles", "max", "error", "keep"},
// "figures": [{"key", "avatar", "clip", "seconds", "relaxed"}]}. "out" (where <key>.glb is written) and "avatars"
// (where each figure's "avatar" path starts) are relative to figures.json. "clips" names the app's pose clips, files in
// its storage/app/public/poses folder; a figure's "clip" is one of those names, played for "seconds" (1 by default).
// A figure with no clip stands in its rest pose, its arms lowered when "relaxed" is true. "lod" is passed to lod.mjs,
// which keeps the textures as PNG for pose.mjs. Naming keys after the command line rebuilds only those figures.
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const [listPath, ...only] = process.argv.slice(2);
if (!listPath) {
	console.error('usage: VERA_APP=<app checkout> node figures.mjs figures.json [key ...]');
	process.exit(1);
}
const app = process.env.VERA_APP;
if (!app) {
	throw new Error('Set VERA_APP to the app checkout.');
}

const list = JSON.parse(fs.readFileSync(listPath, 'utf8'));
const base = path.dirname(path.resolve(listPath));
const out = path.resolve(base, list.out);
const avatars = path.resolve(base, list.avatars);
const poses = path.join(app, 'storage', 'app', 'public', 'poses');
fs.mkdirSync(out, { recursive: true });
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'figures-'));
const lodArgs = Object.entries(list.lod ?? {}).flatMap(([name, value]) => [`--${name}`, String(value)]);

const reduced = new Map();
function reduce(avatar) {
	if (!reduced.has(avatar)) {
		const target = path.join(work, `${reduced.size}.vrm`);
		execFileSync('node', [path.join(here, 'lod.mjs'), path.join(avatars, avatar), target, ...lodArgs, '--png'], { stdio: 'pipe' });
		reduced.set(avatar, target);
	}
	return reduced.get(avatar);
}

for (const figure of list.figures) {
	if (only.length && !only.includes(figure.key)) {
		continue;
	}
	const args = [path.join(here, 'pose.mjs'), reduce(figure.avatar), path.join(out, `${figure.key}.glb`), '--seconds', String(figure.seconds ?? 1)];
	if (figure.clip) {
		const clip = list.clips[figure.clip];
		if (!clip) {
			throw new Error(`${figure.key}: no clip named ${figure.clip}`);
		}
		args.push('--clip', path.join(poses, clip));
	}
	if (figure.relaxed) {
		args.push('--relaxed');
	}
	execFileSync('node', args, { stdio: 'pipe', env: process.env });
	console.log(`${figure.key}: ${figure.avatar}${figure.clip ? `, ${figure.clip}` : ''}`);
}
fs.rmSync(work, { recursive: true, force: true });
