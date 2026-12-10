"""! @file
@brief The right pane (templates/partials/controls_pane.html): the controls tabs,
the first being the editor of the open file, in the web page's order: the file's
actions (ext area editor_actions + Delete), its albums, the flag banner, the
regions with the region editor, tags (unconfirmed ones to confirm), the
description (ext area description_tools), the AI picker, the modules' AI tools
(ext area ai_tools), Reconcile and the status line. Edits save by themselves a
moment after the last change (gallery.js triggerAutosave).

Module controls tabs that are declared panels (add_panel place "controls") are drawn
here (panels.py); a pane a module draws with its own page script shows the panel it
declared for the desktop, else offers the web app.
"""

import webbrowser

import dearpygui.dearpygui as dpg

from . import layout, panels, schema

AUTOSAVE = 1.0             # seconds after the last edit
AMBER = (245, 158, 11)
BLUE = (96, 165, 250)
RED = (248, 113, 113)
MUTED = (140, 146, 158)


class ControlsPane:
    """! @brief The right pane; edits the app's open file (app.current, app.regions, app.tags)."""

    def __init__(self, app):
        self.app = app
        self.ai_groups = []
        self._save_seq = 0
        self.pending = None          # the file an unsaved edit belongs to

    def build(self, parent):
        with dpg.tab_bar(tag="controls_tabs", parent=parent, callback=lambda s, v: self.on_tab(v)):
            with dpg.tab(label="Editor", tag="controls_tab_main"):
                self.build_editor()

    def on_tab(self, tab):
        """! @brief A controls tab shown: a declared panel re-reads its views for the open file."""
        alias = dpg.get_item_alias(tab) if isinstance(tab, int) else tab
        view = getattr(self, "panel_views", {}).get(alias)
        if view is not None:
            view.refresh()

    def file_opened(self):
        """! @brief The open file changed: the strips and the visible panel tab follow it."""
        for v in getattr(self, "strips", []):
            v.refresh()
        cur = dpg.get_value("controls_tabs")
        if cur is not None:
            self.on_tab(cur)

    def build_editor(self):
        a = self.app
        with dpg.child_window(tag="editor_panel", border=False):
            with dpg.group(tag="editor_actions", horizontal=True):
                dpg.add_group(tag="editor_actions_ext", horizontal=True)
                dpg.add_button(label="Delete", tag="btn_delete", callback=self.delete_current)
            with dpg.group(horizontal=True):
                dpg.add_text("Albums", color=MUTED)
                dpg.add_combo(tag="album_pick", items=[], width=140)
                dpg.add_button(label="Add", tag="btn_add_to_album", callback=self.add_to_album)
            dpg.add_group(tag="album_chips", horizontal=True)
            dpg.add_text("", tag="flag_banner", color=RED, wrap=0, show=False)
            dpg.add_text("Regions", color=MUTED)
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
            with dpg.group(horizontal=True):
                dpg.add_text("Tags", color=MUTED)
                dpg.add_text("", tag="tag_count", color=MUTED)
                dpg.add_button(label="Confirm all", tag="btn_confirm_all_tags", small=True, show=False,
                               callback=self.confirm_all_tags)
            dpg.add_group(tag="tag_list")
            dpg.add_input_text(tag="tag_add_input", hint="add tag(s), comma separated", width=-1, on_enter=True,
                               callback=lambda s, v: self.add_tags(v))
            with dpg.group(horizontal=True):
                dpg.add_text("Description", color=MUTED)
                dpg.add_group(tag="description_tools", horizontal=True)
            dpg.add_input_text(tag="meta_desc", multiline=True, height=90, width=-1,
                               callback=lambda: self.changed())
            dpg.add_separator()
            dpg.add_text("AI tools", color=MUTED)
            with dpg.group(tag="ai_picker", horizontal=True):
                dpg.add_combo(tag="ai_group", items=[], width=110, callback=lambda s, v: self.ai_group_changed(v))
                dpg.add_combo(tag="ai_action", items=[], width=150)
                dpg.add_button(label="Run", tag="btn_ai_run", callback=self.run_ai)
            dpg.add_group(tag="ext_ai_tools")
            dpg.add_button(label="Reconcile library", tag="btn_reconcile", small=True,
                           callback=lambda: a.post("/api/reconcile", {}, label="reconcile"))
            with dpg.group(horizontal=True):
                dpg.add_text("Status:", color=MUTED)
                dpg.add_text("Ready", tag="status_text")

    # -- what the modules declare -------------------------------------------------------
    def declared(self):
        a = self.app
        self.strips = []
        for area, holder in (("editor_actions", "editor_actions_ext"), ("description_tools", "description_tools")):
            dpg.delete_item(holder, children_only=True)
            for b in schema.buttons_for(a.module_ui, (area,), needs="file"):
                a.declared_button(b, holder)
            self.strips += panels.build_strips(a, area, holder)
        dpg.delete_item("ext_ai_tools", children_only=True)
        for b in schema.buttons_for(a.module_ui, ("ai_tools",), needs="file"):
            with dpg.group(horizontal=True, parent="ext_ai_tools"):
                a.declared_button(b, dpg.last_container())
        # module controls tabs: declared panels drawn here; a pane a module draws with its
        # own page script shows its desktop panel (register_controls_pane(desktop=)), else
        # offers the web app
        for t in list(dpg.get_item_children("controls_tabs", 1) or []):
            if dpg.get_item_alias(t) not in ("controls_tab_main",) and dpg.get_item_type(t).endswith("mvTab"):
                dpg.delete_item(t)
        self.panel_views = {}
        covered = {c["id"] for c in a.module_ui.get("custom_ui", []) if c.get("desktop")}
        for t in a.module_ui.get("controls_tabs", []):
            if t["id"] in covered or schema.panel(a.module_ui, t["id"]):
                continue
            with dpg.tab(label=schema.plain(t.get("label") or t["id"]), parent="controls_tabs"):
                dpg.add_text("This tab has no desktop version yet.", wrap=300, color=MUTED)
                dpg.add_button(label="Open it in the web app", callback=lambda: webbrowser.open(a.api_url))
        for spec in schema.panels_at(a.module_ui, "controls"):
            tag = "ctab_" + spec["id"]
            with dpg.tab(label=schema.plain(spec.get("title") or spec["id"]), parent="controls_tabs", tag=tag):
                with dpg.child_window(border=False) as box:
                    pass
            self.panel_views[tag] = panels.PanelView(a, spec, box, with_file=True, width=300)
        dpg.configure_item("album_pick", items=[x["name"] for x in a.albums])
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

    # -- the open file ----------------------------------------------------------------------
    def load(self, meta):
        """! @brief Show a file's metadata (after /api/metadata read)."""
        a = self.app
        dpg.set_value("meta_desc", meta.get("description") or "")
        flag = meta.get("flag")
        dpg.configure_item("flag_banner", show=bool(flag))
        if flag:
            dpg.set_value("flag_banner", "Flagged: " + str((flag or {}).get("reason") or "for deletion"))
        self.refresh_albums()
        self.render_tags()
        self.render_regions()
        self.close_region_editor()
        dpg.set_value("status_text", "Ready")
        a.viewer.redraw()

    def refresh_albums(self):
        """! @brief The open file's album chips and the picker's albums (albums.js: /api/albums/of)."""
        a = self.app
        key = a.current
        if not key:
            return

        def done(d):
            if a.current == key and d.get("success", True):
                self.render_albums(d.get("albums") or [])
                dpg.configure_item("album_pick", items=d.get("all") or [])
        a.bg(lambda: a.client.post("/api/albums/of", {"filename": key}), done, lambda e: None)

    def render_albums(self, names):
        dpg.delete_item("album_chips", children_only=True)
        for n in names:
            dpg.add_button(label=n + "  x", small=True, parent="album_chips",
                           callback=lambda s, _, u=n: self.remove_from_album(u))

    def add_to_album(self):
        a, name = self.app, dpg.get_value("album_pick")
        if a.current and name:
            a.post("/api/albums/add", {"album": name, "files": [a.current]}, label="add to album",
                   then=lambda r: self.refresh_albums())

    def remove_from_album(self, name):
        a = self.app
        if a.current:
            a.post("/api/albums/remove", {"album": name, "files": [a.current]}, label="remove from album",
                   then=lambda r: self.refresh_albums())

    def delete_current(self):
        a = self.app
        key = a.current
        if not key:
            return

        def go():
            a.post("/api/delete", {"filename": key}, label="delete", then=lambda r: a.after_delete(key))
        a.confirm("Delete {}? (Where the server keeps a trash, it goes there.)".format(key), go)

    def ready(self):
        """! @brief True once the open file's metadata is in: an edit before that would be
        overwritten by it, or (saved first) would replace the tags the file has."""
        if self.app.current and "tags" in self.app.meta:
            return True
        dpg.set_value("status_text", "loading the file..." if self.app.current else "open a file first")
        return False

    # -- tags ---------------------------------------------------------------------------------
    def render_tags(self):
        a = self.app
        dpg.delete_item("tag_list", children_only=True)
        row = None
        for i, (name, ok) in enumerate(a.tags):
            if i % 3 == 0:
                row = dpg.add_group(horizontal=True, parent="tag_list")
            if not ok:
                dpg.add_button(label="? " + name, small=True, parent=row,
                               callback=lambda s, _, u=i: self.confirm_tag(u))
                dpg.bind_item_theme(dpg.last_item(), a.theme_amber)
            else:
                dpg.add_button(label=name, small=True, parent=row, enabled=False)
            dpg.add_button(label="x", small=True, parent=row, callback=lambda s, _, u=i: self.remove_tag(u))
        unconf = sum(1 for _, ok in a.tags if not ok)
        dpg.set_value("tag_count", "{}{}".format(len(a.tags), " ({} to confirm)".format(unconf) if unconf else ""))
        dpg.configure_item("btn_confirm_all_tags", show=unconf > 0)

    def add_tags(self, text):
        if not self.ready():
            return
        a = self.app
        have = {n for n, _ in a.tags}
        for t in schema.parse_tags(text):
            if t not in have:
                a.tags.append((t, True))
        dpg.set_value("tag_add_input", "")
        self.render_tags()
        self.changed()

    def confirm_tag(self, i):
        if not self.ready():
            return
        a = self.app
        a.tags[i] = (a.tags[i][0], True)
        self.render_tags()
        self.changed()

    def confirm_all_tags(self):
        if not self.ready():
            return
        a = self.app
        a.tags = [(n, True) for n, _ in a.tags]
        self.render_tags()
        self.changed()

    def remove_tag(self, i):
        if not self.ready():
            return
        del self.app.tags[i]
        self.render_tags()
        self.changed()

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
        if not a.regions:
            dpg.add_text("none", parent="regions_list", color=MUTED)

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
            dpg.configure_item("btn_ai_run", label="Run", enabled=True)
            if not d.get("success"):
                dpg.set_value("status_text", "failed: " + str(d.get("error") or ""))
                return
            if a.current == key:
                self.apply_ai(d)
            dpg.set_value("status_text", d.get("note") or "done")

        def failed(e):
            dpg.configure_item("btn_ai_run", label="Run", enabled=True)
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
        if d.get("tags"):
            have = {n for n, _ in a.tags}
            a.tags += [p for p in layout.tag_list(d["tags"]) if p[0] not in have]
            self.render_tags()
        if d.get("description"):
            cur = (dpg.get_value("meta_desc") or "").strip()
            dpg.set_value("meta_desc", (cur + "\n\n" if cur else "") + d["description"])
        if d.get("regions") or d.get("tags") or d.get("description"):
            self.changed()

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
        """! @brief Write the open file's tags, description and regions now."""
        a = self.app
        if not self.pending or self.pending != a.current:
            self.pending = None
            return
        key, self.pending = self.pending, None
        payload = {"action": "write", "filename": key, "tags": layout.stored_tags(a.tags),
                   "description": dpg.get_value("meta_desc") or "", "regions": a.regions}
        dpg.set_value("save_indicator", "saving...")

        def done(r):
            ok = schema.reply_ok(r)
            dpg.set_value("save_indicator", "saved" if ok else "save failed: " + str(r.get("error") or ""))
            if ok:
                a.gallery.update_entry(key, tags=payload["tags"], description=payload["description"])
        a.bg(lambda: a.client.post("/api/metadata", payload), done)

    def flush(self):
        """! @brief Save an unsaved edit at once (before another file opens)."""
        if self.pending:
            self._save_seq += 1
            self.save()