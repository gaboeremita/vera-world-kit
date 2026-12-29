// Appends marker nodes (and optional invisible collider boxes) to a GLB without touching its geometry.
// usage: node glb-append-markers.mjs <in.glb> <markers.json> <out.glb>
//
// markers.json is a list of nodes:
//   { "name": "Object.some-id", "translation": [x, y, z], "facing": radians, "vera": { ... },
//     "collider": [width, height, depth], "children": [ ...nodes ] }
// Coordinates are glTF (y up). `facing` turns the node about y so its local +z points that way,
// the direction the app reads a passage's facing from. `collider` adds a child mesh named
// "Collision.<name>": an open-bottomed box standing on the node, hidden in the app but solid,
// so a blocking object seals the space it encloses.
import fs from 'node:fs';

const [inPath, markersPath, outPath] = process.argv.slice(2);
if (!inPath || !markersPath || !outPath) throw new Error('usage: node glb-append-markers.mjs <in.glb> <markers.json> <out.glb>');

const glb = fs.readFileSync(inPath);
if (glb.readUInt32LE(0) !== 0x46546c67) throw new Error(`${inPath} is not a GLB.`);
const jsonLength = glb.readUInt32LE(12);
const json = JSON.parse(glb.subarray(20, 20 + jsonLength).toString('utf8'));
const binHeader = 20 + jsonLength;
const binLength = glb.readUInt32LE(binHeader);
let bin = glb.subarray(binHeader + 8, binHeader + 8 + binLength);
if (json.buffers?.length !== 1) throw new Error('Expected exactly one buffer, the GLB binary chunk.');

const chunks = [bin];
let offset = bin.length;

function append(buffer, target) {
	const padding = (4 - (offset % 4)) % 4;
	if (padding) {
		chunks.push(Buffer.alloc(padding));
		offset += padding;
	}
	json.bufferViews.push({ buffer: 0, byteOffset: offset, byteLength: buffer.length, target });
	chunks.push(buffer);
	offset += buffer.length;
	return json.bufferViews.length - 1;
}

function boxMesh(name, [width, height, depth]) {
	const x = width / 2;
	const z = depth / 2;
	const corners = [[-x, 0, -z], [x, 0, -z], [x, 0, z], [-x, 0, z], [-x, height, -z], [x, height, -z], [x, height, z], [-x, height, z]];
	const faces = [[0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7], [4, 5, 6, 7]];
	const positions = Buffer.alloc(corners.length * 12);
	corners.forEach((corner, index) => corner.forEach((value, axis) => positions.writeFloatLE(value, index * 12 + axis * 4)));
	const indices = faces.flatMap(([a, b, c, d]) => [a, b, c, a, c, d, a, c, b, a, d, c]);
	const indexBuffer = Buffer.alloc(indices.length * 2);
	indices.forEach((value, index) => indexBuffer.writeUInt16LE(value, index * 2));

	json.accessors.push({ bufferView: append(positions, 34962), componentType: 5126, count: corners.length, type: 'VEC3', min: [-x, 0, -z], max: [x, height, z] });
	const position = json.accessors.length - 1;
	json.accessors.push({ bufferView: append(indexBuffer, 34963), componentType: 5123, count: indices.length, type: 'SCALAR' });
	json.meshes.push({ name, primitives: [{ attributes: { POSITION: position }, indices: json.accessors.length - 1 }] });
	return json.meshes.length - 1;
}

function addNode(spec) {
	const node = { name: spec.name };
	if (spec.translation) node.translation = spec.translation;
	if (typeof spec.facing === 'number') node.rotation = [0, Math.sin(spec.facing / 2), 0, Math.cos(spec.facing / 2)];
	if (spec.vera) node.extras = { vera: spec.vera };
	json.nodes.push(node);
	const index = json.nodes.length - 1;
	const children = (spec.children ?? []).map(addNode);
	if (spec.collider) {
		json.nodes.push({ name: `Collision.${spec.name}`, mesh: boxMesh(`Collision.${spec.name}`, spec.collider) });
		children.push(json.nodes.length - 1);
	}
	if (children.length) json.nodes[index].children = children;
	return index;
}

const existing = new Set(json.nodes.map((node) => node.name));
const markers = JSON.parse(fs.readFileSync(markersPath, 'utf8'));
for (const spec of markers) {
	if (existing.has(spec.name)) throw new Error(`${inPath} already has a node named "${spec.name}".`);
}
json.accessors ??= [];
json.bufferViews ??= [];
json.meshes ??= [];
const scene = json.scenes[json.scene ?? 0];
for (const spec of markers) scene.nodes.push(addNode(spec));

bin = Buffer.concat(chunks);
const binPadding = (4 - (bin.length % 4)) % 4;
bin = Buffer.concat([bin, Buffer.alloc(binPadding)]);
json.buffers[0].byteLength = bin.length;

let text = JSON.stringify(json);
while (text.length % 4) text += ' ';
const jsonChunk = Buffer.from(text, 'utf8');
const header = Buffer.alloc(12);
header.writeUInt32LE(0x46546c67, 0);
header.writeUInt32LE(2, 4);
header.writeUInt32LE(12 + 8 + jsonChunk.length + 8 + bin.length, 8);
const jsonHeader = Buffer.alloc(8);
jsonHeader.writeUInt32LE(jsonChunk.length, 0);
jsonHeader.writeUInt32LE(0x4e4f534a, 4);
const binChunkHeader = Buffer.alloc(8);
binChunkHeader.writeUInt32LE(bin.length, 0);
binChunkHeader.writeUInt32LE(0x004e4942, 4);
fs.writeFileSync(outPath, Buffer.concat([header, jsonHeader, jsonChunk, binChunkHeader, bin]));
console.log(`Appended ${markers.length} marker node(s) to ${outPath}.`);
