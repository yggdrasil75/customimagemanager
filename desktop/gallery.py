"""! @file
@brief The left column (templates/partials/left_pane.html): header, the left tabs
(Gallery, Albums, module tabs) and the gallery: folder breadcrumb + tree, search
with quick filters, bulk bar, upload and the masonry grid (static/gallery.js).

The grid is drawn, not built from widgets: a drawlist the height of every loaded
tile, of which only the tiles near the visible band are drawn and only those have
thumbnails in memory. Pages load one after another as the end comes into view
(the web page pages at 200 because the browser keeps every <img>; this does not).
"""

from collections import OrderedDict
import webbrowser

import dearpygui.dearpygui as dpg

from . import imaging, layout, panels, schema
from .client import path_url

THUMB_CACHE = 600         # thumbnail textures kept (those on screen always are)
THUMB_INFLIGHT = 24       # thumbnail requests at once
TILE_BG = (31, 41, 55, 255)
CURRENT = (59, 130, 246, 255)        # app.css .selected-item
MULTI = (34, 197, 94, 255)           # app.css .multi-selected
HOVER = (96, 165, 250, 255)
BADGE_BG = (0, 0, 0, 170)
MUTED = (140, 146, 158)


class GalleryPane:
    """! @brief The left column; `app` is the Desktop (session, state, selection, current file)."""

    def __init__(self, app):
        self.app = app
        self.entries = []            # loaded gallery entries, in the server's order
        self.total = 0
        self.page_size = 200
        self.next_page = 0
        self.loading = False
        self.gen = 0
        self.query = ""
        self.last_search = ""
        self.folder = ""
        self.include_subfolders = False
        self.album = ""
        self.view = "grid"           # "grid" or a module's gallery view (add_gallery_view)
        self.view_ids = {"Gallery": "grid"}
        self.tree = {}
        self.masonry = layout.Masonry(400)
        self.tex = OrderedDict()     # thumbnail rel -> (texture, w, h)
        self.wanted = set()          # thumbnail rels requested
        self.drawn = (None, None, None)
        self.hover = None
        self.width = 0
        self.dirty = True
        self._search_timer = 0

    # -- building ---------------------------------------------------------------------
    def build(self, parent):
        a = self.app
        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                dpg.add_text("CIM", tag="brand_name", color=(147, 197, 253))
                dpg.add_spacer(width=10)
                dpg.add_group(tag="header_tools", horizontal=True)   # module buttons (area header_tools)
                dpg.add_button(label="Settings", small=True, callback=a.open_settings)
                dpg.add_text("-", tag="file_count", color=MUTED)
            with dpg.tab_bar(tag="left_tabs", callback=lambda s, v: self.on_tab(v)):
                with dpg.tab(label="Gallery", tag="tab_gallery"):
                    self.build_gallery()
                with dpg.tab(label="Albums", tag="tab_albums"):
                    with dpg.group(horizontal=True):
                        dpg.add_input_text(tag="album_new_name", hint="new album", width=160, on_enter=True,
                                           callback=lambda: self.create_album())
                        dpg.add_button(label="Create", callback=lambda: self.create_album())
                    dpg.add_group(tag="albums_list")

    def build_gallery(self):
        a = self.app
        with dpg.group(horizontal=True):
            dpg.add_group(tag="folder_crumbs", horizontal=True)
            dpg.add_button(label="v", tag="folder_tree_btn", small=True)
            with dpg.popup("folder_tree_btn", mousebutton=dpg.mvMouseButton_Left, tag="folder_tree_pop",
                           min_size=(280, 120), max_size=(420, 520)):
                dpg.add_input_text(tag="folder_tree_filter", hint="filter folders", width=-1,
                                   callback=lambda: self.render_tree())
                dpg.add_checkbox(label="Include subfolders", tag="folder_recursive",
                                 callback=lambda s, v: self.set_subfolders(v))
                dpg.add_group(tag="folder_tree")
        with dpg.group(horizontal=True):
            dpg.add_input_text(tag="search_input", hint="search: words, tag:x, date:2024, sem:...", width=-60,
                         callback=lambda s, v: self.search_typed(v))
            dpg.add_button(label="Filters", tag="quick_btn", small=True)
            with dpg.popup("quick_btn", mousebutton=dpg.mvMouseButton_Left, tag="quick_filters_pop"):
                dpg.add_group(tag="quick_filters_list")
        with dpg.group(tag="gallery_album_bar", horizontal=True, show=False):
            dpg.add_text("", tag="gallery_album_name", color=(250, 204, 21))
            dpg.add_text("", tag="gallery_album_desc", color=MUTED)
            dpg.add_group(tag="album_tools", horizontal=True)
            dpg.add_button(label="x", small=True, callback=lambda: self.set_album(""))
        with dpg.group(tag="bulk_bar", show=False):
            with dpg.group(horizontal=True):
                dpg.add_text("", tag="bulk_count", color=(147, 197, 253))
                dpg.add_input_text(tag="bulk_tag_input", hint="add tag(s), comma separated", width=170, on_enter=True,
                             callback=lambda: self.bulk_tag(True))
                dpg.add_button(label="Tag", callback=lambda: self.bulk_tag(True))
                dpg.add_button(label="More", tag="bulk_more_btn")
                dpg.add_button(label="Clear", callback=lambda: a.set_selection(set()))
            with dpg.popup("bulk_more_btn", mousebutton=dpg.mvMouseButton_Left, tag="bulk_more"):
                with dpg.group(horizontal=True):
                    dpg.add_input_text(tag="bulk_untag_input", hint="remove tag(s)", width=160)
                    dpg.add_button(label="Untag", callback=lambda: self.bulk_tag(False))
                with dpg.group(horizontal=True):
                    dpg.add_combo(tag="bulk_album", items=[], width=160)
                    dpg.add_button(label="Add to album", callback=self.bulk_album)
                dpg.add_button(label="Delete selected", callback=self.bulk_delete)
                dpg.add_separator()
                dpg.add_group(tag="gallery_bulk")          # module buttons (area gallery_bulk)
        with dpg.group(horizontal=True):
            dpg.add_button(label="Upload files", small=True, callback=lambda: a.pick("dlg_files"))
            dpg.add_button(label="Upload folder", small=True, callback=lambda: a.pick("dlg_folder"))
            dpg.add_button(label="Select all", small=True, callback=self.select_all_matching)
            # the gallery's view switcher: the plain listing and the modules' views
            dpg.add_combo(tag="gallery_view_combo", items=["Gallery"], default_value="Gallery", width=110,
                          show=False, callback=lambda s, a: self.set_view(self.view_ids.get(a, "grid")))
            dpg.add_text("", tag="showing_info", color=MUTED)
        dpg.add_group(tag="gallery_view_strips")     # the shown gallery view's strips
        with dpg.child_window(tag="gallery_scroll", border=False, height=-1):
            with dpg.drawlist(tag="gallery_draw", width=400, height=10):
                dpg.add_draw_layer(tag="grid_tiles")
                dpg.add_draw_layer(tag="grid_hover")

    # -- data ---------------------------------------------------------------------------
    def refresh_meta(self, folders, albums, sections):
        """! @brief Folder tree, albums, quick filters and module buttons from a fresh boot read."""
        self.tree = folders.get("tree") or {}
        if self.folder and self.folder != "/" and layout.folder_node(self.tree, self.folder) is None:
            self.folder = ""
        dpg.set_value("brand_name", self.app.state.get("brand_name") or "CIM")
        self.render_crumbs()
        self.render_tree()
        self.render_albums(albums)
        dpg.delete_item("quick_filters_list", children_only=True)
        for f in self.app.state.get("search_quick_filters") or []:
            dpg.add_button(label=schema.plain(f.get("label", "?")), parent="quick_filters_list", width=-1,
                           callback=lambda s, a, u=f.get("query", ""): self.apply_quick(u))
        views = self.app.module_ui.get("gallery_views", [])
        self.view_ids = {"Gallery": "grid", **{schema.plain(v["label"]): v["id"] for v in views}}
        dpg.configure_item("gallery_view_combo", items=list(self.view_ids), show=bool(views))
        if self.view != "grid" and not schema.gallery_view(self.app.module_ui, self.view):
            self.view = "grid"
        dpg.set_value("gallery_view_combo", next(k for k, v in self.view_ids.items() if v == self.view))
        self.build_view_buttons()
        self.build_view_strips()
        dpg.delete_item("album_tools", children_only=True)
        for b in schema.buttons_for(self.app.module_ui, ("album_tools",), needs="album"):
            self.app.declared_button(b, "album_tools")
        self.album_strips = panels.build_strips(self.app, "album_tools", "album_tools")
        self.build_panel_tabs()

    def build_view_buttons(self):
        """! @brief The header's and the bulk bar's module buttons for the view showing
        (a button declared views= shows in those only: the trash's Restore)."""
        ui, view = self.app.module_ui, self.view
        dpg.delete_item("header_tools", children_only=True)
        for b in schema.buttons_for(ui, ("header_tools",), view=view):
            self.app.declared_button(b, "header_tools")
        dpg.delete_item("gallery_bulk", children_only=True)
        for b in schema.buttons_for(ui, ("gallery_bulk", "gallery_tools"), needs="selection", view=view):
            with dpg.group(horizontal=True, parent="gallery_bulk"):
                self.app.declared_button(b, dpg.last_container())

    def set_view(self, vid):
        """! @brief Show the plain listing ("grid") or a module's gallery view: the grid
        lists that view's route with the same search, folder, album and paging."""
        if vid == self.view:
            return
        self.view = vid
        self.app.set_selection(set())
        self.build_view_buttons()
        self.build_view_strips()
        self.load()

    def build_view_strips(self):
        """! @brief The shown view's strips above the grid (add_panel place "view:<id>")."""
        dpg.delete_item("gallery_view_strips", children_only=True)
        self.view_strips = panels.build_view_strips(self.app, self.view, "gallery_view_strips", self.scope()) \
            if self.view != "grid" else []

    def scope(self):
        """! @brief What the grid lists (search, folder, album): a view strip speaks of it."""
        out = {k: v for k, v in (("q", self.query), ("folder", self.folder), ("album", self.album)) if v}
        if layout.recursive_for(self.tree, self.folder, self.include_subfolders):
            out["recursive"] = 1
        return out

    def list_url(self):
        """! @brief The listing's route: the core's, or the module view's."""
        v = schema.gallery_view(self.app.module_ui, self.view) if self.view != "grid" else None
        return v["url"] if v else "/api/list"

    def build_panel_tabs(self):
        """! @brief A left tab per declared panel placed "left" (add_panel): drawn from its
        declaration, like every module UI in this window."""
        for t in list(dpg.get_item_children("left_tabs", 1) or []):
            if str(dpg.get_item_alias(t) or "").startswith("ptab_"):
                dpg.delete_item(t)
        self.panel_views = {}
        for spec in schema.panels_at(self.app.module_ui, "left"):
            tag = "ptab_" + spec["id"]
            with dpg.tab(label=schema.plain(spec.get("title") or spec["id"]), parent="left_tabs", tag=tag):
                with dpg.child_window(border=False, height=-1) as box:
                    pass
            self.panel_views[tag] = panels.PanelView(self.app, spec, box, width=560)

    def load(self, reset=True):
        """! @brief List from the first page (reset) or append the next one."""
        a = self.app
        if not a.client or (self.loading and not reset):
            return
        if reset:
            self.gen += 1
            self.entries, self.total, self.next_page = [], 0, 0
            self.masonry = layout.Masonry(self.width or 400)
            self.dirty = True
            dpg.set_y_scroll("gallery_scroll", 0)
        gen, page = self.gen, self.next_page
        self.loading = True
        rec = layout.recursive_for(self.tree, self.folder, self.include_subfolders)
        q, folder, album = self.query, self.folder, self.album
        searched = q != self.last_search
        self.last_search = q
        params = {"q": q, "folder": folder, "album": album, "page": page}
        if rec:
            params["recursive"] = 1
        if searched and reset and a.current:
            params["contains"] = a.current

        def done(d):
            if gen != self.gen:
                return
            self.loading = False
            if d.get("success") is False:
                a.notify(d.get("error") or "listing failed", (248, 113, 113))
            new = d.get("files", [])
            self.total = int(d.get("total") or 0)
            self.page_size = int(d.get("page_size") or 200)
            self.next_page = page + 1
            for e in new:
                self.entries.append(e)
                self.masonry.add(*layout.tile_size(e, self.kinds()))
            self.dirty = True
            self.update_info()
            for v in getattr(self, "view_strips", []):   # a view's totals follow its listing
                if v.alive():
                    v.extra = self.scope()
                    v.refresh()
            if a._nav_after_load is not None:          # Right pressed on the last loaded file
                n, a._nav_after_load = a._nav_after_load, None
                keys = self.keys()
                if len(keys) > n:
                    a.anchor = keys[n]
                    a.open_file(keys[n])
            if searched and reset and not d.get("contains"):
                keys = self.keys()
                if keys and keys[0] != a.current:
                    a.set_selection(set())
                    a.open_file(keys[0])

        def failed(e):
            self.loading = False
            a.fail(e)
        url = self.list_url()
        a.bg(lambda: a.client.get(url, **params), done, failed)

    def show_files(self, files):
        """! @brief A button's result list (on_done "show_files") in place of the listing,
        until the next search, folder or album."""
        self.gen += 1                     # a listing still on its way is dropped
        self.loading = False
        self.entries, self.masonry = [], layout.Masonry(self.width or 400)
        for e in files or []:
            self.entries.append(e)
            self.masonry.add(*layout.tile_size(e, self.kinds()))
        self.total, self.next_page = len(self.entries), 1
        self.dirty = True
        dpg.set_y_scroll("gallery_scroll", 0)
        self.update_info()

    def more_to_load(self):
        return len(self.entries) < self.total and self.next_page * self.page_size < self.total

    def kinds(self):
        """! @brief {kind: declaration} of the entry kinds modules declared (add_entry_kind)."""
        return {k["kind"]: k for k in self.app.module_ui.get("entry_kinds", [])}

    def keys(self):
        """! @brief Keys of the loaded files that open in the viewer: not audio (it plays in
        the system player), not a module kind that opens some other way."""
        kinds = self.kinds()
        return [schema.entry_key(e) for e in self.entries if not schema.is_container(e)
                and e.get("kind") != "audio"
                and (e.get("kind") not in kinds or kinds[e["kind"]].get("opens") == "viewer")]

    def entry(self, key):
        return next((e for e in self.entries if schema.entry_key(e) == key), None)

    def update_entry(self, key, **fields):
        """! @brief A saved edit shows on its tile (the tag count badge) without a reload."""
        e = self.entry(key)
        if e is not None:
            e.update(fields)
            self.dirty = True

    def update_info(self):
        dpg.set_value("file_count", "{} files".format(self.total))
        dpg.set_value("showing_info", "{} of {} loaded".format(len(self.entries), self.total))

    # -- folder, search, album ------------------------------------------------------------
    def set_folder(self, path):
        self.folder = path or ""
        dpg.configure_item("folder_tree_pop", show=False)
        self.render_crumbs()
        self.load()

    def set_subfolders(self, on):
        self.include_subfolders = bool(on)
        self.render_crumbs()
        if self.folder:
            self.load()

    def render_crumbs(self):
        dpg.delete_item("folder_crumbs", children_only=True)
        for i, (label, path) in enumerate(layout.crumbs(self.folder)):
            if i:
                dpg.add_text("/", parent="folder_crumbs", color=MUTED)
            dpg.add_button(label=label, parent="folder_crumbs", small=True,
                           callback=lambda s, a, u=path: self.set_folder(u))
        if layout.recursive_for(self.tree, self.folder, self.include_subfolders):
            dpg.add_text("+sub", parent="folder_crumbs", color=(147, 197, 253))
        dpg.set_value("folder_recursive", self.include_subfolders)

    def render_tree(self):
        dpg.delete_item("folder_tree", children_only=True)
        q = (dpg.get_value("folder_tree_filter") or "").strip().lower()
        root = self.tree or {}

        def add(label, path, n, depth):
            dpg.add_selectable(label="{}{}  ({})".format("  " * depth, label, n), parent="folder_tree",
                               default_value=path == self.folder, callback=lambda s, a, u=path: self.set_folder(u))
        add("All folders", "", root.get("total", 0), 0)
        if root.get("count") and root.get("children"):
            add("Top level", "/", root.get("count", 0), 1)
        for depth, path, name, total in schema.folder_rows(root):
            if q and q not in path.lower():
                continue
            node = layout.folder_node(root, path) or {}
            n = total if node.get("count") == total else "{} / {}".format(node.get("count", 0), total)
            add(name, path, n, depth + 1)

    def search_typed(self, text):
        """! @brief Search 300 ms after the last keystroke (gallery.js searchDebounce)."""
        self._search_timer += 1
        mine = self._search_timer

        def fire():
            if mine == self._search_timer:
                self.query = (text or "").strip()
                self.load()
        self.app.after(0.3, fire)

    def apply_quick(self, query):
        dpg.configure_item("quick_filters_pop", show=False)
        dpg.set_value("search_input", query)
        self.query = query
        self.load()

    def set_album(self, name):
        self.album = name or ""
        for v in getattr(self, "album_strips", []) + getattr(self.app.viewer, "strips", []):
            v.refresh()
        panels.refresh_drawers()
        info = next((x for x in self.app.albums if x.get("name") == self.album), {})
        dpg.configure_item("gallery_album_bar", show=bool(self.album))
        dpg.set_value("gallery_album_name", "Album: " + self.album)
        dpg.set_value("gallery_album_desc", info.get("description") or "")
        self.load()

    def on_tab(self, tab):
        alias = dpg.get_item_alias(tab) if isinstance(tab, int) else tab
        view = getattr(self, "panel_views", {}).get(alias)
        if view is not None:
            view.refresh()
            return
        if tab == dpg.get_alias_id("tab_albums") or tab == "tab_albums":
            self.app.bg(lambda: self.app.client.get("/api/albums"),
                        lambda d: self.render_albums(d.get("albums", [])))

    def render_albums(self, albums):
        self.app.albums = albums
        dpg.configure_item("bulk_album", items=[x["name"] for x in albums])
        dpg.delete_item("albums_list", children_only=True)
        for x in albums:
            with dpg.group(horizontal=True, parent="albums_list"):
                dpg.add_button(label="{}  ({})".format(x["name"], x.get("count", 0)), width=-1,
                               callback=lambda s, a, u=x["name"]: self.open_album(u))
            for note in x.get("notes") or []:       # modules' lines (register_album_enricher)
                dpg.add_text("  " + note, parent="albums_list", color=MUTED)
        if not albums:
            dpg.add_text("No albums yet.", parent="albums_list", color=MUTED)

    def open_album(self, name):
        dpg.set_value("left_tabs", "tab_gallery")
        self.set_album(name)

    def create_album(self):
        name = (dpg.get_value("album_new_name") or "").strip()
        if not name:
            return
        dpg.set_value("album_new_name", "")
        self.app.post("/api/albums/create", {"name": name}, label="create album",
                      then=lambda r: self.on_tab("tab_albums"))

    # -- bulk ---------------------------------------------------------------------------------
    def bulk_tag(self, add):
        a = self.app
        tags = schema.parse_tags(dpg.get_value("bulk_tag_input" if add else "bulk_untag_input"))
        if not tags or not a.selected:
            return
        a.post("/api/bulk_tag" if add else "/api/bulk_untag", {"filenames": sorted(a.selected), "tags": tags},
               label="tagging" if add else "untagging", then=lambda r: a.reopen())
        dpg.set_value("bulk_tag_input" if add else "bulk_untag_input", "")

    def bulk_album(self):
        a = self.app
        name = dpg.get_value("bulk_album")
        if name and a.selected:
            a.post("/api/albums/add", {"album": name, "files": sorted(a.selected)}, label="add to album")

    def bulk_delete(self):
        a = self.app
        names = sorted(a.selected)
        if not names:
            return

        def go():
            a.set_selection(set())
            a.post("/api/bulk_delete", {"filenames": names}, label="delete", then=lambda r: self.load())
        a.confirm("Delete {} file(s)? (Where the server keeps a trash, they go there.)".format(len(names)), go)

    def select_all_matching(self):
        """! @brief Every file the search matches, every page (gallery.js selectAllMatching)."""
        a = self.app
        params = {"q": self.query, "folder": self.folder, "album": self.album}
        if layout.recursive_for(self.tree, self.folder, self.include_subfolders):
            params["recursive"] = 1

        def done(d):
            if d.get("success") is False:
                a.notify(d.get("error") or "select all failed", (248, 113, 113))
                return
            a.set_selection(set(d.get("filenames", [])))
        url = self.list_url()
        if url != "/api/list":
            params["all"] = 1                    # a module view lists every file of its own
        a.bg(lambda: a.client.get("/api/list_all" if url == "/api/list" else url, **params), done)

    def on_selection(self):
        n = len(self.app.selected)
        dpg.configure_item("bulk_bar", show=n > 0)
        dpg.set_value("bulk_count", "{} selected".format(n))
        self.dirty = True

    # -- the grid -------------------------------------------------------------------------------
    def tick(self):
        """! @brief Once per frame: relayout on a width change, draw what scrolled into view,
        load the next page near the end, track the hovered tile."""
        if not dpg.does_item_exist("gallery_scroll") or not dpg.is_item_shown("gallery_scroll"):
            return
        w, h = dpg.get_item_rect_size("gallery_scroll")
        w = int(w) - 14
        if w > 50 and abs(w - self.width) > 2:
            self.width = w
            self.masonry = layout.masonry_for(self.entries, w, kinds=self.kinds())
            self.dirty = True
        top = dpg.get_y_scroll("gallery_scroll")
        band = (int(top) // 100, int(h) // 100)
        if self.dirty or band != self.drawn[:2]:
            self.draw(top, max(h, 100))
        if self.more_to_load() and not self.loading and top + 2 * h >= self.masonry.total_height:
            self.load(reset=False)
        self.track_hover()

    def draw(self, top, view_h):
        m = self.masonry
        dpg.configure_item("gallery_draw", width=max(1, self.width), height=max(1, int(m.total_height)))
        dpg.delete_item("grid_tiles", children_only=True)
        shown = m.visible(top - view_h * 0.5, top + view_h * 1.5)
        a = self.app
        for i in shown:
            if i >= len(self.entries):
                continue
            e = self.entries[i]
            x, y, tw, th = m.rects[i]
            rel = schema.entry_thumb(e)
            t = self.tex.get(rel)
            if t:
                self.tex.move_to_end(rel)
                dpg.draw_image(t[0], (x, y), (x + tw, y + th), parent="grid_tiles")
            else:
                dpg.draw_rectangle((x, y), (x + tw, y + th), fill=TILE_BG, color=TILE_BG, rounding=6,
                                   parent="grid_tiles")
                if rel:
                    self.want(rel)
            key = schema.entry_key(e)
            if key == a.current:
                dpg.draw_rectangle((x, y), (x + tw, y + th), color=CURRENT, thickness=3, rounding=6, parent="grid_tiles")
            elif key in a.selected:
                dpg.draw_rectangle((x, y), (x + tw, y + th), color=MULTI, thickness=3, rounding=6, parent="grid_tiles")
            badges = schema.tile_badges(e, a.module_ui.get("tile_badges", []))
            tags = e.get("tags") or []
            if tags:
                badges.append(str(len(tags)))
            if badges:
                txt = " ".join(badges)
                dpg.draw_rectangle((x + tw - 8 - 7 * len(txt), y + 4), (x + tw - 4, y + 20), fill=BADGE_BG,
                                   color=BADGE_BG, rounding=4, parent="grid_tiles")
                dpg.draw_text((x + tw - 6 - 7 * len(txt), y + 5), txt, size=13, parent="grid_tiles")
            kind = e.get("kind")
            if kind in ("video",) or (e.get("filename") or "").lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
                dpg.draw_text((x + tw / 2 - 8, y + th / 2 - 12), ">", size=26, color=(255, 255, 255, 200),
                              parent="grid_tiles")
            elif kind in self.kinds() and self.kinds()[kind].get("badge"):
                dpg.draw_text((x + 4, y + 4), schema.plain(self.kinds()[kind]["badge"]), size=13,
                              color=(250, 204, 21), parent="grid_tiles")
            # a module entry's own lines on its tile (a trash item's name, date and size);
            # its buttons are a right click away (tile_menu)
            cap = [str(c) for c in e.get("caption") or []][:3]
            if cap:
                ch = 15 * len(cap) + 4 + (12 if e.get("actions") else 0)
                dpg.draw_rectangle((x, y + th - ch), (x + tw, y + th), fill=(17, 24, 39, 215), color=(0, 0, 0, 0),
                                   parent="grid_tiles")
                for n, line in enumerate(cap):
                    dpg.draw_text((x + 5, y + th - ch + 2 + 15 * n), line[: max(4, int(tw // 7))], size=12,
                                  color=(209, 213, 219) if n == 0 else (156, 163, 175), parent="grid_tiles")
                if e.get("actions"):
                    dpg.draw_text((x + 5, y + th - 14), "right click: " + ", ".join(
                        schema.plain(a.get("label", "")) for a in e["actions"])[: max(4, int(tw // 6))],
                        size=11, color=(107, 114, 128), parent="grid_tiles")
        self.drawn = (int(top) // 100, int(view_h) // 100, len(shown))
        self.dirty = False
        self.hover = None
        self.evict(shown)

    def track_hover(self):
        """! @brief The hovered tile's outline and file name (app.css .gallery-item:hover .label)."""
        i = None
        if dpg.is_item_hovered("gallery_draw"):
            x, y = dpg.get_drawing_mouse_pos()
            i = self.masonry.hit(x, y)
        if i == self.hover:
            return
        self.hover = i
        dpg.delete_item("grid_hover", children_only=True)
        if i is None or i >= len(self.entries):
            return
        x, y, tw, th = self.masonry.rects[i]
        dpg.draw_rectangle((x, y), (x + tw, y + th), color=HOVER, thickness=2, rounding=6, parent="grid_hover")
        name = schema.entry_title(self.entries[i])
        dpg.draw_rectangle((x, y + th - 18), (x + tw, y + th), fill=(0, 0, 0, 200), color=(0, 0, 0, 0),
                           parent="grid_hover")
        dpg.draw_text((x + 5, y + th - 16), name[: max(4, int(tw // 7))], size=13, parent="grid_hover")

    def right_click(self):
        """! @brief A right click on a tile with buttons of its own (a trash item's Restore /
        Delete forever): them, in a menu at the pointer."""
        if not dpg.is_item_hovered("gallery_draw"):
            return
        x, y = dpg.get_drawing_mouse_pos()
        i = self.masonry.hit(x, y)
        if i is None or i >= len(self.entries) or not self.entries[i].get("actions"):
            return
        e, a = self.entries[i], self.app
        if dpg.does_item_exist("tile_menu"):
            dpg.delete_item("tile_menu")
        with dpg.window(tag="tile_menu", popup=True, no_title_bar=True, pos=dpg.get_mouse_pos(local=False)):
            for c in e.get("caption") or []:
                dpg.add_text(str(c), color=MUTED)
            for act in e["actions"]:
                def run(_s=None, _a=None, act=act):
                    """! @brief Run one tile action from the right-click menu (confirming first when it asks)."""
                    dpg.delete_item("tile_menu")
                    go = lambda: a.post(act["url"], dict(act.get("body") or {}),
                                        label=schema.plain(act.get("label", "")), then=lambda r: self.load())
                    a.confirm(act["confirm"], go) if act.get("confirm") else go()
                dpg.add_button(label=schema.plain(act.get("label", "?")), width=-1, callback=run)

    def click(self):
        """! @brief A left click on the grid (gallery.js handleGalleryClick): open, Ctrl toggles,
        Shift extends from the last clicked file; an entry of a kind declared to open as a
        folder (or a container entry) opens its folder, one declared "web" the web app."""
        if not dpg.is_item_hovered("gallery_draw"):
            return
        x, y = dpg.get_drawing_mouse_pos()
        i = self.masonry.hit(x, y)
        if i is None or i >= len(self.entries):
            return
        e, a = self.entries[i], self.app
        how = (self.kinds().get(e.get("kind")) or {}).get("opens")
        if schema.is_container(e) or (how == "folder" and e.get("folder")):
            self.set_folder(e["folder"])
            return
        if how == "web":
            webbrowser.open(a.api_url)
            return
        key = schema.entry_key(e)
        ctrl = dpg.is_key_down(dpg.mvKey_LControl) or dpg.is_key_down(dpg.mvKey_RControl)
        shift = dpg.is_key_down(dpg.mvKey_LShift) or dpg.is_key_down(dpg.mvKey_RShift)
        if how == "select":               # nothing to open (a bin or packed item): it selects
            if shift and a.anchor:
                every = [schema.entry_key(x) for x in self.entries]
                a.set_selection(a.selected | set(layout.span(every, a.anchor, key)))
            elif ctrl:
                a.set_selection(a.selected ^ {key})
            else:                         # this one alone (again: none)
                a.set_selection(set() if a.selected == {key} else {key})
            a.anchor = key
            self.dirty = True
            return
        if shift:
            a.set_selection(a.selected | set(layout.span(self.keys(), a.anchor, key)))
        elif ctrl:
            a.set_selection(a.selected ^ {key})
            a.anchor = key
        else:
            a.anchor = key
            if a.selected:
                a.set_selection(set())
            a.open_file(key)

    def scroll_to(self, key):
        """! @brief Keep a tile in view (CIMNav open: scrollIntoView block nearest)."""
        i = next((k for k, e in enumerate(self.entries) if schema.entry_key(e) == key), None)
        if i is None or i >= len(self.masonry.rects):
            return
        _, y, _, th = self.masonry.rects[i]
        top = dpg.get_y_scroll("gallery_scroll")
        h = dpg.get_item_rect_size("gallery_scroll")[1]
        if y < top:
            dpg.set_y_scroll("gallery_scroll", y)
        elif y + th > top + h:
            dpg.set_y_scroll("gallery_scroll", y + th - h + 8)
        self.dirty = True

    # -- thumbnails ---------------------------------------------------------------------------
    def want(self, rel):
        if rel in self.wanted or len(self.wanted) >= THUMB_INFLIGHT:
            return
        self.wanted.add(rel)
        a = self.app
        c, v, cw = a.client, a.state.get("thumb_v", ""), max(64, min(320, int(self.masonry.col_w * 1.5)))

        def work():
            # an entry's own thumbnail route (schema.entry_thumb), else the core's
            status, data = c.get_bytes(rel if rel.startswith("/api/") else path_url("/api/thumb/", rel, v=v))
            im = imaging.decode(data, cw) if status == 200 else None
            return imaging.to_texture(im) if im is not None else None

        def done(r):
            self.wanted.discard(rel)
            if r is None or rel in self.tex:
                return
            w, h, buf = r
            self.tex[rel] = (dpg.add_static_texture(w, h, buf, parent="texreg"), w, h)
            self.dirty = True
        a.bg(work, done, lambda e: self.wanted.discard(rel), pool=a.thumb_pool)

    def evict(self, shown):
        keep = {schema.entry_thumb(self.entries[i]) for i in shown if i < len(self.entries)}
        for rel in list(self.tex):
            if len(self.tex) <= THUMB_CACHE:
                break
            if rel not in keep:
                dpg.delete_item(self.tex.pop(rel)[0])

    def reset_textures(self):
        """! @brief Forget every thumbnail (the server's thumbnail settings changed)."""
        dpg.delete_item("grid_tiles", children_only=True)
        for t in self.tex.values():
            dpg.delete_item(t[0])
        self.tex.clear()
        self.dirty = True