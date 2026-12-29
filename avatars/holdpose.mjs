// Writes a VRM animation (.vrma) that holds a VRM in the pose its mesh was skinned in, for an idle that keeps a model's
// own pose (arms held out, a floating stance) where a standard clip would replace it.
// usage: node holdpose.mjs in.vrm out.vrma [--hover]
// Every humanoid bone gets the normalized rotation that puts its raw bone back where the skin was bound, from the app's
// boundPose.js. The check at the end poses the VRM with the clip and prints how far any bone lands from its bound place;
// "--hover" checks it as a hovering body plays it. Needs VERA_APP set to the app checkout.
import fs from 'node:fs';

const REPO = process.env.VERA_APP;
if (!REPO) throw new Error('Set VERA_APP to the app checkout.');
globalThis.self = globalThis;
globalThis.window = globalThis;
globalThis.createImageBitmap = async () => ({ width: 1, height: 1, close() {} });
const THREE = await import(`${REPO}/node_modules/three/build/three.module.js`);
const { GLTFLoader } = await import(`${REPO}/node_modules/three/examples/jsm/loaders/GLTFLoader.js`);
const { VRMLoaderPlugin, VRMHumanBoneParentMap } = await import(`${REPO}/node_modules/@pixiv/three-vrm/lib/three-vrm.module.js`);
const { VRMAnimationLoaderPlugin, createVRMAnimationClip } = await import(`${REPO}/node_modules/@pixiv/three-vrm-animation/lib/three-vrm-animation.module.js`);
const { boundPoseRotations } = await import(`${REPO}/resources/js/utils/boundPose.js`);
const { withHeldLegs } = await import(`${REPO}/resources/js/utils/hover.js`);

const args = process.argv.slice(2);
const [input, output] = args;

function readGlb(buffer) {
	const length = buffer.readUInt32LE(12);
	return { json: JSON.parse(buffer.subarray(20, 20 + length).toString('utf8')), bin: buffer.subarray(28 + length) };
}

function writeGlb(json, bin) {
	let text = JSON.stringify(json);
	while (text.length % 4) text += ' ';
	const jsonChunk = Buffer.from(text);
	const padded = Buffer.concat([bin, Buffer.alloc((4 - (bin.length % 4)) % 4)]);
	const chunk = (type, data) => {
		const head = Buffer.alloc(8);
		head.writeUInt32LE(data.length, 0);
		head.writeUInt32LE(type, 4);
		return Buffer.concat([head, data]);
	};
	const header = Buffer.alloc(12);
	header.writeUInt32LE(0x46546c67, 0);
	header.writeUInt32LE(2, 4);
	header.writeUInt32LE(12 + 8 + jsonChunk.length + 8 + padded.length, 8);
	return Buffer.concat([header, chunk(0x4e4f534a, jsonChunk), chunk(0x004e4942, padded)]);
}

async function parse(buffer, plugin) {
	const loader = new GLTFLoader();
	loader.register(plugin);
	const array = buffer.buffer.slice(buffer.byteOffset, buffer.byteOffset + buffer.byteLength);
	return new Promise((resolve, reject) => loader.parse(array, '', resolve, reject));
}

// three cannot decode images in Node, so the VRM is read from a copy whose images are one blank pixel.
const { json, bin } = readGlb(fs.readFileSync(input));
json.images = (json.images ?? []).map(() => ({ uri: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==', mimeType: 'image/png' }));
json.textures = (json.textures ?? []).map((texture) => ({ ...texture, source: texture.source ?? texture.extensions?.KHR_texture_basisu?.source ?? 0, extensions: undefined }));
const gltf = await parse(writeGlb(json, bin), (parser) => new VRMLoaderPlugin(parser));
const vrm = gltf.userData.vrm;
vrm.scene.updateMatrixWorld(true);

// Where each skinned bone was bound, in the scene's space, for the check at the end.
const bound = new Map();
vrm.scene.traverse((node) => {
	if (!node.isSkinnedMesh) return;
	node.skeleton.bones.forEach((bone, index) => {
		if (!bound.has(bone)) bound.set(bone, new THREE.Matrix4().copy(node.bindMatrix).multiply(new THREE.Matrix4().copy(node.skeleton.boneInverses[index]).invert()));
	});
});
const rotations = Object.fromEntries(boundPoseRotations(vrm, Object.keys(vrm.humanoid.humanBones)));

// The animation's own skeleton rests with no rotation, so its track values are the normalized rotations as they are.
const names = Object.keys(rotations);
const rest = vrm.humanoid.normalizedRestPose;
const nodes = names.map((name) => ({ name, translation: rest[name]?.position ?? [0, 0, 0], children: [] }));
const roots = [];
names.forEach((name, index) => {
	let parent = VRMHumanBoneParentMap[name];
	while (parent && !names.includes(parent)) parent = VRMHumanBoneParentMap[parent];
	if (parent) {
		nodes[names.indexOf(parent)].children.push(index);
		const own = new THREE.Vector3().fromArray(nodes[index].translation);
		nodes[index].translation = own.sub(new THREE.Vector3().fromArray(rest[parent]?.position ?? [0, 0, 0])).toArray();
	} else {
		roots.push(index);
	}
});
for (const node of nodes) if (node.children.length === 0) delete node.children;
const values = [new Float32Array([0, 1])];
for (const name of names) values.push(new Float32Array([...rotations[name].toArray(), ...rotations[name].toArray()]));
const bufferViews = [];
const accessors = [];
let offset = 0;
for (const value of values) {
	bufferViews.push({ buffer: 0, byteOffset: offset, byteLength: value.byteLength });
	const isTime = value.length === 2;
	accessors.push({ bufferView: bufferViews.length - 1, componentType: 5126, count: 2, type: isTime ? 'SCALAR' : 'VEC4', ...(isTime ? { min: [0], max: [1] } : {}) });
	offset += value.byteLength;
}
const animation = {
	name: 'hold',
	samplers: names.map((_, index) => ({ input: 0, output: index + 1, interpolation: 'LINEAR' })),
	channels: names.map((_, index) => ({ sampler: index, target: { node: index, path: 'rotation' } })),
};
const vrma = {
	asset: { version: '2.0', generator: 'vera-world-kit holdpose.mjs' },
	extensionsUsed: ['VRMC_vrm_animation'],
	extensions: { VRMC_vrm_animation: { specVersion: '1.0', humanoid: { humanBones: Object.fromEntries(names.map((name, index) => [name, { node: index }])) } } },
	scene: 0,
	scenes: [{ nodes: roots }],
	nodes,
	buffers: [{ byteLength: offset }],
	bufferViews,
	accessors,
	animations: [animation],
};
const written = writeGlb(vrma, Buffer.concat(values.map((value) => Buffer.from(value.buffer))));
fs.writeFileSync(output, written);

// Check: play the written clip on the VRM as the app does and measure every skinned bone against its bound place.
const animationGltf = await parse(written, (parser) => new VRMAnimationLoaderPlugin(parser));
let clip = createVRMAnimationClip(animationGltf.userData.vrmAnimations[0], vrm);
if (args.includes('--hover')) clip = withHeldLegs(clip, vrm);
const mixer = new THREE.AnimationMixer(vrm.scene);
mixer.clipAction(clip).play();
mixer.update(0.5);
vrm.humanoid.update();
vrm.scene.updateMatrixWorld(true);
let worstPosition = 0;
let worstAngle = 0;
let worstBone = '';
const position = new THREE.Vector3();
const rotation = new THREE.Quaternion();
const boundPosition = new THREE.Vector3();
const boundQuaternion = new THREE.Quaternion();
for (const [bone, matrix] of bound) {
	bone.matrixWorld.decompose(position, rotation, new THREE.Vector3());
	matrix.decompose(boundPosition, boundQuaternion, new THREE.Vector3());
	const distance = position.distanceTo(boundPosition);
	const angle = rotation.angleTo(boundQuaternion);
	if (distance > worstPosition || angle > worstAngle) worstBone = bone.name;
	worstPosition = Math.max(worstPosition, distance);
	worstAngle = Math.max(worstAngle, angle);
}
console.log(output, JSON.stringify({ bones: names.length, worstPositionMetres: Number(worstPosition.toFixed(5)), worstAngleDegrees: Number(((worstAngle * 180) / Math.PI).toFixed(3)), worstBone }));
