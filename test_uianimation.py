#!/usr/bin/env python3
"""Self-contained tests: build synthetic .uianimation files byte by byte, then parse and sample them.

    python3 test_uianimation.py              # synthetic tests only
    python3 test_uianimation.py ASSET_DIR    # also parse every real file under ASSET_DIR
"""
import math
import struct
import sys
import unittest
from pathlib import Path

import uianimation as ua

ASSET_DIR = None


class Writer:
    def __init__(self):
        self.b = bytearray()

    def u8(self, v): self.b += bytes([v]); return self
    def u32(self, v): self.b += struct.pack("<I", v); return self
    def u64(self, v): self.b += struct.pack("<Q", v); return self
    def f32(self, v): self.b += struct.pack("<f", v); return self

    def varuint(self, v):
        while True:
            byte = v & 0x7F
            v >>= 7
            self.b.append(byte | (0x80 if v else 0))
            if not v:
                return self

    def string(self, s):
        raw = s.encode()
        return self.varuint(len(raw)).bytes(raw)

    def bytes(self, raw): self.b += raw; return self


def write_key(w, version, kind, t, value=None, flags=0, variable=None, interp=0, bezier=None):
    w.f32(t)
    if version >= 3:
        w.u8(flags)
    if flags & ua.KEY_FROM_DATA:
        w.varuint(variable)
    elif kind == ua.KIND_SCALAR:
        w.f32(value)
    elif kind == ua.KIND_VEC2:
        w.f32(value[0]).f32(value[1])
    else:
        w.varuint(value)
    w.u8(interp)
    if interp == ua.INTERP_BEZIER:
        for f in bezier:
            w.f32(f)


def write_channel(w, version, name, groups, components, text=None, size=(100, 100),
                  span=(3.4028234663852886e38, 0.0), color_field=""):
    w.string(name)
    if version < 5:
        w.varuint(0xFFFFFFFFFFFFFFFF)
    else:
        w.varuint(0xFFFFFFFF)
    w.u32(size[0]).u32(size[1])
    for f in (0.5, 0.5, 562.5, 1218.0, span[0], span[1]):
        w.f32(f)
    w.string(color_field)
    w.u8(1 if text else 0)
    if text:
        w.string(text[0]).string(text[1]).f32(text[2]).u8(text[3])
        if version >= 4:
            w.u8(1)
    mask = 0
    for bit in components:
        mask |= 1 << bit
    w.u8(mask)
    for bit in sorted(components):
        a, b = components[bit]
        if version < 5:
            w.u64(a).u64(b)
        else:
            w.u32(a).u32(b)
    w.varuint(len(groups))
    for kind, keys in groups:
        w.u8(kind).varuint(len(keys))
        for k in keys:
            write_key(w, version, kind, **k)


def build(version=5):
    w = Writer()
    w.u32(version).u32(1125).u32(2436).f32(2.0)
    N = 0xFFFFFFFF
    w.varuint(2)
    # Channel 0: the hosting control's transform, untouched.
    write_channel(w, version, "Origin",
                  groups=[(ua.KIND_VEC2, [dict(t=0.0, value=(0.0, 0.0))]),
                          (ua.KIND_VEC2, [dict(t=0.0, value=(1.0, 1.0))])],
                  components={0: (0, N), 1: (1, N)})
    # Channel 1: an image that eases x 0 -> 100, flies to a data-supplied y, fades in, swaps texture.
    dyn = version >= 3
    y_keys = [dict(t=0.0, value=0.0)]
    y_keys.append(dict(t=1.0, flags=ua.KEY_FROM_DATA, variable=0) if dyn else dict(t=1.0, value=50.0))
    write_channel(w, version, "Chest",
                  groups=[(ua.KIND_SCALAR, [dict(t=0.0, value=0.0, interp=1, bezier=(0.42, 0.0, 0.58, 1.0)),
                                            dict(t=1.0, value=100.0, interp=2)]),
                          (ua.KIND_SCALAR, y_keys),
                          (ua.KIND_VEC2, [dict(t=0.0, value=(2.0, 2.0)), dict(t=2.0, value=(1.0, 1.0))]),
                          (ua.KIND_SCALAR, [dict(t=0.0, value=0.0), dict(t=0.5, value=1.0)]),
                          (ua.KIND_SCALAR, [dict(t=0.0, value=0.0)]),
                          (ua.KIND_INDEX, [dict(t=0.0, value=0), dict(t=1.5, value=1)])],
                  components={0: (0, 1), 1: (2, N), 2: (3, N), 3: (4, N), 4: (5, N)},
                  span=(0.25, 1.75), color_field="Chest_Color" if dyn else "")
    # States, resources, variables, data header.
    w.varuint(2).string("Enter").f32(0.0).f32(1.0).string("Hold").f32(1.0).f32(0.0)
    w.varuint(2).string("textures/ui/chest_closed").string("textures/ui/chest_open")
    if version > 2:
        w.varuint(1).string("Chest_Y")
    if version >= 2:
        w.u32(1).varuint(1).varuint(0).varuint(1)        # version, type ranges [(0, 1)]
        w.varuint(1).string("Chest_Color")               # member names
        w.varuint(1).u8(0x08)                            # member types
        w.varuint(1).varuint(0)                          # member offsets
        w.varuint(4).bytes(struct.pack("<I", 0xFFFFEFAC))  # default data
    else:
        w.string("null\n")
    return bytes(w.b)


class SyntheticTests(unittest.TestCase):
    def test_every_version_parses_exactly(self):
        for v in (1, 2, 3, 4, 5):
            with self.subTest(version=v):
                a = ua.parse(build(v))
                self.assertEqual(a.trailing, b"")
                self.assertEqual([c.name for c in a.channels], ["Origin", "Chest"])
                self.assertEqual(a.state("Enter").duration, 1.0)
                self.assertEqual(a.variables, ["Chest_Y"] if v > 2 else [])
                self.assertEqual(a.data_header is not None, v >= 2)

    def test_data_header_default(self):
        m = ua.parse(build(5)).data_header.members[0]
        self.assertEqual((m.name, m.type, m.default), ("Chest_Color", 0x08, 0xFFFFEFAC))

    def test_sampling(self):
        a = ua.parse(build(5))
        ch = a.channel("Chest")
        ctx = ua.Context(a, data={"Chest_Y": 400.0})
        s = ch and ua.sample_channel(ch, 0.5, ctx)
        self.assertAlmostEqual(s["translation"][0], 50.0, places=3)   # symmetric ease: midpoint
        self.assertAlmostEqual(s["translation"][1], 200.0, places=3)  # linear towards data value
        self.assertAlmostEqual(s["scale"][0], 1.75, places=5)
        self.assertAlmostEqual(s["opacity"], 1.0)
        self.assertEqual(s["image"], "textures/ui/chest_closed")
        self.assertEqual(ua.sample_channel(ch, 1.6, ctx)["image"], "textures/ui/chest_open")
        self.assertFalse(ua.sample_channel(ch, 0.1, ctx)["visible"])
        self.assertFalse(ua.sample_channel(a.channel("Origin"), 0.1, ctx)["visible"])  # FLT_MAX..0: never spawned

    def test_bezier_ease_ends(self):
        b = (0.42, 0.0, 0.58, 1.0)
        self.assertAlmostEqual(ua.bezier_ease(0.0, b), 0.0)
        self.assertAlmostEqual(ua.bezier_ease(1.0, b), 1.0)
        self.assertLess(ua.bezier_ease(0.25, b), 0.25)                # ease-in starts slow

    def test_old_text_size_is_replaced(self):
        w = Writer()
        w.u32(3).u32(1125).u32(2436).f32(1.0).varuint(1)
        write_channel(w, 3, "Label", groups=[], components={}, text=("Label_Text", "MinecraftSeven", 90.0, 3))
        w.varuint(0).varuint(0).varuint(0)
        w.u32(1).varuint(0).varuint(0).varuint(0).varuint(0).varuint(0)
        t = ua.parse(bytes(w.b)).channels[0].text
        self.assertEqual((t.size, t.shadow, t.alignment), (2.0, True, 3))

    def test_screen_and_relative_keys(self):
        w = Writer()
        w.u32(5).u32(1125).u32(2436).f32(1.0).varuint(1)
        write_channel(w, 5, "P", groups=[(ua.KIND_VEC2, [
            dict(t=0.0, value=(375.0, 812.0), flags=ua.KEY_SCREEN),        # screen centre -> (0, 0)
            dict(t=1.0, value=(10.0, -20.0), flags=ua.KEY_RELATIVE)])],
            components={0: (0, ua.NONE_INDEX)})
        w.varuint(0).varuint(0).varuint(0)
        w.u32(1).varuint(0).varuint(0).varuint(0).varuint(0).varuint(0)
        a = ua.parse(bytes(w.b))
        ctx = ua.Context(a, screen=(750.0, 1624.0))
        x, y = ua.sample_channel(a.channels[0], 1.0, ctx)["translation"]
        self.assertTrue(math.isclose(x, 10.0, abs_tol=1e-4) and math.isclose(y, -20.0, abs_tol=1e-4))

    def test_truncation_raises(self):
        data = build(5)
        with self.assertRaises(ua.FormatError):
            ua.parse(data[: len(data) // 2])


class RealAssetTests(unittest.TestCase):
    def test_all_assets_parse_exactly(self):
        if not ASSET_DIR:
            self.skipTest("pass an asset directory to run")
        files = sorted(Path(ASSET_DIR).rglob("*.uianimation"))
        self.assertTrue(files)
        for f in files:
            with self.subTest(file=f.name):
                self.assertEqual(ua.parse(f.read_bytes()).trailing, b"")


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        ASSET_DIR = sys.argv.pop(1)
    unittest.main()
