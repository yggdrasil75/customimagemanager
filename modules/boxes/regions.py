"""! @file
@brief Pure region logic of the boxes module: duplicate detection and merging, oriented
boxes settled into corners and bounds, the documented orders and the overlay draw items.
No app state: everything comes in as arguments.

A region is a dict in centre form, normalized to the displayed picture: class_name, cx,
cy, w, h, confirmed, uuid, region_description, region_tags and, when a producer gave
them, region_name, region_type, mask_svg, obb (4 corners), polygon, conf, pose, debug,
needs_review, is_animal, barcode_*.
"""
import math

import common

from modules import overlay_kit as ov

# The orders order() knows. "stored" is the canonical one every index refers to.
ORDERS = ("stored", "position", "class", "confirmed", "area")

# Overlay tones (modules/overlay_kit.py TONES: the theme picks the colors) by kind.
KIND_TONES = {"confirmed": "accent", "unconfirmed": "warn", "debug": "muted"}

KIND_DASH = {"confirmed": "solid", "unconfirmed": "dashed", "debug": "dotted"}

# Review overlay tones by decision; a box without one ("pending") is "warn".
DECISION_TONES = {"deny": "danger", "accept": "ok", "keep": "accent", "pending": "warn"}

# Overlay stroke weight class (overlay_kit.LINES) by state.
LINE_CLASSES = {"normal": "normal", "active": "thick", "pinned": "heavy"}

# How far (centre, size) a region may be from the pinned box and still be it.
PIN_TOLERANCE = (0.01, 0.02)

# The fields a lower-precedence duplicate fills when the kept region lacks them.
MERGE_FIELDS = ("region_description", "region_tags", "uuid", "barcode_value", "barcode_format",
                "region_type", "mask_svg", "polygon", "obb")


def region_valid(r):
    """! @brief True for a region with a numeric centre-form box (what can be compared)."""
    try:
        return all(float(r[k]) == float(r[k]) for k in ("cx", "cy", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return False


def regions_overlap(a, b, iou_thresh=0.5, center_thresh=0.04, cover_thresh=0.5):
    """! @brief True when two centre-form boxes are the same region: an IoU of at least
    `iou_thresh`, or close centres and sizes (within `center_thresh` / twice that) while
    the boxes really overlap (the intersection covers at least `cover_thresh` of the
    smaller box). Boxes that do not overlap are never the same region, however close."""
    iou = common.iou_center(a, b)
    if iou <= 0:
        return False
    if iou >= iou_thresh:
        return True
    if not (abs(a["cx"] - b["cx"]) <= center_thresh and abs(a["cy"] - b["cy"]) <= center_thresh
            and abs(a["w"] - b["w"]) <= center_thresh * 2 and abs(a["h"] - b["h"]) <= center_thresh * 2):
        return False
    area_a, area_b = a["w"] * a["h"], b["w"] * b["h"]
    inter = iou * (area_a + area_b) / (1.0 + iou)
    return inter >= cover_thresh * min(area_a, area_b)


# How merge_regions matches a region of a later source to an earlier one (its `rule`):
# "overlap" (reads, the service's add): any class, regions_overlap, the first earlier region
# it overlaps, which may take several; the empty MERGE_FIELDS (and a class "object") filled.
# "same_kind" (a detection run's boxes into a file's, the pipeline): the same class or region
# type, IoU >= 0.5 only, the best earlier region, each taken at most once per source (two
# people standing close stay two); the kept region keeps its box, class and confirmed
# state, every empty field is filled and new region tags are added.
MERGE_RULES = {
    "overlap": {"same_kind": False, "center_thresh": 0.04, "once": False, "fill_all": False},
    "same_kind": {"same_kind": True, "center_thresh": 0.0, "once": True, "fill_all": True},
}

# Fields a "same_kind" merge never fills from the incoming region.
_KEEP_ALWAYS = ("cx", "cy", "w", "h", "confirmed", "region_tags", "class_name")


def same_kind(a, b):
    """! @brief True when two regions name the same kind of thing: the same class or the
    same region type (case-insensitive, empty never matches)."""
    ca, cb = str(a.get("class_name") or "").lower(), str(b.get("class_name") or "").lower()
    ta, tb = str(a.get("region_type") or "").lower(), str(b.get("region_type") or "").lower()
    return bool((ca and ca == cb) or (ta and ta == tb))


def merge_region(keep, incoming, fill_all=False):
    """! @brief Fill a region's empty fields from a lower-precedence duplicate.
    @param fill_all  False: MERGE_FIELDS and a class "object", confirmed OR-ed. True (rule
                     "same_kind"): every field but the box, class and confirmed state, and
                     the incoming region tags the kept one lacks (by name) are added.
    @return `keep`, updated in place."""
    if fill_all:
        for k, v in incoming.items():
            if k not in _KEEP_ALWAYS and v not in (None, "", [], {}) and keep.get(k) in (None, "", [], {}):
                keep[k] = v
        have = {str(t.get("tag", "")).lower() for t in keep.get("region_tags") or [] if isinstance(t, dict)}
        extra = [t for t in incoming.get("region_tags") or []
                 if isinstance(t, dict) and str(t.get("tag", "")).lower() not in have]
        if extra:
            keep["region_tags"] = list(keep.get("region_tags") or []) + extra
        return keep
    if not keep.get("class_name") or keep["class_name"] == "object":
        if incoming.get("class_name") and incoming["class_name"] != "object":
            keep["class_name"] = incoming["class_name"]
    for k in MERGE_FIELDS:
        if not keep.get(k) and incoming.get(k):
            keep[k] = incoming[k]
    if not keep.get("barcode_binary") and incoming.get("barcode_binary"):
        keep["barcode_binary"] = True
    keep["confirmed"] = bool(keep.get("confirmed")) or bool(incoming.get("confirmed"))
    return keep


def merge_regions(*sources, rule="overlap"):
    """! @brief Region lists from several sources merged, earlier lists winning: a region of
    a later source that is the same region as one of an EARLIER source (MERGE_RULES[rule])
    fills that one's empty fields and is dropped; duplicates inside one source are kept
    (two people standing close).
    @return one new list, the sources in turn, each in its own order (inputs unchanged)."""
    opt = MERGE_RULES[rule]
    merged = []
    for src in sources:
        prior = [e for e in merged if region_valid(e)]
        taken = set()
        for r in src or []:
            if not isinstance(r, dict):
                continue
            if region_valid(r):
                cands = [e for e in prior if id(e) not in taken
                         and (not opt["same_kind"] or same_kind(e, r))
                         and regions_overlap(e, r, center_thresh=opt["center_thresh"])]
                if opt["once"]:
                    cands.sort(key=lambda e: -common.iou_center(e, r))
                if cands:
                    hit = cands[0]
                    if opt["once"]:
                        taken.add(id(hit))
                    merge_region(hit, r, opt["fill_all"])
                    continue
            merged.append(dict(r))
    return merged


def obb_corners(cx, cy, w, h, angle, W, H):
    """! @brief An oriented box (normalised centre, side lengths normalised by image
    width / height as ultralytics' xywhr is, angle in radians) as its 4 corners [[x, y]]
    (0..1). The rotation happens in pixels so a non-square picture doesn't skew it."""
    pcx, pcy, pw, ph = cx * W, cy * H, w * W, h * H
    c, s = math.cos(angle), math.sin(angle)
    out = []
    for dx, dy in ((-pw / 2, -ph / 2), (pw / 2, -ph / 2), (pw / 2, ph / 2), (-pw / 2, ph / 2)):
        out.append([round((pcx + dx * c - dy * s) / W, 6), round((pcy + dx * s + dy * c) / H, 6)])
    return out


def obb_angle(corners, W, H):
    """! @brief The rotation (radians) of an oriented box along its first edge, in pixels."""
    (x0, y0), (x1, y1) = corners[0], corners[1]
    return math.atan2((y1 - y0) * H, (x1 - x0) * W)


def points_bounds(pts):
    """! @brief The axis-aligned centre-form box {cx, cy, w, h} around [[x, y]] (clamped to 0..1)."""
    xs = [min(1.0, max(0.0, float(p[0]))) for p in pts]
    ys = [min(1.0, max(0.0, float(p[1]))) for p in pts]
    return {"cx": (min(xs) + max(xs)) / 2, "cy": (min(ys) + max(ys)) / 2,
            "w": max(xs) - min(xs), "h": max(ys) - min(ys)}


def needs_settle(regions):
    """! @brief True when some region still has an `angle` and no corners."""
    return any(isinstance(b, dict) and b.get("angle") is not None and not b.get("obb")
               for b in regions or [])


def settle_obb(regions, W, H):
    """! @brief Regions holding an oriented box as (cx, cy, w, h, angle), a detector's
    xywhr, get its 4 corners (`obb`) and the axis-aligned bounds as their box, so every
    reader draws the right box. In place (the writer fills uuids into these dicts).
    `angle` is dropped once the corners are there; with an unknown size (W or H 0) the
    region keeps its `angle` (the sidecar stores it, a later write settles it).
    @return regions."""
    for b in regions or []:
        if not isinstance(b, dict) or b.get("angle") is None:
            continue
        if not b.get("obb") and W and H:
            try:
                corners = obb_corners(float(b["cx"]), float(b["cy"]), float(b["w"]),
                                      float(b["h"]), float(b["angle"]), W, H)
                b.update(points_bounds(corners), obb=corners)
            except (KeyError, TypeError, ValueError):
                continue
        if b.get("obb"):
            b.pop("angle", None)
    return regions


def fold_background(insts, person_regions, out, iou_thresh=0.5):
    """! @brief Background detection instances into region lists, in place: a "person" with a
    mask gives it (and its outline) to the person box it overlaps most (IoU >= iou_thresh);
    anything else becomes its own unconfirmed region, appended to `person_regions` when it
    is a person, else to `out`."""
    for inst in insts:
        if inst.get("class_name") == "person" and inst.get("mask_svg"):
            best, best_iou = None, 0.0
            for r in person_regions:
                iou = common.iou_center(r, inst)
                if iou > best_iou:
                    best, best_iou = r, iou
            if best is not None and best_iou >= iou_thresh:
                best["mask_svg"] = inst["mask_svg"]
                if inst.get("polygon"):
                    best["polygon"] = inst["polygon"]
                continue
        reg = {"class_name": inst.get("class_name", "object"), "region_name": "",
               "cx": inst["cx"], "cy": inst["cy"], "w": inst["w"], "h": inst["h"],
               "confirmed": False, "region_tags": [], "region_description": ""}
        for k in ("mask_svg", "conf", "polygon", "obb"):
            if inst.get(k) is not None:
                reg[k] = inst[k]
        (person_regions if reg["class_name"] == "person" else out).append(reg)


def _f(r, k, default=0.0):
    """! @brief A numeric field of a region, `default` when missing or bad."""
    try:
        return float(r.get(k, default))
    except (TypeError, ValueError):
        return default


def order_key(by):
    """! @brief The sort key of an order name (see ORDERS); None for "stored"."""
    if by in (None, "", "stored"):
        return None
    if by == "position":        # reading order: top to bottom, then left to right
        return lambda r: (round(_f(r, "cy") - _f(r, "h") / 2, 3), _f(r, "cx") - _f(r, "w") / 2)
    if by == "class":
        return lambda r: (str(r.get("class_name") or "").casefold(),
                          _f(r, "cy") - _f(r, "h") / 2, _f(r, "cx") - _f(r, "w") / 2)
    if by == "confirmed":
        return lambda r: 0 if r.get("confirmed", True) else 1
    if by == "area":            # largest first: what a viewer draws underneath
        return lambda r: -(_f(r, "w") * _f(r, "h"))
    raise ValueError(f"unknown order {by!r}; one of {', '.join(ORDERS)}")


def order(regions, by="stored"):
    """! @brief The regions as a new list in an order (stable sort).
    @param by  "stored" (the canonical order every region index refers to: kept as is),
               "position", "class", "confirmed" (confirmed first) or "area" (largest first).
    @return [region, ...]; use order_indices() when the canonical index must survive."""
    key = order_key(by)
    out = list(regions or [])
    return out if key is None else sorted(out, key=key)


def order_indices(regions, by="stored"):
    key = order_key(by)
    idx = list(range(len(regions or [])))
    return idx if key is None else sorted(idx, key=lambda i: key(regions[i]))


def kind(r):
    """! @brief A region's overlay kind: "debug" (a model's validation output),
    "confirmed" or "unconfirmed"."""
    if r.get("debug"):
        return "debug"
    return "confirmed" if r.get("confirmed", True) is not False else "unconfirmed"


def mask_d(r):
    """! @brief The mask outline path a region carries (mask_svg: a path, or its centerline,
    overscan or underscan variant, in that preference), "" for none."""
    m = r.get("mask_svg")
    if isinstance(m, str):
        return m
    if isinstance(m, dict):
        return next((m[k] for k in ("centerline", "overscan", "underscan") if isinstance(m.get(k), str) and m[k]), "")
    return ""


def mask_paths(m):
    """! @brief A mask_svg as {variant: path} without empty variants (a bare path is the
    underscan one, as the sidecar stores it): what makes two masks the same."""
    if isinstance(m, str):
        return {"underscan": m} if m else {}
    return {k: v for k, v in m.items() if v} if isinstance(m, dict) else {}


def is_pinned(r, pin):
    """! @brief True when region `r` is the pinned box `pin` ({cx, cy, w, h}): centres
    within PIN_TOLERANCE[0], sizes within PIN_TOLERANCE[1]."""
    if not isinstance(pin, dict):
        return False
    c, s = PIN_TOLERANCE
    return (abs(_f(r, "cx") - _f(pin, "cx")) < c and abs(_f(r, "cy") - _f(pin, "cy")) < c
            and abs(_f(r, "w") - _f(pin, "w")) < s and abs(_f(r, "h") - _f(pin, "h")) < s)


def _decision(decisions, i):
    """! @brief The review decision of canonical index `i` (keys may be ints or strings)."""
    d = decisions.get(i)
    return decisions.get(str(i)) if d is None else d


def _points(v, n):
    """! @brief A list of at least `n` [x, y] points as floats (exactly 4 when n is 4), or None."""
    if not isinstance(v, (list, tuple)) or len(v) < n or (n == 4 and len(v) != 4):
        return None
    try:
        return [[float(p[0]), float(p[1])] for p in v]
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def draw_items(regions, by="area", active=None, pinned=None, decisions=None, pinned_text="", unnamed=""):
    """! @brief What the viewers draw over the picture for the regions, as core overlay
    draw items (modules/overlay_kit.py) with semantic tones only: per region in draw
    order (`by`, default largest first so small boxes stay on top) its mask path (group
    "mask", under the box), its box (a rect, or a polygon through its oriented corners),
    its outline polygon (when it has no mask: the mask already draws that shape), each
    with `hit` and `region` set to the canonical index (the one /api/metadata,
    /api/review_boxes and region_index use).

    The box carries the number badge ("3", "3?" unconfirmed, "3D" debug; "3 cat" above the
    box in review mode), its class as `hover` (the caption a front end shows while it
    highlights the box) and, when active / pinned, a caption. Tones: confirmed "accent",
    unconfirmed "warn" (dashed), debug "muted" (dotted), pinned "selected"; in review
    mode by decision (accept "ok", deny "danger", keep "accent", pending "warn"), dark
    badge ink, `active` / `pinned` ignored.

    @param active       canonical index of the hovered / selected box (thick line, captioned
                        with its class, " (?)" when unconfirmed).
    @param pinned       a box {cx, cy, w, h}: the region at it is pinned (heaviest line,
                        captioned with pinned_text unless it is also active).
    @param decisions    review mode: {index: "accept" | "deny" | "keep" | "pending"}.
    @param pinned_text  the pinned caption's text (translated by the caller).
    @param unnamed      the hovered caption of a region without a class (translated).
    @return [item]."""
    review = decisions is not None
    items = []
    for i in order_indices(regions, by):
        r = regions[i]
        if not isinstance(r, dict) or not region_valid(r):
            continue
        k = kind(r)
        conf = r.get("confirmed", True) is not False
        cx, cy, w, h = _f(r, "cx"), _f(r, "cy"), _f(r, "w"), _f(r, "h")
        act = not review and active is not None and i == active
        pin = not review and is_pinned(r, pinned)
        if review:
            tone = DECISION_TONES.get(_decision(decisions, i), DECISION_TONES["pending"])
            dash = KIND_DASH["debug"] if k == "debug" else "solid"
            label = f"{i + 1} {r.get('class_name') or ''}".strip()
        else:
            tone = "selected" if pin and k != "debug" else KIND_TONES[k]
            dash = KIND_DASH[k]
            label = str(i + 1) + {"debug": "D", "unconfirmed": "?"}.get(k, "")
        hover = "" if review else (r.get("class_name") or unnamed) + ("" if conf else " (?)")
        if act:
            caption = hover
        elif pin:
            caption = "\u25B6 " + (pinned_text or "")
        else:
            caption = ""
        line = LINE_CLASSES["pinned" if pin else "active" if act else "normal"]
        ids = {"hit": i, "region": i, "tone": tone}
        d = mask_d(r)
        if d:
            items.append(ov.path(d, fill=0.35 if act else 0.22, fill_rule="evenodd", group="mask",
                                 line="thick" if act else "normal", **ids))
        obb = _points(r.get("obb"), 4)
        badge = {"label": label, "label_at": "above" if review else "inside",
                 "ink": "ink_dark" if review else "ink", "caption": caption, "hover": hover,
                 "line": line, "dash": dash}
        if obb:
            items.append(ov.polygon(obb, **badge, **ids))
        else:
            items.append(ov.rect([cx - w / 2, cy - h / 2, w, h], **badge, **ids))
        poly = _points(r.get("polygon"), 3)
        if poly and not d:
            items.append(ov.polygon(poly, line=line, dash=dash, **ids))
    return items


## @brief The "contain" duplicate rule: two same-class boxes are one object when they
# overlap at least this much (IoU), or the smaller one lies at least CONTAIN_COVER inside
# the larger (a slightly bigger re-draw of the same object).
CONTAIN_IOU = 0.5
CONTAIN_COVER = 0.85


def same_object(a, b, iou_thresh=CONTAIN_IOU, cover_thresh=CONTAIN_COVER):
    """! @brief The "contain" rule: True when two boxes of the same class (spaces trimmed)
    cover the same object, by IoU or by the smaller one lying inside the larger. Unlike
    regions_overlap it needs the same class, so different objects on one spot stay apart."""
    if (a.get("class_name") or "").strip() != (b.get("class_name") or "").strip():
        return False
    iou = common.iou_center(a, b)
    if iou >= iou_thresh:
        return True
    if iou <= 0:
        return False
    area_a, area_b = max(1e-9, a["w"] * a["h"]), max(1e-9, b["w"] * b["h"])
    inter = iou * (area_a + area_b) / (1.0 + iou)
    return inter / min(area_a, area_b) >= cover_thresh


def split_duplicates(regions, rule="contain"):
    """! @brief One list's duplicates set apart: the first region of each same-object
    cluster is kept (the earliest drawn, usually the careful one), later ones are
    duplicates. Regions without a valid box are always kept.
    @param rule  "contain" (same_object); the only rule so far.
    @return (kept, duplicates), both in the input order."""
    if rule != "contain":
        raise ValueError(f"unknown duplicate rule {rule!r}")
    kept, dups = [], []
    for r in regions or []:
        dup = region_valid(r) and any(region_valid(k) and same_object(k, r) for k in kept)
        (dups if dup else kept).append(r)
    return kept, dups
