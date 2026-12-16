# The Minecraft Earth `.uianimation` format

This document describes the `.uianimation` binary format: the compiled, After-Effects-style timeline
animations that Minecraft Earth's UI plays for reward reveals, level-up screens, notifications,
particle bursts and similar effects. It also covers how to evaluate one, meaning how to turn the
keyframes into a position, scale, opacity, rotation and texture for each layer at a given time.

[`uianimation.py`](uianimation.py) is a dependency-free Python reference parser and sampler that
follows this document.

The layout was worked out by studying how the game reads these files, then checked against every
file the game ships: all **162 files (format versions 1–5) parse to the last byte**, with no unread
bytes and no read past the end. Field meanings are marked **confirmed** (the game's use of the field
is understood) or **observed** (inferred from the shipped data alone).

> Not affiliated with or endorsed by Mojang Studios or Microsoft. No game files are included in this
> repository; you need your own copy of the game's resource pack to try the parser on real data.
> The one sample file here, `example.uianimation`, was written by hand for this document, byte by
> byte (section 12). It isn't taken from or derived from any game file.
>
> Minecraft and Minecraft Earth are trademarks of Microsoft Corporation. This project only describes
> the file format. It is released into the public domain under the [Unlicense](LICENSE) and is
> provided as is, without warranty: use it at your own risk.

---

## Contents

1. [Where the files live and how they are used](#1-where-the-files-live-and-how-they-are-used)
2. [Primitive encodings](#2-primitive-encodings)
3. [File layout at a glance](#3-file-layout-at-a-glance)
4. [Header](#4-header)
5. [Channels (layers)](#5-channels-layers)
6. [Properties and the component mask](#6-properties-and-the-component-mask)
7. [Keyframe groups and keys](#7-keyframe-groups-and-keys)
8. [States](#8-states)
9. [Resources and variables](#9-resources-and-variables)
10. [Data defaults block](#10-data-defaults-block)
11. [Evaluating an animation](#11-evaluating-an-animation)
12. [Worked example (annotated hex)](#12-worked-example-annotated-hex)
13. [Statistics from the shipped files](#13-statistics-from-the-shipped-files)
14. [Pitfalls](#14-pitfalls)
15. [Open questions](#15-open-questions)
16. [Using the Python parser](#16-using-the-python-parser)

---

## 1. Where the files live and how they are used

The files live in the game's resource pack under `ui/animation/assets/`, partly in subfolders
(`VFX_Components/`, `Tappable_Reward/`, `Collect_Items/`, …). The game doesn't play them on its
own. Three kinds of JSON/JS data in the same `ui/animation/` tree refer to them by path, relative
to `assets/` and without the extension:

- **Sequence scripts** chain *commands*. Each command names an `animation_name` (for example
  `Tappable_Reward/Tappable_Reward_Bezier_Position`), optionally a `state` (section 8) and a `data`
  object. `data` supplies the runtime values the animation asks for (section 9): positions, colours,
  text, item IDs.
- **Controllers** are small state machines (selected, hover, pressed, …) whose states name a
  `.uianimation` state to pose or play on a control.
- **Screen managers** attach controllers to the controls of a screen.

Each `.uianimation` is a self-contained timeline. It holds a list of **layers** (images, texts, or
custom-rendered items/mobs), and each layer has keyframed **properties**. Named **states** mark
spans of that timeline ("Enter", "Fly", "Exit", "Selected", …).

---

## 2. Primitive encodings

Everything is little-endian. Strings and counts use the same encodings as Bedrock Edition's
network protocol.

| Name | Encoding |
|---|---|
| `u8` | 1 byte |
| `bool` | 1 byte, non-zero = true |
| `u32` / `u64` | 4 / 8 bytes, little-endian |
| `f32` | IEEE-754 single, little-endian |
| `varuint` | unsigned LEB128, at most 5 bytes (32-bit) |
| `varuint64` | unsigned LEB128, at most 10 bytes (64-bit) |
| `string` | `varuint` byte length, then that many bytes (UTF-8 in practice; no terminator) |
| `vector<T>` | `varuint` element count, then the elements |

---

## 3. File layout at a glance

```
Header                       u32 version, u32 canvas_w, u32 canvas_h, f32 duration
vector<Channel>   channels   the layers (section 5)
vector<State>     states     named timeline spans (section 8)
vector<string>    resources  texture paths (section 9)
vector<string>    variables  data member names, only if version >= 3 (section 9)
DataDefaults                 only if version >= 2 (section 10)
string                       only if version == 1: "null\n" in every shipped file
```

Version gating summary (all of it is detailed below):

| Feature | v1 | v2 | v3 | v4 | v5 |
|---|---|---|---|---|---|
| Channel `parent` | `varuint64` | `varuint64` | `varuint64` | `varuint64` | `varuint` |
| Component group indices | `u64`×2 | `u64`×2 | `u64`×2 | `u64`×2 | `u32`×2 |
| Per-key `flags` byte | no | no | yes | yes | yes |
| Text shadow `bool` | no¹ | no¹ | no¹ | yes | yes |
| `variables` vector | no | no | yes | yes | yes |
| Data defaults block | no | yes | yes | yes | yes |

¹ Without the stored flag, the game forces text size 2.0 and shadow on (section 5.2).

---

## 4. Header

| Offset | Type | Field | Notes |
|---|---|---|---|
| 0 | `u32` | `version` | 1–5. Gates the field encodings, as shown in the table above. **Confirmed.** |
| 4 | `u32` | `canvas_width` | Authoring canvas width in pixels: 1125 (one file has 1124). **Confirmed.** |
| 8 | `u32` | `canvas_height` | Authoring canvas height: 2436 in every file, so usable as a magic number. **Confirmed.** |
| 12 | `f32` | `duration` | Timeline length in seconds. A command without a `state` plays 0 → `duration`. **Confirmed.** |

1125 × 2436 is an iPhone X screen in pixels. All translations, layer sizes and data-supplied
positions are in these **canvas pixels**, measured from the canvas centre, with +y pointing down.
To draw on a screen of width `W`, multiply by `W / canvas_width`.

---

## 5. Channels (layers)

```
Channel {
    string     name            layer name: "Origin", "Chest_Open", "Particle_07", ...
    index      parent          index of the parent layer (5.3); varuint64 if version < 5, else varuint;
                               0xFFFFFFFF[FFFFFFFF] = none
    u32        width           layer size in canvas pixels
    u32        height
    f32[6]     base            see 5.1
    string     color_field     data member that tints this layer ("" = none)
    bool       has_text
    if has_text:
        string data_field      data member holding the text to draw
        string font            "MinecraftSeven", "MinecraftTen", ...
        f32    size
        u8     alignment       1 = left, 2 = right, 3 = centre (anything else: left)
        if version >= 4:
            bool shadow
    u8         mask            bit i set = property i is animated (section 6)
    for each set bit i, in ascending order:
        index  group_a         u64 if version < 5, else u32
        index  group_b         same encoding
    vector<Group> groups       the keyframe tracks (section 7)
}
```

Group indices of `0xFFFFFFFE` or more (including 64-bit all-ones) mean *none*. The game clamps
them all to `0xFFFFFFFF`.

### 5.1 `base`

| Index | Meaning | Status |
|---|---|---|
| 0, 1 | 0.5/0.5 on 796 of 947 layers, 0/0 on 135, other values in [-0.02, 0.5] on the rest. Most likely the layer's pivot/anchor as a fraction of its size in the authoring tool. **The game never reads them.** | confirmed (unused) |
| 2, 3 | Usually 562.5 × 1218, the canvas in points (half the pixel size). 0 × 0 on every layer that has a parent (5.3), and on two layers that have none. The game copies them into the runtime layer but doesn't use them to place or scale anything. | confirmed (unused) |
| 4, 5 | The layer's **visible span** in seconds, `[start, end]`. A spawned element is drawn only while `start <= t <= end`. With `start > end` (Origin uses `FLT_MAX, 0`) it is never drawn. The span doesn't apply to a layer that poses an existing control (5.3). | confirmed |

The visible span matters. Particle bursts rely on it to make their squares vanish once they have
flown out, so they don't sit on their last keyframe for the rest of the sequence.

### 5.2 Text layers

A channel with `has_text` is a text element, not an image. Its string comes from the command's
`data[data_field]`, and its colour from `data[color_field]`, falling back to the defaults block.

- **v1–v3 files:** the game discards the stored `size`, uses **2.0**, and turns the shadow **on**.
  The authored sizes (60, 90, 120) are never used.
- **v4/v5:** `size` and `shadow` are used as stored.
- **`size` is always a font scale**, handed to the text measurer as is (it isn't multiplied by the
  layer scale or the screen scale; the layer's matrix is applied when the text is drawn). The six
  v5 layers that store 60 (`Text` in the slot animations, `text` in `tab_complete_banner`) are
  all bound to an existing control through `control_layers`, so their text block is never used.
- **`alignment`** maps to the engine's text alignment as `value − 1`: 1 = left, 2 = right,
  3 = centre. Any other value falls back to left. The text box is centred on the layer position
  whatever the alignment.
- The string is passed through the game's localisation lookup, so it may be a translation key.
- A text layer whose string resolves empty isn't drawn as text.
- The shadow is drawn black, offset by a fraction of the text size.

### 5.3 Special layers

- **`Origin`** (present in nearly every file) is the transform of the *hosting control itself*,
  which is the control the sequence plays on. It isn't a parent of the other layers and isn't
  drawn. Several files keep its opacity at 0 while their other layers show.
- **Control layers and spawned layers:** a layer bound to an existing control (the manager's or
  command's `control_layers`) *poses* that control: opacity sets the control's alpha, the image
  index sets its sprite texture, and translation/scale become the control's relative transform.
  Its visible span is ignored. Every other layer is *spawned* as a temporary image, text or
  custom-renderer element for as long as its span allows.
- **Child layers:** a layer whose `parent` isn't *none* is a child of the layer at that index in
  the channel list. The parent always comes earlier in the file. The game builds a 3×3 matrix per
  layer from scale and translation only and multiplies the child's by its parent's
  (`parent · child`), so the child's translation is scaled by the parent and then offset by the
  parent's translation, and its scale multiplies the parent's. A parent may itself have a parent. Opacity isn't part of the matrix
  and isn't inherited: the grouping layers (`Null Layer`, `Parent_Scale`, `global_scale`) sit at
  opacity 0 for the whole timeline while their children animate their own. 51 of the 947 shipped
  layers have a parent: the particles of the burst effects, and each glow of the boost effects,
  which follows its own particle.
- **Custom layers:** property bit 6 marks a layer drawn by a custom renderer (an item icon or a
  mob model) rather than an image. The renderer receives the command's `data`, for example
  `item_id` and `item_aux`.
- **Draw order:** earlier channels draw **on top of** later ones.

---

## 6. Properties and the component mask

The `mask` byte selects which of up to 7 properties a layer animates. Each set bit has a
`(group_a, group_b)` pair pointing into the layer's own `groups` vector.

| Bit | Property | Group kind | Value | Status |
|---|---|---|---|---|
| 0 | **translation** | one vec2 group in `a`, **or** scalar x in `a` + scalar y in `b` | canvas pixels from the centre, +y down | confirmed |
| 1 | **scale** | vec2 in `a` | multiplier (1, 1 = rest) | confirmed |
| 2 | **opacity** | scalar in `a` | 0..1 | confirmed |
| 3 | **rotation** | scalar in `a` | degrees (−15..90 in shipped data). **Sampled but never applied by the game** (see below). | confirmed (unused) |
| 4 | **image** | index group (kind 2) in `a` | index into `resources`; out-of-range indices are ignored | confirmed |
| 5 | unused | scalar | set on only two layers, with an empty or constant-0 track. **Sampled but never applied by the game.** | confirmed (unused) |
| 6 | **element type** | index group (kind 2) in `a` | 1 = plain image (also the default when the bit is clear); any other value = custom renderer. Every shipped track holds 0. | confirmed |

In shipped data, every layer animates bits 0–3. Translation splits evenly between
the two layouts: 478 layers use a single vec2 group, 469 use separate x/y scalar groups.

The game samples all seven properties every frame but acts on only five of them: 0, 1, 2, 4 and 6.
Properties 3 and 5 have no handler, so **rotation never reaches the screen**. Only two shipped
files would show it: `ar_scanning` tilts its phone between −15° and 15°, and
`particle_burst_small_03` holds its squares at 90°. An implementation that wants to match the
game leaves rotation out; one that wants what the artist drew applies it about the layer centre.

Properties 0 and 1 may each use one vec2 group or two scalar groups (`a` = x, `b` = y); the
others take a single group. The sampler's dispatch has 9 cases, but the mask has only 7 bits.

---

## 7. Keyframe groups and keys

```
Group {
    u8           kind          0 = scalar, 1 = vec2, 2 = index
    vector<Key>  keys
}

Key {
    f32  time                  seconds on the asset timeline
    if version >= 3:
        u8 flags               see 7.1
    if flags & 1:
        varuint variable       index into the `variables` vector (section 9)
    else if kind == 0:  f32 value
    else if kind == 1:  f32 x, f32 y
    else if kind == 2:  varuint index
    u8   interp                interpolation INTO the next key: 0 linear, 1 cubic bezier, else hold
    if interp == 1:
        f32 x1, f32 y1, f32 x2, f32 y2     CSS-style cubic-bezier control points
}
```

The group's `kind` decides how the value is encoded. Nothing per key does that.

### 7.1 Key flags (version ≥ 3)

| Bit | Meaning |
|---|---|
| `0x1` **from data** | The stored value is replaced by a value from the command's `data`, under the member name `variables[variable]`. Scalar groups take the number, or element *[component]* of a list (x = 0, y = 1). Vec2 groups take `[0]`, `[1]`. Index groups take an integer. |
| `0x2` **screen space** | The value is in *screen* pixels (as the sequence script laid it out). Convert it to canvas pixels about the centre: `v' = (v − screen/2) · (canvas_width / screen_width)` per axis. A scalar group uses the screen width for component 0 and the screen height for component 1. |
| `0x4` **relative** | Add the previous key's *fully resolved* value, recursively, so a run of relative keys accumulates. Ignored on the first key. |

Flags combine. The commonest non-zero value is `0x3`: a screen-space position supplied by the
script, such as "fly to wherever the inventory button is on this device".

---

## 8. States

```
State { string name; f32 start; f32 duration }
```

A state is a named span of the timeline.

- A **zero-duration** state is a static pose, sampled once at `start`. Examples: `Selected`,
  `Deselected`, `Set`.
- A **non-zero** state is a clip, played from `start` to `start + duration`. Examples: `Enter`,
  `Fly`, `Exit`, `Increment`.

A sequence command that names a state plays only that span, at the command's `speed` if it has
one. A command without a state plays the whole timeline. The controller JSON refers to these
names in its `animation` fields.

---

## 9. Resources and variables

- **`resources`** is a list of texture paths (`textures/ui/inventory_active`, …). The image
  property's index keys point into it. Some paths use **backslashes** (`textures\ui\ruby`), so
  normalise them.
- **`variables`** (version ≥ 3) holds data member names, one entry *per reference*. Repeats are
  normal: `Tappable_Inventory` lists `Chest_Position` four times because four keys read it. A
  from-data key stores an index into this list.

Member names are free-form. Some include a field suffix, like `"level_up_text Color"` or
`"25 Text"`, which seems to be how the authoring tool names a layer's sub-property.

---

## 10. Data defaults block

Present when `version >= 2`. It declares the data members the animation reads, with their types
and default values. A command whose `data` doesn't set a member falls back to its default here.

```
DataDefaults {
    u32                       version       1 in every shipped file; the game reads and ignores it
    vector<(varuint, varuint)> types        one (first_member, end_member) range per struct type; the
                                            last entry is the root object. Always [(0, N)] in shipped files
    vector<string>            names
    vector<u8>                member_types  see the type byte below
    vector<varuint>           offsets       byte offset of each member into `defaults`
    vector<u8>                defaults      the default values, packed
}
```

The block is a general typed-struct description. It can describe nested objects and lists, but the
shipped animations only ever declare one flat root object, which is why `types` is always the
single range `(0, N)`.

The type byte:

| Bits | Meaning |
|---|---|
| bit 0 | the member is a **list** of the type the other bits describe |
| bit 1 | the member is an **object**; `byte >> 2` is then an index into `types` |
| bit 2 | with bits 0 and 1 clear: no value |
| `byte >> 3` | for a primitive: 0 = int32, 1 = uint32, 2 = float, 3 = string, 4 = bool |

So `0x00` is a signed integer, `0x08` an unsigned integer (colours are stored this way), `0x10` a
float, `0x18` a string and `0x20` a bool. Shipped files use only `0x00`, `0x08` and `0x18`.

In `defaults`, each primitive sits at its `offset` rounded up to its own size (4 bytes; 1 for a
bool). A string is a `u32` byte length, 4-byte aligned, followed by its bytes.

- 4-byte values (types `0x00` and `0x08`) are little-endian. Colours are ARGB: `0xFFFFEFAC` is the
  pale yellow of the level-up title, and `0xFFFFFFFF` (white) is by far the most common default.
- Integer members' names carry a **trailing NUL** in the data (`"item_id\0"`, `"item_aux\0"`).
  The other names don't.
- String defaults are all empty (a zero length). Strings always come from the command's `data` in
  practice.
- The parallel vectors were always the same length in shipped data. Treat a mismatch as
  corruption.

Version 1 files have no defaults block. They end with a single `string`, `"null\n"` in all four
shipped v1 files, which looks like an empty JSON property bag left over from an older pipeline.

---

## 11. Evaluating an animation

Sampling one layer at time `t` (seconds on the asset timeline):

1. **Visibility:** a spawned layer is drawn only while `base[4] <= t <= base[5]`. A layer that
   poses an existing control ignores the span.
2. **For each set mask bit**, sample its group(s):
   - Find keys `a`, `b` with `a.time <= t < b.time`. If there is no such pair (a single key, `t`
     before the first key, or `t` at or after the last key), the result is the **last** key's
     *stored* value, with its flags **not** applied (see the note below).
   - Otherwise compute
     `u = (t − a.time) / (b.time − a.time)`, then:
     - `a.interp == 0`: linear, `value = va + (vb − va)·u`.
     - `a.interp == 1`: cubic-bezier easing. Treat `(x1, y1, x2, y2)` as the curve
       `(0,0) (x1,y1) (x2,y2) (1,1)`, solve `X(s) = u` for `s` with **4 Newton–Raphson steps**
       (clamping `s` to [0, 1]), and use `u' = Y(s)`. This is the same as CSS
       `cubic-bezier()`. `y1`/`y2` may lie far outside [0, 1]: the shipped data has values down
       to −18, which give dramatic overshoots.
     - Any other `interp`: hold `va` until the next key.
     - Index groups (kind 2) never interpolate. They step.
   - Key values are resolved first (flags, section 7.1).
3. **Compose:** translation as (x, y), from the single vec2 group or from the x group plus the y
   group. Then scale, opacity and image index. The game stops there: rotation is sampled but
   dropped (section 6). Child layers compose onto their parent as described in 5.3. When several
   animations drive one layer at once, the game averages their scale and translation by weight;
   opacity and image come from the last one.
4. **Place on screen:** `screen_pos = anchor + translation · (screen_w / canvas_width)`. The
   anchor is where the command plays: the centre of its control, or the screen centre. Layer
   size on screen is `(width, height) · scale · (screen_w / canvas_width)`.

**Past the last key.** Because the fallback returns the stored value without resolving flags, a
track whose last key is *from data* or *relative* doesn't hold its resolved end value once `t`
reaches that key: a from-data key yields its variable index reinterpreted as a float (in effect
0), a relative key yields only its own delta. 25 shipped tracks end this way, all of them
translations (the XP orbs, the tappable reward and chest, the ruby). The parser here resolves the
flags instead, which holds the pose the artist intended, and before the first key it returns the
first key rather than the last.

`sample_channel()` in the parser does steps 1–3. Step 4 depends on your renderer.

```python
import uianimation as ua

anim = ua.load("Tappable_Reward/Tappable_Inventory.uianimation")
ctx = ua.Context(anim, data={"Chest_Position": [900, 2200]}, screen=(1125, 2436))
enter = anim.state("Enter")
for frame in range(26):
    t = enter.start + enter.duration * frame / 25
    print(ua.sample_channel(anim.channel("Chest_Open"), t, ctx))
```

---

## 12. Worked example (annotated hex)

[`example.uianimation`](example.uianimation) is a 134-byte, version-5 file written by hand for this document. It isn't a game file and
contains no game data. [`make_example.py`](make_example.py) rebuilds it byte for byte
(`python3 make_example.py --check` verifies the committed copy). It has one
64×64 layer, `Box`, which fades in from opacity 0 to 1 over one second with an ease-in-out curve,
and one state, `Enter`.

```
0000  05 00 00 00                version = 5
0004  65 04 00 00                canvas_width  = 1125
0008  84 09 00 00                canvas_height = 2436
000c  00 00 80 3f                duration = 1.0
0010  01                         channels: 1
0011  03 42 6f 78                  name = "Box"
0015  ff ff ff ff 0f               parent = 0xFFFFFFFF (none; varuint, v5)
001a  40 00 00 00                  width  = 64
001e  40 00 00 00                  height = 64
0022  00 00 00 3f 00 00 00 3f      base[0..1] = 0.5, 0.5
002a  00 a0 0c 44 00 40 98 44      base[2..3] = 562.5, 1218.0
0032  ff ff 7f 7f 00 00 00 00      base[4..5] = FLT_MAX, 0   (always visible)
003a  00                           color_field = ""
003b  00                           has_text = false
003c  04                           mask = 0b0000100  → bit 2 (opacity)
003d  00 00 00 00 ff ff ff ff      bit 2: group_a = 0, group_b = none   (u32 pair, v5)
0045  01                           groups: 1
0046  00                             kind = 0 (scalar)
0047  02                             keys: 2
0048  00 00 00 00                      time = 0.0
004c  00                               flags = 0
004d  00 00 00 00                      value = 0.0
0051  01                               interp = 1 (bezier)
0052  3d 0a d7 3e 00 00 00 00          x1 = 0.42, y1 = 0.0
005a  e1 7a 14 3f 00 00 80 3f          x2 = 0.58, y2 = 1.0
0062  00 00 80 3f                      time = 1.0
0066  00                               flags = 0
0067  00 00 80 3f                      value = 1.0
006b  00                               interp = 0
006c  01                         states: 1
006d  05 45 6e 74 65 72            name = "Enter"
0073  00 00 00 00 00 00 80 3f      start = 0.0, duration = 1.0
007b  00                         resources: 0
007c  00                         variables: 0          (v ≥ 3)
007d  01 00 00 00                defaults: version = 1  (v ≥ 2)
0081  00 00 00 00 00               types, names, member_types, offsets, defaults: all empty
0086                             end of file
```

---

## 13. Statistics from the shipped files

Collected over the 162 files in the game's final resource pack.

| | |
|---|---|
| Versions | v1: 4, v2: 19, v3: 15, v4: 9, v5: 115 |
| Layers | 947 total, 39 of them text |
| Keys | 14,412. Flags: 0 on 14,300, `0x3` on 79, `0x4` on 33 |
| Interp on non-final keys | 0: 6,776, 1: 2,684, 2: 15, other: 9 |
| Interp on final keys | 0: 476, 1: 30, 2: 4,183, other values (19–240): 239 |
| Fonts | `MinecraftSeven` 35, `MinecraftTen` 3, `Minecraft-Ten` 1 |
| Files with data members | 66 (303 members: 248 colours, 28 integers, 27 strings) |

The final key's `interp` byte is never read, because there is no next key, and it often holds
junk such as 104 or 176. That suggests the exporter didn't initialise it. Don't treat unexpected
values there as an error.

---

## 14. Pitfalls

- **Read the parent index and group indices by version.** v1–v4 use a 64-bit var-int parent and
  **fixed** 8-byte group indices. v5 uses a 32-bit var-int parent and **fixed** 4-byte indices. The
  parent index is a var-int in every version; reading it as a fixed `u32` in v5 desynchronises everything after it.
- **A zero-sized layer isn't necessarily a child.** Only the `parent` index says so, and the
  parent is often not the nearest full-size layer before it.
- **Per-key flags exist only from v3.** In v1/v2 every key goes straight from `time` to its value.
- **The value kind is per group, not per key.** A from-data key carries no inline value at all,
  whatever the group kind.
- **Interp describes the segment that leaves a key**, so the last key's byte is meaningless (see
  section 13).
- **Text size in v1–v3 is overridden** to 2.0 with the shadow on, whatever is stored.
- **Integer member names end in `\0`.** Strip the NUL if you match them against script `data`
  keys, which don't have it.
- **Texture paths may use backslashes.**
- **Font names are inconsistent** (`MinecraftTen` vs `Minecraft-Ten`).
- **The visible span (`base[4..5]`) is easy to miss.** Without it, particles freeze in place
  instead of disappearing.

---

## 15. Open questions

Contributions welcome.

- What `base[0..3]` and property 5 meant to the authoring tool. The game ignores all of them, so
  only their values in the files are left to go on (`base[0..1]` looks like an anchor fraction,
  `base[2..3]` like a rest position in half-pixels).
- The `interp` byte on a track's last key, and the handful of mid-track values other than 0, 1
  and 2. The game never reads the last key's byte and treats every other value as hold, so these
  look like bytes the exporter left uninitialised.
- Whether the stored-value fallback past the last key (section 11) is ever visible in the game, or
  whether sequences always end a command before it shows.

---

## 16. Using the Python parser

Requires Python 3.9+ and no third-party packages.

```sh
python3 uianimation.py dump   path/to/file.uianimation      # human-readable listing
python3 uianimation.py json   path/to/file.uianimation      # everything, as JSON
python3 uianimation.py sample path/to/file.uianimation LAYER --state Enter --fps 30 \
        --data '{"Chest_Position": [900, 2200]}'            # per-frame property values
python3 uianimation.py check  path/to/ui/animation/assets   # parse a whole folder, report leftovers

python3 test_uianimation.py                                  # synthetic round-trip tests
python3 test_uianimation.py path/to/ui/animation/assets      # + every real file
python3 make_example.py --check                              # example.uianimation matches its source
```

As a library:

```python
import uianimation as ua

anim = ua.load("level_up_text.uianimation")
for ch in anim.channels:
    print(ch.name, ch.width, ch.height, ch.text, sorted(ch.components))
print([(s.name, s.start, s.duration) for s in anim.states])
print({m.name: m.default for m in anim.data_header.members})
```

`parse()` raises `FormatError` on truncation or a bad header, and leaves any unparsed bytes in
`Animation.trailing`, which is empty for every shipped file.
