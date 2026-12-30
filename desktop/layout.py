"""! @file
@brief Gallery geometry and navigation, GUI-free: the masonry the web page lays
out with CSS columns (static/app.css .masonry), which tiles are on screen, which
tile is under the mouse, and the arrow-key order (static/gallery.js CIMNav).
"""

import bisect

## @brief The web gallery's tile column width and gap (app.css .masonry: column-width 130px, gap 8px).
COLUMN = 130
GAP = 8


class Masonry:
    """! @brief Tiles placed in columns at the width the gallery has, each keeping its
    aspect ratio, every new tile going under the shortest column (so pages appended
    while scrolling never move the tiles above them).

    `rects[i]` is (x, y, w, h) of tile i in the gallery's coordinates.
    """

    def __init__(self, width, column=COLUMN, gap=GAP):
        self.width = max(1, int(width))
        self.gap = gap
        self.cols = max(1, (self.width + gap) // (column + gap))
        self.col_w = (self.width - gap * (self.cols - 1)) / self.cols
        self.heights = [0.0] * self.cols
        self.rects = []
        self._by_col = [[] for _ in range(self.cols)]     # (y, index) per column, y ascending

    @property
    def total_height(self):
        return max(self.heights) if self.rects else 0.0

    def add(self, w, h):
        """! @brief Place one tile of pixel size w x h (unknown: square). @return its index."""
        ratio = (h / w) if (w and h) else 1.0
        c = min(range(self.cols), key=lambda k: self.heights[k])
        x = c * (self.col_w + self.gap)
        y = self.heights[c]
        th = self.col_w * ratio
        i = len(self.rects)
        self.rects.append((x, y, self.col_w, th))
        self._by_col[c].append((y, i))
        self.heights[c] = y + th + self.gap
        return i

    def visible(self, top, bottom):
        """! @brief Indices of the tiles that overlap the band top..bottom, in index order."""
        out = []
        for col in self._by_col:
            ys = [y for y, _ in col]
            # the first tile that may reach `top` starts at most one tile above it
            k = max(0, bisect.bisect_right(ys, top) - 1)
            while k < len(col) and col[k][0] <= bottom:
                i = col[k][1]
                if self.rects[i][1] + self.rects[i][3] >= top:
                    out.append(i)
                k += 1
        return sorted(out)

    def hit(self, x, y):
        """! @brief The tile under the point (x, y), or None."""
        if x < 0 or y < 0:
            return None
        c = int(x // (self.col_w + self.gap))
        if c >= self.cols or x - c * (self.col_w + self.gap) > self.col_w:
            return None
        col = self._by_col[c]
        k = bisect.bisect_right([yy for yy, _ in col], y) - 1
        if k < 0:
            return None
        i = col[k][1]
        rx, ry, rw, rh = self.rects[i]
        return i if ry <= y <= ry + rh else None


def tile_size(e, kinds=None):
    """! @brief A gallery entry's (width, height): its own, else its declared kind's aspect
    (host.add_entry_kind: books 2:3). @param kinds  {kind: declaration}."""
    k = (kinds or {}).get(e.get("kind"))
    if k and k.get("aspect") and not (e.get("width") and e.get("height") and e.get("kind") != k["kind"]):
        return tuple(k["aspect"])
    return e.get("width") or 0, e.get("height") or 0


def cover_uv(w, h, tw, th):
    """! @brief The part of a w x h picture that fills a tw x th tile undistorted, centered.
    @return (uv_min, uv_max)."""
    if min(w, h, tw, th) <= 0:
        return (0.0, 0.0), (1.0, 1.0)
    k = (tw / th) / (w / h)
    cx, cy = max(0.0, (1 - k) / 2), max(0.0, (1 - 1 / k) / 2)
    return (cx, cy), (1 - cx, 1 - cy)


def masonry_for(entries, width, column=COLUMN, gap=GAP, kinds=None):
    """! @brief A Masonry with one tile per gallery entry (tile_size)."""
    m = Masonry(width, column, gap)
    for e in entries:
        m.add(*tile_size(e, kinds))
    return m


def step(keys, current, key):
    """! @brief Arrow-key navigation (gallery.js CIMNav): the key to open after pressing
    `key` ("left", "right", "home", "end") with `current` open, or None at an edge.
    Nothing open: Right / Home give the first, Left / End the last.
    """
    if not keys:
        return None
    if key == "home":
        return keys[0]
    if key == "end":
        return keys[-1]
    if current not in keys:
        return keys[0] if key == "right" else keys[-1]
    i = keys.index(current) + (1 if key == "right" else -1)
    return keys[i] if 0 <= i < len(keys) else None


def span(keys, anchor, key):
    """! @brief Shift+click: the keys from `anchor` to `key` inclusive (just `key` without an anchor)."""
    if anchor not in keys or key not in keys:
        return [key]
    a, b = sorted((keys.index(anchor), keys.index(key)))
    return keys[a:b + 1]


def folder_node(tree, path):
    """! @brief The /api/folders?tree=1 node of a folder path, or None."""
    node = tree
    if not path:
        return node
    for part in str(path).strip("/").split("/"):
        node = next((c for c in (node or {}).get("children", []) if c.get("name") == part), None)
        if node is None:
            return None
    return node


## @brief The entry kind of a folder tile (dir_entries): the window's own, not a module's.
DIR = "dir"


def dir_entries(tree, folder):
    """! @brief The folder view's tiles for `folder` ("" or "/": the top), before its files:
    ".." up to the parent, then its subfolders by name."""
    folder = folder.strip("/")
    tile = {"kind": DIR, "width": 130, "height": 56}
    out = [dict(tile, folder=parent(folder), title="..")] if folder else []
    for c in (folder_node(tree, folder) or {}).get("children", []):
        out.append(dict(tile, folder=c["path"], title=c["name"], count=c.get("count", 0), total=c.get("total", 0)))
    return out


def parent(path):
    """! @brief The folder a path is in ("" for the top)."""
    return path.rpartition("/")[0]


def moved_path(path, folder):
    """! @brief `path` (a file or a folder) after moving it into `folder` ("": the top)."""
    folder = folder.strip("/")
    return (folder + "/" if folder else "") + path.rpartition("/")[2]


def recursive_for(tree, folder, include_subfolders):
    """! @brief Whether a folder's listing takes in its subfolders: when asked to, or when
    the folder holds no files of its own but its subfolders do (opening it would
    otherwise show nothing)."""
    if not folder or folder == "/":
        return False
    if include_subfolders:
        return True
    node = folder_node(tree, folder)
    return bool(node) and not node.get("count") and bool(node.get("total"))


def crumbs(folder):
    """! @brief Breadcrumb segments of a folder: [("All", ""), ("2026", "2026"), ("trip", "2026/trip")]."""
    out = [("All", "")]
    if folder == "/":
        return out + [("Top level", "/")]
    parts = [p for p in str(folder or "").split("/") if p]
    for i, p in enumerate(parts):
        out.append((p, "/".join(parts[:i + 1])))
    return out


def fit(w, h, box_w, box_h):
    """! @brief (x, y, w, h) of an image of size w x h fitted and centred in a box (never enlarged
    past 4x, so a thumbnail-sized file is not blown up to a blur)."""
    if w <= 0 or h <= 0 or box_w <= 0 or box_h <= 0:
        return 0, 0, 0, 0
    s = min(box_w / w, box_h / h, 4.0)
    dw, dh = w * s, h * s
    return (box_w - dw) / 2, (box_h - dh) / 2, dw, dh


def tag_list(tags):
    """! @brief A region's stored region_tags ("?" prefix: unconfirmed) -> [(name, confirmed)]."""
    out = []
    for t in tags or []:
        t = t.get("name", "") if isinstance(t, dict) else str(t)
        out.append((t[1:], False) if t.startswith("?") else (t, True))
    return out


def stored_tags(pairs):
    """! @brief [(name, confirmed)] -> a region's stored region_tags (unconfirmed keep their "?")."""
    return [n if ok else "?" + n for n, ok in pairs]


# -- the panes -------------------------------------------------------------------------------
## @brief The panes' smallest sizes (pixels at scale 1): the rows of buttons each one holds fit in them.
MIN_LEFT, MIN_VIEW, MIN_RIGHT = 460, 360, 420
MIN_BOTTOM, MIN_VIEW_H = 220, 220           # the controls under a wide picture, the picture over them
MIN_TOP_H, MIN_TABS_H, MIN_HALF = 120, 180, 320     # the controls' two parts, one over the other / side by side
MIN_SIDE = 200                              # a layout's panel beside the picture


def clamp(v, lo, hi):
    """! @brief `v` within lo..hi; `lo` wins where there is no room for both."""
    return int(max(lo, min(v, hi)))


def is_wide(w, h):
    """! @brief Whether the controls go under a picture of this size (viewer.js applyMediaLayout:
    portrait, square and unknown keep them beside it)."""
    return bool(w and h) and w > h


def pane_sizes(want, w, h, stacked, has_left=True, scale=1.0, bar=6):
    """! @brief The panes' sizes in a window whose columns have w x h pixels.
    @param want     {name: pixels} the user dragged to; missing or 0: the default.
    @param stacked  the controls are under the picture, their two parts side by side.
    @return {left_w, right_w, bottom_h, top_w, top_h, side_w}, each kept to its minimum."""
    def m(v):
        return int(v * scale)
    gaps = bar + 32                 # the pane's padding and the spacing around the bar between its parts
    beside = 2 * m(MIN_HALF) + gaps if stacked else m(MIN_VIEW) + bar + m(MIN_RIGHT)
    left = clamp(want.get("left_w") or w * 0.32, m(MIN_LEFT), min(w * 0.6, w - bar - beside))
    rest = w - (left + bar if has_left else 0)             # the picture and the controls
    right = clamp(want.get("right_w") or m(440), m(MIN_RIGHT), rest - bar - m(MIN_VIEW))
    bottom = clamp(want.get("bottom_h") or h * 0.4, m(MIN_BOTTOM), h - bar - m(MIN_VIEW_H))
    return {"left_w": left, "right_w": right, "bottom_h": bottom,
            "top_w": clamp(want.get("top_w") or rest * 0.54, m(MIN_HALF), rest - gaps - m(MIN_HALF)),
            "top_h": clamp(want.get("top_h") or m(300), m(MIN_TOP_H), h - m(MIN_TABS_H)),
            "side_w": clamp(want.get("side_w") or m(300), m(MIN_SIDE), (rest if stacked else rest - right) * 0.6)}


def drop_side(pane, x, y, w, h):
    """! @brief Where a pane dragged to (x, y) in a w x h window lands: "left" or "right", and for
    the controls "bottom"."""
    if pane == "controls" and y > h * 0.65:
        return "bottom"
    return "left" if x < w / 2 else "right"


def move_over(order, item, target):
    """! @brief `order` after `item` is dropped on `target`: it takes that place."""
    if item == target or item not in order or target not in order:
        return list(order)
    out = [i for i in order if i != item]
    out.insert(order.index(target), item)
    return out


def saved_order(have, saved):
    """! @brief `have` in the remembered order; what is not in it keeps its place behind its neighbor."""
    out = [i for i in saved if i in have]
    for n, i in enumerate(have):
        if i not in out:
            out.insert(out.index(have[n - 1]) + 1 if n else 0, i)
    return out


def rows(widths, limit, gap=6):
    """! @brief Indices of items of these widths dealt into rows no wider than `limit` (a
    DearPyGui row does not wrap)."""
    out, used = [], 0
    for i, w in enumerate(widths):
        if not out or used + gap + w > limit:
            out.append([i])
            used = w
        else:
            out[-1].append(i)
            used += gap + w
    return out