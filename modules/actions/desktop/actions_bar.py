"""! @file
@brief The actions in the desktop window (the page's actions.js): the user's starred actions
as one-click buttons, then a picker (group -> action -> Run, a star to keep the picked one
as a favorite). Two bars: the editor's Edit tab (the open file) and the bulk bar's More (the
selection). Every action is a declared button's spec, so
app.declared_button / app.run_button run it like any declared button (the same body,
confirm, reply handling and job following). The module's client service "action_picker"
names the list route and the per-user setting a star is saved in (through
/api/user/settings); without it (no permission) nothing is drawn.
"""

import dearpygui.dearpygui as dpg

from desktop import layout, schema

## @brief How wide a row of favorites gets (a DearPyGui row does not wrap): what the
#  narrowest editor pane shows.
ROW_W = layout.MIN_RIGHT - 40


class Actions:
    """! @brief The list (one fetch for every bar) and the bars drawing it."""

    def __init__(self, app):
        self.app = app
        self.data = {"groups": [], "actions": [], "starred": [], "can_star": False}
        self.bars = []

    def service(self):
        return schema.client_service(self.app.module_ui or {}, "action_picker")

    def bar(self, scope, parent):
        """! @brief A bar for `scope` ("file" / "selection") drawn into a group of its own in `parent`."""
        self.bars = [b for b in self.bars if dpg.does_item_exist(b.holder)]
        b = Bar(self, scope, dpg.add_group(parent=parent))
        self.bars.append(b)
        b.draw()
        return b

    def reload(self):
        a = self.app
        svc = self.service()
        if not a.client or not svc or not svc.get("list_url"):
            self.data = {"groups": [], "actions": [], "starred": [], "can_star": False}
            for b in list(self.bars):
                if dpg.does_item_exist(b.holder):
                    b.draw()
            return

        def got(d):
            if isinstance(d, dict) and d.get("success", True) is not False and "actions" in d:
                self.data = d
            else:                                   # no permission
                self.data = {"groups": [], "actions": [], "starred": [], "can_star": False}
            for b in list(self.bars):
                if dpg.does_item_exist(b.holder):
                    b.draw()
        a.bg(lambda: a.client.get(svc["list_url"]), got, lambda e: got({}))

    def by_id(self, aid):
        return next((x for x in self.data.get("actions") or [] if x["id"] == aid), None)

    def star(self, aid, on):
        """! @brief Star / unstar an action for the requester (their own favorites list)."""
        starred = [i for i in self.data.get("starred") or [] if i != aid] + ([aid] if on else [])
        self._save(starred)

    def reset(self):
        """! @brief Forget the requester's own list: the admin's favorites apply again."""
        self._save(None)

    def _save(self, value):
        a = self.app
        svc = self.service() or {}

        def done(r):
            if not schema.reply_ok(r):
                a.notify(schema.t("actions.ui.star_failed", "Couldn't save the favorite: {error}",
                                  error=r.get("error", "")), (248, 113, 113))
            self.reload()
        a.bg(lambda: a.client.post("/api/user/settings", {svc.get("setting"): value}), done, a.fail)


class Bar:
    """! @brief One place's favorites and picker."""

    def __init__(self, owner, scope, holder):
        self.owner, self.app, self.scope, self.holder = owner, owner.app, scope, holder
        self.group, self.action = None, None

    def spec(self, act):
        return act and act.get(self.scope)

    def draw(self):
        a, d = self.app, self.owner.data
        if not dpg.does_item_exist(self.holder):
            return
        dpg.delete_item(self.holder, children_only=True)
        acts = [x for x in d.get("actions") or [] if self.spec(x)]
        starred = [self.owner.by_id(i) for i in d.get("starred") or []]
        starred = [x for x in starred if x and self.spec(x)]
        # ponytail: 8 px a letter (there is no text size before the first frame); measure if rows get cut
        widths = [8 * len(schema.plain(self.spec(x).get("label") or x["label"])) + 18 for x in starred]
        for line in layout.rows(widths, ROW_W):
            row = dpg.add_group(horizontal=True, parent=self.holder)
            for i in line:
                a.declared_button(dict(self.spec(starred[i]), variant="tertiary"), row)
        groups = [g for g in d.get("groups") or [] if any(x["group"] == g["id"] for x in acts)]
        if not groups:
            return
        if self.group not in [g["id"] for g in groups]:
            self.group = groups[0]["id"]
        in_group = [x for x in acts if x["group"] == self.group]
        if self.action not in [x["id"] for x in in_group]:
            self.action = in_group[0]["id"]
        cur = self.owner.by_id(self.action)
        glabels = [schema.plain(g["label"]) for g in groups]
        alabels = [schema.plain(x["label"]) for x in in_group]
        with dpg.group(horizontal=True, parent=self.holder):
            dpg.add_combo(glabels, default_value=schema.plain(next(g["label"] for g in groups if g["id"] == self.group)),
                          width=130, callback=lambda s, v, u=groups: self.pick_group(v, u))
            dpg.add_combo(alabels, default_value=schema.plain(cur["label"]), width=170, show=len(alabels) > 1,
                          callback=lambda s, v, u=in_group: self.pick_action(v, u))
            if d.get("can_star"):
                st = dpg.add_button(label="*" if cur.get("starred") else "+", width=24,
                                    callback=lambda s, a_, u=cur: self.owner.star(u["id"], not u.get("starred")))
                with dpg.tooltip(st):
                    dpg.add_text(schema.t("actions.ui.unstar" if cur.get("starred") else "actions.ui.star",
                                          "Remove from favorites" if cur.get("starred") else "Add to favorites"))
        run_label = schema.plain(cur["label"]) if len(in_group) == 1 else schema.t(
            "actions.ui.run_file" if self.scope == "file" else "actions.ui.run_selection",
            "Run on this file" if self.scope == "file" else "Run on the selection")
        # the picker's Run is for whatever is picked: not hidden by the open file's fields
        a.declared_button(dict(self.spec(cur), label=run_label, variant="primary", when=None), self.holder,
                          block=self.scope == "file")
        if self.scope == "file" and d.get("own") and d.get("can_star"):
            r = dpg.add_button(label=schema.t("actions.ui.reset", "Use the default favorites"), small=True,
                               parent=self.holder, callback=lambda: self.owner.reset())
            with dpg.tooltip(r):
                dpg.add_text(schema.t("actions.ui.reset_title",
                                      "Forget your own stars and use the favorites your admin picked"))

    def pick_group(self, label, groups):
        g = next((g for g in groups if schema.plain(g["label"]) == label), None)
        self.group, self.action = (g["id"] if g else None), None
        self.draw()

    def pick_action(self, label, acts):
        x = next((x for x in acts if schema.plain(x["label"]) == label), None)
        self.action = x["id"] if x else None
        self.draw()


def register(ext):
    actions = Actions(ext.app)
    ext.provide("actions", actions)
    ext.area("ai_tools", lambda app, parent: actions.bar("file", parent))            # the Edit tab
    ext.area("gallery_bulk", lambda app, parent: actions.bar("selection", parent))   # the bulk bar's More
    actions.reload()