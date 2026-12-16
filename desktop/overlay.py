"""! @file
@brief The core image overlay on the desktop, GUI-free: the draw items modules' overlay
providers return (modules/overlay_kit.py has the format; the "overlay" client service
serves them) turned into draw operations on the screen, which desktop/viewer.py hands to
DearPyGui. Colors are the desktop theme's (schema.OVERLAY_TONES), looked up by tone.

DearPyGui fills a polygon correctly only when it is convex, so a filled path (a mask)
fills each ring on its own, holes included; its outline is exact. Image items are
skipped, and a text glyph needs the window font to have it.
"""

import math
import re

from . import schema

## @brief Stroke width of each weight class in screen pixels (overlay_kit.LINES).
LINES = {"none": 0, "thin": 1, "normal": 1.5, "thick": 3, "heavy": 4}
## @brief Dash patterns in screen pixels (overlay_kit.DASHES).
DASHES = {"solid": (), "dashed": (5, 4), "dotted": (2, 3)}
## @brief How a highlighted (hovered / selected) item is drawn (overlay_kit.HIGHLIGHT).
HIGHLIGHT = {"tone": "selected", "fill": 1.6,
             "line": {"none": "none", "thin": "normal", "normal": "thick", "thick": "heavy", "heavy": "heavy"}}
## @brief Line segments per curve when a path is flattened.
CURVE_STEPS = 12
_TOKENS = re.compile(r"[MmLlHhVvCcQqZz]|-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "Q": 4}


def color(tone, alpha=1.0):
    """! @brief The RGBA of a tone at `alpha` (0..1)."""
    r, g, b = schema.OVERLAY_TONES.get(tone) or schema.OVERLAY_TONES["accent"]
    return r, g, b, int(round(255 * max(0.0, min(1.0, alpha))))


def path_rings(d):
    """! @brief SVG path data (M L H V C Q Z, lower case relative) as rings of points, the
    curves flattened: [(points, closed)] in the path's own coordinates."""
    toks = _TOKENS.findall(str(d or ""))
    rings, pts, closed = [], [], False
    i, cmd, x, y, sx, sy = 0, "", 0.0, 0.0, 0.0, 0.0

    def isnum(t):
        return not t.isalpha()
    while i < len(toks):
        if not isnum(toks[i]):
            cmd = toks[i]
            i += 1
        elif not cmd:
            i += 1
            continue
        up, rel = cmd.upper(), cmd.islower()
        if up == "Z":
            if pts:
                rings.append((pts, True))
            pts, x, y, cmd = [], sx, sy, ""
            continue
        n = _ARGS.get(up)
        if not n or i + n > len(toks) or not all(isnum(t) for t in toks[i:i + n]):
            i += 1
            continue
        a = [float(t) for t in toks[i:i + n]]
        i += n
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if up == "M":
            if pts:
                rings.append((pts, closed))
            x, y = ox + a[0], oy + a[1]
            sx, sy, pts, cmd = x, y, [(x, y)], "l" if rel else "L"
        elif up in ("L", "H", "V"):
            if up == "L":
                x, y = ox + a[0], oy + a[1]
            elif up == "H":
                x = ox + a[0]
            else:
                y = oy + a[0]
            pts.append((x, y))
        else:
            ctrl = [(ox + a[k], oy + a[k + 1]) for k in range(0, n, 2)]
            p0 = (x, y)
            for s in range(1, CURVE_STEPS + 1):
                t = s / CURVE_STEPS
                if up == "C":
                    (x1, y1), (x2, y2), (x3, y3) = ctrl
                    px = (1 - t) ** 3 * p0[0] + 3 * (1 - t) ** 2 * t * x1 + 3 * (1 - t) * t * t * x2 + t ** 3 * x3
                    py = (1 - t) ** 3 * p0[1] + 3 * (1 - t) ** 2 * t * y1 + 3 * (1 - t) * t * t * y2 + t ** 3 * y3
                else:
                    (x1, y1), (x2, y2) = ctrl
                    px = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * x1 + t * t * x2
                    py = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * y1 + t * t * y2
                pts.append((px, py))
            x, y = ctrl[-1]
    if pts:
        rings.append((pts, closed))
    return [(p, c) for p, c in rings if len(p) >= 2]


def dashed(pts, pattern):
    """! @brief A screen polyline cut into its dashes: [[(x, y), ...]] (the whole line when
    the pattern is solid)."""
    if not pattern or len(pts) < 2:
        return [list(pts)]
    out, cur, on, k, left = [], [pts[0]], True, 0, pattern[0]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        pos = 0.0
        while seg - pos > left:
            pos += left
            p = (x0 + (x1 - x0) * pos / seg, y0 + (y1 - y0) * pos / seg)
            if on:
                cur.append(p)
                out.append(cur)
            cur = [p]
            on, k = not on, k + 1
            left = pattern[k % len(pattern)]
        left -= seg - pos
        if on:
            cur.append((x1, y1))
    if on and len(cur) > 1:
        out.append(cur)
    return out


def bounds(it):
    """! @brief An item's bounds (x, y, w, h), 0..1 of the picture, or None."""
    if it.get("box") and it["shape"] != "path":
        return tuple(it["box"])
    if it["shape"] in ("point", "text"):
        return (it["at"][0], it["at"][1], 0.0, 0.0)
    if it["shape"] == "path":
        if it.get("box"):
            return tuple(it["box"])
        pts = [p for ring, _c in path_rings(it.get("d")) for p in ring]
    else:
        pts = it.get("points") or []
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def _outline(it, fx, fy, fw, fh):
    """! @brief An item's outline on the screen: [(points, closed)] (rect, polygon,
    polyline, path; a path with a box scaled into it)."""
    s = it["shape"]
    S = lambda x, y: (fx + x * fw, fy + y * fh)
    if s == "rect":
        x, y, w, h = it["box"]
        return [([S(x, y), S(x + w, y), S(x + w, y + h), S(x, y + h)], True)]
    if s in ("polygon", "polyline"):
        return [([S(*p) for p in it["points"]], s == "polygon")]
    if s == "path":
        bx, by, bw, bh = it.get("box") or (0.0, 0.0, 1.0, 1.0)
        return [([S(bx + x * bw, by + y * bh) for x, y in ring], c) for ring, c in path_rings(it.get("d"))]
    return []


def names(h, it):
    """! @brief Does highlight entry `h` name item `it`? {"region"} names every item standing
    for that region, {"provider"?, "hit"} the items with that hit id (of that provider)."""
    if h.get("region") is not None:
        return it.get("region") == h["region"]
    return h.get("hit") is not None and it.get("hit") == h["hit"] \
        and (not h.get("provider") or it.get("provider") == h["provider"])


def styled(it, highlight=()):
    """! @brief Item `it` as drawn while highlighted (HIGHLIGHT), or `it` itself when no entry
    of `highlight` names it."""
    if not any(names(h, it) for h in highlight or ()):
        return it
    return dict(it, tone=HIGHLIGHT["tone"], line=HIGHLIGHT["line"].get(it.get("line"), "thick"),
                fill=min(1.0, float(it.get("fill") or 0) * HIGHLIGHT["fill"]),
                caption=it.get("caption") or it.get("hover") or "")


def plan(items, fx, fy, fw, fh, hidden=(), masks=True, highlight=()):
    """! @brief The draw operations for a draw list over a picture placed at (fx, fy, fw, fh):
    ("polyline", points, rgba, thickness) / ("polygon", points, rgba fill) /
    ("rect", (x0, y0), (x1, y1), rgba fill) / ("circle", centre, radius, rgba line,
    rgba fill, thickness) / ("ellipse", (x0, y0), (x1, y1), rgba line, rgba fill,
    thickness) / ("text", (x, y), text, size, rgba) / ("image", src, (x0, y0), (x1, y1),
    opacity) (a raster mask: the viewer loads src as a texture), in draw order.
    @param hidden     provider names whose items are left out (layer toggles).
    @param masks      False leaves out "mask" items.
    @param highlight  [{"region"} | {"provider"?, "hit"}]: the hovered / selected items,
                      drawn as HIGHLIGHT says."""
    ops = []
    for it in items or []:
        if not isinstance(it, dict) or it.get("shape") is None or it.get("provider") in hidden:
            continue
        if it.get("group") == "mask" and not masks:
            continue
        it = styled(it, highlight)
        s, a = it["shape"], float(it.get("opacity", 1.0))
        tone, fill_tone = it.get("tone", "accent"), it.get("fill_tone") or it.get("tone", "accent")
        th = LINES.get(it.get("line"), 1.5)
        fill = float(it.get("fill") or 0)
        line_c, fill_c = color(tone, a), color(fill_tone, a * fill)
        if s in ("rect", "polygon", "polyline", "path"):
            rings = _outline(it, fx, fy, fw, fh)
            if fill > 0:
                ops += [("polygon", pts + [pts[0]], fill_c) for pts, _c in rings if len(pts) >= 3]
            if th > 0:
                for pts, closed in rings:
                    for part in dashed(pts + [pts[0]] if closed else pts, DASHES.get(it.get("dash"), ())):
                        ops.append(("polyline", part, line_c, th))
        elif s == "ellipse":
            x, y, w, h = it["box"]
            ops.append(("ellipse", (fx + x * fw, fy + y * fh), (fx + (x + w) * fw, fy + (y + h) * fh),
                        line_c if th else (0, 0, 0, 0), fill_c if fill > 0 else (0, 0, 0, 0), th))
        elif s == "point":
            ops.append(("circle", (fx + it["at"][0] * fw, fy + it["at"][1] * fh), float(it.get("radius", 3)),
                        line_c if th and fill <= 0 else (0, 0, 0, 0), fill_c if fill > 0 else (0, 0, 0, 0), th))
        elif s == "text":
            ops.append(("text", (fx + it["at"][0] * fw, fy + it["at"][1] * fh), str(it.get("text") or ""),
                        float(it.get("size", 12)), line_c))
        elif s == "image" and it.get("src"):
            x, y, w, h = it["box"]
            ops.append(("image", str(it["src"]), (fx + x * fw, fy + y * fh), (fx + (x + w) * fw, fy + (y + h) * fh),
                        a))
        elif s == "glyph":
            x, y, w, h = it["box"]
            g, size = str(it.get("glyph") or ""), max(6.0, h * fh)
            ops.append(("text", (fx + (x + w / 2) * fw - size * 0.3 * len(g), fy + y * fh), g, size, line_c))
        ops += _badge(it, fx, fy, fw, fh)
    return ops


def _badge(it, fx, fy, fw, fh):
    """! @brief An item's label badge and caption tab as draw operations."""
    if not (it.get("label") or it.get("caption")):
        return []
    b = bounds(it)
    if not b:
        return []
    x, y = fx + b[0] * fw, fy + b[1] * fh
    bg, ink = color(it.get("tone", "accent")), color(it.get("ink") or "ink")
    ops = []
    label = str(it.get("label") or "")
    if label:
        w = 7 * len(label) + 6
        top = y - 15 if it.get("label_at") == "above" else y
        ops += [("rect", (x, top), (x + w, top + 14), bg), ("text", (x + 3, top), label, 13, ink)]
    caption = str(it.get("caption") or "")
    if caption:
        ops += [("rect", (x, y - 18), (x + 7 * len(caption) + 8, y), bg), ("text", (x + 4, y - 16), caption, 13, ink)]
    return ops


def hit_at(items, px, py, fx, fy, fw, fh, hidden=()):
    """! @brief The item with a hit id under the screen point (px, py): the one with the
    smallest bounds (a box inside another stays reachable), the topmost of equals.
    @return {"provider", "hit", "region"}, or None."""
    best, area = None, None
    for it in reversed(items or []):
        if it.get("hit") is None or it.get("provider") in hidden:
            continue
        b = bounds(it)
        if b and fx + b[0] * fw <= px <= fx + (b[0] + b[2]) * fw and fy + b[1] * fh <= py <= fy + (b[1] + b[3]) * fh:
            if area is None or b[2] * b[3] < area:
                best, area = it, b[2] * b[3]
    return None if best is None else {"provider": best.get("provider"), "hit": best["hit"], "region": best.get("region")}
