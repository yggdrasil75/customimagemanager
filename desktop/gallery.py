"""! @file
@brief The left column (templates/partials/left_pane.html): header, the left tabs
(Gallery, then the modules' declared tabs) and the gallery: folder breadcrumb + tree,
search with quick filters, the listing scopes' banners (static/module_panels.js
placeScope), bulk bar, upload and the masonry grid (static/gallery.js).

The grid is drawn, not built from widgets: a drawlist the height of every loaded
tile, of which only the tiles near the visible band are drawn and only those have
thumbnails in memory. Pages load one after another as the end comes into view
(the web page pages at 200 because the browser keeps every <img>; this does not).
"""

from collections import OrderedDict
import textwrap
import time
import webbrowser

import dearpygui.dearpygui as dpg

from . import imaging, layout, panels, schema
from .client import TransportError, path_url

## @brief Files whose tile shows a note when they have no picture.
SOUND_EXT = (".mp3", ".flac", ".aac", ".ogg", ".oga", ".opus", ".wav", ".wma", ".aif", ".aiff", ".m4a", ".m4p")
THUMB_CACHE = 600         # thumbnail textures kept (those on screen always are)
THUMB_INFLIGHT = 24       # thumbnail requests at once
## @brief A delete of more files than this is confirmed (the web's page size).
ASK_ABOVE = 200
## @brief Seconds before a picture the server had none of is asked for again.
MISSING_RETRY = 60
# the tile, current (app.css .selected-item), multi-selected and hover colours: the
# palette's (app.colors, theme.py)
BADGE_BG = (0, 0, 0, 170)
MUTED, ERR, OK = (140, 146, 158), (248, 113, 113), (74, 222, 128)
FOLDER = (234, 179, 8)    # the folder tiles' drawn folder


## @brief The view switcher's width, and the least the search box keeps.
VIEW_W, SEARCH_MIN = 92, 110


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
        self.scopes = {}             # listing scope argument -> its value (ui_kit place "scope:<arg>")
        self.scope_strips = []
        self.reorder = None          # (url, context) while a scope's banner allows dragging tiles
        self.drag_from = None
        self.folder_view = bool(app.cfg.get("folder_view"))   # folders as tiles before the files
        self.ndirs = 0               # how many of `entries` are folder tiles (they come first)
        self.picked = None           # the selected folder's path (its controls: controls.py)
        self.press = None            # folder view: the entry the left button went down on
        self.press_y = 0             # ... and the pointer's height then
        self.crumbs = []             # (button, path) of the breadcrumb, for dropping onto
        self.view = "grid"           # "grid" or a module's gallery view (add_gallery_view)
        self.view_ids = {"Gallery": "grid"}
        self.tree = {}
        self.masonry = layout.Masonry(400)
        self.tex = OrderedDict()     # thumbnail rel -> (texture, w, h)
        self.wanted = set()          # thumbnail rels requested
        self.missing = {}
        self.listed = None
        self.drawn = (None, None, None)
        self.hover = None
        self.width = 0
        self.dirty = True
        self._search_timer = 0
        self.crumbs, self.folder_tools, self.tools_w = [], [], 0

    # -- building ---------------------------------------------------------------------
    def build(self, parent):
        a = self.app
        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                dpg.add_button(label="::", tag="left_grip", small=True)      # drag it: the pane moves (app.drag)
                dpg.add_text("CIM", tag="brand_name", color=(147, 197, 253))
                dpg.add_spacer(width=10)
                dpg.add_group(tag="header_tools", horizontal=True)   # module buttons (area header_tools)
                dpg.add_button(label="Settings", tag="btn_settings", small=True, callback=a.open_settings)
                dpg.add_text("-", tag="file_count", color=MUTED)
                with dpg.tooltip("file_count"):
                    dpg.add_text("", tag="showing_info")
            # the tab bar holds the tabs only; their contents stack beside it in left_content, so
            # a layout can draw tabs of its own (a vertical list in left_side) and hide the bar
            with dpg.group(horizontal=True, tag="left_body"):
                dpg.add_child_window(tag="left_side", width=150, border=False, show=False)
                with dpg.group(tag="left_main"):
                    with dpg.tab_bar(tag="left_tabs", callback=lambda s, v: self.on_tab(v)):
                        dpg.add_tab(label="Gallery", tag="tab_gallery")
                    with dpg.group(tag="left_content"):
                        with dpg.group(tag="lc_tab_gallery"):
                            self.build_gallery()
            a.label("tab_gallery", "tabs.gallery", "Gallery")
            a.label("btn_settings", "header.settings_title", "Settings")

    def build_gallery(self):
        a = self.app
        with dpg.group(horizontal=True):
            dpg.add_group(tag="folder_crumbs", horizontal=True)
            dpg.add_button(label="v", tag="folder_tree_btn")
            with self.menu("folder_tree_btn", "folder_tree_pop",
                           min_size=(280, 120), max_size=(420, 520)):
                dpg.add_input_text(tag="folder_tree_filter", hint="filter folders", width=-1,
                                   callback=lambda: self.render_tree())
                dpg.add_checkbox(label="Include subfolders", tag="folder_recursive",
                                 callback=lambda s, v: self.set_subfolders(v))
                dpg.add_checkbox(label="Folder view", tag="folder_view_chk", default_value=self.folder_view,
                                 callback=lambda s, v: self.set_folder_view(v))
                a.label("folder_view_chk", "desktop.folder_view", "Folder view")
                with dpg.tooltip("folder_view_chk"):
                    dpg.add_text("Show the folders before the files", tag="folder_view_tip")
                a.label("folder_view_tip", "desktop.folder_view_tip", "Show the folders before the files", attr="value")
                dpg.add_group(tag="folder_tree")
            dpg.add_input_text(tag="search_input", hint="search: words, date:2024, is:..., sem:...", width=120,
                               callback=lambda s, v: self.search_typed(v))
            a.label("search_input", "gallery.search", "Search...", attr="hint")
            dpg.add_group(tag="search_tools", horizontal=True)
            dpg.add_combo(tag="gallery_view_combo", items=["Gallery"], default_value="Gallery", width=VIEW_W,
                          show=False, callback=lambda s, a: self.set_view(self.view_ids.get(a, "grid")))
            dpg.add_button(label="...", tag="gallery_more_btn")
            with self.menu("gallery_more_btn", "gallery_more_pop"):
                for tag, key, en, fn in (
                        ("btn_upload_files", "desktop.upload_files", "Upload files", lambda: a.pick("dlg_files")),
                        ("btn_upload_folder", "desktop.upload_folder", "Upload folder", lambda: a.pick("dlg_folder")),
                        ("btn_select_all", "gallery.select_all", "Select all", self.select_all_matching)):
                    dpg.add_button(label=en, tag=tag, callback=fn)
                    self.closes_more(tag)
                    a.label(tag, key, en)
                dpg.add_group(tag="gallery_tools")
        with dpg.item_handler_registry(tag="search_used"):
            dpg.add_item_activated_handler(callback=lambda: self.show_quick())
        dpg.bind_item_handler_registry("search_input", "search_used")
        dpg.add_group(tag="gallery_scope_bars")     # a banner per listing scope (build_scope_bars)
        with dpg.group(tag="bulk_bar", show=False):
            with dpg.group(horizontal=True):
                dpg.add_text("", tag="bulk_count", color=(147, 197, 253))
                dpg.add_group(tag="bulk_primary", horizontal=True)   # module buttons (area bulk_primary)
                dpg.add_button(label="More", tag="bulk_more_btn")
                dpg.add_button(label="Clear", tag="bulk_clear", callback=lambda: a.set_selection(set()))
            with self.menu("bulk_more_btn", "bulk_more"):
                dpg.add_button(label="Delete selected", tag="bulk_delete_btn", callback=self.bulk_delete)
                a.button_theme("bulk_delete_btn", "danger")
                dpg.add_separator()
                dpg.add_group(tag="gallery_bulk")          # the modules' (area gallery_bulk)
        for item, key, en in (("bulk_clear", "gallery.clear", "Clear"), ("bulk_more_btn", "gallery.more", "More"),
                              ("bulk_delete_btn", "desktop.delete_selected", "Delete selected")):
            a.label(item, key, en)
        dpg.add_group(tag="gallery_view_strips")     # the shown gallery view's strips
        dpg.add_group(tag="gallery_top")             # a layout's strip above the grid (Simple's albums)
        with dpg.child_window(tag="gallery_scroll", border=False, height=-1):
            with dpg.drawlist(tag="gallery_draw", width=400, height=10):
                dpg.add_draw_layer(tag="grid_tiles")
                dpg.add_draw_layer(tag="grid_hover")

    # -- data ---------------------------------------------------------------------------
    def refresh_meta(self, folders, sections):
        """! @brief Folder tree, quick filters, module buttons and panels from a fresh boot read."""
        self.tree = folders.get("tree") or {}
        if self.folder and self.folder != "/" and layout.folder_node(self.tree, self.folder) is None:
            self.folder = ""
        dpg.set_value("brand_name", self.app.state.get("brand_name") or "CIM")
        self.render_crumbs()
        self.render_tree()
        views = self.app.module_ui.get("gallery_views", [])
        self.view_ids = {"Gallery": "grid", **{schema.plain(v["label"]): v["id"] for v in views}}
        dpg.configure_item("gallery_view_combo", items=list(self.view_ids), show=bool(views))
        if self.view != "grid" and not schema.gallery_view(self.app.module_ui, self.view):
            self.view = "grid"
        dpg.set_value("gallery_view_combo", next(k for k, v in self.view_ids.items() if v == self.view))
        self.build_view_buttons()
        self.build_view_strips()
        self.build_scope_bars()
        self.build_panel_tabs()

    def build_scope_bars(self):
        """! @brief A banner per listing scope the panels declare (place "scope:<arg>"),
        shown while that scope is set: its strips, the buttons and strips of the area
        "<arg>_tools" (buttons needing the scope) and a button that leaves the scope."""
        ui = self.app.module_ui
        dpg.delete_item("gallery_scope_bars", children_only=True)
        self.scope_strips, self.reorder = [], None
        args = schema.scope_args(ui)
        self.scopes = {arg: v for arg, v in self.scopes.items() if arg in args}
        for arg in args:
            area = arg + "_tools"
            with dpg.group(horizontal=True, parent="gallery_scope_bars", tag="scope_bar_" + arg,
                           show=bool(self.scopes.get(arg))):
                strips = dpg.add_group(horizontal=True)
                tools = dpg.add_group(horizontal=True)
                close = dpg.add_button(label="x", small=True, callback=lambda s, a, u=arg: self.set_scope(u, ""))
                with dpg.tooltip(close):
                    dpg.add_text(schema.t("module_ui.leave_scope", "Leave"))
            for b in schema.buttons_for(ui, (area,), needs=arg):
                self.app.declared_button(b, tools)
            self.scope_strips += panels.build_scope_strips(self.app, arg, strips) \
                + panels.build_strips(self.app, area, tools)
        self.sync_row()

    def build_view_buttons(self):
        """! @brief The header's and the bulk bar's module buttons for the view showing
        (a button declared views= shows in those only: the trash's Restore)."""
        ui, view = self.app.module_ui, self.view
        dpg.delete_item("header_tools", children_only=True)
        for b in schema.buttons_for(ui, ("header_tools",), view=view):
            self.app.declared_button(b, "header_tools")
        dpg.delete_item("bulk_primary", children_only=True)
        for b in schema.buttons_for(ui, ("bulk_primary",), needs="selection", view=view):
            self.app.declared_button(b, "bulk_primary")
        dpg.delete_item("search_tools", children_only=True)
        tools = [self.app.declared_button(b, "search_tools")
                 for b in schema.buttons_for(ui, ("search_tools",), view=view)]
        self.tools_w = sum(24 + 8 * len(dpg.get_item_label(b) or "") for b in tools if b is not None)
        dpg.delete_item("gallery_tools", children_only=True)
        self.folder_tools = []
        for b in schema.buttons_for(ui, ("gallery_tools",), view=view):
            if b.get("needs") == "selection":
                continue
            btn = self.app.declared_button(b, "gallery_tools")
            if btn is not None:
                self.closes_more(btn)
                if b.get("needs") == "folder":
                    self.folder_tools.append(btn)
        self.sync_row()
        dpg.delete_item("gallery_bulk", children_only=True)
        for b in schema.buttons_for(ui, ("gallery_bulk", "gallery_tools"), needs="selection", view=view):
            with dpg.group(horizontal=True, parent="gallery_bulk"):
                self.app.declared_button(b, dpg.last_container())
        for area in ("header_tools", "bulk_primary", "gallery_tools", "gallery_bulk"):
            panels.build_area(self.app, area, area)

    def menu(self, btn, tag, **size):
        """! @brief A menu that opens right under its button.
        @param btn The button.
        @param tag The menu's tag.
        @return The menu's window, to fill in a `with`."""
        def drop():
            """! @brief Open it."""
            x, y = dpg.get_item_rect_min(btn)
            dpg.configure_item(tag, show=True, pos=(int(x), int(y) + 28))
        dpg.set_item_callback(btn, drop)
        return dpg.window(tag=tag, popup=True, show=False, autosize=True, **size)

    def closes_more(self, btn):
        """! @brief Close the "..." menu when `btn` in it is used."""
        used = dpg.get_item_callback(btn)

        def run(sender, value):
            """! @brief The button's own work, the menu out of the way."""
            dpg.configure_item("gallery_more_pop", show=False)
            if used:
                used(*(sender, value)[:used.__code__.co_argcount - (1 if hasattr(used, "__self__") else 0)])
        dpg.set_item_callback(btn, run)

    def sync_row(self):
        """! @brief Fit the row over the grid: the search box takes what the rest leaves, the
        folders above the open one go first when that is too little, and a tool that works on a folder
        shows while one is open."""
        for btn in self.folder_tools:
            if dpg.does_item_exist(btn):
                dpg.configure_item(btn, show=(self.picked or self.folder) not in (None, "", "/"))
        right = self.tools_w + 48 + (VIEW_W + 8 if dpg.is_item_shown("gallery_view_combo") else 0)
        names = [24 + 8 * len(dpg.get_item_label(b) or "") for b, _path in self.crumbs]
        room = (self.width or 400) - right - 32 - SEARCH_MIN - (40 if self.listing()[1] else 0)
        for b, _path in self.crumbs[:-1]:
            if dpg.does_item_exist(b):
                dpg.configure_item(b, show=sum(names) <= room)
        dpg.configure_item("folder_crumbs", show=bool(names) and names[-1] <= room and not any(self.scopes.values())
                           and not self.app.look.hidden("folder"))
        dpg.configure_item("search_input", width=-right)

    def show_quick(self):
        """! @brief The saved searches, under the search box while it is in use."""
        saved = self.app.state.get("search_quick_filters") or []
        self.hide_quick()
        if not saved:
            return
        x, y = dpg.get_item_rect_min("search_input")
        with dpg.window(tag="quick_filters_pop", no_title_bar=True, no_resize=True, no_move=True, autosize=True,
                        no_focus_on_appearing=True, no_saved_settings=True, min_size=(80, 20),
                        pos=(int(x), int(y) + 26)):
            for i in range(0, len(saved), 4):
                with dpg.group(horizontal=True) as row:
                    for f in saved[i:i + 4]:
                        panels.labelled(dpg.add_button, f, parent=row, small=True,
                                        callback=lambda s, a, u=f.get("query", ""): self.apply_quick(u))

    def hide_quick(self):
        """! @brief Put the saved searches away."""
        if dpg.does_item_exist("quick_filters_pop"):
            dpg.delete_item("quick_filters_pop")

    def set_view(self, vid):
        """! @brief Show the plain listing ("grid") or a module's gallery view: the grid
        lists that view's route with the same search, folder, listing scopes and paging."""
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
        """! @brief What the grid lists (search, folder, listing scopes): a view strip speaks of it."""
        out = {k: v for k, v in (("q", self.query), ("folder", self.folder)) if v}
        out.update({arg: v for arg, v in self.scopes.items() if v})
        if self.listing()[1]:
            out["recursive"] = 1
        return out

    def foldered(self):
        """! @brief The grid lists one folder with its subfolders as tiles (the folder view: off
        while a search, a listing scope or a module's view decides what is listed)."""
        return self.folder_view and self.view == "grid" and not self.query and not any(self.scopes.values())

    def listing(self):
        """! @brief (folder, recursive) the listing is asked for. The folder view lists a folder's
        own files only (the top's are "/"), and a search in it looks through the subfolders."""
        if self.folder_view and self.view == "grid" and not any(self.scopes.values()):
            inside = self.folder not in ("", "/")
            if self.query or self.include_subfolders:
                return self.folder, inside
            return self.folder or "/", False
        return self.folder, layout.recursive_for(self.tree, self.folder, self.include_subfolders)

    def set_folder_view(self, on):
        """! @brief Switch the folder view (View menu, the folder popup); remembered."""
        self.folder_view = bool(on)
        self.app.keep(folder_view=self.folder_view)
        dpg.set_value("folder_view_chk", self.folder_view)
        dpg.set_value("mi_folder_view", self.folder_view)
        self.pick_folder(None)
        self.render_crumbs()
        self.load()

    def list_url(self):
        """! @brief The listing's route: the core's, or the module view's."""
        v = schema.gallery_view(self.app.module_ui, self.view) if self.view != "grid" else None
        return v["url"] if v else "/api/list"

    def build_panel_tabs(self):
        """! @brief The left tabs after Gallery, as the page's bar has them (left_tabs.html,
        panes.js): every tab the modules declare - a panel placed "left" drawn from its
        declaration, a module-drawn pane (register_left_pane) by the module's desktop code
        (extensions.py) or its declared desktop panel, else an offer to open it in the web
        app - then Review. Tabs of the "tools" group, and the ones the layout leaves out of
        the bar, sit under More. The layout (theming desktop spec) decides which show."""
        a = self.app
        for t in list(dpg.get_item_children("left_tabs", 1) or []):
            alias = str(dpg.get_item_alias(t) or "")
            if alias.startswith("ltab_") or alias == "left_more":
                dpg.delete_item(t)
        for g in list(dpg.get_item_children("left_content", 1) or []):
            if str(dpg.get_item_alias(g) or "").startswith("lc_ltab_"):
                dpg.delete_item(g)
        if dpg.does_item_exist("left_more_pop"):
            dpg.delete_item("left_more_pop")
        self.panel_views, self.left_specs = {}, {}
        look = a.look
        order = list(a.modules)
        tabs = schema.left_tabs(a.module_ui, order)
        tabs.append({"id": "review", "label": schema.t("tabs.review", "Review"), "kind": "review",
                     "group": None, "controls_tab": None, "feature": "tab.review"})
        more = []
        for t in tabs:
            if not look.tab_shown(t["id"]) or not a.may(t.get("feature")):
                continue
            tag = "ltab_" + t["id"]
            self.left_specs[tag] = t
            tools = t.get("group") == "tools"
            dpg.add_tab(label=schema.plain(t["label"]), parent="left_tabs", tag=tag, show=not tools)
            with dpg.group(parent="left_content", tag="lc_" + tag, show=False):
                with dpg.child_window(border=False, height=-1) as box:
                    pass
            if tools:
                more.append(t)
            self.panel_views[tag] = self.left_view(t, box)
        a.order_tabs("left_tabs")
        if more and not look.hidden("more"):
            dpg.add_tab_button(label=schema.t("tabs.more", "More") + " v", parent="left_tabs", tag="left_more",
                               trailing=True, callback=self.open_more)
            # a tab button takes no popup of its own: a popup window, shown under the mouse
            with dpg.window(tag="left_more_pop", popup=True, show=False, no_title_bar=True, autosize=True):
                for t in more:
                    dpg.add_selectable(label=schema.plain(t["label"]),
                                       callback=lambda s, v, u="ltab_" + t["id"]: self.select_tab(u))
        a.review_count()
        self.show_content(self.current_tab())
        a.events.emit("tabs")

    def tabs(self):
        """! @brief [(tag, label, id, under More)] of the left tabs the layout shows, Gallery first
        (what a layout drawing its own tab list lists)."""
        out = [("tab_gallery", dpg.get_item_label("tab_gallery"), "gallery", False)]
        for tag, t in getattr(self, "left_specs", {}).items():
            out.append((tag, dpg.get_item_label(tag), t["id"], t.get("group") == "tools"))
        return out

    def current_tab(self):
        """! @brief The tag of the left tab showing."""
        cur = dpg.get_value("left_tabs")
        cur = dpg.get_item_alias(cur) if isinstance(cur, int) else cur
        return cur if cur and dpg.does_item_exist("lc_" + str(cur)) else "tab_gallery"

    def show_content(self, tag):
        """! @brief Show the content of left tab `tag` (the bar holds the tabs only)."""
        for g in dpg.get_item_children("left_content", 1) or []:
            dpg.configure_item(g, show=dpg.get_item_alias(g) == "lc_" + tag)

    def left_view(self, t, box):
        """! @brief What draws a left tab: its panel, the module's desktop code, the Review
        queues, or (none of those) the offer to open it in the web app."""
        a = self.app
        if t["kind"] == "panel":
            return panels.PanelView(a, t["spec"], box, width=560)
        if t["kind"] == "review":
            return ReviewView(a, box)
        desk = t.get("desktop")
        spec = schema.panel(a.module_ui, desk) if desk else None
        if spec is not None:
            return panels.PanelView(a, spec, box, width=560)
        if a.ext.has_left(t["id"]):
            return ExtView(a, a.ext.left[t["id"]][1], box)
        return WebOffer(a, box, "tab", t["id"])

    def open_more(self, *_):
        """! @brief The More menu: the tabs that sit under it."""
        if dpg.does_item_exist("left_more_pop"):
            x, y = dpg.get_mouse_pos(local=False)
            dpg.configure_item("left_more_pop", show=True, pos=(int(x) - 20, int(y) + 12))

    def select_tab(self, tag):
        """! @brief Show left tab `tag` (a tab under More shows in the bar while it is active)."""
        if not dpg.does_item_exist(tag):
            return
        for other, t in self.left_specs.items():
            if t.get("group") == "tools" and other != tag:
                dpg.configure_item(other, show=False)
        dpg.configure_item(tag, show=True)
        dpg.set_value("left_tabs", tag)
        if dpg.does_item_exist("left_more_pop"):
            dpg.configure_item("left_more_pop", show=False)
        self.on_tab(tag)

    def load(self, reset=True):
        """! @brief List from the first page (reset) or append the next one. What is listed
        already is listed again in place: the grid keeps its scroll position."""
        a = self.app
        if not a.client or (self.loading and not reset):
            return
        what = (self.list_url(), self.query, self.listing(), dict(self.scopes))
        again = self.pages_in_use() if reset and what == self.listed else 0
        if reset:
            self.gen += 1
        if reset and not again:
            self.listed = None
            self.entries, self.total, self.next_page, self.ndirs = [], 0, 0, 0
            self.masonry = layout.Masonry(self.width or 400)
            self.dirty = True
            dpg.set_y_scroll("gallery_scroll", 0)
            dpg.set_value("file_count", schema.t("common.loading", "Loading..."))
        gen, page = self.gen, 0 if again else self.next_page
        self.loading = True
        foldered = self.foldered()
        q, (folder, rec) = self.query, self.listing()
        searched = q != self.last_search
        self.last_search = q
        params = {"q": q, "folder": folder, "page": page, **{k: v for k, v in self.scopes.items() if v}}
        if rec:
            params["recursive"] = 1
        if searched and reset and a.current:
            params["contains"] = a.current

        def done(d):
            if gen != self.gen:
                return
            self.loading = False
            if d.get("success") is False:
                a.notify(d.get("error") or schema.t("gallery.search_failed", "Search failed."), (248, 113, 113))
                if again:
                    return
            new = d.get("files", [])
            if page == 0 and foldered:
                self.tree = d.get("tree") or self.tree
                self.render_tree()
                dirs = layout.dir_entries(self.tree, self.folder)
                self.ndirs, new = len(dirs), dirs + new
            self.total = int(d.get("total") or 0)
            self.page_size = int(d.get("page_size") or 200)
            self.next_page = page + max(1, again)
            if again:
                self.entries, self.masonry = [], layout.Masonry(self.width or 400)
            if d.get("success") is not False:
                self.listed = what
            for e in new:
                self.entries.append(e)
                self.masonry.add(*layout.tile_size(e, self.kinds()))
            self.dirty = True
            self.update_info()
            if page == 0 and self.picked:              # its counts may have changed; gone: let go
                self.pick_folder(self.picked if any(e.get("kind") == layout.DIR and e["folder"] == self.picked
                                                    and e["title"] != ".." for e in self.entries) else None)
            a.events.emit("listed")
            for v in getattr(self, "view_strips", []):   # a view's totals follow its listing
                if v.alive():
                    v.extra = self.scope()
                    v.refresh()
            if a._nav_after_load is not None:          # Right pressed on the last loaded file
                n, a._nav_after_load = a._nav_after_load, None
                keys = self.keys()
                if len(keys) > n:
                    self.open_clicked(keys[n])
            if searched and reset and not d.get("contains"):
                keys = self.keys()
                if keys and keys[0] != a.current:
                    a.set_selection(set())
                    a.open_file(keys[0])

        def failed(e):
            if gen != self.gen:
                return
            self.loading = False
            self.update_info()
            a.fail(e)
        url, c = self.list_url(), a.client

        def work():
            d = c.get(url, **params)
            for n in range(1, again):
                if d.get("success") is False or n * int(d.get("page_size") or 200) >= int(d.get("total") or 0):
                    break
                more = c.get(url, **dict(params, page=n))
                d["files"] = d.get("files", []) + more.get("files", [])
            if page == 0 and foldered:
                d["tree"] = c.get("/api/folders", tree=1).get("tree")
            return d
        a.bg(work, done, failed)

    def pages_in_use(self):
        """! @brief How many of the loaded pages reach the end of what is in view and the open file."""
        top, h = dpg.get_y_scroll("gallery_scroll"), max(100, dpg.get_item_rect_size("gallery_scroll")[1])
        last = max(self.masonry.visible(top, top + 2 * h), default=0)
        last = max(last, next((i for i, e in enumerate(self.entries) if schema.entry_key(e) == self.app.current), 0))
        return max(1, min(self.next_page, (last - self.ndirs) // self.page_size + 1))

    def drop(self, names):
        """! @brief Take deleted or moved files off the grid, ahead of the new listing."""
        left = [e for e in self.entries if e.get("kind") == layout.DIR or schema.entry_key(e) not in names]
        self.total = max(0, self.total - len(self.entries) + len(left))
        self.entries = left
        self.masonry = layout.masonry_for(left, self.width or 400, kinds=self.kinds())
        self.dirty = True

    def show_files(self, files):
        """! @brief A button's result list (on_done "show_files") in place of the listing,
        until the next search, folder or listing scope."""
        self.gen += 1                     # a listing still on its way is dropped
        self.loading, self.listed = False, None
        self.entries, self.masonry = [], layout.Masonry(self.width or 400)
        for e in files or []:
            self.entries.append(e)
            self.masonry.add(*layout.tile_size(e, self.kinds()))
        self.total, self.next_page, self.ndirs = len(self.entries), 1, 0
        self.pick_folder(None)
        self.dirty = True
        dpg.set_y_scroll("gallery_scroll", 0)
        self.update_info()

    def more_to_load(self):
        return len(self.entries) - self.ndirs < self.total and self.next_page * self.page_size < self.total

    def kinds(self):
        """! @brief {kind: declaration} of the entry kinds modules declared (add_entry_kind)."""
        return {k["kind"]: k for k in self.app.module_ui.get("entry_kinds", [])}

    def keys(self):
        """! @brief Keys of the loaded files that open in the viewer: not audio (it plays in
        the system player), not a module kind that opens some other way."""
        kinds = self.kinds()
        return [schema.entry_key(e) for e in self.entries if not schema.is_container(e)
                and e.get("kind") not in ("audio", layout.DIR)
                and (e.get("kind") not in kinds or kinds[e["kind"]].get("opens") == "viewer")]

    def entry(self, key):
        return next((e for e in self.entries if schema.entry_key(e) == key), None)

    def update_entry(self, key, **fields):
        """! @brief A saved edit shows on its tile (its badges) without a reload."""
        e = self.entry(key)
        if e is not None:
            e.update(fields)
            self.dirty = True

    def update_info(self):
        dpg.set_value("file_count", schema.tn("gallery.files", self.total, "1 file", "{n} files"))
        dpg.set_value("showing_info", schema.t("desktop.loaded", "{n} of {total} loaded",
                                               n=len(self.entries) - self.ndirs, total=self.total))

    # -- folder, search, listing scopes -------------------------------------------------------
    def set_folder(self, path):
        self.folder = path or ""
        self.press = None
        self.pick_folder(None)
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
        self.crumbs = []
        trail = layout.crumbs(self.folder)
        if len(trail) > 3:
            trail = [trail[0], ("..", trail[-2][1]), trail[-1]]
        for i, (label, path) in enumerate(trail):
            b = dpg.add_button(label=label if len(label) <= 18 else label[:16] + "..", parent="folder_crumbs",
                               callback=lambda s, a, u=path: self.set_folder(u))
            self.crumbs.append((b, path.strip("/")))
        if self.listing()[1]:
            dpg.add_text("+sub", parent="folder_crumbs", color=self.app.colors["accent_text"])
        dpg.set_value("folder_recursive", self.include_subfolders)
        self.sync_row()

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

    def search_now(self):
        """! @brief Enter in the search box: list what it holds without the wait."""
        text = (dpg.get_value("search_input") or "").strip()
        if text != self.query:
            self._search_timer += 1
            self.query = text
            self.load()

    def apply_quick(self, query):
        self.hide_quick()
        dpg.set_value("search_input", query)
        self.query = query
        self.load()

    def set_scope(self, arg, value):
        """! @brief Set listing scope `arg` (a row action's scope= {arg: value}, module_panels.js
        setScope) or leave it (""): the gallery lists it with no folder or search of its
        own, its banner shows, the strips and drawers that follow it re-read."""
        if value:
            self.scopes[arg] = value
            self.folder, self.query = "", ""
            dpg.set_value("search_input", "")
            self.render_crumbs()
            self.select_tab("tab_gallery")
        else:
            self.scopes.pop(arg, None)
            self.reorder = None
        if dpg.does_item_exist("scope_bar_" + arg):
            dpg.configure_item("scope_bar_" + arg, show=bool(value))
        self.sync_row()
        for v in self.scope_strips + getattr(self.app.viewer, "strips", []) \
                + getattr(self.app.controls, "strips", []):
            v.refresh()
        panels.refresh_drawers()
        self.app.set_selection(set())
        self.load()

    def on_tab(self, tab):
        """! @brief A left tab shown: its view re-reads; a tab that claims a controls tab
        (register_left_pane(controls_tab=)) shows it while it is active (panes.js
        applyControlsMode); a "tools" tab leaving the bar goes back under More."""
        alias = dpg.get_item_alias(tab) if isinstance(tab, int) else tab
        self.show_content(alias)
        for other, t in getattr(self, "left_specs", {}).items():
            if t.get("group") == "tools" and other != alias and dpg.does_item_exist(other):
                dpg.configure_item(other, show=False)
        view = getattr(self, "panel_views", {}).get(alias)
        if view is not None:
            view.refresh()
        spec = getattr(self, "left_specs", {}).get(alias) or {}
        self.app.left_tab = spec.get("id") or "gallery"
        self.app.controls.apply_mode()
        self.app.events.emit("left_tab", self.app.left_tab)

    # -- bulk ---------------------------------------------------------------------------------
    def bulk_delete(self):
        """! @brief Delete the selection, asked first only when it is a large one (gallery.js bulkDelete)."""
        a = self.app
        names = sorted(a.selected)
        if not names:
            return

        def go():
            a.set_selection(set())
            a.post("/api/bulk_delete", {"filenames": names}, label="delete",
                   then=lambda r: a.after_delete(a.current if a.current in names else names[0], names))
        if len(names) <= ASK_ABOVE:
            return go()
        a.confirm(schema.t("gallery.confirm_delete", "Delete {n} files? This can't be undone.", n=len(names)), go)

    def select_all_matching(self):
        """! @brief Every file the search matches, every page (gallery.js selectAllMatching)."""
        a = self.app
        folder, rec = self.listing()
        params = {"q": self.query, "folder": folder, **{k: v for k, v in self.scopes.items() if v}}
        if rec:
            params["recursive"] = 1

        gen = self.gen

        def done(d):
            if gen != self.gen:
                return
            if d.get("success") is False:
                a.notify(d.get("error") or schema.t("gallery.select_all_failed", "Select all failed."), (248, 113, 113))
                return
            a.set_selection(set(d.get("filenames", [])))
        url = self.list_url()
        if url != "/api/list":
            params["all"] = 1                    # a module view lists every file of its own
        a.bg(lambda: a.client.get("/api/list_all" if url == "/api/list" else url, **params), done)

    def on_selection(self):
        n = len(self.app.selected)
        dpg.configure_item("bulk_bar", show=n > 0)
        dpg.set_value("bulk_count", schema.t("gallery.selected", "{n} selected", n=n))
        self.app.controls.selection_changed()
        self.dirty = True

    # -- the grid -------------------------------------------------------------------------------
    def tick(self):
        """! @brief Once per frame: relayout on a width change, draw what scrolled into view,
        load the next page near the end, track the hovered tile."""
        if dpg.does_item_exist("quick_filters_pop") and not (
                dpg.is_item_focused("search_input") or dpg.is_item_hovered("quick_filters_pop")
                or dpg.is_item_focused("quick_filters_pop")):
            self.hide_quick()
        if not dpg.does_item_exist("gallery_scroll") or not dpg.is_item_shown("gallery_scroll"):
            return
        w, h = dpg.get_item_rect_size("gallery_scroll")
        w = int(w) - 14
        if w > 50 and abs(w - self.width) > 2:
            self.width = w
            self.sync_row()
            self.masonry = layout.masonry_for(self.entries, w, kinds=self.kinds())
            self.dirty = True
        top = dpg.get_y_scroll("gallery_scroll")
        band = (int(top) // 100, int(h) // 100)
        if self.dirty or band != self.drawn[:2]:
            self.draw(top, max(h, 100))
        if self.more_to_load() and not self.loading and top + 2 * h >= self.masonry.total_height:
            self.load(reset=False)
        if self.press and abs(dpg.get_mouse_pos(local=False)[1] - self.press_y) > 6:   # a drag near an edge scrolls
            y, y0 = dpg.get_mouse_pos(local=False)[1], dpg.get_item_rect_min("gallery_draw")[1] + top
            if y < y0 + 30:
                dpg.set_y_scroll("gallery_scroll", max(0, top - 18))
            elif y > y0 + h - 30:
                dpg.set_y_scroll("gallery_scroll", min(dpg.get_y_scroll_max("gallery_scroll"), top + 18))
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
            if e.get("kind") == layout.DIR:
                self.draw_folder(e, x, y, tw, th)
                continue
            rel = schema.entry_thumb(e)
            t = self.tex.get(rel)
            if t:
                self.tex.move_to_end(rel)
                uv0, uv1 = layout.cover_uv(t[1], t[2], tw, th)
                dpg.draw_image(t[0], (x, y), (x + tw, y + th), uv_min=uv0, uv_max=uv1, parent="grid_tiles")
            else:
                dpg.draw_rectangle((x, y), (x + tw, y + th), fill=self.app.colors["tile"], color=self.app.colors["tile"], rounding=6,
                                   parent="grid_tiles")
                if not rel or rel in self.missing:
                    self.draw_note(e, x, y, tw, th)
                if rel:
                    self.want(rel)
            key = schema.entry_key(e)
            if key == a.current:
                dpg.draw_rectangle((x, y), (x + tw, y + th), color=self.app.colors["current"], thickness=3, rounding=6, parent="grid_tiles")
            elif key in a.selected:
                dpg.draw_rectangle((x, y), (x + tw, y + th), color=self.app.colors["multi"], thickness=3, rounding=6, parent="grid_tiles")
            badges = schema.tile_badges(e, a.module_ui.get("tile_badges", []))
            if badges:
                # in the font that has its symbols (a star), measured in it so it stays on the tile
                txt, font = schema.fit_text(" ".join(badges))
                ftag = "cim_font_{}".format(font) if font and dpg.does_alias_exist("cim_font_{}".format(font)) else 0
                tw_txt = (dpg.get_text_size(txt, font=ftag) or [7 * len(txt)])[0] * 13 / 16
                dpg.draw_rectangle((x + tw - 10 - tw_txt, y + 4), (x + tw - 4, y + 20), fill=BADGE_BG,
                                   color=BADGE_BG, rounding=4, parent="grid_tiles")
                panels.bind_font(dpg.draw_text((x + tw - 7 - tw_txt, y + 5), txt, size=13, parent="grid_tiles"), font)
            kind = e.get("kind")
            if kind in ("video",) or (e.get("filename") or "").lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
                dpg.draw_text((x + tw / 2 - 8, y + th / 2 - 12), ">", size=26, color=(255, 255, 255, 200),
                              parent="grid_tiles")
            elif kind in self.kinds() and self.kinds()[kind].get("badge"):
                badge, font = schema.fit_text(self.kinds()[kind]["badge"])
                panels.bind_font(dpg.draw_text((x + 4, y + 4), badge, size=13,
                                               color=(250, 204, 21), parent="grid_tiles"), font)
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

    def draw_note(self, e, x, y, tw, th):
        """! @brief The tile of an entry without a picture: its title, a note over a sound's."""
        lines = textwrap.wrap(schema.plain(schema.entry_title(e)), max(6, int(tw // 8)))[:3]
        top = y + th / 2 - 8 * len(lines)
        if e.get("kind") == "audio" or schema.entry_key(e).lower().endswith(SOUND_EXT):
            note, font = schema.fit_text("\u266a")
            panels.bind_font(dpg.draw_text((x + tw / 2 - 8, top - 26), note, size=24, color=MUTED,
                                           parent="grid_tiles"), font)
        for n, line in enumerate(lines):
            dpg.draw_text((x + max(4, (tw - 7 * len(line)) / 2), top + 16 * n), line, size=13, color=MUTED,
                          parent="grid_tiles")

    def draw_folder(self, e, x, y, tw, th):
        """! @brief A folder's tile: a drawn folder (no font has to have one), its name, its file count."""
        col, on = self.app.colors, e["folder"] == self.picked and e["title"] != ".."
        p = "grid_tiles"
        dpg.draw_rectangle((x, y), (x + tw, y + th), fill=col["frame"] if on else col["tile"],
                           color=col["current"] if on else col["border"], thickness=3 if on else 1, rounding=6, parent=p)
        ix, iy = x + 10, y + th / 2 - 9
        dpg.draw_rectangle((ix, iy - 3), (ix + 10, iy + 4), fill=FOLDER, color=FOLDER, rounding=2, parent=p)
        dpg.draw_rectangle((ix, iy), (ix + 24, iy + 18), fill=FOLDER, color=FOLDER, rounding=3, parent=p)
        up = e["title"] == ".."
        name, font = schema.fit_text(e["title"])
        room = max(3, int((tw - 48) // 7))
        panels.bind_font(dpg.draw_text((x + 42, y + th / 2 - (8 if up else 16)), name if len(name) <= room else name[:room - 1] + "~",
                                       size=14, color=col["text"], parent=p), font)
        if not up:
            dpg.draw_text((x + 42, y + th / 2 + 2), str(e.get("total", 0)), size=12, color=col["muted"], parent=p)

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
        dpg.draw_rectangle((x, y), (x + tw, y + th), color=self.app.colors["hover"], thickness=2, rounding=6, parent="grid_hover")
        name = schema.entry_title(self.entries[i])
        if self.entries[i].get("kind") == layout.DIR:
            if not self.press or self.drop(self.entries[i]["folder"], dry=True) is None:
                return                    # the name is on the tile; a drag over it says what a drop does
            name = schema.t("desktop.drop_here", "Move here")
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
                panels.labelled(dpg.add_button, act, width=-1, callback=run)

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
        self.drag_from = schema.entry_key(e) if self.reorder else None
        self.press, self.press_y = None, dpg.get_mouse_pos(local=False)[1]
        if e.get("kind") == layout.DIR:   # one click selects, two open (double_click), a drag moves
            self.press = e
            self.pick_folder(e["folder"] if e["title"] != ".." else None)
            return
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
                every = [schema.entry_key(x) for x in self.entries if x.get("kind") != layout.DIR]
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
            a.opened = None
        elif ctrl:
            first = {a.opened} if not a.selected and a.opened == a.current and a.opened in self.keys() else set()
            a.set_selection(a.selected | first | {key} if key not in a.selected else a.selected - {key})
            a.anchor, a.opened = key, None
        elif self.foldered():             # a press may start a drag: it opens when let go (release)
            self.press = e
        else:
            self.open_clicked(key)

    def open_clicked(self, key):
        """! @brief A plain click on a file (or an arrow key to it): it opens, the multi-selection
        goes; a Ctrl+click next adds to it."""
        a = self.app
        a.anchor = a.opened = key
        if a.selected:
            a.set_selection(set())
        a.open_file(key)

    # -- the folder view ------------------------------------------------------------------------
    def double_click(self):
        """! @brief Two clicks on a folder tile open it (".." goes up)."""
        i = self.under_mouse()
        if i is not None and self.entries[i].get("kind") == layout.DIR:
            self.set_folder(self.entries[i]["folder"])

    def under_mouse(self):
        """! @brief The index of the tile at the pointer, or None."""
        if not dpg.is_item_hovered("gallery_draw"):
            return None
        i = self.masonry.hit(*dpg.get_drawing_mouse_pos())
        return i if i is not None and i < len(self.entries) else None

    def pick_folder(self, path):
        """! @brief Select a folder tile (None: no folder): the right pane shows its controls."""
        if path is None and self.picked is None:
            return
        was, self.picked, self.dirty = self.picked, path, True
        self.app.controls.show_folder(next((e for e in self.entries if e.get("kind") == layout.DIR
                                            and e["folder"] == path), None) if path else None)
        self.sync_row()
        if bool(was) != bool(path):
            self.app.layout_columns()

    def drop_folder(self):
        """! @brief The folder at the pointer, to drop onto: a folder tile's or a breadcrumb's, or None."""
        i = self.under_mouse()
        if i is not None:
            return self.entries[i]["folder"] if self.entries[i].get("kind") == layout.DIR else None
        mx, my = dpg.get_mouse_pos(local=False)
        for b, path in self.crumbs:
            (x, y), (w, h) = dpg.get_item_rect_min(b), dpg.get_item_rect_size(b)
            if x <= mx <= x + w and y <= my <= y + h:
                return path
        return None

    def drop(self, dst, dry=False):
        """! @brief Move what is dragged (the pressed folder; the selection when the pressed file is
        part of it, else that file) into folder `dst`. @param dry  only say whether it would move.
        @return the paths it moves, or None when there is nothing to do there."""
        e, a = self.press, self.app
        if not a.may("data.move", "write") or not e:
            return None
        if e.get("kind") == layout.DIR:
            src = e["folder"]
            if e["title"] == ".." or layout.parent(src) == dst or (dst + "/").startswith(src + "/"):
                return None
            if not dry:
                a.confirm(schema.t("desktop.move_folder_confirm", "Move the folder {folder} into {into}?", folder=src,
                                   into=dst or schema.t("desktop.top_level", "the top level")),
                          lambda: self.move_folder(src, layout.moved_path(src, dst)))
            return [src]
        key = schema.entry_key(e)
        names = [n for n in (sorted(a.selected) if key in a.selected else [key]) if layout.parent(n) != dst]
        if names and not dry:
            self.move_files(names, dst)
        return names or None

    def move_files(self, names, dst):
        """! @brief Move library files into folder `dst` ("": the top), then list again."""
        a = self.app
        c, edit = a.client, a.controls.flush()
        names = [n for n in names if layout.parent(n) != dst]

        def work():
            if edit:
                edit.result()             # the open file's last edit is written before it moves
            moved, errors = {}, []
            for i, n in enumerate(names):
                try:
                    r = c.post("/api/move", {"filename": n, "new_folder": dst})
                except TransportError as e:
                    errors.append(str(e))
                    break                 # the server is gone: what moved so far still counts
                if schema.reply_ok(r):
                    moved[n] = layout.moved_path(n, dst)
                else:
                    errors.append("{}: {}".format(n, r.get("error") or "failed"))
                a.ui(lambda i=i: a.notify("{} {}/{}".format(schema.t("editor.move", "Move"), i + 1, len(names))))
            return moved, errors
        a.bg(work, lambda r: self.moved(len(r[0]), r[1], r[0].get(a.current)))

    def move_folder(self, src, dst):
        """! @brief Move or rename a folder: `src` becomes `dst` (POST /api/move_folder)."""
        a = self.app
        c, edit = a.client, a.controls.flush()
        a.notify("{} {}...".format(schema.t("editor.move", "Move"), src))

        def work():
            if edit:
                edit.result()
            # a big folder takes a while: every file in it is moved and read again
            return c.post_any("/api/move_folder", {"folder": src, "new_folder": dst}, timeout=3600)[0]

        def done(r):
            if not schema.reply_ok(r):
                a.notify("{}: {}".format(src, r.get("error") or "failed"), ERR)
                return
            stayed = {s["rel_path"]: s.get("error") for s in r.get("skipped") or []}
            cur = a.current or ""
            if self.picked == src:
                self.picked = r.get("folder") or dst       # still selected when it is listed here (a rename)
            self.moved(r.get("moved", 0), ["{}: {}".format(k, v) for k, v in stayed.items()],
                       dst + cur[len(src):] if cur.startswith(src + "/") and cur not in stayed else None)
        a.bg(work, done)

    def moved(self, n, errors, current):
        """! @brief After a move: say how it went, follow the open file to `current`, list again."""
        a = self.app
        text = schema.t("desktop.moved", "{n} moved", n=n)
        if errors:
            text += ", " + schema.t("desktop.not_moved", "{n} not moved: {error}", n=len(errors), error=errors[0])
        a.notify(text, ERR if errors else OK)
        if a.selected:
            a.set_selection(set())
        if current:
            picked = self.picked
            if a.look.gallery_only and not a.viewing:
                a.current = None          # opening it would cover the gallery
            else:
                a.open_file(current)
            self.picked = picked          # opening a file lets go of the folder; the listing picks it again
        self.load()

    def forget(self):
        """! @brief Another library: no folder, search, scope, tile or thumbnail of the last one."""
        self.folder = self.query = self.last_search = ""
        self.scopes, self.tree, self.view, self.press, self.reorder = {}, {}, "grid", None, None
        self.pick_folder(None)
        dpg.set_value("search_input", "")
        self.wanted.clear()
        self.reset_textures()
        self.show_files([])

    def release(self):
        """! @brief The left button let go: a tile dragged onto another while a scope's
        banner allows it (a manual order) moves there; the loaded files' new order
        goes to the banner's reorder route."""
        press, self.press = self.press, None
        if press:
            dst = self.drop_folder()
            i = self.under_mouse()
            if i is not None and schema.entry_key(self.entries[i]) == schema.entry_key(press):
                if press.get("kind") != layout.DIR:       # let go where it was pressed: a click
                    self.open_clicked(schema.entry_key(press))
            elif dst is not None:
                self.press = press
                self.drop(dst)
                self.press = None
            self.hover = -1               # drawn again without the drop hint
            return
        src, self.drag_from = self.drag_from, None
        if not src or not self.reorder or not dpg.is_item_hovered("gallery_draw"):
            return
        x, y = dpg.get_drawing_mouse_pos()
        i = self.masonry.hit(x, y)
        if i is None or i >= len(self.entries):
            return
        dst = schema.entry_key(self.entries[i])
        if dst == src:
            return
        url, ctx = self.reorder
        order = schema.moved_order([schema.entry_key(e) for e in self.entries], src, dst)
        self.app.post(url, dict(ctx, rel_paths=order), label="reorder", then=lambda r: self.load())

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
        if rel in self.wanted or len(self.wanted) >= THUMB_INFLIGHT \
                or time.time() - self.missing.get(rel, 0) < MISSING_RETRY:
            return
        self.wanted.add(rel)
        a = self.app
        c, v, cw = a.client, a.state.get("thumb_v", ""), max(64, min(320, int(self.masonry.col_w * 1.5)))

        def work():
            # an entry's own thumbnail route (schema.entry_thumb), else the core's
            status, data = c.get_bytes(rel if rel.startswith("/api/") else path_url("/api/thumb/", rel, v=v))
            im = imaging.decode(data, cw) if status == 200 else None
            return imaging.to_texture(im) if im is not None else status

        def done(r):
            if a.client is not c:
                return                    # the last library's picture
            self.wanted.discard(rel)
            if r == 404:
                self.missing[rel] = time.time()
                self.dirty = True
            if isinstance(r, int) or rel in self.tex:
                return
            self.missing.pop(rel, None)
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
        self.missing.clear()
        self.dirty = True

class ExtView:
    """! @brief A module's own desktop code in a tab (extensions.py): drawn once, refreshed
    when the tab shows."""

    def __init__(self, app, build, box):
        self.obj = None
        try:
            self.obj = build(app, box)
        except Exception as e:      # a module's bug shows in its tab, the window lives on
            dpg.add_text("This tab failed to draw: {}".format(e), parent=box, color=(248, 113, 113), wrap=400)

    def refresh(self):
        if self.obj is not None and hasattr(self.obj, "refresh"):
            self.obj.refresh()


class WebOffer:
    """! @brief A pane with no desktop version yet: says so and opens it in the web app,
    on that pane (?tab=<id>, panes.js _syncPaneUrl)."""

    def __init__(self, app, box, param, tab_id):
        dpg.add_text(schema.t("desktop.no_desktop_version", "This tab has no desktop version yet."),
                     parent=box, wrap=300, color=MUTED)
        dpg.add_button(label=schema.t("desktop.open_in_web", "Open it in the web app"), parent=box,
                       callback=lambda: webbrowser.open("{}/?{}={}".format(app.api_url, param, tab_id)))

    def refresh(self):
        pass


class ReviewView:
    """! @brief The Review tab (review_pane.html): each queue with what waits in it - the
    files flagged for deletion, the unconfirmed boxes and the modules' queues
    (host.register_review_queue). Show lists a queue in the gallery, where the arrow keys
    walk it with the editor beside (the flag banner's Delete / Keep, Confirm all)."""

    def __init__(self, app, box):
        self.app, self.box = app, box
        with dpg.group(horizontal=True, parent=box):
            dpg.add_button(label=schema.t("common.refresh", "Refresh"), small=True, callback=self.refresh)
            self.tools = dpg.add_group(horizontal=True)
            self.status = dpg.add_text("", color=MUTED)
        for b in schema.buttons_for(app.module_ui, ("review_actions",), needs=None):
            app.declared_button(b, self.tools)
        self.rows = dpg.add_group(parent=box)

    def refresh(self):
        a = self.app
        if not a.client:
            return

        def done(d):
            if not dpg.does_item_exist(self.rows):
                return
            counts = d.get("counts") or {}
            a.set_review_count(int(d.get("total") or 0))
            dpg.delete_item(self.rows, children_only=True)
            dpg.set_value(self.status, schema.t("desktop.review_pending", "{n} item(s) pending", n=d.get("total") or 0))
            for key, n in counts.items():
                if not n:
                    continue
                with dpg.group(horizontal=True, parent=self.rows):
                    dpg.add_text("{}  ({})".format(schema.t("review.queue.{}.title".format(key),
                                                            key.replace("_", " ").title()), n), color=a.colors["text"])
                    dpg.add_button(label=schema.t("desktop.show_in_gallery", "Show"), small=True,
                                   callback=lambda s, v, u=key: self.show(u))
            if not any(counts.values()):
                dpg.add_text(schema.t("review.nothing", "Nothing to review."), parent=self.rows, color=MUTED)
        a.bg(lambda: a.client.get("/api/review_list", offset=0, limit=1), done, lambda e: None)

    def show(self, queue):
        """! @brief The queue's files in the gallery (up to 5000, as the review modal pages)."""
        a = self.app

        def done(d):
            files = [dict(it, rel_path=it.get("filename")) for it in d.get("items") or []]
            a.gallery.select_tab("tab_gallery")
            a.gallery.show_files(files)
            keys = a.gallery.keys()
            if keys:
                a.open_file(keys[0])
        a.bg(lambda: a.client.get("/api/review_list", queue=queue, offset=0, limit=5000), done)