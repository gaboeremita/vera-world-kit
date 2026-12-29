// Stores a GLB/VRM's morph targets (expressions) sparsely: each target keeps only the vertices it moves, which for a face's
// expressions on a whole body is a small part of the mesh. Targets that move most of their vertices stay dense.
// usage: node sparse.mjs in.vrm out.vrm
import fs from 'node:fs';

const [input, output] = process.argv.slice(2);
const buffer = fs.readFileSync(input);
const jsonLength = buffer.readUInt32LE(12);
const json = JSON.parse(buffer.subarray(20, 20 + jsonLength).toString('utf8'));
const bin = buffer.subarray(20 + jsonLength + 8, 20 + jsonLength + 8 + buffer.readUInt32LE(20 + jsonLength));
const views = json.bufferViews.map((view) => bin.subarray(view.byteOffset ?? 0, (view.byteOffset ?? 0) + view.byteLength));

function addView(data) {
	views.push(data);
	json.bufferViews.push({ buffer: 0, byteLength: data.length });
	return json.bufferViews.length - 1;
}

let before = 0;
let after = 0;
const converted = new Set();
for (const mesh of json.meshes ?? []) {
	for (const primitive of mesh.primitives) {
		for (const target of primitive.targets ?? []) {
			for (const index of Object.values(target)) {
				const accessor = json.accessors[index];
				if (converted.has(index) || accessor.sparse || accessor.componentType !== 5126 || accessor.bufferView === undefined) continue;
				const width = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 }[accessor.type];
				const view = json.bufferViews[accessor.bufferView];
				const stride = view.byteStride ?? width * 4;
				const data = views[accessor.bufferView];
				const moved = [];
				for (let i = 0; i < accessor.count; i++) {
					for (let c = 0; c < width; c++) {
						if (data.readFloatLE((accessor.byteOffset ?? 0) + i * stride + c * 4) !== 0) {
							moved.push(i);
							break;
						}
					}
				}
				if (moved.length > accessor.count / 3) continue;
				const indices = Buffer.alloc(moved.length * 4);
				const values = Buffer.alloc(moved.length * width * 4);
				moved.forEach((vertex, i) => {
					indices.writeUInt32LE(vertex, i * 4);
					for (let c = 0; c < width; c++) values.writeFloatLE(data.readFloatLE((accessor.byteOffset ?? 0) + vertex * stride + c * 4), (i * width + c) * 4);
				});
				before += accessor.count * width * 4;
				after += indices.length + values.length;
				delete accessor.bufferView;
				delete accessor.byteOffset;
				if (moved.length > 0) {
					accessor.sparse = { count: moved.length, indices: { bufferView: addView(indices), componentType: 5125 }, values: { bufferView: addView(values) } };
				}
				converted.add(index);
			}
		}
	}
}

// Buffer views nothing refers to any more are dropped, and the references to the rest renumbered.
const used = new Set();
for (const accessor of json.accessors ?? []) {
	if (accessor.bufferView !== undefined) used.add(accessor.bufferView);
	if (accessor.sparse) {
		used.add(accessor.sparse.indices.bufferView);
		used.add(accessor.sparse.values.bufferView);
	}
}
for (const image of json.images ?? []) {
	if (image.bufferView !== undefined) used.add(image.bufferView);
}
const renumber = new Map();
const keptViews = [];
const keptData = [];
json.bufferViews.forEach((view, index) => {
	if (!used.has(index)) return;
	renumber.set(index, keptViews.length);
	keptViews.push(view);
	keptData.push(views[index]);
});
for (const accessor of json.accessors ?? []) {
	if (accessor.bufferView !== undefined) accessor.bufferView = renumber.get(accessor.bufferView);
	if (accessor.sparse) {
		accessor.sparse.indices.bufferView = renumber.get(accessor.sparse.indices.bufferView);
		accessor.sparse.values.bufferView = renumber.get(accessor.sparse.values.bufferView);
	}
}
for (const image of json.images ?? []) {
	if (image.bufferView !== undefined) image.bufferView = renumber.get(image.bufferView);
}
json.bufferViews = keptViews;

const chunks = [];
let offset = 0;
json.bufferViews.forEach((view, index) => {
	const padding = (8 - (offset % 8)) % 8;
	if (padding) chunks.push(Buffer.alloc(padding));
	offset += padding;
	view.byteOffset = offset;
	view.byteLength = keptData[index].length;
	chunks.push(keptData[index]);
	offset += keptData[index].length;
});
const binPadding = (4 - (offset % 4)) % 4;
if (binPadding) chunks.push(Buffer.alloc(binPadding));
const binChunk = Buffer.concat(chunks);
json.buffers = [{ byteLength: binChunk.length }];

let text = JSON.stringify(json);
while (text.length % 4) text += ' ';
const jsonChunk = Buffer.from(text);
const header = Buffer.alloc(20);
header.writeUInt32LE(0x46546c67, 0);
header.writeUInt32LE(2, 4);
header.writeUInt32LE(12 + 8 + jsonChunk.length + 8 + binChunk.length, 8);
header.writeUInt32LE(jsonChunk.length, 12);
header.writeUInt32LE(0x4e4f534a, 16);
const binHeader = Buffer.alloc(8);
binHeader.writeUInt32LE(binChunk.length, 0);
binHeader.writeUInt32LE(0x004e4942, 4);
fs.writeFileSync(output, Buffer.concat([header, jsonChunk, binHeader, binChunk]));
console.log(output, `${converted.size} morph targets sparse, ${(before / 1048576).toFixed(1)}MB -> ${(after / 1048576).toFixed(1)}MB`);
