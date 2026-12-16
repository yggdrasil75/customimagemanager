"""! @file
@brief The Simple layout's window, and the shared full-screen viewer the Intermediate layout
reuses: the desktop counterpart of static/simple_viewer.js + theme_simple.js
(window.CIMSimpleViewer), provided as ext.service("simple_viewer").

The layout's data spec (module.py, theming.register(desktop=)) already makes the gallery
fill the window and opens a file over it, with Back and Meta. This adds what the page's
script does on top:
  - prev / next and a position counter beside the file name;
  - a side panel beside the picture: the people in it (one chip per named face / person
    region; hovering a chip shows its box), and in "simple" meta mode the read-only Meta
    (description, tags from the tagging module, albums from the albums module) that the
    Meta button opens instead of the editor;
  - the albums strip above the gallery (opts albums_strip), a click lists the album.
Other layouts decorate the people chips (SharedViewer.decorators: fn(group, region, idx)).
"""

from urllib.parse import quote

import dearpygui.dearpygui as dpg

SIDE_W = 300


def people_of(regions):
    """! @brief simple_viewer.js peopleOf: [(name, region index)] of the named regions and the
    unnamed faces / persons, one per name."""
    out, seen = [], set()
    for i, r in enumerate(regions or []):
        name = str(r.get("region_name") or r.get("name") or "").strip()
        kind = str(r.get("region_type") or r.get("class_name") or "").lower()
        if not (name or kind in ("face", "person")):
            continue
        key = name.lower() if name else "?{}".format(i)
        if key in seen:
            continue
        seen.add(key)
        out.append((name, i))
    return out


class SharedViewer:
    """! @brief The full-screen viewer's extras on the window (see the file comment).
    @param meta_mode     "simple": Meta opens the read-only panel; "controls": the editor.
    @param albums_strip  the albums strip above the gallery."""

    def __init__(self, app, owner, meta_mode="simple", albums_strip=False):
        self.app, self.owner = app, owner
        self.meta_mode, self.albums_strip = meta_mode, albums_strip
        self.decorators = []          # fn(chip group, chip button, region, region index): chip extras
        self.meta_open = False
        self.chips = []               # (button, region index) for the hover highlight
        self._hover = None            # (region index, the selection it replaced)
        self.textures = []
        self.strip_textures = []
        self._subs = []

    # -- life cycle -----------------------------------------------------------------------
    def apply(self):
        a = self.app
        with dpg.group(parent="viewer_nav", horizontal=True):
            dpg.add_button(label="<", callback=lambda: a.nav("left"))
            dpg.add_text("", tag="sv_pos", color=a.colors["muted"])
            dpg.add_button(label=">", callback=lambda: a.nav("right"))
        with dpg.group(parent="viewer_side"):
            dpg.add_text("PEOPLE", color=a.colors["muted"])
            dpg.add_group(tag="sv_people")
            with dpg.group(tag="sv_meta_simple", show=False):
                dpg.add_separator()
                dpg.add_text("DESCRIPTION", color=a.colors["muted"])
                dpg.add_text("-", tag="sv_desc", wrap=SIDE_W - 20)
                dpg.add_text("TAGS", tag="sv_tags_title", color=a.colors["muted"])
                dpg.add_text("", tag="sv_tags", wrap=SIDE_W - 20)
                dpg.add_text("ALBUMS", tag="sv_albums_title", color=a.colors["muted"])
                dpg.add_text("", tag="sv_albums", wrap=SIDE_W - 20)
        a.viewer.set_side(SIDE_W)
        if self.albums_strip:
            self.load_albums()
        for name, fn in (("file_opened", lambda k: self.refresh()), ("meta", lambda k, m: self.refresh()),
                         ("listed", lambda: self.position()), ("people_changed", lambda f, r: self.refresh()),
                         ("viewer_closed", lambda: self.close_meta())):
            self._subs.append((name, a.events.on(name, fn)))
        self.refresh()

    def release(self):
        a = self.app
        for name, fn in self._subs:
            a.events.off(name, fn)
        self._subs = []
        for holder in ("viewer_nav", "viewer_side", "gallery_top"):
            if dpg.does_item_exist(holder):
                dpg.delete_item(holder, children_only=True)
        a.viewer.set_side(0)
        self.drop_textures(self.textures)
        self.drop_textures(self.strip_textures)

    @staticmethod
    def drop_textures(lst):
        for t in lst:
            if dpg.does_item_exist(t):
                dpg.delete_item(t)
        lst.clear()

    # -- Meta ---------------------------------------------------------------------------------
    def toggle_meta(self):
        a = self.app
        if self.meta_mode == "controls":        # the editor and its tabs beside the picture
            a.meta_shown = not a.meta_shown
            a.layout_columns()
            return
        self.meta_open = not self.meta_open
        dpg.configure_item("sv_meta_simple", show=self.meta_open)
        if self.meta_open:
            self.fill_meta()

    def close_meta(self):
        self.meta_open = False
        if dpg.does_item_exist("sv_meta_simple"):
            dpg.configure_item("sv_meta_simple", show=False)

    def fill_meta(self):
        """! @brief The read-only Meta: description, confirmed tags, albums (each section only
        while its module answers)."""
        a = self.app
        key = a.current
        if not key or not dpg.does_item_exist("sv_desc"):
            return
        dpg.set_value("sv_desc", (a.meta or {}).get("description") or "-")

        def tags(d):
            ok = bool(d and d.get("success"))
            for item in ("sv_tags_title", "sv_tags"):
                dpg.configure_item(item, show=ok)
            if ok and a.current == key:
                shown = [t.get("display") or t["tag"].split(":", 1)[-1] for t in d.get("tags") or [] if t.get("confirmed")]
                dpg.set_value("sv_tags", ", ".join(shown) or "No tags")

        def albums(d):
            ok = bool(d and d.get("success"))
            for item in ("sv_albums_title", "sv_albums"):
                dpg.configure_item(item, show=ok)
            if ok and a.current == key:
                dpg.set_value("sv_albums", ", ".join(d.get("albums") or []) or "In no album")
        a.bg(lambda: a.client.get("/api/tagging/file", filename=key), tags, lambda e: tags(None))
        a.bg(lambda: a.client.post("/api/albums/of", {"filename": key}), albums, lambda e: albums(None))

    # -- people and position -------------------------------------------------------------------
    def position(self):
        a = self.app
        if not dpg.does_item_exist("sv_pos"):
            return
        keys = a.gallery.keys()
        i = keys.index(a.current) if a.current in keys else -1
        dpg.set_value("sv_pos", "{} / {}".format(i + 1, a.gallery.total) if i >= 0 else "")

    def refresh(self):
        """! @brief The people chips, the position and (when open) Meta, for the open file."""
        a = self.app
        if not dpg.does_item_exist("sv_people"):
            return
        self.position()
        dpg.delete_item("sv_people", children_only=True)
        self.drop_textures(self.textures)
        self.chips = []
        people = people_of(a.regions if a.meta_for == a.current else [])
        for name, idx in people:
            with dpg.group(horizontal=True, parent="sv_people") as g:
                b = dpg.add_button(label=name or "Unknown person")
            self.chips.append((b, idx))
            for deco in self.decorators:
                deco(g, b, a.regions[idx], idx)
        if not people:
            dpg.add_text("Nobody named here.", parent="sv_people", color=a.colors["muted"])
        if self.meta_open:
            self.fill_meta()

    def tick(self):
        """! @brief Hovering a person chip shows that person's box (simple_viewer.js highlightRegion)."""
        a = self.app
        hit = next((idx for b, idx in self.chips if dpg.does_item_exist(b) and dpg.is_item_hovered(b)), None)
        cur = self._hover[0] if self._hover else None
        if hit == cur:
            return
        if self._hover:
            a.region_idx = self._hover[1]
            self._hover = None
        if hit is not None:
            self._hover = (hit, a.region_idx)
            a.region_idx = hit
            if dpg.does_item_exist("toggle_regions"):
                dpg.set_value("toggle_regions", True)
        a.viewer.redraw()

    # -- the albums strip ------------------------------------------------------------------------
    def load_albums(self):
        a = self.app
        a.bg(lambda: a.client.get("/api/albums"), self.draw_albums, lambda e: None)

    def draw_albums(self, d):
        a = self.app
        if not dpg.does_item_exist("gallery_top"):
            return
        dpg.delete_item("gallery_top", children_only=True)
        self.drop_textures(self.strip_textures)
        albums = (d or {}).get("albums") or [] if (d or {}).get("success") else []
        if not albums:
            return
        cur = a.gallery.scopes.get("album") or ""
        dpg.add_text("Albums  {}".format(len(albums)), parent="gallery_top", color=a.colors["muted"])
        with dpg.child_window(parent="gallery_top", height=150, horizontal_scrollbar=True, border=False):
            with dpg.group(horizontal=True):
                for al in albums:
                    name = al.get("name") or ""
                    with dpg.group():
                        holder = dpg.add_group()
                        b = dpg.add_button(label="{}  {}".format(name, al.get("count") or 0), width=120,
                                           callback=lambda s, v, u=name: self.pick_album(u, cur))
                        if name == cur:
                            a.button_theme(b, "primary")
                    if al.get("cover"):
                        a.texture("/api/thumb/" + quote(al["cover"]), 240,
                                  lambda t, w, h, g=holder, u=name: self.cover(g, t, w, h, u, cur))

    def cover(self, holder, tex, w, h, name, cur):
        self.strip_textures.append(tex)
        if not dpg.does_item_exist(holder):
            return
        s = min(120 / w, 100 / h)
        dpg.add_image_button(tex, width=int(w * s), height=int(h * s), parent=holder,
                             callback=lambda: self.pick_album(name, cur))

    def pick_album(self, name, cur):
        """! @brief List the album (a second click on the open one leaves it)."""
        self.app.gallery.set_scope("album", "" if name == cur else name)
        self.load_albums()


def register(ext):
    ext.provide("simple_viewer", SharedViewer)
    ext.layout("simple", lambda app: SharedViewer(app, "simple", meta_mode="simple", albums_strip=True))
