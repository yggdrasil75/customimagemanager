"""! @file
@brief Declared panels (host.add_panel, modules/ui_kit.py) drawn with DearPyGui.

A module describes its UI as blocks - text, a status view its route answers, forms
with actions - and a place; the web page draws it with static/module_panels.js and
this file draws the same declaration here. Nothing in it knows a module: the panel,
its routes and what their replies mean all come from /api/module_ui.

The GUI-free half (form state, view blocks, conditions, bodies) is in schema.py.
"""
import base64
import copy
import io
import urllib.parse
import webbrowser

import dearpygui.dearpygui as dpg
from PIL import Image

from . import schema
from .imaging import to_texture

MUTED, WARN, ERR, OK = (140, 146, 158), (252, 211, 77), (248, 113, 113), (74, 222, 128)
COLORS = ((96, 165, 250), (244, 114, 182), (52, 211, 153), (251, 191, 36), (167, 139, 250), (248, 113, 113))
_seq = [0]


def _tag(prefix):
    """! @brief A fresh, unique DearPyGui tag starting with `prefix`."""
    _seq[0] += 1
    return "{}_{}".format(prefix, _seq[0])


def tone(t):
    """! @brief The RGBA color of a kit tone name."""
    return schema.TONES.get(t, schema.TONES[None])


## @brief The room the button beside a text box takes (suggestions, a calendar).
SUGGEST_W = 34
## @brief The width of a compact form, and of the group folded beside it.
COMPACT_W, SIDE_W = 440, 330


class PanelView:
    """! @brief One panel drawn into `parent`: its blocks, its status views re-read after
    every action (and polled while busy / live), its forms and their actions.
    @param with_file  send the open file (controls / area panels, dialogs they open).
    @param extra      context an opener gave (a row action's open / context).
    @param compact    an area strip: the view's lines and buttons on one row.
    @param close      fn() that closes the panel's window (a dialog).
    """

    def __init__(self, app, spec, parent, with_file=False, extra=None, compact=False, close=None, width=700):
        self.app, self.spec, self.parent = app, spec, parent
        self.with_file, self.extra, self.compact = with_file, dict(extra or {}), compact
        self.view_strip = False
        self.scope_strip = False      # a listing scope's banner (place "scope:<arg>")
        self.close = close
        self.width = width
        self.forms = {}         # block id -> (FormState, group tag)
        self.keys = {}          # an area strip's shortcuts: letter -> row action
        if compact:
            _STRIPS.append(self)
        self.status = []        # (block, group tag)
        self.root = _tag("panel_" + spec["id"])
        self.polling = False
        self._typing = {}
        self.sides = {}
        self.drawn = {}
        self.waiting = set()
        blocks = spec.get("blocks") or []
        ncol = 1 if compact else max(1, int(spec.get("columns") or 1))
        per = -(-len(blocks) // ncol) if blocks else 1
        with dpg.group(parent=parent, tag=self.root, horizontal=compact):
            cells = [self.root]
            if ncol > 1:          # the blocks side by side, split evenly in their order
                with dpg.table(header_row=False, policy=dpg.mvTable_SizingStretchSame):
                    for _ in range(ncol):
                        dpg.add_table_column()
                    with dpg.table_row():
                        cells = [dpg.add_group() for _ in range(ncol)]
                self.width = max(200, width // ncol)
            for i, b in enumerate(blocks):
                if compact and b["type"] != "status":
                    continue
                cell = cells[min(len(cells) - 1, i // per)]
                if b["type"] == "text":
                    add_fitted_text(b.get("text", ""), wrap=self.width, color=tone(b.get("tone") or "muted"),
                                    parent=cell)
                elif b["type"] == "status":
                    g = dpg.add_group(horizontal=compact, parent=cell, user_data=b["id"])
                    if not compact:
                        dpg.add_text("loading...", parent=g, color=MUTED)
                    self.status.append((b, g))
                elif b["type"] == "form":
                    g = dpg.add_group(parent=cell)
                    self.forms[b["id"]] = (schema.FormState(b), g)
                    self.draw_form(b["id"])
                    if b.get("fields_url"):
                        self.ask_fields(b["id"], None)
                if not compact:
                    dpg.add_spacer(height=6, parent=cell)

    def alive(self):
        """! @brief True while the panel's root item still exists."""
        return dpg.does_item_exist(self.root)

    # -- status views ---------------------------------------------------------------------
    def context(self):
        """! @brief What this window has open, sent with every request (ui_kit: Context)."""
        return schema.panel_context(self.extra, self.app.current if self.with_file else None,
                                    self.app.gallery.scopes)

    def refresh(self):
        """! @brief Re-read every status view (and keep polling while one is busy / live)."""
        if not self.alive() or not self.app.client:
            return
        # a panel that follows the open file: edits not saved belong to the file they were
        # made on, so another file's view fills every field again
        file = (self.context().get("filename") or "") if self.with_file else None
        if file != getattr(self, "last_file", file):
            for st, _g in self.forms.values():
                st.touched = set()
        if self.with_file and (file != getattr(self, "last_file", None)):
            self.expect_views()
        self.last_file = file
        c, qs = self.app.client, schema.context_query(self.context())
        about = (file, self.extra.get("filenames"))
        self.run = run = getattr(self, "run", 0) + 1

        def show(b, g, v):
            """! @brief Draw the reply, unless the view was read again or another file was opened
            while it was on its way."""
            if run != self.run:
                return
            if not self.with_file or about == (self.context().get("filename") or "", self.extra.get("filenames")):
                self.show_view(b, g, v)
                if b is not None and schema.reply_ok(v):
                    self.waiting.discard(b["id"])
        for b, g in self.status:
            url = b["url"] + (("&" if "?" in b["url"] else "?") + qs if qs else "")
            self.app.bg(lambda u=url: c.get(u), lambda v, b=b, g=g: show(b, g, v),
                        lambda e, g=g: show(None, g, {"success": False, "error": str(e)}))

    def reread(self):
        """! @brief Read the views again for another context: what was typed belonged to the last."""
        for st, _g in self.forms.values():
            st.touched = set()
        self.expect_views()
        self.refresh()

    def expect_views(self):
        """! @brief The forms hold another context's values until every view is read again: their
        actions wait for that (run_action)."""
        self.waiting = {b["id"] for b, _g in self.status}

    def show_view(self, block, g, view):
        """! @brief Redraw a status block's group from a fresh view."""
        if not dpg.does_item_exist(g):
            return
        v = schema.view_blocks(view)
        if self.compact:
            dpg.delete_item(g, children_only=True)
            # an area strip: short lines and the view's buttons; hidden when it says so
            dpg.configure_item(self.root, show=not v["hidden"])
            if self.scope_strip:
                self.app.gallery.reorder = (v["reorder"], self.context()) if v["reorder"] else None
            self.keys = {a["key"]: a for a in v["actions"] if a.get("key")}
            for blk in v["blocks"]:
                if blk[0] == "text":
                    add_fitted_text(blk[1], parent=g, color=MUTED)
                elif blk[0] == "stars":
                    self.keys.update(draw_stars(g, blk[1], self.row_action))
            for a in v["actions"]:
                btn = labelled(dpg.add_button, a, parent=g, small=True,
                                     callback=lambda s, x, u=a: self.row_action(u))
                if a.get("variant"):           # as the page's cim-btn-<variant> (lit stars amber)
                    self.app.button_theme(btn, a["variant"])
            return
        if getattr(self, "holder", None) and dpg.does_item_exist(self.holder):
            dpg.configure_item(self.holder, show=not v["hidden"])   # a block strip, title and all
        if g not in self.drawn:
            dpg.delete_item(g, children_only=True)
            self.drawn[g] = {"head": dpg.add_group(parent=g), "body": dpg.add_group(parent=g), "blocks": (), "tabs": {}}
        d = self.drawn[g]
        dpg.delete_item(d["head"], children_only=True)
        if v["state"]:
            add_fitted_text(v["state"], parent=d["head"], color=tone(v["state_tone"]))
        if v["actions"]:
            row = dpg.add_group(horizontal=True, parent=d["head"])
            for a in v["actions"]:
                labelled(dpg.add_button, a, parent=row, small=True,
                               callback=lambda s, x, u=a: self.row_action(u))
        d["blocks"] = draw_blocks(self.app, d["body"], v["blocks"], self.row_action, self.width,
                                  tabs=d["tabs"], was=d["blocks"])
        for fid, (st, _g) in self.forms.items():
            redraw = st.set_options(v["options"])
            fd = v["forms"].get(fid)
            dpg.configure_item(_g, show=not (fd or {}).get("hidden"))
            if fd:
                if fd.get("fields"):
                    st.apply({"fields": fd["fields"]})
                    redraw = True
                redraw = st.fill(fd.get("values") or {}) or redraw
            if redraw:
                self.draw_form(fid)
            self.disable(fid, set(v["disabled"]))
        if block is not None and block.get("poll") and (v["busy"] or v["live"]) and not self.polling:
            self.polling = True

            def again():
                """! @brief Poll the view again after its interval."""
                self.polling = False
                self.refresh()
            self.app.after(float(block["poll"]), again)

    # -- forms ----------------------------------------------------------------------------
    def draw_form(self, fid):
        """! @brief Redraw a form's fields from its current state."""
        st, g = self.forms[fid]
        if not dpg.does_item_exist(g):
            return
        dpg.delete_item(g, children_only=True)
        spec = st.spec
        if spec.get("title"):
            add_fitted_text(spec["title"], parent=g, color=WARN)
        if spec.get("compact"):
            self.draw_compact(fid, st, g)
            return
        if int(spec.get("columns") or 1) > 1:
            self.draw_columns(fid, st, g)
            return
        group = None
        for f in st.fields():
            if not st.shown(f):
                continue
            if (f.get("group") or "") != group:
                group = f.get("group") or ""
                if group:
                    dpg.add_text(group.upper(), parent=g, color=MUTED)
            self.draw_field(fid, st, f, g)
        if st.note:
            dpg.add_text(st.note, parent=g, wrap=self.width, color=MUTED)
        self.draw_result(st, g)
        if spec.get("actions"):
            self.draw_actions(fid, spec, dpg.add_group(horizontal=True, parent=g))

    def draw_result(self, st, g):
        """! @brief An action's result shown in its form (reply form.result: a new key)."""
        r = getattr(st, "result", None)
        if not r:
            return
        v = schema.view_blocks(r)
        if v["state"]:
            dpg.add_text(v["state"], parent=g, color=tone(v["state_tone"]))
        draw_blocks(self.app, g, v["blocks"], None, self.width)

    def draw_actions(self, fid, spec, row):
        """! @brief Draw a form's action buttons into `row`."""
        for a in spec["actions"]:
            b = labelled(dpg.add_button, dict(a, label=a.get("label", a["id"])), parent=row,
                               tag=_tag("act_{}_{}".format(fid, a["id"])), user_data=a["id"],
                               callback=lambda s, x, u=(fid, a): self.run_action(*u, s))
            if a.get("title"):
                with dpg.tooltip(b):
                    dpg.add_text(a["title"], wrap=360)

    def draw_compact(self, fid, st, g):
        """! @brief A compact form (ui.form compact=): its fields, each label beside its
        control, the buttons, and the folded group (side=) beside them while it is open: by
        its button, or because one of its fields is set."""
        side = st.spec.get("side")
        shown = [f for f in st.fields() if st.shown(f) and f["kind"] != "hidden"]
        main, more = [f for f in shown if f.get("group") != side or not side], \
            [f for f in shown if side and f.get("group") == side]
        opened = self.sides.get(fid)
        if opened is None:
            opened = any(st.vals.get(f["key"]) not in (None, "", False, f.get("default")) for f in more)
        with dpg.group(horizontal=True, parent=g):
            with dpg.group() as box:
                self.draw_lines(fid, st, main, box, COMPACT_W)
                self.draw_result(st, box)
                with dpg.group(horizontal=True) as row:
                    pass
                self.draw_actions(fid, st.spec, row)
                if more:
                    dpg.add_button(label="{} {}".format(schema.plain(side), "<" if opened else ">"), parent=row,
                                   callback=lambda: self.fold(fid, not opened))
            if more and opened:
                with dpg.group() as box:
                    dpg.add_text(side, color=MUTED)
                    self.draw_lines(fid, st, more, box, SIDE_W)
        self.fit_dialog(COMPACT_W + (SIDE_W + 16 if more and opened else 0))

    def draw_lines(self, fid, st, fields, box, width):
        """! @brief A compact form's fields in lines `width` px wide; one marked beside=
        shares the line and the label of the field before it."""
        at = 16 + 8 * max((len(schema.plain(f.get("label") or f["key"])) for f in fields
                           if f["kind"] != "toggle" and not f.get("beside")), default=0)
        lines = []
        for f in fields:
            if f.get("beside") and lines:
                lines[-1].append(f)
            else:
                lines.append([f])
        for line in lines:
            each = (width - at - 8 * (len(line) - 1)) // len(line)
            with dpg.group(horizontal=True, parent=box) as row:
                for i, f in enumerate(line):
                    self.draw_field(fid, st, f, row, compact=True, cell=(0 if i else at, each), bare=i > 0)

    def fold(self, fid, opened):
        """! @brief Open or fold a compact form's side group."""
        self.sides[fid] = opened
        self.draw_form(fid)

    def fit_dialog(self, width):
        """! @brief Make the panel's dialog as large as its compact form, once that is drawn."""
        if not self.close or not all(b["type"] != "form" or b.get("compact") for b in self.spec.get("blocks") or []):
            return

        def fit_height():
            """! @brief The window's height from what was drawn in it."""
            if self.alive() and dpg.get_item_rect_size(self.root)[1]:
                dpg.configure_item(self.parent, height=int(dpg.get_item_rect_size(self.root)[1]) + 48)
        dpg.configure_item(self.parent, width=width + 24)
        self.app.after(0.1, fit_height)

    def draw_columns(self, fid, st, g):
        """! @brief A form in columns (ui.form columns=): the ungrouped fields and the
        buttons first, then the groups dealt into that many table columns, the shortest
        column taking the next group (a group is never split)."""
        shown = [f for f in st.fields() if st.shown(f) and f["kind"] != "hidden"]
        for f in shown:
            if not f.get("group"):
                self.draw_field(fid, st, f, g, compact=True)
        if st.spec.get("actions"):
            self.draw_actions(fid, st.spec, dpg.add_group(horizontal=True, parent=g))
        if st.note:
            dpg.add_text(st.note, parent=g, wrap=self.width, color=MUTED)
        self.draw_result(st, g)
        groups = {}
        for f in shown:
            if f.get("group"):
                groups.setdefault(f["group"], []).append(f)
        n = min(int(st.spec["columns"]), max(1, len(groups)))
        cols, size = [[] for _ in range(n)], [0] * n
        for name, fs in groups.items():
            i = size.index(min(size))
            cols[i].append((name, fs))
            size[i] += len(fs) + 1
        room = self.width // n - 16
        with dpg.table(parent=g, header_row=False, borders_innerV=False, policy=dpg.mvTable_SizingStretchSame):
            for _ in range(n):
                dpg.add_table_column()
            with dpg.table_row():
                for col in cols:
                    at = 16 + 8 * max((len(schema.plain(f.get("label") or f["key"])) for _n, fs in col for f in fs
                                       if f["kind"] not in ("toggle", "textarea", "checks")), default=0)
                    cell = (at, room - at) if room - at >= 140 else None
                    with dpg.group() as box:
                        for name, fs in col:
                            dpg.add_text(name, color=WARN)
                            for f in fs:
                                self.draw_field(fid, st, f, box, compact=True, cell=cell)

    def disable(self, fid, off):
        """! @brief Enable or disable a form's inputs while an action runs."""
        st, g = self.forms[fid]
        if not dpg.does_item_exist(g):
            return
        for row in dpg.get_item_children(g, 1) or []:
            if dpg.get_item_type(row).endswith("mvGroup"):
                for b in dpg.get_item_children(row, 1) or []:
                    aid = dpg.get_item_user_data(b)
                    if isinstance(aid, str) and dpg.get_item_type(b).endswith("mvButton"):
                        dpg.configure_item(b, enabled=aid not in off)

    def draw_field(self, fid, st, f, g, compact=False, cell=None, bare=False):
        """! @brief One field: its label above the control, or (`compact`: a form in
        columns) beside a narrow one.
        @param cell  (x of the controls, their width) in a column with room for both.
        @param bare  no label: the line has one already."""
        key, kind, val = f["key"], f["kind"], st.vals.get(f["key"])

        def changed(_s, a, _u=None, key=key):
            """! @brief Store a field's new value."""
            self.changed(fid, key, a)

        def w(width):
            """! @brief An input width, narrowed for compact forms."""
            return cell[1] if cell else 110 if compact else min(width, self.width)
        with dpg.group(parent=g, horizontal=compact and kind not in ("textarea", "checks"),
                       xoffset=cell[0] if cell else 0) as box:
            label = schema.plain(f.get("label") or key)
            if compact and f.get("help"):
                with dpg.tooltip(box):
                    dpg.add_text(f["help"], wrap=360)
            if f.get("editable") is False:           # shown, never posted (an option shows its label)
                shown = next((lab for v, lab in st.options_of(f) if str(v) == str(val)), val) \
                    if kind == "select" else val
                dpg.add_text(label, color=MUTED)
                dpg.add_text(schema.display_value(shown) if shown not in (None, "") else "-",
                             wrap=max(120, self.width - 140))
            elif kind == "toggle":
                dpg.add_checkbox(label=label, default_value=bool(val), callback=changed)
            else:
                if not bare:
                    dpg.add_text(label, color=MUTED)
                if kind == "textarea":
                    # tab_input: a pasted cookies.txt or TSV keeps its tabs (ImGui drops them otherwise)
                    dpg.add_input_text(default_value=schema.display_value(val), multiline=True, width=-20,
                                       height=18 * int(f.get("rows") or 3) + 8, hint=f.get("placeholder") or "",
                                       callback=changed, on_enter=False, tab_input=True)
                elif kind in ("date", "time", "datetime"):
                    date_input(box, kind, val, lambda v: self.changed(fid, key, v),
                               width=w(220 if kind == "datetime" else 140) - (SUGGEST_W + 14 if cell else 0))
                elif kind == "number":
                    try:
                        num = float(val if val not in (None, "") else 0)
                    except (TypeError, ValueError):
                        num = 0.0
                    dpg.add_input_double(default_value=num, width=w(200), format="%.6g", callback=changed)
                elif kind == "select":
                    opts = st.options_of(f)
                    dpg.add_combo([lab for _, lab in opts], width=w(320),
                                  default_value=next((lab for v, lab in opts if str(v) == str(val)), ""),
                                  callback=lambda s, a, o=opts: self.changed(
                                      fid, key, next((v for v, lab in o if lab == a), a)))
                elif kind == "checks":
                    picked = set(str(x) for x in (val if isinstance(val, list) else
                                                  [x for x in str(val or "").split(",") if x]))
                    opts = st.options_of(f)

                    def toggled(_s, a, v, picked=picked, opts=opts):
                        """! @brief Add or drop one option of a multi-choice field."""
                        picked.add(str(v)) if a else picked.discard(str(v))
                        self.changed(fid, key, [o for o, _l in opts if str(o) in picked])
                    with dpg.group(horizontal=True):
                        for v, lab in opts:
                            dpg.add_checkbox(label=lab, default_value=str(v) in picked, user_data=v,
                                             callback=toggled)
                else:
                    text = dict(default_value="" if kind == "password" else schema.display_value(val),
                                password=kind == "password", hint=f.get("placeholder") or "", callback=changed)
                    if not f.get("suggest"):
                        dpg.add_input_text(width=w(480), **text)
                    else:
                        with dpg.group(horizontal=True):
                            inp = dpg.add_input_text(width=w(480) - SUGGEST_W, **text)
                            dpg.add_button(label="v", small=True, callback=lambda: self.suggest(fid, f, inp))
            # as on the page: a wide field's help under it, the others' on hover
            if f.get("help") and not compact:
                if kind in ("textarea", "checks"):
                    dpg.add_text(f["help"], wrap=self.width, color=MUTED)
                else:
                    with dpg.tooltip(box):
                        dpg.add_text(f["help"], wrap=360)

    def suggest(self, fid, f, inp):
        """! @brief The list of values a text field offers, by its box: a click puts one in."""
        st, _g = self.forms[fid]

        def show(reply=None):
            """! @brief Open the list, narrowed by what is typed over it."""
            if not dpg.does_item_exist(inp):
                return
            found = schema.suggested(f, st.vals, reply)
            if not found:
                self.app.notify(schema.t("module_ui.no_suggestions", "Nothing to suggest."), WARN)
                return
            x, y = dpg.get_item_rect_min(inp)
            with dpg.window(popup=True, pos=(int(x), int(y) + 24), min_size=(220, 40), no_move=True) as win:
                narrow = dpg.add_input_text(width=-1, hint=schema.t("module_ui.narrow", "Filter"))
                box = dpg.add_listbox(found, num_items=min(10, len(found)), width=-1, default_value="")

            def pick(_s, value):
                """! @brief Put the picked value into the field."""
                text = schema.with_suggestion(f, dpg.get_value(inp), value)
                dpg.set_value(inp, text)
                self.changed(fid, f["key"], text)
                dpg.delete_item(win)
            dpg.configure_item(box, callback=pick)
            dpg.configure_item(narrow, callback=lambda _s, t: dpg.configure_item(
                box, items=[v for v in found if t.lower() in v.lower()]))
        url = f["suggest"].get("url")
        if url:
            self.app.bg(lambda: self.app.client.get(url), show, lambda e: show())
        else:
            show()

    def changed(self, fid, key, value):
        """! @brief A field changed: store the value, then refresh dependent fields."""
        st, _g = self.forms[fid]
        f = next((x for x in st.fields() if x["key"] == key), {})
        if f.get("kind") == "number" and isinstance(value, float) and value.is_integer():
            value = int(value)
        shown_before = [x["key"] for x in st.fields() if st.shown(x)]
        ask = st.set(key, value)
        if f.get("context"):           # a filter field: the panel's views follow its value
            self.extra[key] = value
            self.refresh()
        if ask and f.get("kind") in ("text", "textarea", "password", "number"):
            # typing: ask once the value has rested a moment, not per key stroke
            self._typing[fid] = gen = self._typing.get(fid, 0) + 1
            self.app.after(0.8, lambda: self._typing.get(fid) == gen and self.ask_fields(fid, key))
        elif ask:
            self.ask_fields(fid, key)
        elif [x["key"] for x in st.fields() if st.shown(x)] != shown_before:
            self.draw_form(fid)     # a field's conditions flipped

    def ask_fields(self, fid, changed):
        """! @brief Ask the module for fields that depend on the changed values."""
        st, _g = self.forms[fid]
        if not self.app.client:
            return
        c, body = self.app.client, {"values": st.values(), "changed": changed}

        def done(d):
            """! @brief Merge the dependent fields the module answered with and redraw."""
            if schema.reply_ok(d) and self.alive():
                st.apply(d)
                self.draw_form(fid)
        self.app.bg(lambda: c.post(st.spec["fields_url"], body), done, lambda e: None)

    # -- actions ----------------------------------------------------------------------------
    def run_action(self, fid, a, sender=None):
        """! @brief Run a form action: ask, confirm, then post the form's values as they were at
        the click, to the file they are of."""
        st = self.forms[fid][0] if fid in self.forms else None
        if st and self.waiting:
            self.app.notify(schema.t("module_ui.form_loading", "Still loading. Try again in a moment."), WARN)
            return
        values, context = copy.deepcopy(st.values()) if st else {}, self.context()

        def post(extra=None):
            """! @brief Post the form's values with the action's extra body."""
            body = schema.action_body(values, context, base=extra)
            self.post(a, body, st, sender)

        def go():
            """! @brief Ask for a value first when the action wants one, else post."""
            if a.get("ask"):
                ask_value(self.app, a["ask"], lambda v: post({a["ask"]["field"]: v}))
            else:
                post()
        if a.get("confirm"):
            self.app.confirm(a["confirm"], go)
        else:
            go()

    def row_action(self, a):
        """! @brief Run a row action of a list or strip item (open, ask, confirm, post)."""
        if a.get("open"):
            spec = schema.panel(self.app.module_ui, a["open"])
            if spec is not None:
                open_dialog(self.app, spec, dict(self.context(), **(a.get("context") or {})))
            return
        if a.get("context") is not None and not a.get("url"):
            self.extra.update(a["context"])
            self.refresh()
            return
        if a.get("file"):
            self.app.open_file(a["file"])
            return
        if a.get("scope"):
            for arg, value in a["scope"].items():
                self.app.gallery.set_scope(arg, value)
            return
        if a.get("tab"):
            self.app.go_tab(a["tab"])
            return
        if a.get("fill"):
            entry = self.forms.get(a["fill"])
            if entry:
                entry[0].fill(a.get("values") or {}, force=True)
                self.draw_form(a["fill"])
            return

        base = dict(a.get("body") or {})
        if a.get("needs") == "selection":
            if not self.app.selected:
                self.app.notify(schema.t("module_ui.select_files", "Select some files first."), WARN)
                return
            base["filenames"] = sorted(self.app.selected)

        def post(extra=None):
            self.post(a, schema.action_body({}, self.context(), base=dict(base, **(extra or {}))), None, None)

        def go():
            """! @brief Ask for a value first when the row action wants one, else post."""
            if a.get("ask"):
                ask_value(self.app, a["ask"], lambda v: post({a["ask"]["field"]: v}))
            else:
                post()
        if a.get("confirm"):
            self.app.confirm(a["confirm"], go)
        else:
            go()

    def post(self, a, body, st, sender):
        """! @brief Post an action off the UI thread, after an edit still being saved, and apply
        its reply."""
        c = self.app.client
        if not c:
            return
        edit = self.app.controls.flush()
        label = schema.plain(a.get("label") or "action")
        if sender and dpg.does_item_exist(sender):
            dpg.configure_item(sender, label=schema.plain(a.get("busy") or label + "..."), enabled=False)

        def work(url=a["url"], body=body):
            """! @brief The POST itself (worker thread)."""
            if edit:
                edit.result()
            r = c.post(url, body)
            return c.await_job(r, lambda j: None)

        def done(r):
            """! @brief Apply the action's reply on the UI thread."""
            if sender and dpg.does_item_exist(sender):
                dpg.configure_item(sender, label=label, enabled=True)
            self.reply(r, a, st)

        def failed(e):
            """! @brief Report a failed action on the UI thread."""
            if sender and dpg.does_item_exist(sender):
                dpg.configure_item(sender, label=label, enabled=True)
            self.app.fail(e)
        self.app.bg(work, done, failed)

    def reply(self, d, a, st):
        """! @brief An action's reply (the keys are listed in modules/ui_kit.py)."""
        label = schema.plain((a or {}).get("label") or "action")
        if not schema.reply_ok(d):
            self.app.notify("{} failed: {}".format(label, (d or {}).get("error", "")), ERR)
            self.refresh()
            return
        if d.get("message") or d.get("note") or schema.failures(d):
            self.app.report(d, label)
        if self.view_strip or d.get("relist"):     # what the grid lists changed: it lists again
            self.app.gallery.load()
        elif isinstance(d.get("tiles"), dict):     # changed rows: those tiles only
            for key, fields in d["tiles"].items():
                self.app.gallery.update_entry(key, **(fields or {}))
        if d.get("refile") and self.app.current:   # what the open file holds changed
            self.app.reopen()
        if d.get("play"):                           # a clip: the system's player plays it
            self.app.play(d["play"], d.get("name"))
        if not self.compact:           # what the action changed may show in the strips too
            refresh_strips(self)
        if d.get("query") is not None:
            self.app.search(d["query"])
        p = d.get("prompt")
        if isinstance(p, dict) and p.get("url") and p.get("field"):
            def answered(v):
                """! @brief Post the prompt's answer to the action's url."""
                self.post({"label": p.get("button") or label, "url": p["url"], "on_done": (a or {}).get("on_done")},
                          dict(p.get("body") or {}, **{p["field"]: v}), st, None)
            if p.get("message"):
                self.app.notify(p["message"], WARN)
            ask_value(self.app, p, answered)
            return
        if isinstance(d.get("form"), dict):
            fid = d["form"].get("id")
            target = self.forms[fid][0] if fid in self.forms else st
            if target is not None:
                target.apply(d["form"])
                self.draw_form(target.spec["id"])
        if isinstance(d.get("view"), dict):
            view_window(self.app, label, d["view"])
        if d.get("reconnect"):
            self.app.await_restart()
            return
        if d.get("reload"):
            self.app.reload_all()
            return
        on = (a or {}).get("on_done")
        if on == "clear" and st is not None:
            st.clear()
            self.draw_form(st.spec["id"])
            if st.spec.get("fields_url"):
                self.ask_fields(st.spec["id"], None)
        elif on == "reload":
            self.app.gallery.load()
        elif on == "close" and self.close:
            self.close()
            return
        self.refresh()


def bind_font(item, font):
    """! @brief Draw `item` in loaded font `font` (schema.fit_text's index; 0: the window's)."""
    if font:
        tag = "cim_font_{}".format(font)
        if dpg.does_alias_exist(tag):
            dpg.bind_item_font(item, tag)


def fit(item, raw, value=False):
    """! @brief Put `raw` on `item` as its label (value=True: its value, a text) in the first
    loaded font that draws all of it (Dear PyGui cannot merge fonts: the item takes a
    fallback font whole); stand-ins only when no font has its symbols."""
    text, font = schema.fit_text(raw)
    if value:
        dpg.set_value(item, text)
    else:
        dpg.configure_item(item, label=text)
    bind_font(item, font)
    return item


def add_fitted_text(raw, **kw):
    """! @brief dpg.add_text of `raw` in the font that draws it (fit)."""
    return fit(dpg.add_text("", **kw), raw, value=True)


def labelled(add, b, **kw):
    """! @brief A widget made by `add` (dpg.add_button, ...) labelled from spec `b` (its label,
    or its title's start when no font draws the label: schema.button_label), in the font
    the label needs."""
    text, font = schema.button_label(b)
    item = add(label=text, **kw)
    bind_font(item, font)
    return item


_STAR_RGB = {"on": (251, 191, 36), "est": (217, 119, 6), "off": (75, 85, 99)}
STAR_PX = 16
STAR_STATES = ("on", "est", "half", "off")
# named, not numbered: a new window (context) reuses item numbers, never these names
_STAR_TAG = "cim_star_{}"
_STAR_THEME_TAG = "cim_star_theme"


def _star_textures():
    """! @brief The stars as small images (lit, an estimate, half, unlit): drawn, not a font
    glyph, so they look the same whatever font the window has (theming.css .cim-star).
    @return {state: texture tag}"""
    tags = {st: _STAR_TAG.format(st) for st in STAR_STATES}
    if all(dpg.does_alias_exist(t) for t in tags.values()):
        return tags
    import math
    from PIL import Image, ImageDraw
    big = STAR_PX * 4                                    # drawn large, scaled down: smooth edges
    pts = []
    for k in range(10):
        r = big * (0.49 if k % 2 == 0 else 0.2)
        a = -math.pi / 2 + k * math.pi / 5
        pts.append((big / 2 + r * math.cos(a), big / 2 + 2 + r * math.sin(a)))
    reg = dpg.add_texture_registry()

    def star(tag, fill_left, fill_right):
        im = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        for rgb, box in ((fill_left, (0, 0, big // 2, big)), (fill_right, (big // 2, 0, big, big))):
            mask = Image.new("L", (big, big), 0)
            ImageDraw.Draw(mask).polygon(pts, fill=255)
            cut = Image.new("L", (big, big), 0)
            cut.paste(mask.crop(box), box[:2])
            im.paste(Image.new("RGBA", (big, big), rgb + (255,)), (0, 0), cut)
        im = im.resize((STAR_PX, STAR_PX), Image.LANCZOS)
        if dpg.does_alias_exist(tag):
            dpg.delete_item(tag)
        dpg.add_static_texture(STAR_PX, STAR_PX, [c / 255 for c in im.tobytes()], parent=reg, tag=tag)
    for st in ("on", "est", "off"):
        star(tags[st], _STAR_RGB[st], _STAR_RGB[st])
    star(tags["half"], _STAR_RGB["on"], _STAR_RGB["off"])
    return tags


def _star_theme():
    """! @brief A frameless image button: no face, a faint one on hover."""
    if not dpg.does_alias_exist(_STAR_THEME_TAG):
        with dpg.theme(tag=_STAR_THEME_TAG):
            with dpg.theme_component(dpg.mvAll):
                dpg.add_theme_color(dpg.mvThemeCol_Button, (0, 0, 0, 0))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (255, 255, 255, 30))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (255, 255, 255, 50))
                dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 1, 1)
    return _STAR_THEME_TAG


def draw_stars(parent, s, on_act):
    """! @brief A view's `stars` (ui_kit.stars) as a row of drawn stars lit to the value; a
    click posts {field: n} through on_act like a row action (read-only without a url).
    @return {key: action} for the number keys (keys=True)."""
    keys, url, field = {}, s.get("url"), s.get("field") or "stars"
    titles = list(s.get("titles") or [])
    tex = _star_textures()
    with dpg.group(horizontal=True, parent=parent, horizontal_spacing=0):
        for i, state in schema.star_states(s):
            look = "est" if state == "on" and s.get("estimate") else state
            act = {"url": url, "body": {field: i}} if url else None
            if act:
                item = dpg.add_image_button(tex[look], width=STAR_PX, height=STAR_PX,
                                            callback=lambda _s, _a, u=act: on_act(u))
                dpg.bind_item_theme(item, _star_theme())
            else:
                item = dpg.add_image(tex[look], width=STAR_PX, height=STAR_PX)
            if i <= len(titles) and titles[i - 1]:
                with dpg.tooltip(item):
                    add_fitted_text(titles[i - 1])
            if act and s.get("keys"):
                keys[str(i)] = act
        if s.get("label"):
            add_fitted_text(" " + str(s["label"]), color=MUTED)
    return keys


def date_input(parent, kind, value, on_change, width=200, enabled=True):
    """! @brief A date / time / datetime field (ui_kit kinds): a text box in the kind's form
    ("YYYY-MM-DD", "HH:MM:SS", "YYYY-MM-DDTHH:MM:SS") and a button that opens the calendar
    or the clock. on_change(value) gets a valid value or "" (a typed value that is not one
    is shown in red and not passed on)."""
    with dpg.group(horizontal=True, parent=parent):
        hint = {"date": "YYYY-MM-DD", "time": "HH:MM:SS"}.get(kind, "YYYY-MM-DD HH:MM:SS")
        box = dpg.add_input_text(default_value=str(value or "").replace("T", " "), width=width, hint=hint,
                                 enabled=enabled)
        bad = dpg.add_text("", color=(239, 68, 68))

        def typed(_s, a):
            v = schema.normalize_datetime(kind, a)
            dpg.set_value(bad, "?" if v is None else "")
            if v is not None:
                on_change(v)
        dpg.configure_item(box, callback=typed)

        def pick():
            """! @brief The calendar and / or clock, set into the box on OK."""
            date, time_ = schema.split_datetime(dpg.get_value(box).replace(" ", "T"))
            import datetime as _dt
            now = _dt.datetime.now()
            date = date or (now.year, now.month, now.day)
            time_ = time_ or (now.hour, now.minute, 0)
            win = dpg.add_window(label=hint, modal=True, no_collapse=True, autosize=True,
                                 pos=dpg.get_mouse_pos(local=False))
            dp = tp = None
            if kind in ("date", "datetime"):
                dp = dpg.add_date_picker(parent=win, level=dpg.mvDatePickerLevel_Day, default_value={
                    "month_day": date[2], "month": date[1] - 1, "year": date[0] - 1900})
            if kind in ("time", "datetime"):
                tp = dpg.add_time_picker(parent=win, hour24=True, default_value={
                    "hour": time_[0], "min": time_[1], "sec": time_[2]})

            def ok():
                d = t = None
                if dp is not None:
                    v = dpg.get_value(dp)
                    d = (v["year"] + 1900, v["month"] + 1, v["month_day"])
                if tp is not None:
                    v = dpg.get_value(tp)
                    t = (v["hour"], v["min"], v["sec"])
                val = schema.join_datetime(kind, d, t)
                dpg.set_value(box, val.replace("T", " "))
                dpg.set_value(bad, "")
                on_change(val)
                dpg.delete_item(win)
            with dpg.group(horizontal=True, parent=win):
                dpg.add_button(label=schema.t("common.ok", "OK"), callback=ok)
                dpg.add_button(label=schema.t("common.cancel", "Cancel"), callback=lambda: dpg.delete_item(win))
        if enabled:
            dpg.add_button(label="...", small=True, callback=pick)
    return box


def keep_scroll(tabs):
    """! @brief Note where a view's tabs are scrolled to, before they are drawn again."""
    at = tabs.setdefault("at", {})
    for tid, box in tabs.pop("frames", {}).items():
        if dpg.does_item_exist(box):
            at[tid] = dpg.get_y_scroll(box)


def draw_blocks(app, parent, blocks, on_row_action=None, width=700, tabs=None, was=()):
    """! @brief A view's blocks (schema.view_blocks / status_blocks) as widgets.
    @param tabs  {"open": tab id, "frames": {tab id: child window}, "at": {tab id: scroll}}: a
                 view's tabs keep the open one and where each was scrolled to (keep_scroll).
    @param was   what this returned for the view's last state, its widgets still in `parent`:
                 their boxes stay, with their scroll and what is folded, and are filled anew.
    @return [{shape, box, subs}], one per block."""
    out, was = [], list(was)
    for b in blocks:
        old = was.pop(0) if was else None
        if old is not None and old["shape"] != _shape(b):
            if tabs is not None:
                keep_scroll(tabs)
            for gone in [old] + was:
                dpg.delete_item(gone["box"])
            old, was = None, []
        d = old or {"shape": _shape(b), "box": _block_box(parent, b), "subs": {}}
        out.append(d)
        if b[0] == "section":
            fit(d["box"], b[1] + ("  " + b[2] if b[2] else "") + "###" + b[1])
            d["subs"] = draw_blocks(app, d["box"], b[4], on_row_action, width - 20, was=d["subs"] or ())
        elif b[0] == "tabs":
            _draw_tabs(app, d, b[1], on_row_action, width, tabs if tabs is not None else {})
        elif b[0] == "pre":
            dpg.set_value(d["box"], b[1])
        else:
            dpg.delete_item(d["box"], children_only=True)
            _draw_block(app, d["box"], b, on_row_action, width)
    for gone in was:
        dpg.delete_item(gone["box"])
    return out


def _shape(b):
    """! @brief What two states of a block must share for one box to hold both."""
    return (b[0], b[1]) if b[0] == "section" else (b[0], tuple(t[0] for t in b[1])) if b[0] == "tabs" else b[0]


def _block_box(parent, b):
    """! @brief The empty box of a block: a folding header, a tab bar, an item's frame,
    a text box or a group."""
    if b[0] == "section":
        return dpg.add_collapsing_header(parent=parent, default_open=b[3])
    if b[0] == "tabs":
        return dpg.add_tab_bar(parent=parent)
    if b[0] == "item":
        return dpg.add_child_window(parent=parent, autosize_x=True, auto_resize_y=True, border=True)
    if b[0] == "pre":
        return dpg.add_input_text(parent=parent, multiline=True, readonly=True, width=-20, height=180)
    return dpg.add_group(parent=parent)


def _draw_tabs(app, d, tabs, on_row_action, width, keep):
    """! @brief Fill a tab bar: new tabs open where the view's last ones were. A label's part
    after ### is its identity, so a count in it may change."""
    bar, new = d["box"], not d["subs"]
    if new:
        dpg.configure_item(bar, callback=lambda s, a: keep.update(open=dpg.get_item_user_data(a)))
    for tid, label, sub in tabs:
        name = "{}###{}".format(label, tid)
        if new:
            t = dpg.add_tab(label=name, parent=bar, user_data=tid)
            box = dpg.add_child_window(parent=t, height=240, border=True)
            d["subs"][tid] = {"tab": t, "box": box, "drawn": ()}
            keep.setdefault("frames", {})[tid] = box
            if keep.get("open") == tid:
                dpg.set_value(bar, t)
            if keep.get("at", {}).get(tid):
                dpg.set_y_scroll(box, keep["at"][tid])
        one = d["subs"][tid]
        dpg.configure_item(one["tab"], label=name)
        one["drawn"] = draw_blocks(app, one["box"], sub, on_row_action, width - 20, was=one["drawn"])


def _draw_block(app, parent, b, on_row_action, width):
    """! @brief One block without boxes of its own, into `parent`."""
    if b[0] == "text":
        add_fitted_text(b[1], parent=parent, wrap=width, color=tone(b[2]))
    elif b[0] == "stars":       # without a handler: shown read-only
        draw_stars(parent, b[1] if on_row_action else dict(b[1], url=None), on_row_action or (lambda a: None))
    elif b[0] == "row":
        with dpg.group(horizontal=True, parent=parent):
            add_fitted_text(b[1] + ":", color=MUTED)
            add_fitted_text(b[2], color=tone(b[3]))
    elif b[0] == "progress":
        dpg.add_progress_bar(default_value=b[2], overlay=b[1], width=min(width, 480), parent=parent)
    elif b[0] == "table":
        acts = b[3] if len(b) > 3 else []
        with_acts = on_row_action is not None and any(acts)
        ncols = max((len(r[0]) for r in b[2]), default=1)
        with dpg.table(parent=parent, header_row=bool(b[1]), policy=dpg.mvTable_SizingStretchProp,
                       borders_innerH=True):
            for h in (b[1] or [""] * ncols):
                dpg.add_table_column(label=h)
            if with_acts:
                dpg.add_table_column(label="")
            for i, (cells, tn) in enumerate(b[2]):
                with dpg.table_row():
                    for cell in cells:
                        dpg.add_text(cell, color=tone(tn))
                    if with_acts:
                        with dpg.group(horizontal=True):
                            for a in (acts[i] if i < len(acts) else []):
                                labelled(dpg.add_button, a, small=True,
                                               callback=lambda s, x, u=a: on_row_action(u))
    elif b[0] == "item":
        _t, title, badge, tn, lines, frac, acts, img = b
        with dpg.group(horizontal=True, parent=parent) as row:
            if img:
                _draw_image(app, row, img, "", 48)
            dpg.add_text(title, color=tone(tn))
            if badge:
                dpg.add_text(badge, color=MUTED)
        for text, lt in lines:
            dpg.add_text(text, parent=parent, wrap=width - 20, color=tone(lt or "muted"))
        if frac is not None:
            dpg.add_progress_bar(parent=parent, default_value=frac, width=min(width - 20, 400))
        if acts and on_row_action is not None:
            with dpg.group(horizontal=True, parent=parent):
                for a in acts:
                    labelled(dpg.add_button, a, small=True,
                                   callback=lambda s, x, u=a: on_row_action(u))
    elif b[0] == "chart":
        series, xlab = b[1], b[2]
        with dpg.plot(parent=parent, height=180, width=-1):
            dpg.add_plot_legend()
            dpg.add_plot_axis(dpg.mvXAxis, label=xlab)
            y = dpg.add_plot_axis(dpg.mvYAxis)
            for name, pts in series:
                if pts:
                    dpg.add_line_series([p[0] for p in pts], [p[1] for p in pts], label=name, parent=y)
            dpg.fit_axis_data(y)
    elif b[0] == "image":
        _draw_image(app, parent, b[1], b[2], b[3])
    elif b[0] == "link":
        dpg.add_button(label=b[2] + " (open)", parent=parent, small=True,
                       callback=lambda s, a, u=b[1]: webbrowser.open(u if "://" in u else app.api_url + u))


def ask_value(app, spec, then):
    """! @brief A small window asking one value (an action's `ask`, a reply's `prompt`)."""
    win = _tag("ask")
    vw, vh = app._viewport_size()
    with dpg.window(tag=win, label=schema.plain(spec.get("button") or "Input"), modal=True, no_resize=True,
                    width=420, pos=(vw // 2 - 210, vh // 2 - 80)):
        if spec.get("message"):
            dpg.add_text(spec["message"], wrap=400)
        dpg.add_text(schema.plain(spec.get("label") or spec.get("field") or ""))
        inp = dpg.add_input_text(default_value=str(spec.get("default") or ""), width=-1, on_enter=True,
                                 callback=lambda: ok())

        def ok():
            """! @brief Hand the typed value to the caller and close the prompt."""
            v = dpg.get_value(inp)
            dpg.delete_item(win)
            then(v)
        with dpg.group(horizontal=True):
            dpg.add_button(label="OK", width=80, callback=ok)
            dpg.add_button(label="Cancel", width=80, callback=lambda: dpg.delete_item(win))
    dpg.focus_item(inp)


def image_bytes(app, src):
    """! @brief A view image's bytes: a data: URL decoded, or a GET of the module's route."""
    if src.startswith("data:"):
        head, _, data = src.partition(",")
        return base64.b64decode(data) if head.endswith(";base64") else urllib.parse.unquote_to_bytes(data)
    if not app.client:
        return None
    status, data = app.client.get_bytes(src, timeout=30)
    return data if status == 200 else None


def _image_texture(app, src, size):
    """! @brief (w, h, buf) of a view picture `size` px wide (runs off the UI thread)."""
    im = Image.open(io.BytesIO(image_bytes(app, src))).convert("RGBA")
    im.thumbnail((size, size * 4), Image.NEAREST if max(im.size) <= size else Image.LANCZOS)
    if im.width < size:                  # small codes scale up without blurring
        im = im.resize((size, im.height * size // im.width), Image.NEAREST)
    return to_texture(im)


def _draw_image(app, parent, src, alt, size):
    """! @brief A view's picture (a QR code, an item's thumbnail), `size` px wide, loaded in
    the background into a group drawn now; its alt text stands in when there is none."""
    slot = dpg.add_group(parent=parent)

    def done(r):
        """! @brief Show the picture once its texture is ready."""
        if dpg.does_item_exist(slot):
            w, h, buf = r
            dpg.add_image(dpg.add_static_texture(w, h, buf, parent="texreg"), parent=slot)

    def failed(_e):
        """! @brief Show the alt text when the picture can't be loaded."""
        if dpg.does_item_exist(slot) and alt:
            dpg.add_text(alt, parent=slot, color=MUTED)

    app.bg(lambda: _image_texture(app, src, size), done, failed)


def view_window(app, title, view):
    """! @brief A view shown in its own window (an action replied `view`)."""
    win = _tag("view")
    vw, vh = app._viewport_size()
    with dpg.window(tag=win, label=schema.plain(title), width=640, height=420, min_size=(420, 240),
                    pos=(vw // 2 - 320, vh // 2 - 210), on_close=lambda: dpg.delete_item(win)):
        draw_blocks(app, win, schema.view_blocks(view)["blocks"], None, 600)


_DRAWERS = {}     # panel id -> PanelView of an open drawer (place "drawer")


def open_dialog(app, spec, context=None):
    """! @brief A dialog panel in its own window (add_button(..., opens=), a row action's
    open=); `context` (the opener's) goes with its requests. A drawer (place "drawer")
    is a tall window at the right edge that follows the open file and listing scope
    (refresh_drawers); opening it again closes it."""
    drawer = (spec.get("where") or {}).get("kind") == "drawer"
    win = _tag("dialog_" + spec["id"])
    if drawer and spec["id"] in _DRAWERS and _DRAWERS[spec["id"]].alive():
        old, want = _DRAWERS[spec["id"]], {k: v for k, v in (context or {}).items() if k != "filename"}
        if old.extra != want:            # another opener (the file's comments): switch to it
            old.extra = want
            old.refresh()
            return old
        _DRAWERS.pop(spec["id"])          # the same opener closes it
        dpg.delete_item(old.parent)
        return None
    vw, vh = app._viewport_size()
    if drawer:
        w, h = min(380, vw - 40), vh - 60
        pos = (vw - w - 10, 30)
    else:
        w, h = min(760, vw - 40), min(640, vh - 40)
        pos = (vw // 2 - w // 2, vh // 2 - h // 2)

    def closed():
        """! @brief Forget the drawer when its window closes."""
        _DRAWERS.pop(spec["id"], None)
        dpg.delete_item(win)
    with dpg.window(tag=win, label=schema.plain(spec.get("title") or spec["id"]), width=w, height=h,
                    min_size=(280, 100), pos=pos, on_close=closed):
        pass
    ctx = dict(context or {})
    with_file = drawer or "filename" in ctx
    ctx.pop("filename", None)       # the window's open file is sent while it is the one open
    view = PanelView(app, spec, win, with_file=with_file, extra=ctx, close=closed, width=w - 40)
    if drawer:
        _DRAWERS[spec["id"]] = view
    view.refresh()
    return view


def close_windows():
    """! @brief Close every panel window (another server's library shows from now on)."""
    _DRAWERS.clear()
    for win in dpg.get_windows():
        if str(dpg.get_item_alias(win) or "").startswith(("dialog_", "view_", "ask_")):
            dpg.delete_item(win)


def refresh_drawers():
    """! @brief The open drawers read again (the open file or a listing scope changed)."""
    for pid, v in list(_DRAWERS.items()):
        if v.alive():
            v.refresh()
        else:
            _DRAWERS.pop(pid, None)


_STRIPS = []      # the area strips drawn, for their shortcut keys


def strip_key(app, letter):
    """! @brief A key pressed in the window (app.on_key): the shown strip whose button has
    that shortcut (row_action key=) runs it. @return whether one did."""
    _STRIPS[:] = [v for v in _STRIPS if v.alive()]
    for v in _STRIPS:
        a = v.keys.get(letter)
        if a and dpg.is_item_shown(v.root):
            v.row_action(a)
            return True
    return False


def build_view_strips(app, vid, parent, scope=None):
    """! @brief The strips of gallery view `vid` (add_panel place "view:<id>") above the
    grid: drawn when the view is picked, re-read after its listings.
    @return their PanelViews."""
    views = []
    for spec in schema.panels_at(app.module_ui, "view"):
        if (spec.get("where") or {}).get("arg") == vid:
            v = PanelView(app, spec, parent, compact=True, width=600, extra=scope)
            v.view_strip = True
            v.refresh()
            views.append(v)
    return views


def refresh_strips(but=None):
    """! @brief Every drawn strip (area, view and scope strips) reads its view again."""
    _STRIPS[:] = [v for v in _STRIPS if v.alive()]
    for v in _STRIPS:
        if v is not but:
            v.refresh()


def build_scope_strips(app, arg, parent):
    """! @brief The banner strips of listing scope `arg` (add_panel place "scope:<arg>"),
    shown over the grid while the scope is set; a view's `reorder` lets tiles be dragged.
    @return their PanelViews."""
    views = []
    for spec in schema.panels_at(app.module_ui, "scope"):
        if (spec.get("where") or {}).get("arg") == arg:
            v = PanelView(app, spec, parent, compact=True, width=600)
            v.scope_strip = True
            v.refresh()
            views.append(v)
    return views


def build_area(app, area, parent):
    """! @brief What modules' own desktop code draws in a button area (ext.area), ahead of what
    the area already holds."""
    for mid, build in app.ext.areas.get(area, []):
        first = (dpg.get_item_children(parent, 1) or [0])[0]
        g = dpg.add_group(before=first) if first else dpg.add_group(parent=parent)
        try:
            build(app, g)
        except Exception as e:             # a module's bug is reported, the window lives on
            app.notify("{}: {}".format(mid, e), (248, 113, 113))


def build_strips(app, area, parent):
    """! @brief The area's module code (build_area) and its strips (add_panel place
    "area:<area>") into a button area.
    @return their PanelViews (refresh them when the file or a listing scope changes)."""
    build_area(app, area, parent)
    views = []
    for spec in schema.panels_at(app.module_ui, "area"):
        if (spec.get("where") or {}).get("arg") == area and app.may(spec.get("feature")):
            # a strip with a form (the tag box in editor_fields) is a block of the column,
            # under its title, as the page draws it; the others are one row
            full = spec.get("block") or any(b.get("type") == "form" for b in spec.get("blocks") or ())
            holder = parent
            if full:
                holder = dpg.add_group(parent=parent)
                add_fitted_text(spec.get("title") or spec["id"], parent=holder, color=app.colors["text"])
            v = PanelView(app, spec, holder, with_file=True, compact=not full, width=380)
            v.holder = holder if full else None
            v.refresh()
            views.append(v)
    return views