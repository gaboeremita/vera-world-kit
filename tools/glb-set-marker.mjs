// Changes fields of one marker's VERA extras in a GLB, leaving everything else as it is.
// usage: node glb-set-marker.mjs <in.glb> <node name> '<json>' <out.glb>
// Each key in the JSON replaces that field of the node's extras.vera; a null removes it.
import fs from 'node:fs';

const [inPath, nodeName, changesText, outPath] = process.argv.slice(2);
if (!inPath || !nodeName || !changesText || !outPath) throw new Error("usage: node glb-set-marker.mjs <in.glb> <node name> '<json>' <out.glb>");

const glb = fs.readFileSync(inPath);
const jsonLength = glb.readUInt32LE(12);
const json = JSON.parse(glb.subarray(20, 20 + jsonLength).toString('utf8'));
const rest = glb.subarray(20 + jsonLength);

const node = json.nodes.find((candidate) => candidate.name === nodeName);
if (!node?.extras?.vera) throw new Error(`${inPath} has no marker named "${nodeName}".`);
for (const [key, value] of Object.entries(JSON.parse(changesText))) {
	if (value === null) delete node.extras.vera[key];
	else node.extras.vera[key] = value;
}

let text = JSON.stringify(json);
while (text.length % 4) text += ' ';
const chunk = Buffer.from(text, 'utf8');
const header = Buffer.alloc(20);
header.writeUInt32LE(0x46546c67, 0);
header.writeUInt32LE(2, 4);
header.writeUInt32LE(20 + chunk.length + rest.length, 8);
header.writeUInt32LE(chunk.length, 12);
header.writeUInt32LE(0x4e4f534a, 16);
fs.writeFileSync(outPath, Buffer.concat([header, chunk, rest]));
console.log(`${nodeName}: ${JSON.stringify(node.extras.vera)}`);
