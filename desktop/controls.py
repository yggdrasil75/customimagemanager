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
    regions with the region editor, the AI picker and the modules' AI tools (ext area
    ai_tools);
  - a footer under the tabs: the status line.
Edits save by themselves a moment after the last change (gallery.js triggerAutosave).
Sync is in Settings > Storage (app.py).

Module controls tabs that are declared panels (add_panel place "controls") are drawn
here (panels.py); a pane a module draws with its own page script shows the panel it
declared for the desktop, else offers the web app. Tags are not the core's: a tagging
module, when one is on, declares its own controls panel, drawn here like any other.
"""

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
        self.ai_groups = []
        self._save_seq = 0
        self.pending = None          # the file an unsaved edit belongs to
        self.panel_views = {}
        self.tab_ids = {}            # dpg tab tag -> the controls tab / panel id it shows

    TOP_HEIGHT = 300          # the top's height; it scrolls inside
    FOOTER = 30               # what the tabs leave under them for the status footer

    def build(self, parent):
        a = self.app
        self.build_top(parent)
        with dpg.tab_bar(tag="controls_tabs", parent=parent, callback=lambda s, v: self.on_tab(v)):
            with dpg.tab(label="Edit", tag="controls_tab_main"):
                self.build_editor()
        a.label("controls_tab_main", "common.edit", "Edit")
        # the footer, pinned under the tabs (each tab's body leaves FOOTER px for it)
        with dpg.group(horizontal=True, parent=parent, tag="editor_footer"):
            dpg.add_text("Status:", tag="status_label", color=MUTED)
            dpg.add_text("Ready.", tag="status_text", color=AMBER)
        a.label("status_label", "editor.status", "Status:", attr="value")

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
        with dpg.child_window(tag="editor_panel", parent=parent, border=False, height=self.TOP_HEIGHT):
            # the header: the file's actions (editor_actions), Move, Delete
            # (two rows: a DearPyGui row doesn't wrap as the page's flex-wrap does)
            with dpg.group(horizontal=True):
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
            # AI Tooling (controls_pane.html): the picker and the modules' AI tools
            dpg.add_separator()
            with dpg.group(tag="ai_tooling"):
                dpg.add_text("AI Tooling", tag="ai_tooling_title")
                a.label("ai_tooling_title", "editor.ai_tooling", "AI Tooling", attr="value")
                with dpg.group(tag="ai_picker"):
                    with dpg.table(header_row=False, policy=dpg.mvTable_SizingStretchSame, tag="ai_picker_row"):
                        dpg.add_table_column()
                        dpg.add_table_column()
                        with dpg.table_row():
                            dpg.add_combo(tag="ai_group", items=[], width=-1,
                                          callback=lambda s, v: self.ai_group_changed(v))
                            dpg.add_combo(tag="ai_action", items=[], width=-1)
                    dpg.add_button(label="Run on this file", tag="btn_ai_run", width=-1, height=28,
                                   callback=self.run_ai)
                a.label("btn_ai_run", "editor.run_on_this_image", "Run on this file")
                a.button_theme("btn_ai_run", "run")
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
        dpg.configure_item("ai_tooling", show=a.may("ai_tooling"))
        dpg.configure_item("btn_move", show=a.may("data.move", "write"))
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
        self.apply_mode()
        a.bg(lambda: a.client.get("/api/ai/actions"), self.set_ai_groups, lambda e: None)

    def set_ai_groups(self, d):
        self.ai_groups = d.get("groups", []) if d.get("success", True) else []
        labels = [schema.plain(g.get("label") or g["target"]) for g in self.ai_groups]
        dpg.configure_item("ai_group", items=labels, default_value=labels[0] if labels else "")
        dpg.configure_item("ai_picker", show=bool(labels))
        if labels:
            self.ai_group_changed(labels[0])

    def ai_group_changed(self, label):
        g = next((g for g in self.ai_groups if schema.plain(g.get("label") or g["target"]) == label), {})
        acts = [schema.plain(x.get("label") or x["id"]) for x in g.get("actions", [])]
        dpg.configure_item("ai_action", items=acts, default_value=acts[0] if acts else "")
        dpg.configure_item("ai_action", show=len(acts) > 1)     # the page hides a lone action

    # -- the open file ----------------------------------------------------------------------
    def load(self, meta):
        """! @brief Show a file's metadata (after /api/metadata read)."""
        a = self.app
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

    # -- AI picker ------------------------------------------------------------------------------
    def run_ai(self):
        a = self.app
        g = next((g for g in self.ai_groups if schema.plain(g.get("label") or g["target"]) == dpg.get_value("ai_group")),
                 {})
        act = next((x for x in g.get("actions", []) if schema.plain(x.get("label") or x["id"]) == dpg.get_value("ai_action")),
                   None)
        if not a.current or not act:
            return
        key = a.current
        dpg.configure_item("btn_ai_run", label="...", enabled=False)
        dpg.set_value("status_text", "running " + (act.get("label") or act["id"]))

        def done(d):
            dpg.configure_item("btn_ai_run", label=schema.t("editor.run_on_this_image", "Run on this file"),
                               enabled=True)
            if not d.get("success"):
                dpg.set_value("status_text", "failed: " + str(d.get("error") or ""))
                return
            if a.current == key:
                self.apply_ai(d)
            dpg.set_value("status_text", d.get("note") or "done")

        def failed(e):
            dpg.configure_item("btn_ai_run", label=schema.t("editor.run_on_this_image", "Run on this file"),
                               enabled=True)
            a.fail(e)
        a.bg(lambda: a.client.post("/api/ai/run", {"filename": key, "action": act["id"]}), done, failed)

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
        if not self.pending or self.pending != a.current:
            self.pending = None
            return
        key, self.pending = self.pending, None
        payload = {"action": "write", "filename": key,
                   "description": dpg.get_value("meta_desc") or "", "regions": a.regions}
        dpg.set_value("save_indicator", "saving...")

        def done(r):
            ok = schema.reply_ok(r)
            dpg.set_value("save_indicator", "saved" if ok else "save failed: " + str(r.get("error") or ""))
            if ok:
                a.gallery.update_entry(key, description=payload["description"])
        a.bg(lambda: a.client.post("/api/metadata", payload), done)

    def flush(self):
        """! @brief Save an unsaved edit at once (before another file opens)."""
        if self.pending:
            self._save_seq += 1
            self.save()