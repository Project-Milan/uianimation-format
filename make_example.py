#!/usr/bin/env python3
"""Rebuild example.uianimation (the hand-authored file walked through in README section 12).

    python3 make_example.py            # writes example.uianimation next to this script
    python3 make_example.py --check    # exits 1 if the committed file differs
"""
import sys
from pathlib import Path

import uianimation as ua
from test_uianimation import Writer, write_channel


def build() -> bytes:
    w = Writer()
    w.u32(5).u32(1125).u32(2436).f32(1.0)            # version, canvas, duration
    w.varuint(1)                                      # one channel
    write_channel(w, 5, "Box",
                  groups=[(ua.KIND_SCALAR, [
                      dict(t=0.0, value=0.0, interp=ua.INTERP_BEZIER, bezier=(0.42, 0.0, 0.58, 1.0)),
                      dict(t=1.0, value=1.0)])],
                  components={2: (0, ua.NONE_INDEX)},   # opacity -> group 0
                  size=(64, 64))
    w.varuint(1).string("Enter").f32(0.0).f32(1.0)   # states
    w.varuint(0)                                      # resources
    w.varuint(0)                                      # variables
    w.u32(1).varuint(0).varuint(0).varuint(0).varuint(0).varuint(0)  # empty data defaults
    return bytes(w.b)


def main() -> int:
    path = Path(__file__).with_name("example.uianimation")
    data = build()
    if "--check" in sys.argv[1:]:
        ok = path.exists() and path.read_bytes() == data
        print("example.uianimation is up to date" if ok else "example.uianimation differs")
        return 0 if ok else 1
    path.write_bytes(data)
    print(f"wrote {path.name} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
