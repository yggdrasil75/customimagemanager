"""! @file
@brief The image overlay kit: the draw items a module hands the core to draw over a
picture, so every front end (the web viewers, the desktop app) draws them with no code
of the module's own. A module registers a provider:

    from modules import overlay_kit as ov
    def hearts(rel, context):
        return [ov.glyph("heart", [.4, .2, .2, .2], tone="danger", fill=.6, hit=0)]
    host.register_overlay("hearts", hearts, feature="tab.hearts", label="Hearts")

provider(rel, context) -> [item]: `rel` is the open file (None when the front end
names none), `context` what the viewer holds right now (it is posted, so unsaved edits
show): `regions` (the region list as edited; left out while it is the saved one),
`pinned` ({cx, cy, w, h} of a box opened from elsewhere), `decisions` (review mode:
{index: accept | deny | keep | pending}); a front end may add keys of its own. The
core serves the combined list (GET /api/overlay/<file> for the saved state, POST
/api/overlay {filename?, context} for a live one).

A front end asks again only when what is drawn changes (an edit, another file, a
review decision), never on hover or selection: it highlights the items of the hovered /
selected hit itself (HIGHLIGHT: stroke and badge in tone "selected", the line one class
heavier, the fill stronger, `hover` shown as the caption), and hit-tests the items it
holds (the item with the smallest bounds under the pointer wins, so a box inside
another stays reachable; `region` maps a hit back to a region index).

Coordinates are 0..1 of the displayed picture (x right, y down). Items (shape, then
its geometry):
  rect      box [x, y, w, h] (top-left corner and size)
  ellipse   box (its bounding box)
  polygon   points [[x, y], ...] (closed)
  polyline  points (open; two points are a line segment: a skeleton's limb)
  path      d (SVG path data: M L H V C Q Z, upper case absolute, lower case relative;
            several M subpaths make rings, holes with fill_rule "evenodd"); with box the
            path's 0..1 coordinates are of that box (a heart drawn around a face)
  point     at [x, y], radius (screen pixels): a dot (a keypoint)
  glyph     box and glyph: a name in GLYPHS (drawn as that path, scaled to the box) or
            any text (an emoji, a symbol) fitted to the box height
  text      at, text, size (screen pixels): a free label
  image     box, src (a route of the module or a data: URL; a raster mask), opacity;
            web only (the desktop app skips it)
Style, all optional:
  tone       stroke color, a semantic token (TONES); themes define the colors
  fill_tone  fill color (default: tone)       fill  fill opacity 0..1 (0: none)
  line       stroke weight class (LINES; "none": no stroke)
  dash       "solid" | "dashed" | "dotted"    fill_rule  "nonzero" | "evenodd"
  opacity    the whole item 0..1 (a keypoint's confidence)
  label      a short badge at the item's top-left; label_at "inside" | "above";
             ink: the badge text's tone (default "ink", "ink_dark" on a light badge)
  caption    a tab above the item
  hover      the caption while the item is highlighted (a hovered box's name)
  hit        an id the owner understands (click / hover map back to it)
  region     the canonical region index the item stands for (the editor's region list
             colors its dot with the item's tone)
  group      a toggle group: "mask" items follow the viewers' Masks toggle
  layer      z-order (lower first; default: the provider's layer)
The core adds `provider` (the registered name), so a viewer can hide one provider's
items. Texts (label, caption, hover, text) are translated by the provider.

How other overlays map: a pose skeleton is a polyline per limb (two points) and a point
per keypoint (radius, opacity from its visibility, low ones left out); a segmentation
mask is a path of its mask_svg (fill .25, fill_rule "evenodd", group "mask"), or an
image item for a raster mask.
"""

SHAPES = ("rect", "ellipse", "polygon", "polyline", "path", "point", "glyph", "text", "image")
# The semantic colors an item may name; each front end resolves them from its theme
# (web: the --cim-overlay-<tone> CSS variables in static/app.css; desktop:
# desktop/schema.py OVERLAY_TONES).
TONES = ("accent", "accent2", "accent3", "ok", "warn", "danger", "muted", "selected", "ink", "ink_dark")
# Stroke weight classes and their width in screen pixels (the same at every zoom).
LINES = {"none": 0, "thin": 1, "normal": 1.5, "thick": 3, "heavy": 4}
# Dash names and their pattern in screen pixels ([] = solid).
DASHES = {"solid": [], "dashed": [5, 4], "dotted": [2, 3]}
# How a front end draws a highlighted item: its stroke and badge tone, the factor on its
# fill opacity (capped at 1), and the line class each class becomes.
HIGHLIGHT = {"tone": "selected", "fill": 1.6,
             "line": {"none": "none", "thin": "normal", "normal": "thick", "thick": "heavy", "heavy": "heavy"}}
# Named symbols as paths in a 0..1 box: a glyph item with one of these names is sent as
# a path item, so every front end draws it the same way without a font for it.
GLYPHS = {
    "heart": "M.5 .28C.5 .1 .05 .05 .05 .38C.05 .62 .35 .78 .5 .95C.65 .78 .95 .62 .95 .38C.95 .05 .5 .1 .5 .28Z",
    "star": "M.5 0L.618 .345L.976 .345L.686 .56L.794 .905L.5 .69L.206 .905L.314 .56L.024 .345L.382 .345Z",
    "check": "M.05 .55L.35 .85L.95 .2",
    "cross": "M.1 .1L.9 .9M.9 .1L.1 .9",
    "diamond": "M.5 0L1 .5L.5 1L0 .5Z",
    "triangle": "M.5 0L1 1L0 1Z",
    "circle": "M.5 0C.776 0 1 .224 1 .5C1 .776 .776 1 .5 1C.224 1 0 .776 0 .5C0 .224 .224 0 .5 0Z",
}
_STYLE_DEFAULTS = {"tone": "accent", "fill": 0.0, "line": "normal", "dash": "solid",
                   "fill_rule": "nonzero", "opacity": 1.0, "label": "", "label_at": "inside",
                   "ink": "ink", "caption": "", "hover": "", "hit": None, "region": None, "group": None}


def _num(v, default=0.0):
    """! @brief A float, `default` when it is not one."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if f == f else default


def _box(v):
    """! @brief [x, y, w, h] as floats, or None."""
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        return None
    try:
        out = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    return out if all(x == x for x in out) else None


def _points(v, least):
    """! @brief At least `least` [x, y] points as floats, or None."""
    if not isinstance(v, (list, tuple)) or len(v) < least:
        return None
    try:
        return [[float(p[0]), float(p[1])] for p in v]
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def item(shape, **kw):
    """! @brief A draw item (see the file's doc); normalize() checks it on the server."""
    return {"shape": shape, **{k: v for k, v in kw.items() if v is not None}}


def rect(box, **style):
    """! @brief A rectangle: box [x, y, w, h]."""
    return item("rect", box=list(box), **style)


def ellipse(box, **style):
    """! @brief An ellipse inside box [x, y, w, h]."""
    return item("ellipse", box=list(box), **style)


def polygon(points, **style):
    """! @brief A closed outline through `points`."""
    return item("polygon", points=[list(p) for p in points], **style)


def polyline(points, **style):
    """! @brief An open line through `points` (two: a segment)."""
    return item("polyline", points=[list(p) for p in points], **style)


def path(d, box=None, **style):
    """! @brief SVG path data `d`, in 0..1 of the picture or of `box`."""
    return item("path", d=str(d), box=list(box) if box else None, **style)


def point(at, radius=3, **style):
    """! @brief A dot at `at` of `radius` screen pixels (filled with its tone)."""
    style.setdefault("fill", 1.0)
    return item("point", at=list(at), radius=radius, **style)


def glyph(name, box, **style):
    """! @brief A named symbol (GLYPHS) or a text glyph fitted to box [x, y, w, h]."""
    return item("glyph", glyph=str(name), box=list(box), **style)


def text(at, text, size=12, **style):
    """! @brief A text label with its top-left at `at`."""
    return item("text", at=list(at), text=str(text), size=size, **style)


def image(src, box, opacity=1.0, **style):
    """! @brief A picture (a raster mask) stretched over box [x, y, w, h]; web only."""
    return item("image", src=str(src), box=list(box), opacity=opacity, **style)


def normalize(raw, provider, layer=0):
    """! @brief A provider's item checked and completed with every style key, so a
    renderer reads them without defaults of its own; a named glyph becomes its path.
    Unknown tones fall back to "accent", unknown line / dash classes to "normal" /
    "solid".
    @param provider  the registered provider name (set as `provider`).
    @param layer     the provider's layer (used when the item names none).
    @return the item, or None when it has no shape or geometry it can be drawn from."""
    if not isinstance(raw, dict) or raw.get("shape") not in SHAPES:
        return None
    it = {k: raw.get(k, v) for k, v in _STYLE_DEFAULTS.items()}
    shape = it["shape"] = raw["shape"]
    for key in ("tone", "ink"):
        if it[key] not in TONES:
            it[key] = _STYLE_DEFAULTS[key]
    it["fill_tone"] = raw.get("fill_tone") if raw.get("fill_tone") in TONES else it["tone"]
    it["line"] = it["line"] if it["line"] in LINES else "normal"
    it["dash"] = it["dash"] if it["dash"] in DASHES else "solid"
    it["fill_rule"] = it["fill_rule"] if it["fill_rule"] in ("nonzero", "evenodd") else "nonzero"
    it["label_at"] = it["label_at"] if it["label_at"] in ("inside", "above") else "inside"
    it["fill"] = min(1.0, max(0.0, _num(it["fill"])))
    it["opacity"] = min(1.0, max(0.0, _num(it["opacity"], 1.0)))
    for key in ("label", "caption", "hover"):
        it[key] = "" if it[key] is None else str(it[key])
    it["layer"] = int(_num(raw.get("layer"), layer))
    it["provider"] = provider
    if shape in ("rect", "ellipse", "glyph", "image"):
        it["box"] = _box(raw.get("box"))
        if it["box"] is None:
            return None
    if shape in ("polygon", "polyline"):
        it["points"] = _points(raw.get("points"), 3 if shape == "polygon" else 2)
        if it["points"] is None:
            return None
    if shape in ("point", "text"):
        it["at"] = _points([raw.get("at")], 1)
        if it["at"] is None:
            return None
        it["at"] = it["at"][0]
    if shape == "point":
        it["fill"] = it["fill"] if "fill" in raw else 1.0
        it["radius"] = max(0.5, _num(raw.get("radius"), 3))
    if shape == "text":
        it["text"] = str(raw.get("text") or "")
        it["size"] = max(4.0, _num(raw.get("size"), 12))
    if shape == "image":
        it["src"] = str(raw.get("src") or "")
    if shape == "glyph":
        name = str(raw.get("glyph") or "")
        it["glyph"] = name
        if name in GLYPHS:
            it["shape"], it["d"] = "path", GLYPHS[name]
    if shape == "path":
        it["d"] = str(raw.get("d") or "")
        it["box"] = _box(raw.get("box"))
        if not it["d"].strip():
            return None
    return it
