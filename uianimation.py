#!/usr/bin/env python3
"""Reference parser and sampler for Minecraft Earth `.uianimation` files.

Standard library only (Python 3.9+). See README.md for the format description.

    python3 uianimation.py dump  path/to/file.uianimation
    python3 uianimation.py json  path/to/file.uianimation > out.json
    python3 uianimation.py check path/to/assets/          # parse every file, report leftovers
    python3 uianimation.py sample path/to/file.uianimation LAYER [--fps 30] [--state NAME]
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

NONE_INDEX = 0xFFFFFFFF
MAGIC_HEIGHT = 2436  # header word 3; constant in every shipped file

# Bit index -> property, for the channel component mask.
PROPERTIES = {
    0: "translation",  # vec2, canvas pixels from the centre (+y is down)
    1: "scale",        # vec2 multiplier
    2: "opacity",      # scalar 0..1
    3: "rotation",     # scalar, degrees; stored in the files but never applied by the game
    4: "image",        # resource index (kind-2 group) into Animation.resources
    5: "unused5",      # set on two shipped layers; the game never applies it
    6: "custom",       # element type: track value 1 = plain image, anything else = custom renderer
}

INTERP_LINEAR = 0
INTERP_BEZIER = 1  # any other value: hold (step)

KEY_FROM_DATA = 0x1   # value is an index into Animation.variables, looked up in the caller's data
KEY_SCREEN = 0x2      # value is in screen pixels; convert to centred canvas pixels
KEY_RELATIVE = 0x4    # value is added to the previous key's resolved value

KIND_SCALAR, KIND_VEC2, KIND_INDEX = 0, 1, 2


class FormatError(Exception):
    pass


# --------------------------------------------------------------------------------------------
# Byte reader: little-endian fixed-width values, LEB128 var-ints, var-int-prefixed strings.
# --------------------------------------------------------------------------------------------
class Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def _take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise FormatError(f"read of {n} bytes at 0x{self.pos:x} runs past end (0x{len(self.data):x})")
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def u8(self) -> int:
        return self._take(1)[0]

    def bool(self) -> bool:
        return self.u8() != 0

    def u32(self) -> int:
        return struct.unpack("<I", self._take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self._take(8))[0]

    def f32(self) -> float:
        return struct.unpack("<f", self._take(4))[0]

    def varuint(self, max_bytes: int = 5) -> int:
        result = shift = 0
        for _ in range(max_bytes):
            b = self.u8()
            result |= (b & 0x7F) << shift
            if not b & 0x80:
                return result
            shift += 7
        raise FormatError(f"var-int longer than {max_bytes} bytes at 0x{self.pos:x}")

    def varuint64(self) -> int:
        return self.varuint(10)

    def string(self) -> str:
        n = self.varuint()
        return self._take(n).decode("utf-8", errors="replace")

    def count(self, limit: int = 1_000_000) -> int:
        n = self.varuint()
        if n > limit:
            raise FormatError(f"implausible count {n} at 0x{self.pos:x}")
        return n


# --------------------------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------------------------
@dataclass
class Key:
    time: float
    flags: int = 0                       # KEY_* bits (version >= 3 only)
    value: tuple = (0.0,)                # (x,) for scalar, (x, y) for vec2, (index,) for kind 2
    variable: Optional[int] = None       # set when flags & KEY_FROM_DATA: index into variables
    interp: int = INTERP_LINEAR
    bezier: Optional[tuple] = None       # (x1, y1, x2, y2) when interp == INTERP_BEZIER


@dataclass
class Group:
    kind: int                            # KIND_SCALAR / KIND_VEC2 / KIND_INDEX
    keys: list[Key] = field(default_factory=list)


@dataclass
class Text:
    """Present on text layers (the channel's optional block)."""
    data_field: str                      # name of the data member holding the string
    font: str                            # e.g. "MinecraftSeven", "MinecraftTen"
    size: float
    alignment: int                       # 1 = left, 2 = right, 3 = centre
    shadow: bool


@dataclass
class Component:
    group_a: int                         # primary group index (NONE_INDEX = none)
    group_b: int                         # secondary group index, e.g. the y track (NONE_INDEX = none)


@dataclass
class Channel:
    name: str                            # layer name ("Origin", "Chest_Closed", ...)
    parent: int                          # index of the parent layer in Animation.channels (NONE_INDEX = none)
    width: int                           # layer size in canvas pixels
    height: int
    base: tuple                          # 6 floats; see README (canvas pts w/h, visible span)
    color_field: str                     # data member supplying the tint ("" = none)
    text: Optional[Text]
    mask: int                            # component bitmask, bits 0..6
    components: dict[int, Component]     # bit -> group indices
    groups: list[Group]

    @property
    def span(self) -> tuple[float, float]:
        return self.base[4], self.base[5]

    def visible_at(self, t: float) -> bool:
        start, end = self.span
        return start <= t <= end           # start > end (Origin): never drawn as its own element


@dataclass
class State:
    name: str
    start: float
    duration: float


@dataclass
class DataMember:
    name: str
    type: int                            # 0x00 int32, 0x08 uint32 (colours), 0x10 float, 0x18 string, 0x20 bool
    offset: int                          # into DataHeader.defaults
    default: Any = None


@dataclass
class DataHeader:
    version: int                         # 1 in every shipped file; the game ignores it
    types: list[tuple[int, int]]         # (first_member, end_member) per struct type; the last is the root
    members: list[DataMember]
    defaults: bytes


@dataclass
class Animation:
    version: int
    canvas_width: int                    # authoring canvas in pixels (1125)
    canvas_height: int                   # (2436)
    duration: float                      # seconds
    channels: list[Channel]
    states: list[State]
    resources: list[str]                 # texture paths, indexed by kind-2 "image" keys
    variables: list[str]                 # data member names, indexed by KEY_FROM_DATA keys
    data_header: Optional[DataHeader]    # version >= 2
    legacy_tail: Optional[str] = None    # version 1 only
    trailing: bytes = b""                # anything left unparsed (empty for every shipped file)

    def channel(self, name: str) -> Channel:
        for c in self.channels:
            if c.name == name:
                return c
        raise KeyError(name)

    def state(self, name: str) -> State:
        for s in self.states:
            if s.name == name:
                return s
        raise KeyError(name)


# --------------------------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------------------------
def _clamp_index(v: int) -> int:
    return NONE_INDEX if v >= 0xFFFFFFFE else v


def _read_key(r: Reader, kind: int, version: int) -> Key:
    k = Key(time=r.f32())
    if version >= 3:
        k.flags = r.u8()
    if k.flags & KEY_FROM_DATA:
        k.variable = r.varuint()
        k.value = ()
    elif kind == KIND_SCALAR:
        k.value = (r.f32(),)
    elif kind == KIND_VEC2:
        k.value = (r.f32(), r.f32())
    elif kind == KIND_INDEX:
        k.value = (r.varuint(),)
    else:
        raise FormatError(f"unknown group kind {kind}")
    k.interp = r.u8()
    if k.interp == INTERP_BEZIER:
        k.bezier = (r.f32(), r.f32(), r.f32(), r.f32())
    return k


def _read_channel(r: Reader, version: int) -> Channel:
    name = r.string()
    parent = _clamp_index(r.varuint64() if version < 5 else r.varuint())
    width, height = r.u32(), r.u32()
    base = tuple(r.f32() for _ in range(6))
    color_field = r.string()

    text = None
    if r.bool():
        data_field, font, size, alignment = r.string(), r.string(), r.f32(), r.u8()
        if version >= 4:
            shadow = r.bool()
        else:
            # Older files store no shadow flag; the game substitutes size 2.0 and shadow on,
            # discarding the size that was just read.
            size, shadow = 2.0, True
        text = Text(data_field, font, size, alignment, shadow)

    mask = r.u8()
    components = {}
    for bit in range(7):
        if mask >> bit & 1:
            if version < 5:
                a, b = r.u64(), r.u64()
            else:
                a, b = r.u32(), r.u32()
            components[bit] = Component(_clamp_index(a), _clamp_index(b))

    groups = []
    for _ in range(r.count()):
        kind = r.u8()
        keys = [_read_key(r, kind, version) for _ in range(r.count())]
        groups.append(Group(kind, keys))

    return Channel(name, parent, width, height, base, color_field, text, mask, components, groups)


def _read_data_header(r: Reader) -> DataHeader:
    version = r.u32()
    type_ranges = [(r.varuint(), r.varuint()) for _ in range(r.count())]
    names = [r.string() for _ in range(r.count())]
    types = [r.u8() for _ in range(r.count())]
    offsets = [r.varuint() for _ in range(r.count())]
    defaults = bytes(r.u8() for _ in range(r.count()))
    members = []
    for i, n in enumerate(names):
        m = DataMember(n, types[i] if i < len(types) else 0, offsets[i] if i < len(offsets) else 0)
        if m.type in (0x00, 0x08) and m.offset + 4 <= len(defaults):
            m.default = struct.unpack_from("<I", defaults, m.offset)[0]
        members.append(m)
    return DataHeader(version, type_ranges, members, defaults)


def parse(data: bytes) -> Animation:
    r = Reader(data)
    version, canvas_w, canvas_h = r.u32(), r.u32(), r.u32()
    if canvas_h != MAGIC_HEIGHT:
        raise FormatError(f"header word 3 is {canvas_h}, expected {MAGIC_HEIGHT}")
    duration = r.f32()

    channels = [_read_channel(r, version) for _ in range(r.count())]
    states = [State(r.string(), r.f32(), r.f32()) for _ in range(r.count())]
    resources = [r.string() for _ in range(r.count())]
    variables: list[str] = []
    header = None
    legacy = None
    if version > 2:
        variables = [r.string() for _ in range(r.count())]
    if version >= 2:
        header = _read_data_header(r)
    elif r.remaining():
        legacy = r.string()  # version 1: a single string, "null\n" in every shipped file

    return Animation(version, canvas_w, canvas_h, duration, channels, states, resources,
                     variables, header, legacy, trailing=data[r.pos:])


def load(path: str | Path) -> Animation:
    return parse(Path(path).read_bytes())


# --------------------------------------------------------------------------------------------
# Sampling
# --------------------------------------------------------------------------------------------
def _bezier(a1: float, a2: float, s: float) -> float:
    r = 1.0 - s
    return 3 * r * r * s * a1 + 3 * r * s * s * a2 + s * s * s


def bezier_ease(u: float, b: tuple) -> float:
    """CSS-style cubic-bezier ease with control points (x1,y1),(x2,y2): solve x(s)=u with four
    Newton steps (as the game does), return y(s)."""
    x1, y1, x2, y2 = b
    s = u
    for _ in range(4):
        c = min(max(s, 0.0), 1.0)
        r = 1.0 - c
        dx = 3 * r * r * x1 + 6 * r * c * (x2 - x1) + 3 * c * c * (1 - x2)
        if dx == 0.0:
            break
        s -= (_bezier(x1, x2, c) - u) / dx
    return _bezier(y1, y2, min(max(s, 0.0), 1.0))


@dataclass
class Context:
    """Everything a key may depend on besides its own bytes."""
    anim: Animation
    data: dict = field(default_factory=dict)   # the sequence command's `data`
    screen: tuple = (1125.0, 2436.0)           # screen size in pixels, for KEY_SCREEN keys


def key_value(group: Group, i: int, comp: int, ctx: Context) -> tuple[float, float]:
    """Resolve key i of a group to (x, y). `comp` picks the list element (0 = x, 1 = y) when a
    scalar group reads a list-valued data member."""
    k = group.keys[i]
    if k.flags & KEY_FROM_DATA:
        x = y = 0.0
        name = ctx.anim.variables[k.variable] if k.variable < len(ctx.anim.variables) else None
        d = ctx.data.get(name) if name else None
        if d is not None:
            if group.kind == KIND_VEC2 and isinstance(d, (list, tuple)) and len(d) >= 2:
                x, y = float(d[0]), float(d[1])
            elif isinstance(d, (list, tuple)) and group.kind == KIND_SCALAR:
                x = float(d[comp]) if comp < len(d) else 0.0
            elif isinstance(d, (int, float)):
                x = float(d)
    else:
        x = float(k.value[0])
        y = float(k.value[1]) if len(k.value) > 1 else 0.0

    if k.flags & KEY_SCREEN:
        sw, sh = ctx.screen
        f = ctx.anim.canvas_width / sw
        if group.kind == KIND_VEC2:
            x, y = (x - sw / 2) * f, (y - sh / 2) * f
        elif group.kind == KIND_SCALAR:
            x = (x - (sw if comp == 0 else sh) / 2) * f

    if k.flags & KEY_RELATIVE and i > 0:
        px, py = key_value(group, i - 1, comp, ctx)
        x += px
        if group.kind == KIND_VEC2:
            y += py
    return x, y


def sample_group(group: Group, t: float, ctx: Context, comp: int = 0) -> tuple[float, float]:
    keys = group.keys
    if not keys:
        return 0.0, 0.0
    if len(keys) == 1 or t <= keys[0].time:
        return key_value(group, 0, comp, ctx)
    for i in range(len(keys) - 1):
        a, b = keys[i], keys[i + 1]
        if not (a.time <= t < b.time):
            continue
        span = b.time - a.time
        u = (t - a.time) / span if span > 1e-6 else 1.0
        if a.interp == INTERP_BEZIER and a.bezier:
            u = bezier_ease(u, a.bezier)
        elif a.interp != INTERP_LINEAR:
            u = 0.0  # hold
        va = key_value(group, i, comp, ctx)
        if group.kind == KIND_INDEX:
            return va
        vb = key_value(group, i + 1, comp, ctx)
        return va[0] + (vb[0] - va[0]) * u, va[1] + (vb[1] - va[1]) * u
    return key_value(group, len(keys) - 1, comp, ctx)


def sample_channel(ch: Channel, t: float, ctx: Context) -> dict:
    """Sample every animated property of one layer at time t (seconds on the asset timeline).

    The values are the layer's own. A layer with a parent is composed onto it afterwards (README 5.3).
    """
    out: dict[str, Any] = {"visible": ch.visible_at(t)}

    def grp(i: int) -> Optional[Group]:
        return ch.groups[i] if i < len(ch.groups) else None

    for bit, comp in ch.components.items():
        ga, gb = grp(comp.group_a), grp(comp.group_b)
        prop = PROPERTIES[bit]
        if bit == 0:  # translation: one vec2 group, or separate x and y scalar groups
            if ga and ga.kind == KIND_VEC2:
                out[prop] = sample_group(ga, t, ctx)
            else:
                x = sample_group(ga, t, ctx, 0)[0] if ga else 0.0
                y = sample_group(gb, t, ctx, 1)[0] if gb else 0.0
                out[prop] = (x, y)
        elif ga is None:
            continue
        elif bit == 1:
            sx, sy = sample_group(ga, t, ctx)
            out[prop] = (sx, sy) if ga.kind == KIND_VEC2 else (sx, sx)
        elif bit == 4:
            idx = int(sample_group(ga, t, ctx)[0])
            out[prop] = ctx.anim.resources[idx] if 0 <= idx < len(ctx.anim.resources) else None
        elif bit == 6:
            out[prop] = True
        else:
            out[prop] = sample_group(ga, t, ctx)[0]
    return out


# --------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------
def _fmt(v: Any) -> str:
    if isinstance(v, float):
        return "FLT_MAX" if v > 3e38 else f"{v:.4g}"
    if isinstance(v, tuple):
        return "(" + ", ".join(_fmt(x) for x in v) + ")"
    return str(v)


def dump(anim: Animation, out=sys.stdout) -> None:
    p = lambda *a: print(*a, file=out)
    p(f"version {anim.version}  canvas {anim.canvas_width}x{anim.canvas_height}  duration {anim.duration:.4g}s")
    for s in anim.states:
        p(f"  state {s.name!r}: {s.start:.4g} + {s.duration:.4g}")
    for i, r in enumerate(anim.resources):
        p(f"  resource[{i}] {r}")
    for i, v in enumerate(anim.variables):
        p(f"  variable[{i}] {v}")
    if anim.data_header:
        for m in anim.data_header.members:
            d = f" default 0x{m.default:08X}" if m.default is not None else ""
            p(f"  data member {m.name!r} type 0x{m.type:02x} @{m.offset}{d}")
    for c in anim.channels:
        p(f"\nchannel {c.name!r}  size {c.width}x{c.height}  base {_fmt(c.base)}  mask 0x{c.mask:02x}")
        if c.parent != NONE_INDEX:
            p(f"  parent: channel {c.parent} {anim.channels[c.parent].name!r}" if c.parent < len(anim.channels)
              else f"  parent: channel {c.parent} (out of range)")
        if c.color_field:
            p(f"  colour from data member {c.color_field!r}")
        if c.text:
            p(f"  text: {c.text}")
        for bit, comp in c.components.items():
            refs = [str(g) for g in (comp.group_a, comp.group_b) if g != NONE_INDEX]
            p(f"  {PROPERTIES[bit]:<11} -> group {', '.join(refs) or '-'}")
        for gi, g in enumerate(c.groups):
            p(f"  group {gi} kind {g.kind}:")
            for k in g.keys:
                val = f"data[{anim.variables[k.variable]!r}]" if k.variable is not None and k.variable < len(anim.variables) \
                    else _fmt(k.value)
                fl = "".join(n for b, n in ((1, "D"), (2, "S"), (4, "R")) if k.flags & b)
                ez = f" bezier{_fmt(k.bezier)}" if k.bezier else ("" if k.interp == 0 else f" interp {k.interp}")
                p(f"    t={k.time:<7.4g} {val}{' [' + fl + ']' if fl else ''}{ez}")
    if anim.trailing:
        p(f"\n{len(anim.trailing)} unparsed trailing bytes")


def _jsonable(o: Any) -> Any:
    if dataclasses.is_dataclass(o):
        return {f.name: _jsonable(getattr(o, f.name)) for f in dataclasses.fields(o)}
    if isinstance(o, bytes):
        return o.hex()
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, float) and not math.isfinite(o):
        return str(o)
    return o


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("dump", "json"):
        sub.add_parser(name).add_argument("file")
    sub.add_parser("check").add_argument("dir")
    sp = sub.add_parser("sample")
    sp.add_argument("file")
    sp.add_argument("layer")
    sp.add_argument("--fps", type=float, default=30.0)
    sp.add_argument("--state")
    sp.add_argument("--data", default="{}", help="JSON object standing in for the command's data")
    args = ap.parse_args(argv)

    if args.cmd == "dump":
        dump(load(args.file))
    elif args.cmd == "json":
        json.dump(_jsonable(load(args.file)), sys.stdout, indent=1)
        print()
    elif args.cmd == "check":
        files = sorted(Path(args.dir).rglob("*.uianimation"))
        bad = 0
        versions: dict[int, int] = {}
        for f in files:
            try:
                a = parse(f.read_bytes())
                versions[a.version] = versions.get(a.version, 0) + 1
                if a.trailing:
                    bad += 1
                    print(f"{f}: {len(a.trailing)} trailing bytes")
            except FormatError as e:
                bad += 1
                print(f"{f}: {e}")
        print(f"{len(files) - bad}/{len(files)} parsed exactly; versions {dict(sorted(versions.items()))}")
        return 1 if bad else 0
    elif args.cmd == "sample":
        anim = load(args.file)
        ch = anim.channel(args.layer)
        start, length = 0.0, anim.duration
        if args.state:
            st = anim.state(args.state)
            start, length = st.start, st.duration
        ctx = Context(anim, json.loads(args.data))
        steps = max(1, round(length * args.fps))
        for i in range(steps + 1):
            t = start + length * i / steps
            s = sample_channel(ch, t, ctx)
            print(f"t={t:7.3f}  " + "  ".join(f"{k}={_fmt(v)}" for k, v in s.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
