"""Moves a binary FBX clip's hips track so its first frame lands where a reference clip's first frame does.

usage: python3 fbx-align-hips.py <source.fbx> <reference.fbx> <out.fbx> [bone, default mixamorig:Hips]

Every key of the bone's translation curves moves by the same amount on each axis, so the clip keeps its own motion and starts
where the reference starts; everything else in the file is written back byte for byte. Clips that play in one posture, such as
seated poses, need this when one was recorded away from the others' origin: the app seats a resident by the posture's default
clip, so a clip whose hips start elsewhere plays away from the seat.
"""
import struct
import sys
import zlib

HEADER_SIZE = 27
FOOTER_ALIGNMENT = 16
SCALAR_SIZES = {b"Y": 2, b"C": 1, b"I": 4, b"F": 4, b"D": 8, b"L": 8}
ARRAY_ITEMS = {b"f": "f", b"d": "d", b"l": "q", b"i": "i", b"b": "?"}


class Fbx:
    def __init__(self, data):
        if not data.startswith(b"Kaydara FBX Binary  \x00"):
            raise SystemExit("Only binary FBX files are supported.")
        self.data = data
        self.version = struct.unpack_from("<I", data, 23)[0]
        self.wide = self.version >= 7500
        self.record = "<QQQ" if self.wide else "<III"
        self.record_size = struct.calcsize(self.record)
        self.nodes = []
        offset = HEADER_SIZE
        while True:
            node, offset = self.read_node(offset)
            if node is None:
                break
            self.nodes.append(node)
        self.footer = data[offset:]

    def read_node(self, offset):
        end, count, _ = struct.unpack_from(self.record, self.data, offset)
        if end == 0:
            return None, offset + self.record_size + 1
        name_length = self.data[offset + self.record_size]
        cursor = offset + self.record_size + 1
        node = {"name": self.data[cursor:cursor + name_length].decode(), "props": [], "kids": []}
        cursor += name_length
        for _ in range(count):
            start = cursor
            kind = self.data[cursor:cursor + 1]
            cursor += 1
            if kind in SCALAR_SIZES:
                cursor += SCALAR_SIZES[kind]
            elif kind in ARRAY_ITEMS:
                cursor += 12 + struct.unpack_from("<I", self.data, cursor + 8)[0]
            else:
                cursor += 4 + struct.unpack_from("<I", self.data, cursor)[0]
            node["props"].append(self.data[start:cursor])
        while cursor < end - self.record_size - 1:
            kid, cursor = self.read_node(cursor)
            node["kids"].append(kid)
        node["terminated"] = cursor < end
        return node, end

    def write(self):
        out = bytearray(self.data[:HEADER_SIZE])
        for node in self.nodes:
            self.write_node(out, node)
        out += bytes(self.record_size + 1)
        footer = bytearray(self.footer)
        # The footer's zero padding aligns what follows its 16-byte id to 16 bytes from the start of the file.
        padded = len(out) + 16
        padding = (FOOTER_ALIGNMENT - padded % FOOTER_ALIGNMENT) or FOOTER_ALIGNMENT
        old_padded = len(self.data) - len(self.footer) + 16
        old_padding = (FOOTER_ALIGNMENT - old_padded % FOOTER_ALIGNMENT) or FOOTER_ALIGNMENT
        footer[16:16 + old_padding] = bytes(padding)
        return bytes(out + footer)

    def write_node(self, out, node):
        start = len(out)
        name = node["name"].encode()
        props = b"".join(node["props"])
        out += bytes(self.record_size) + bytes([len(name)]) + name + props
        for kid in node["kids"]:
            self.write_node(out, kid)
        if node["terminated"]:
            out += bytes(self.record_size + 1)
        struct.pack_into(self.record, out, start, len(out), len(node["props"]), len(props))

    def value(self, prop):
        kind = prop[:1]
        if kind in SCALAR_SIZES:
            return struct.unpack_from("<" + {b"Y": "h", b"C": "?", b"I": "i", b"F": "f", b"D": "d", b"L": "q"}[kind], prop, 1)[0]
        if kind in ARRAY_ITEMS:
            length, encoding, _ = struct.unpack_from("<III", prop, 1)
            raw = prop[13:]
            if encoding == 1:
                raw = zlib.decompress(raw)
            return list(struct.unpack("<%d%s" % (length, ARRAY_ITEMS[kind]), raw))
        return prop[5:]

    def translation_curves(self, bone):
        objects = next(node for node in self.nodes if node["name"] == "Objects")["kids"]
        links = [[self.value(prop) for prop in link["props"]] for link in next(node for node in self.nodes if node["name"] == "Connections")["kids"]]
        by_id = {self.value(node["props"][0]): node for node in objects}
        model = next((key for key, node in by_id.items() if node["name"] == "Model" and self.value(node["props"][1]).split(b"\x00")[0] == bone.encode()), None)
        if model is None:
            raise SystemExit(f"No {bone} bone in the file.")
        curve_node = next((link[1] for link in links if link[2] == model and len(link) > 3 and link[3] == b"Lcl Translation"), None)
        if curve_node is None:
            raise SystemExit(f"{bone} has no translation curves.")
        curves = {}
        for link in links:
            if link[2] == curve_node and len(link) > 3:
                curve = by_id[link[1]]
                curves[link[3].decode()[-1]] = next(kid for kid in curve["kids"] if kid["name"] == "KeyValueFloat")
        if sorted(curves) != ["X", "Y", "Z"]:
            raise SystemExit(f"{bone} is missing a translation curve: has {sorted(curves)}.")
        return curves


def replace_floats(node, values):
    prop = node["props"][0]
    encoding = struct.unpack_from("<I", prop, 5)[0]
    raw = struct.pack("<%df" % len(values), *values)
    if encoding == 1:
        raw = zlib.compress(raw)
    node["props"][0] = prop[:1] + struct.pack("<III", len(values), encoding, len(raw)) + raw


def main():
    if len(sys.argv) not in (4, 5):
        raise SystemExit(__doc__)
    source_path, reference_path, out_path = sys.argv[1:4]
    bone = sys.argv[4] if len(sys.argv) == 5 else "mixamorig:Hips"
    source_data = open(source_path, "rb").read()
    source = Fbx(source_data)
    if source.write() != source_data:
        raise SystemExit("The source file does not round-trip unchanged, so it is left alone.")
    reference = Fbx(open(reference_path, "rb").read())
    source_curves = source.translation_curves(bone)
    reference_curves = reference.translation_curves(bone)
    for axis in "XYZ":
        values = source.value(source_curves[axis]["props"][0])
        shift = reference.value(reference_curves[axis]["props"][0])[0] - values[0]
        replace_floats(source_curves[axis], [value + shift for value in values])
        print(f"{axis}: {values[0]:.3f} -> {values[0] + shift:.3f} (moved {shift:+.3f})")
    open(out_path, "wb").write(source.write())


main()
