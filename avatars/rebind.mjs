// Repairs a GLB whose skin binds some joints at the origin: an identity inverse bind matrix on a joint that sits away
// from the origin, as some exporters write for joints no vertex follows. Such a joint drags every joint under it out of
// place once the file is imported and re-exported, stretching limbs metres long. Each one gets its parent joint's bind
// pose followed by its own node transform, the parents first.
// usage: node rebind.mjs in.glb out.glb
import fs from 'node:fs';

const [input, output] = process.argv.slice(2);
if (!input || !output) {
	console.error('usage: node rebind.mjs in.glb out.glb');
	process.exit(1);
}

const buffer = fs.readFileSync(input);
const jsonLength = buffer.readUInt32LE(12);
const gltf = JSON.parse(buffer.subarray(20, 20 + jsonLength).toString('utf8'));
const binStart = 20 + jsonLength + 8;
const bin = buffer.subarray(binStart, binStart + buffer.readUInt32LE(20 + jsonLength));

const parentOf = {};
gltf.nodes.forEach((node, index) => (node.children ?? []).forEach((child) => (parentOf[child] = index)));

// Column-major 4×4 matrices, as glTF stores them.
const multiply = (a, b) => {
	const result = new Array(16).fill(0);
	for (let row = 0; row < 4; row++) {
		for (let column = 0; column < 4; column++) {
			for (let k = 0; k < 4; k++) {
				result[column * 4 + row] += a[k * 4 + row] * b[column * 4 + k];
			}
		}
	}
	return result;
};
const local = (node) => {
	if (node.matrix) {
		return node.matrix;
	}
	const [x, y, z, w] = node.rotation ?? [0, 0, 0, 1];
	const [sx, sy, sz] = node.scale ?? [1, 1, 1];
	const [tx, ty, tz] = node.translation ?? [0, 0, 0];
	return [
		(1 - 2 * (y * y + z * z)) * sx, 2 * (x * y + z * w) * sx, 2 * (x * z - y * w) * sx, 0,
		2 * (x * y - z * w) * sy, (1 - 2 * (x * x + z * z)) * sy, 2 * (y * z + x * w) * sy, 0,
		2 * (x * z + y * w) * sz, 2 * (y * z - x * w) * sz, (1 - 2 * (x * x + y * y)) * sz, 0,
		tx, ty, tz, 1,
	];
};
const world = (index) => (parentOf[index] === undefined ? local(gltf.nodes[index]) : multiply(world(parentOf[index]), local(gltf.nodes[index])));
const invert = (m) => {
	const [a, b, c, , d, e, f, , g, h, i] = m;
	const det = a * (e * i - f * h) - d * (b * i - c * h) + g * (b * f - c * e);
	const r = [(e * i - f * h), -(b * i - c * h), (b * f - c * e), -(d * i - f * g), (a * i - c * g), -(a * f - c * d), (d * h - e * g), -(a * h - b * g), (a * e - b * d)].map((v) => v / det);
	const [tx, ty, tz] = [m[12], m[13], m[14]];
	return [r[0], r[1], r[2], 0, r[3], r[4], r[5], 0, r[6], r[7], r[8], 0,
		-(r[0] * tx + r[3] * ty + r[6] * tz), -(r[1] * tx + r[4] * ty + r[7] * tz), -(r[2] * tx + r[5] * ty + r[8] * tz), 1];
};
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const depth = (index) => (parentOf[index] === undefined ? 0 : 1 + depth(parentOf[index]));

let repaired = 0;
for (const skin of gltf.skins ?? []) {
	if (skin.inverseBindMatrices === undefined) {
		continue;
	}
	const accessor = gltf.accessors[skin.inverseBindMatrices];
	const view = gltf.bufferViews[accessor.bufferView];
	const offset = (view.byteOffset ?? 0) + (accessor.byteOffset ?? 0);
	const read = (k) => Array.from({ length: 16 }, (_, q) => bin.readFloatLE(offset + k * 64 + q * 4));
	const write = (k, m) => m.forEach((value, q) => bin.writeFloatLE(value, offset + k * 64 + q * 4));
	const slot = new Map(skin.joints.map((node, k) => [node, k]));
	const order = [...skin.joints].sort((a, b) => depth(a) - depth(b));
	for (const node of order) {
		const k = slot.get(node);
		const placed = world(node);
		const away = Math.hypot(placed[12], placed[13], placed[14]) > 1e-4;
		if (!away || read(k).some((value, q) => Math.abs(value - IDENTITY[q]) > 1e-6)) {
			continue;
		}
		const parent = parentOf[node];
		const parentBind = parent === undefined ? IDENTITY : slot.has(parent) ? invert(read(slot.get(parent))) : world(parent);
		write(k, invert(multiply(parentBind, local(gltf.nodes[node]))));
		console.log(`rebound ${gltf.nodes[node].name ?? node}`);
		repaired++;
	}
}

fs.writeFileSync(output, buffer);
console.log(`${repaired} joint(s) rebound`);
