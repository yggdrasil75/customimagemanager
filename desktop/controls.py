"""! @file
@brief The right pane (templates/partials/controls_pane.html), in the web page's three
parts:
  - the top, the open file's shared fields, shown for every kind of file whichever
    controls tab is open: the file's actions (ext area editor_actions + Move, Delete),
    the flag banner, the modules' strips of the file (ext area editor_fields: tags,
    albums, quality), the description (ext area description_tools) and the fields after
    it (description_fields: the taken date);
  - the controls tabs, the first ("Edit") holding the actions for an image or a video:
    the edit tools (ext area edit_tools: rotate, crop, location...), Confirm all, the
    regions with the region editor, then Actions: the modules' own controls of that place
    (ext area ai_tools);
  - a footer under the tabs: the status line.
Edits save by themselves a moment after the last change (gallery.js triggerAutosave).
Sync is in Settings > Storage (app.py).

Module controls tabs that are declared panels (add_panel place "controls") are drawn
here (panels.py); a pane a module draws with its own page script shows the panel it
declared for the desktop, else offers the web app. Tags are not the core's: a tagging
module, when one is on, declares its own controls panel, drawn here like any other.
"""

import copy

import dearpygui.dearpygui as dpg

from . import layout, panels, schema
from .gallery import ExtView, WebOffer

AUTOSAVE = 1.0             # seconds after the last edit
AMBER = (245, 158, 11)
BLUE = (96, 165, 250)
RED = (248, 113, 113)
MUTED = (140, 146, 158)

class ControlsPane:
    """! @brief The right pane; edits the app's open file (app.current, app.regions)."""

    def __init__(self, app):
        self.app = app
        self._save_seq = 0
        self.pending = None          # the file an unsaved edit belongs to
        self.panel_views = {}
        self.tab_ids = {}            # dpg tab tag -> the controls tab / panel id it shows

    FOOTER = 30               # what the tabs leave under them for the status footer

    def build(self, parent):
        a = self.app
        self.build_folder(parent)
        # the top over the tabs, or beside them under a wide picture (arrange)
        with dpg.group(parent=parent, tag="controls_parts", horizontal_spacing=8):
            self.build_top("controls_parts")
            dpg.add_button(tag="top_splitter", width=-1, height=6)
            with dpg.group(tag="controls_rest"):
                with dpg.tab_bar(tag="controls_tabs", callback=lambda s, v: self.on_tab(v)):
                    with dpg.tab(label="Edit", tag="controls_tab_main"):
                        self.build_editor()
                # the footer, pinned under the tabs (each tab's body leaves FOOTER px for it)
                with dpg.group(horizontal=True, tag="editor_footer"):
                    dpg.add_text("Status:", tag="status_label", color=MUTED)
                    dpg.add_text("Ready.", tag="status_text", color=AMBER)
        a.label("controls_tab_main", "common.edit", "Edit")
        a.label("status_label", "editor.status", "Status:", attr="value")

    def arrange(self, stacked, sizes):
        """! @brief The top and the tabs one over the other, or side by side while the pane is
        under the picture (app.css #editor_region.horizontal #controls_pane)."""
        dpg.configure_item("controls_parts", horizontal=stacked)
        dpg.configure_item("editor_panel", width=sizes["top_w"] if stacked else -1,
                           height=-1 if stacked else sizes["top_h"])
        dpg.configure_item("top_splitter", width=6 if stacked else -1, height=-1 if stacked else 6)

    # -- the selected folder (the gallery's folder view) ------------------------------------
    def build_folder(self, parent):
        """! @brief What shows in place of the file's editor while a folder is selected."""
        a = self.app
        g = a.gallery
        with dpg.child_window(tag="folder_panel", parent=parent, border=False, show=False):
            dpg.add_text("", tag="folder_name", wrap=0)
            dpg.add_text("", tag="folder_info", wrap=0, color=MUTED)
            dpg.add_button(label="Open", tag="btn_folder_open", callback=lambda: g.set_folder(g.picked))
            with dpg.group(horizontal=True, tag="folder_edit"):
                dpg.add_button(label="Move", tag="btn_folder_move", callback=self.move_folder)
                dpg.add_button(label="Rename", tag="btn_folder_rename", callback=self.rename_folder)
            dpg.add_button(label="Move the selected files here", tag="btn_folder_take", show=False,
                           callback=lambda: g.move_files(sorted(a.selected), g.picked))
            dpg.add_button(label="Select its files", tag="btn_folder_select", callback=self.select_folder_files)
            dpg.add_group(tag="folder_tools")           # the modules' buttons that need a folder
            for item, key, en in (("btn_folder_open", "desktop.open_folder", "Open"),
                                  ("btn_folder_move", "editor.move", "Move"),
                                  ("btn_folder_rename", "common.rename", "Rename"),
                                  ("btn_folder_take", "desktop.move_selected_here", "Move the selected files here"),
                                  ("btn_folder_select", "desktop.select_folder_files", "Select its files")):
                a.label(item, key, en)

    def show_folder(self, e):
        """! @brief The controls of folder tile `e` in place of the file's (None: the file's again)."""
        for item in ("editor_panel", "top_splitter", "controls_tabs", "editor_footer"):
            dpg.configure_item(item, show=e is None)
        dpg.configure_item("folder_panel", show=e is not None)
        if e is not None:
            dpg.set_value("folder_name", e["folder"])
            dpg.set_value("folder_info", schema.t("desktop.folder_counts", "{n} files, {total} with subfolders",
                                                  n=e.get("count", 0), total=e.get("total", 0)))
            self.selection_changed()

    def selection_changed(self):
        """! @brief The multi-selection changed: what speaks of it follows (the folder's "Move the
        selected files here", a panel a bulk button opened in this pane: show_panel)."""
        a = self.app
        dpg.configure_item("btn_folder_take", show=bool(a.selected) and a.may("data.move", "write"))
        for view in self.panel_views.values():
            extra = getattr(view, "extra", {})
            if "filenames" in extra:
                extra.pop("filenames")
                if a.selected:
                    extra["filenames"] = sorted(a.selected)
                view.reread()

    def rename_folder(self):
        a, src = self.app, self.app.gallery.picked

        def go(name):
            name = (name or "").strip()
            if "/" in name or "\\" in name:
                a.notify(schema.t("desktop.folder_name_slash", "A folder's name has no slash: use Move."), RED)
            elif name and name != src.rpartition("/")[2]:
                a.gallery.move_folder(src, layout.moved_path(name, layout.parent(src)))
        a.ask(schema.t("desktop.rename_folder", "New name of the folder:"), src.rpartition("/")[2], go)

    def move_folder(self):
        a, src = self.app, self.app.gallery.picked

        def go(into):
            into = (into or "").strip().replace("\\", "/").strip("/")
            if into != layout.parent(src):
                a.gallery.move_folder(src, layout.moved_path(src, into))
        a.ask(schema.t("gallery.move_file_prompt", "Move to folder (blank = top level):"), layout.parent(src), go)

    def select_folder_files(self):
        """! @brief Select every file in the folder and below it: the bulk bar acts on them."""
        a = self.app
        c, path = a.client, a.gallery.picked
        a.bg(lambda: c.get("/api/list_all", folder=path, recursive=1),
             lambda d: a.set_selection(d.get("filenames") or []))

    def show_panel(self, spec, context=None):
        """! @brief Bring a panel placed "controls" forward for a button that opens it, with the
        button's context (the selection: until it changes). @return False when the panel has no
        tab here now (a layout without this pane): it opens as a dialog then."""
        tag = "ctab_" + spec["id"]
        if tag not in self.panel_views or not dpg.get_item_configuration(tag)["show"] \
                or not dpg.get_item_configuration("controls_pane")["show"]:
            return False
        self.app.gallery.pick_folder(None)
        view = self.panel_views[tag]
        view.extra = {k: v for k, v in (context or {}).items() if k != "filename"}
        dpg.set_value("controls_tabs", tag)
        view.reread()
        return True

    def on_tab(self, tab):
        """! @brief A controls tab shown: a declared panel re-reads its views for the open file."""
        alias = dpg.get_item_alias(tab) if isinstance(tab, int) else tab
        view = self.panel_views.get(alias)
        if view is not None:
            view.refresh()

    def file_opened(self):
        """! @brief The open file changed: the strips and the visible panel tab follow it, and
        the tabs the file's kind shows (apply_mode)."""
        for v in getattr(self, "strips", []):
            v.refresh()
        self.apply_mode()
        cur = dpg.get_value("controls_tabs")
        if cur is not None:
            self.on_tab(cur)

    def apply_mode(self):
        """! @brief Show the controls tabs the page would (panes.js applyControlsMode /
        applyMediaModeTabs): a mode tab while the active left tab claims it or the open file
        is of its kind, landing on it; the metadata tabs not then. The layout's Meta "editor"
        shows the Editor only."""
        a = self.app
        modes = schema.controls_modes(a.module_ui)
        claim = None
        if a.left_tab and a.left_tab != "gallery":
            claim = next((t.get("controls_tab") for t in a.module_ui.get("left_tabs", [])
                          if t["id"] == a.left_tab), None)
        entry = a.gallery.entry(a.current) if a.current else None
        kind = (entry or {}).get("kind")
        editor_only = a.look.gallery_only and a.look.layout.get("meta") == "editor"
        landing = None
        for tag, tid in self.tab_ids.items():
            if not dpg.does_item_exist(tag):
                continue
            show = tid == "main" if editor_only else schema.controls_tab_shown(tid, modes, claim, kind)
            dpg.configure_item(tag, show=show)
            rule = modes.get(tid)
            if show and rule and rule["mode"] and landing is None:
                landing = tag
        cur = dpg.get_value("controls_tabs")
        cur = dpg.get_item_alias(cur) if isinstance(cur, int) else cur
        if landing and landing != self._landed:
            dpg.set_value("controls_tabs", landing)       # the mode lands on its tab
            self.on_tab(landing)
        elif cur in self.tab_ids and not dpg.is_item_shown(cur):
            dpg.set_value("controls_tabs", "controls_tab_main")
        self._landed = landing

    _landed = None

    def build_top(self, parent):
        """! @brief The top: what every file has, above the tabs (the page's #editor_panel)."""
        a = self.app
        with dpg.child_window(tag="editor_panel", parent=parent, border=False, height=300):
            # the header: the file's actions (editor_actions), Move, Delete
            # (two rows: a DearPyGui row doesn't wrap as the page's flex-wrap does)
            with dpg.group(horizontal=True):
                dpg.add_button(label="::", tag="controls_grip", small=True)      # drag it: the pane moves (app.drag)
                dpg.add_text("Editor", tag="editor_title")
                dpg.add_button(label="Move", tag="btn_move", small=True, callback=self.move_current)
                dpg.add_button(label="Delete", tag="btn_delete", small=True, callback=self.delete_current)
            dpg.add_group(tag="editor_actions_ext", horizontal=True)
            a.label("editor_title", "editor.editor", "Editor", attr="value")
            a.label("btn_move", "editor.move", "Move")
            a.label("btn_delete", "common.delete", "Delete")
            a.button_theme("btn_delete", "danger")
            with dpg.group(tag="flag_box", show=False):
                dpg.add_text("", tag="flag_banner", color=RED, wrap=0)
                with dpg.group(horizontal=True):
                    dpg.add_button(label="Delete", tag="btn_flag_delete", small=True, callback=self.delete_current)
                    dpg.add_button(label="Keep", tag="btn_flag_keep", small=True, callback=self.keep_current)
            a.label("btn_flag_delete", "common.delete", "Delete")
            a.label("btn_flag_keep", "editor.keep", "Keep")
            a.button_theme("btn_flag_delete", "danger")
            # the modules' fields of the file (editor_fields): the tag box, the albums line,
            # the quality stars
            dpg.add_group(tag="editor_fields")
            with dpg.group(horizontal=True):
                dpg.add_text("Description", tag="desc_label", color=MUTED)
                dpg.add_group(tag="description_tools", horizontal=True)
            a.label("desc_label", "editor.description", "Description", attr="value")
            dpg.add_input_text(tag="meta_desc", multiline=True, height=70, width=-1,
                               callback=lambda: self.changed())
            dpg.add_group(tag="description_fields")      # the modules' fields after it (the taken date)

    def build_editor(self):
        """! @brief The Edit tab: the edit tools, the boxes and the AI tooling."""
        a = self.app
        with dpg.child_window(tag="editor_tools", border=False, height=-self.FOOTER):
            # (Confirm all on a row of its own: a DearPyGui row doesn't wrap)
            dpg.add_group(tag="edit_tools", horizontal=True)
            dpg.add_button(label="Confirm all", tag="btn_confirm_all", small=True, callback=self.confirm_all)
            a.label("btn_confirm_all", "editor.confirm_all", "Confirm all")
            a.button_theme("btn_confirm_all", "warn")
            dpg.add_group(tag="regions_list")
            with dpg.group(tag="region_editor", show=False):
                dpg.add_text("", tag="region_editor_name", color=BLUE)
                with dpg.group(horizontal=True):
                    dpg.add_input_text(tag="region_name", hint="name, e.g. Jill", width=150,
                                       callback=lambda s, v: self.region_field("class_name", v))
                    dpg.add_input_text(tag="region_type", hint="type", width=110,
                                       callback=lambda s, v: self.region_field("type", v))
                dpg.add_group(tag="region_tag_list", horizontal=True)
                dpg.add_input_text(tag="region_tag_add_input", hint="add region tag(s)", width=-1, on_enter=True,
                                   callback=lambda s, v: self.add_region_tags(v))
                dpg.add_input_text(tag="region_desc", multiline=True, height=50, width=-1, hint="region description",
                                   callback=lambda s, v: self.region_field("region_description", v))
            a.label("region_name", "editor.e_g_jill", "e.g. jill", attr="hint")
            a.label("region_type", "editor.type_2", "type...", attr="hint")
            a.label("region_tag_add_input", "editor.add_region_tag_s_comma", "Add region tag(s), comma-separated",
                    attr="hint")
            a.label("region_desc", "editor.region_description", "Region Description", attr="hint")
            # Actions (controls_pane.html): the modules' own controls of the area (ai_tools)
            dpg.add_separator()
            with dpg.group(tag="ai_tooling"):
                dpg.add_text("Actions", tag="ai_tooling_title")
                a.label("ai_tooling_title", "editor.actions_title", "Actions", attr="value")
                dpg.add_group(tag="ext_ai_tools")

    # -- what the modules declare -------------------------------------------------------
    def declared(self):
        a = self.app
        self.strips = []
        for area, holder in (("editor_actions", "editor_actions_ext"), ("description_tools", "description_tools"),
                             ("edit_tools", "edit_tools")):
            dpg.delete_item(holder, children_only=True)
            for b in schema.buttons_for(a.module_ui, (area,), needs="file"):
                a.declared_button(b, holder)
            self.strips += panels.build_strips(a, area, holder)
        for area in ("editor_fields", "description_fields"):
            dpg.delete_item(area, children_only=True)
            self.strips += panels.build_strips(a, area, area)
        # the modules' AI tools: a full-width button each in its variant's colour (the page's
        # "block" size for the ai_tools area), and their strips (the rating's stars)
        dpg.delete_item("ext_ai_tools", children_only=True)
        for b in schema.buttons_for(a.module_ui, ("ai_tools",), needs="file"):
            a.declared_button(b, "ext_ai_tools", block=True)
        self.strips += panels.build_strips(a, "ai_tools", "ext_ai_tools")
        # no heading over nothing (app.css #actions_section)
        dpg.configure_item("ai_tooling", show=a.may("ai_tooling") and bool(dpg.get_item_children("ext_ai_tools", 1)))
        dpg.configure_item("btn_move", show=a.may("data.move", "write"))
        dpg.configure_item("folder_edit", show=a.may("data.move", "write"))
        dpg.delete_item("folder_tools", children_only=True)
        for b in schema.buttons_for(a.module_ui, ("gallery_tools", "gallery_bulk"), needs="folder"):
            a.declared_button(b, "folder_tools")
        dpg.configure_item("btn_delete", show=a.may("data.delete", "write"))
        # module controls tabs: declared panels, a module's own desktop code, else an offer
        # of the web app; which of them shows follows the open file (apply_mode)
        for t in list(dpg.get_item_children("controls_tabs", 1) or []):
            if dpg.get_item_alias(t) not in ("controls_tab_main",) and dpg.get_item_type(t).endswith("mvTab"):
                dpg.delete_item(t)
        self.panel_views, self.tab_ids, self._landed = {}, {"controls_tab_main": "main"}, None
        covered = {c["id"] for c in a.module_ui.get("custom_ui", []) if c.get("desktop")}
        for t in a.module_ui.get("controls_tabs", []):
            if t["id"] in covered or schema.panel(a.module_ui, t["id"]) or not a.may(t.get("feature")):
                continue
            tag = "ctab_" + t["id"]
            with dpg.tab(label=schema.plain(t.get("label") or t["id"]), parent="controls_tabs", tag=tag):
                with dpg.child_window(border=False, height=-self.FOOTER) as box:
                    pass
            self.tab_ids[tag] = t["id"]
            if a.ext.has_controls(t["id"]):
                self.panel_views[tag] = ExtView(a, a.ext.controls[t["id"]][1], box)
            else:
                self.panel_views[tag] = WebOffer(a, box, "tab", "gallery")
        for spec in schema.panels_at(a.module_ui, "controls"):
            if not a.may(spec.get("feature")):
                continue
            tag = "ctab_" + spec["id"]
            with dpg.tab(label=schema.plain(spec.get("title") or spec["id"]), parent="controls_tabs", tag=tag):
                with dpg.child_window(border=False, height=-self.FOOTER) as box:
                    pass
            self.tab_ids[tag] = spec["id"]
            self.panel_views[tag] = panels.PanelView(a, spec, box, with_file=True, width=300)
        a.order_tabs("controls_tabs")
        self.apply_mode()

    # -- the open file ----------------------------------------------------------------------
    def clear_fields(self, locked=True):
        """! @brief The fields stop holding what they held: an edit not saved by now is gone.
        @param locked  no typing until the open file's metadata is in."""
        self.filled += 1
        self.pending = None
        dpg.set_value("meta_desc", "")
        dpg.configure_item("meta_desc", readonly=locked)

    def load(self, meta):
        """! @brief Show a file's metadata (after /api/metadata read)."""
        a = self.app
        self.clear_fields(locked=bool(a.current) and a.meta_for != a.current)
        dpg.set_value("meta_desc", meta.get("description") or "")
        flag = meta.get("flag")
        flagged = bool(flag) and (not isinstance(flag, dict) or flag.get("delete", True))
        dpg.configure_item("flag_box", show=flagged)
        if flagged:
            reason = (flag or {}).get("reason") if isinstance(flag, dict) else ""
            dpg.set_value("flag_banner", schema.t("editor.ai_suggests_deletion", "AI suggests deletion")
                          + (": " + str(reason) if reason else ""))
        self.render_regions()
        self.close_region_editor()
        dpg.set_value("status_text", schema.t("editor.ready", "Ready."))
        a.viewer.redraw()

    def delete_current(self):
        a = self.app
        key = a.current
        if not key:
            return

        def go():
            a.post("/api/delete", {"filename": key}, label="delete", then=lambda r: a.after_delete(key))
        a.confirm("Delete {}? (Where the server keeps a trash, it goes there.)".format(key), go)

    def move_current(self):
        """! @brief Move the open file to another folder (gallery.js moveCurrentFile)."""
        a = self.app
        key = a.current
        if not key:
            return
        cur = "/".join(key.split("/")[:-1])

        def go(folder):
            a.post("/api/move", {"filename": key, "new_folder": folder}, label=schema.t("editor.move", "Move"),
                   then=lambda r: a.after_delete(key))
        a.ask(schema.t("gallery.move_file_prompt", "Move to folder (blank = top level):"), cur, go)

    def confirm_all(self):
        """! @brief Confirm every box of the open file (editor.js confirmAllRegions)."""
        if not self.ready():
            return
        a = self.app
        n = sum(1 for r in a.regions if r.get("confirmed") is False)
        if not n:
            dpg.set_value("status_text", schema.t("editor.no_unconfirmed", "No unconfirmed boxes."))
            return
        for r in a.regions:
            r["confirmed"] = True
        self.render_regions()
        a.viewer.redraw()
        self.changed()
        dpg.set_value("status_text", schema.tn("editor.confirmed_boxes", n, "Confirmed 1 box.",
                                               "Confirmed {n} boxes."))

    def keep_current(self):
        """! @brief Keep a file the AI flagged for deletion (review.js clearCurrentFlag)."""
        a = self.app
        key = a.current
        if not key:
            return
        a.post("/api/flag", {"filename": key, "delete": False, "reason": ""}, label=schema.t("editor.keep", "Keep"),
               then=lambda r: (dpg.configure_item("flag_box", show=False), a.review_count()))

    def ready(self):
        """! @brief True once the open file's metadata is in: an edit before that would be
        overwritten by it, or (saved first) would replace the description and regions the
        file has."""
        if self.app.current and self.app.meta_for == self.app.current:
            return True
        dpg.set_value("status_text", "loading the file..." if self.app.current else "open a file first")
        return False

    # -- regions --------------------------------------------------------------------------------
    def render_regions(self):
        a = self.app
        dpg.delete_item("regions_list", children_only=True)
        for i, b in enumerate(a.regions):
            conf = b.get("confirmed") is not False
            with dpg.group(horizontal=True, parent="regions_list"):
                dpg.add_selectable(label="{:>2} {}".format(i + 1, b.get("class_name") or "region"), width=170,
                                   default_value=i == a.region_idx, callback=lambda s, _, u=i: self.select_region(u))
                tags = b.get("region_tags") or []
                if tags:
                    dpg.add_text("{}t".format(len(tags)), color=MUTED)
                if b.get("debug"):
                    dpg.add_text("debug", color=MUTED)
                elif conf:
                    dpg.add_text("ok", color=BLUE)
                else:
                    dpg.add_button(label="confirm", small=True, callback=lambda s, _, u=i: self.confirm_region(u))
                dpg.add_button(label="x", small=True, callback=lambda s, _, u=i: self.delete_region(u))
        dpg.configure_item("regions_list", show=bool(a.regions))

    def select_region(self, i):
        a = self.app
        a.region_idx = i
        b = a.regions[i]
        dpg.configure_item("region_editor", show=True)
        dpg.set_value("region_editor_name", "Region {}".format(i + 1))
        dpg.set_value("region_name", b.get("class_name") or "")
        dpg.set_value("region_type", b.get("type") or "")
        dpg.set_value("region_desc", b.get("region_description") or "")
        self.render_region_tags()
        self.render_regions()
        a.viewer.redraw()

    def close_region_editor(self):
        self.app.region_idx = -1
        dpg.configure_item("region_editor", show=False)

    def region_field(self, key, value):
        if not self.ready():
            return
        a = self.app
        if 0 <= a.region_idx < len(a.regions):
            a.regions[a.region_idx][key] = value if key != "class_name" else (value.strip() or "region")
            if key == "class_name":
                self.render_regions()
            a.viewer.redraw()
            self.changed()

    def render_region_tags(self):
        a = self.app
        dpg.delete_item("region_tag_list", children_only=True)
        if not 0 <= a.region_idx < len(a.regions):
            return
        for j, (name, ok) in enumerate(layout.tag_list(a.regions[a.region_idx].get("region_tags"))):
            dpg.add_button(label=("? " if not ok else "") + name + "  x", small=True, parent="region_tag_list",
                           callback=lambda s, _, u=j: self.remove_region_tag(u))

    def add_region_tags(self, text):
        if not self.ready():
            return
        a = self.app
        if not 0 <= a.region_idx < len(a.regions):
            return
        b = a.regions[a.region_idx]
        pairs = layout.tag_list(b.get("region_tags"))
        have = {n for n, _ in pairs}
        pairs += [(t, True) for t in schema.parse_tags(text) if t not in have]
        b["region_tags"] = layout.stored_tags(pairs)
        dpg.set_value("region_tag_add_input", "")
        self.render_region_tags()
        self.render_regions()
        self.changed()

    def remove_region_tag(self, j):
        if not self.ready():
            return
        a = self.app
        b = a.regions[a.region_idx]
        pairs = layout.tag_list(b.get("region_tags"))
        del pairs[j]
        b["region_tags"] = layout.stored_tags(pairs)
        self.render_region_tags()
        self.changed()

    def confirm_region(self, i):
        if not self.ready():
            return
        self.app.regions[i]["confirmed"] = True
        self.render_regions()
        self.app.viewer.redraw()
        self.changed()

    def delete_region(self, i):
        if not self.ready():
            return
        a = self.app
        del a.regions[i]
        if a.region_idx == i:
            self.close_region_editor()
        elif a.region_idx > i:
            a.region_idx -= 1
        self.render_regions()
        a.viewer.redraw()
        self.changed()

    # -- an action's result ---------------------------------------------------------------
    def apply_ai(self, d):
        """! @brief Merge an AI / module result into the open file (ai_tools.js applyAiResult)."""
        if not self.ready():
            return
        a = self.app
        if d.get("regions"):
            a.regions += d["regions"]
            self.render_regions()
            a.viewer.redraw()
        if d.get("description"):
            cur = (dpg.get_value("meta_desc") or "").strip()
            dpg.set_value("meta_desc", (cur + "\n\n" if cur else "") + d["description"])
        if d.get("regions") or d.get("description"):
            self.changed()
        # what a module wrote to the file itself (tags, ...) shows in its own panels
        self.file_opened()

    # -- saving -----------------------------------------------------------------------------------
    def changed(self):
        """! @brief An edit: save a moment after the last one (gallery.js triggerAutosave)."""
        if not self.ready():
            return
        a = self.app
        if not a.current:
            return
        self.pending = a.current
        self._save_seq += 1
        mine = self._save_seq
        dpg.set_value("save_indicator", "unsaved")
        a.after(AUTOSAVE, lambda: mine == self._save_seq and self.save())

    def save(self):
        """! @brief Write the open file's description and regions now."""
        a = self.app
        if not self.pending or self.pending != a.current or not a.client:
            return
        c, before, filled = a.client, self.saving, self.filled
        key, self.pending = self.pending, None
        payload = {"action": "write", "filename": key,
                   "description": dpg.get_value("meta_desc") or "", "regions": copy.deepcopy(a.regions)}
        dpg.set_value("save_indicator", "saving...")

        def work():
            if before:
                before.result()
            return c.post("/api/metadata", payload)

        def done(r):
            if not schema.reply_ok(r):
                lost(r.get("error") or "")
                return
            if a.current == key and not self.pending:
                dpg.set_value("save_indicator", "saved")
            a.gallery.update_entry(key, description=payload["description"])

        def lost(why):
            """! @brief The save failed: the edit waits for the next one while the fields hold it."""
            if self.filled == filled:
                self.pending = key
            if a.current == key:
                dpg.set_value("save_indicator", "save failed: " + str(why))
            a.notify("{} {}".format(schema.t("editor.save_failed", "Not saved: {file}", file=key), why), RED)

        def failed(e):
            lost(e)
            a.fail(e)
        self.saving = a.bg(work, done, failed)

    ## @property saving  The last save's future: the next save, and whatever reads or changes
    #  the file, waits for it.
    saving = None
    ## @property filled  Counts what the fields held: a failed save is kept only for the same.
    filled = 0

    def store_ai(self, key, d):
        """! @brief Store a result's regions and description to the file it was made for, when the
        fields hold another one by now (ai_tools.js storeAiResult)."""
        a = self.app
        if not (d.get("regions") or d.get("description")):
            return
        c, before = a.client, self.flush()

        def work():
            if before:
                before.result()
            cur = c.post("/api/metadata", {"action": "read", "filename": key})
            if not schema.reply_ok(cur):
                return cur
            meta = cur.get("metadata") or {}
            texts = [(meta.get("description") or "").strip(), d.get("description") or ""]
            return c.post("/api/metadata", {
                "action": "write", "filename": key, "regions": (meta.get("regions") or []) + (d.get("regions") or []),
                "description": "\n\n".join(t for t in texts if t) if texts[1] else meta.get("description") or ""})

        def done(r):
            if schema.reply_ok(r):
                a.notify(schema.t("editor.result_stored", "Result saved to {file}.", file=key), BLUE)
                if a.current == key:
                    a.reopen()
            else:
                a.notify("{} {}".format(schema.t("editor.save_failed", "Not saved: {file}", file=key),
                                        r.get("error") or ""), RED)
        self.saving = a.bg(work, done)

    def flush(self):
        """! @brief Save an unsaved edit at once (before another file opens).
        @return the last save's future, to wait for on a worker, or None."""
        if self.pending:
            self._save_seq += 1
            self.save()
        return self.saving