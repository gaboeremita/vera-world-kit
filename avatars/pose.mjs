// Poses a VRM the way the app does and writes the result as a static GLB, for rendering a frame of motion with shots.py.
// usage: node pose.mjs in.vrm out.glb [--clip walk.fbx] [--seconds 2] [--speed 1] [--relaxed] [--hover] [--ornaments] [--rotate bone=x,y,z ...] [--expression name=weight ...]
// The VRM is loaded with the app's three-vrm. "--relaxed" lowers the arms as the app does when a body loads; "--clip"
// plays a Mixamo FBX clip retargeted with the app's own retargeting, or a VRM animation (.vrma), in place. The body walks forward at "--speed"
// metres a second for "--seconds" while its spring bones run at 60 steps a second, so hair and straps trail as they do
// in the world. "--hover" holds the legs in their modelled pose as the app does for a hovering body. "--ornaments" moves orbit_, float_ and sway_ bones as the app does at "--seconds". Each "--rotate" turns a humanoid bone (such as head or neck) to those degrees about its normalized X, Y and Z axes over the first half second, so springs meet the moved part as they do in motion. Each "--expression" sets a VRM expression, such as happy=1 or blink=0.5. The output keeps the input's materials and textures, with every skinned mesh baked into its pose at the
// origin, facing +Z: a VRM 0.x file, which faces -Z, is turned as the app turns it. Needs VERA_APP set to the app checkout. Input textures must be PNG or JPEG.
import fs from 'node:fs';

const REPO = process.env.VERA_APP;
if (!REPO) throw new Error('Set VERA_APP to the app checkout.');
globalThis.self = globalThis;
globalThis.window = globalThis;
globalThis.createImageBitmap = async () => ({ width: 1, height: 1, close() {} });
const THREE = await import(`${REPO}/node_modules/three/build/three.module.js`);
const { GLTFLoader } = await import(`${REPO}/node_modules/three/examples/jsm/loaders/GLTFLoader.js`);
const { FBXLoader } = await import(`${REPO}/node_modules/three/examples/jsm/loaders/FBXLoader.js`);
const { VRMLoaderPlugin, VRMUtils } = await import(`${REPO}/node_modules/@pixiv/three-vrm/lib/three-vrm.module.js`);
const { retargetMixamoAnimation } = await import(`${REPO}/resources/js/utils/mixamoRetargeting.js`);
const { makeClipInPlace } = await import(`${REPO}/resources/js/components/world/residentMotion.js`);

const args = process.argv.slice(2);
const [input, output] = args;
const option = (name, fallback) => (args.includes(name) ? args[args.indexOf(name) + 1] : fallback);
const seconds = Number(option('--seconds', 2));
const speed = Number(option('--speed', 0));
const clipPath = option('--clip', null);
const rotations = args.flatMap((arg, i) => (args[i - 1] === '--rotate' ? [arg.split('=')] : []));
const expressions = args.flatMap((arg, i) => (args[i - 1] === '--expression' ? [arg.split('=')] : []));

function readGlb(buffer) {
	const length = buffer.readUInt32LE(12);
	const json = JSON.parse(buffer.subarray(20, 20 + length).toString('utf8'));
	const binStart = 20 + length;
	const bin = buffer.subarray(binStart + 8, binStart + 8 + buffer.readUInt32LE(binStart));
	return { json, bin };
}

function writeGlb(json, bin) {
	let text = JSON.stringify(json);
	while (text.length % 4) text += ' ';
	const jsonChunk = Buffer.from(text);
	const padded = Buffer.concat([bin, Buffer.alloc((4 - (bin.length % 4)) % 4)]);
	const header = Buffer.alloc(12);
	header.writeUInt32LE(0x46546c67, 0);
	header.writeUInt32LE(2, 4);
	header.writeUInt32LE(12 + 8 + jsonChunk.length + 8 + padded.length, 8);
	const chunk = (type, data) => {
		const head = Buffer.alloc(8);
		head.writeUInt32LE(data.length, 0);
		head.writeUInt32LE(type, 4);
		return Buffer.concat([head, data]);
	};
	return Buffer.concat([header, chunk(0x4e4f534a, jsonChunk), chunk(0x004e4942, padded)]);
}

// three cannot decode images in Node, so it loads a copy whose images are one blank pixel; the output keeps the originals.
const source = fs.readFileSync(input);
const { json, bin } = readGlb(source);
const blank = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==';
const stripped = structuredClone(json);
stripped.images = (stripped.images ?? []).map(() => ({ uri: blank, mimeType: 'image/png' }));
const strippedGlb = writeGlb(stripped, bin);

const loader = new GLTFLoader();
loader.register((parser) => new VRMLoaderPlugin(parser));
const gltf = await new Promise((resolve, reject) => loader.parse(strippedGlb.buffer.slice(strippedGlb.byteOffset, strippedGlb.byteOffset + strippedGlb.byteLength), '', resolve, reject));
const vrm = gltf.userData.vrm;
VRMUtils.rotateVRM0(vrm);
const scene = new THREE.Scene();
scene.add(vrm.scene);
vrm.scene.updateMatrixWorld(true);

if (args.includes('--relaxed')) {
	const { relaxedArmAngle } = await import(`${REPO}/resources/js/components/world/residentMotion.js`);
	const armAngle = relaxedArmAngle(vrm.meta?.metaVersion);
	vrm.humanoid.getNormalizedBoneNode('leftUpperArm').rotation.z = armAngle;
	vrm.humanoid.getNormalizedBoneNode('rightUpperArm').rotation.z = -armAngle;
}
let mixer = null;
if (clipPath) {
	const clipBuffer = fs.readFileSync(clipPath);
	const clipArray = clipBuffer.buffer.slice(clipBuffer.byteOffset, clipBuffer.byteOffset + clipBuffer.byteLength);
	let clip;
	if (clipPath.toLowerCase().endsWith('.fbx')) {
		clip = retargetMixamoAnimation(new FBXLoader().parse(clipArray, ''), vrm);
	} else {
		const { VRMAnimationLoaderPlugin, createVRMAnimationClip } = await import(`${REPO}/node_modules/@pixiv/three-vrm-animation/lib/three-vrm-animation.module.js`);
		const animationLoader = new GLTFLoader();
		animationLoader.register((parser) => new VRMAnimationLoaderPlugin(parser));
		const animation = await new Promise((resolve, reject) => animationLoader.parse(clipArray, '', resolve, reject));
		clip = animation.userData.vrmAnimations?.[0] ? createVRMAnimationClip(animation.userData.vrmAnimations[0], vrm) : null;
	}
	if (!clip) throw new Error(`${clipPath} did not retarget`);
	mixer = new THREE.AnimationMixer(vrm.scene);
	const { withHeldLegs } = await import(`${REPO}/resources/js/utils/hover.js`);
	mixer.clipAction(makeClipInPlace(args.includes('--hover') ? withHeldLegs(clip, vrm) : clip)).play();
}

const step = 1 / 60;
vrm.update(0);
vrm.springBoneManager?.reset();
for (let time = 0; time < seconds - 1e-9; time += step) {
	mixer?.update(step);
	for (const [name, angles] of rotations) {
		const [x, y, z] = angles.split(',').map((degrees) => (Number(degrees) * Math.PI) / 180 * Math.min(1, (time + step) / 0.5));
		vrm.humanoid.getNormalizedBoneNode(name).rotation.set(x, y, z);
	}
	for (const [name, weight] of expressions) vrm.expressionManager.setValue(name, Number(weight));
	vrm.scene.position.z += speed * step;
	vrm.scene.updateMatrixWorld(true);
	vrm.update(step);
}
if (args.includes('--ornaments')) {
	const { findOrnaments, moveOrnaments } = await import(`${REPO}/resources/js/utils/hologram.js`);
	moveOrnaments(findOrnaments(vrm.scene), seconds);
	vrm.update(0);
}
vrm.scene.updateMatrixWorld(true);
const offset = vrm.scene.position.clone();

// Each skinned primitive's posed positions and normals replace its own, in a static, skin-free copy of the file.
const extra = [];
let extraLength = bin.length;
function addAccessor(values, withBounds) {
	const byteOffset = extraLength + ((4 - (extraLength % 4)) % 4);
	const padding = byteOffset - extraLength;
	if (padding) extra.push(Buffer.alloc(padding));
	const data = Buffer.from(values.buffer, values.byteOffset, values.byteLength);
	extra.push(data);
	extraLength = byteOffset + data.length;
	json.bufferViews.push({ buffer: 0, byteOffset, byteLength: data.length });
	const accessor = { bufferView: json.bufferViews.length - 1, componentType: 5126, count: values.length / 3, type: 'VEC3' };
	if (withBounds) {
		accessor.min = [Infinity, Infinity, Infinity];
		accessor.max = [-Infinity, -Infinity, -Infinity];
		values.forEach((value, i) => {
			accessor.min[i % 3] = Math.min(accessor.min[i % 3], value);
			accessor.max[i % 3] = Math.max(accessor.max[i % 3], value);
		});
	}
	json.accessors.push(accessor);
	return json.accessors.length - 1;
}

const posed = new Set();
const point = new THREE.Vector3();
const tip = new THREE.Vector3();
const normalMatrix = new THREE.Matrix3();
vrm.scene.traverse((object) => {
	if (!object.isSkinnedMesh) return;
	const association = gltf.parser.associations.get(object);
	if (!association || association.meshes === undefined) return;
	const primitive = json.meshes[association.meshes].primitives[association.primitives];
	const position = object.geometry.attributes.position;
	const normal = object.geometry.attributes.normal;
	const positions = new Float32Array(position.count * 3);
	const normals = new Float32Array(position.count * 3);
	normalMatrix.getNormalMatrix(object.matrixWorld);
	for (let i = 0; i < position.count; i++) {
		// The plain mesh's vertex position applies the expressions' morph targets; the bones then move it.
		THREE.Mesh.prototype.getVertexPosition.call(object, i, point);
		tip.copy(point).addScaledVector(new THREE.Vector3().fromBufferAttribute(normal, i), 0.001);
		object.applyBoneTransform(i, point);
		object.applyBoneTransform(i, tip);
		tip.sub(point).applyMatrix3(normalMatrix).normalize();
		point.applyMatrix4(object.matrixWorld).sub(offset);
		point.toArray(positions, i * 3);
		tip.toArray(normals, i * 3);
	}
	primitive.attributes.POSITION = addAccessor(positions, true);
	primitive.attributes.NORMAL = addAccessor(normals, false);
	delete primitive.attributes.JOINTS_0;
	delete primitive.attributes.WEIGHTS_0;
	delete primitive.targets;
	posed.add(association.meshes);
});

const meshNodes = json.nodes.map((node, index) => (posed.has(node.mesh) ? index : -1)).filter((index) => index >= 0);
for (const node of json.nodes) {
	if (node.children) node.children = node.children.filter((child) => !meshNodes.includes(child));
}
for (const index of meshNodes) {
	const node = json.nodes[index];
	delete node.skin;
	delete node.matrix;
	delete node.translation;
	delete node.rotation;
	delete node.scale;
}
for (const mesh of json.meshes) delete mesh.extras;
json.scenes = [{ nodes: meshNodes }];
json.scene = 0;
delete json.skins;
delete json.animations;
delete json.extensions;
json.extensionsUsed = (json.extensionsUsed ?? []).filter((name) => !name.startsWith('VRMC_'));
json.buffers = [{ byteLength: extraLength }];
fs.writeFileSync(output, writeGlb(json, Buffer.concat([bin, ...extra])));
console.log(output, JSON.stringify({ meshes: meshNodes.length, seconds, speed, clip: clipPath, expressions: Object.fromEntries(expressions), springJoints: vrm.springBoneManager?.joints.size ?? 0 }));
