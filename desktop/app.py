"""! @file
@brief The desktop window (DearPyGui): the web page's layout drawn natively.
Left column: the gallery and the left tabs (gallery.py); centre: the media viewer
(viewer.py); right: the controls pane with the editor (controls.py); the columns
are resized by dragging the bars between them, as on the web page; a wide picture
takes the controls pane under it, and a pane's grip moves it. Settings and
Modules are drawn from what the server declares (schema.py).

Threading: every HTTP call runs on a worker pool; its result comes back to the
GUI thread through a queue that the render loop drains each frame. DearPyGui
callbacks are run by that same loop (manual callback management), so all widget
work happens on one thread.
"""

import copy
import hashlib
import heapq
import inspect
import json
import os
import queue
import subprocess
import tempfile
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, wait

import dearpygui.dearpygui as dpg

import upload
from . import extensions, imaging, layout, panels, route, saved, schema, storage, theme
from .client import AuthError, Client, SecondFactorRequired, Use
from .controls import ControlsPane
from .gallery import GalleryPane
from .server import ServerManager, is_local
from .viewer import ViewerPane, download_to_temp

DEFAULT_URL = "http://127.0.0.1:8000"
PUMP_PER_FRAME = 40          # queued GUI updates applied per frame
SPLIT_W = 6                  # the drag bars between the columns (app.css .pane-splitter)
SPLITTERS = ("left_splitter", "controls_splitter", "top_splitter", "side_splitter")
GRIPS = {"left_grip": "left", "controls_grip": "controls"}      # drag one: its pane moves
TAB_BARS = ("left_tabs", "controls_tabs")
STATUS_H = 26                # what the columns leave for the status bar
CHROME_H = 60                # the menu bar, the status bar and the window's padding
DOCKS = {"auto": "Below wide pictures, beside the others", "side": "Always beside the picture",
         "bottom": "Always below the picture"}                  # where the controls pane goes
NAV_KEYS = {"left": "mvKey_Left", "right": "mvKey_Right", "home": "mvKey_Home", "end": "mvKey_End"}
CONFIG_PATH = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~/.config"),
                           "cim-desktop", "config.json")
WARN, ERR, OK, MUTED = (252, 211, 77), (248, 113, 113), (74, 222, 128), (140, 146, 158)
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
)
## @brief Fonts a label falls back to when the window's font lacks one of its symbols (Dear
#  PyGui cannot merge fonts: the item takes the first font that has all of it). Each has
#  Latin letters too, so "★ Rate" stays whole.
FALLBACK_FONTS = (
    "C:/Windows/Fonts/seguisym.ttf",                     # Segoe UI Symbol: stars, arrows, shapes
    "C:/Windows/Fonts/seguiemj.ttf",                     # Segoe UI Emoji (its outline glyphs)
    "/System/Library/Fonts/Apple Symbols.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf",
    "/usr/share/fonts/truetype/libreoffice/opens___.ttf", # OpenSymbol
)
FONT_TAG = "cim_font_{}"


def load_config():
    """! @brief The remembered connection (server URL, username, start-local choice)."""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            out = json.load(f)
        return out if isinstance(out, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    """! @brief Remember the connection. Passwords and keys are never written."""
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
    except OSError:
        pass


def run_callbacks(jobs):
    """! @brief dpg.run_callbacks, but a parameter with a default keeps it. dpg's fills every
    parameter from (sender, app_data, user_data), so the loop-variable idiom
    `lambda s, a, u=i: ...` got user_data (None) in place of i."""
    for job in jobs or ():
        fn = job[0]
        if fn is None:
            continue
        params = inspect.signature(fn).parameters.values()
        if any(p.kind is p.VAR_POSITIONAL for p in params):
            n = 3
        else:
            n = sum(1 for p in params if p.default is p.empty
                    and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD))
        fn(*job[1:1 + min(n, 3)])


def open_with_system(path):
    """! @brief Hand a local file to the OS's default application."""
    if os.name == "nt":
        os.startfile(path)  # noqa: S606 - the user asked to open their own file
    else:
        subprocess.Popen(["xdg-open", path])


def _short(text, n):
    """! @brief `text` cut to `n` characters (a trailing ~ marks the cut)."""
    text = str(text)
    return text if len(text) <= n else text[:max(1, n - 1)] + "~"


class Desktop:
    """! @brief The desktop app: one instance owns the window, the session and the server."""

    def __init__(self, url=None, start_local=None, username="", api_key="", keep_server=False,
                 link=None, link_path=None):
        self.cfg = load_config()
        self.url = (url or self.cfg.get("url") or DEFAULT_URL).rstrip("/")
        # the encrypted link (route.py): the mode, its pairing file, and while it is up the
        # tunnel and its 127.0.0.1 address, which every request then goes to (api_url)
        self.link_mode = route.mode_of(link or self.cfg.get("link") or "auto")
        self.link_path = link_path or route.default_path(CONFIG_PATH)
        self.link_pub = ""                # the key of the server the link is known to reach (saved.py)
        self.unlinked = set()             # paired URLs the user let go over plain HTTP until the app closes
        self.saved_path = os.path.join(os.path.dirname(CONFIG_PATH), "servers.json")
        self.library = None               # (url, username) of the library the window shows
        self.tunnel = None
        self.api_url = self.url
        self.start_local = self.cfg.get("start_local", False) if start_local is None else start_local
        self.username = username or self.cfg.get("username", "")
        self.api_key = api_key
        self.keep_server = keep_server
        self.restarting = False           # the server is restarting: polls wait
        self.server = ServerManager(self.url)
        self.client = None
        self.user = None
        self.pool = ThreadPoolExecutor(4, thread_name_prefix="cim-api")
        self.thumb_pool = ThreadPoolExecutor(6, thread_name_prefix="cim-thumb")
        self.q = queue.Queue()
        self.timers = []                      # heap of (when, seq, fn)
        self._seq = 0
        # the open file and the selection (window.currentFile / selectedFiles)
        self.current, self.meta, self.selected, self.anchor, self.opened = None, {}, set(), None, None
        self.meta_for = None                  # the file whose metadata self.meta holds
        self.regions, self.region_idx = [], -1
        self.regions_saved = "[]"             # self.regions as read from the file (JSON)
        # server data
        self.state, self.module_ui, self.modules = {}, {}, {}
        # the panes: the sizes dragged to (pixels; layout.pane_sizes), the ones shown, where the
        # controls go (DOCKS) and whether the columns are mirrored (the gallery on the right)
        self.sizes = {k: int(self.cfg.get(k) or 0) for k in ("left_w", "right_w", "bottom_h", "top_w",
                                                             "top_h", "side_w")}
        self.shown = {}
        self.dock = self.cfg.get("dock") if self.cfg.get("dock") in DOCKS else "auto"
        self.flip = bool(self.cfg.get("flip"))
        self.stacked = False                  # the controls are under the picture now
        self._drag = None                     # (bar or grip, x, y, the sizes at its start)
        self._drop = None                     # the side a dragged pane would land on
        self._tab_drag = None                 # (tab bar, tab) pressed
        self._nav_after_load = None
        self.gallery, self.viewer, self.controls = GalleryPane(self), ViewerPane(self), ControlsPane(self)
        # settings
        self.pages, self.page_id, self.pending, self.user_pending = [], None, {}, {}
        self.status_text = ""
        # the look (theme.py: the server's palette, scheme and layout) and the modules'
        # own desktop code (extensions.py)
        self.look = theme.Look()
        self.colors = self.look.ui()
        self.ext = extensions.Registry()
        self.code_from = None           # extensions.SERVER / LOCAL / None: what the module code ran from
        self.events = extensions.Events(lambda t: self.notify(t, ERR))
        self.layout_obj, self.layout_for = None, None   # the active layout's desktop code
        self.left_tab = "gallery"         # the active left tab's id
        self.viewing = False              # a file is open over the gallery (layout columns "gallery")
        self.meta_shown = False           # ... with its controls beside it (Meta)
        self._labels = []                 # (item, key, english, attr): texts that follow the locale
        self._msg_seq = 0
        self._theme_items = {}            # theme tag -> {colour constant: theme colour item}

    # -- plumbing ------------------------------------------------------------------
    def keep(self, **choices):
        """! @brief Remember the window's choices in config.json."""
        self.cfg.update(choices)
        save_config(self.cfg)

    def bg(self, fn, then=None, fail=None, pool=None):
        """! @brief Run fn() on a worker; then(result) / fail(exc) back on the GUI thread.
        @return the job's future (done once fn has run)."""
        c = self.client

        def job():
            try:
                r = fn()
            except Exception as e:      # reported in the window, never lost
                if isinstance(e, AuthError) and c is not None and self.client is not c:
                    return              # of a session already left: not this one's to end
                self.q.put(lambda e=e: (fail or self.fail)(e))   # bound now: `e` is cleared after except
                return
            if then:
                self.q.put(lambda: then(r))
        return (pool or self.pool).submit(job)

    def ui(self, fn):
        """! @brief Queue fn for the GUI thread (from a worker)."""
        self.q.put(fn)

    def after(self, seconds, fn):
        """! @brief Run fn on the GUI thread in `seconds`."""
        self._seq += 1
        heapq.heappush(self.timers, (time.time() + seconds, self._seq, fn))

    def pump(self):
        """! @brief Apply queued GUI updates and due timers (once per frame)."""
        for _ in range(PUMP_PER_FRAME):
            try:
                fn = self.q.get_nowait()
            except queue.Empty:
                break
            self._call(fn)
        now = time.time()
        while self.timers and self.timers[0][0] <= now:
            _, _, fn = heapq.heappop(self.timers)
            self._call(fn)

    def _call(self, fn):
        """! @brief Run one queued GUI update; an exception becomes a status message."""
        try:
            fn()
        except Exception as e:
            self.notify("internal error: {}".format(e), ERR)

    def fail(self, e):
        """! @brief A failed call: back to the sign-in window when signed out, else a message."""
        if isinstance(e, AuthError):
            self.notify(str(e), ERR)
            self.show_login(str(e))
            return
        self.notify(str(e) or e.__class__.__name__, ERR)

    def notify(self, text, color=None):
        """! @brief The status bar's message."""
        if dpg.does_item_exist("sb_msg"):
            dpg.set_value("sb_msg", time.strftime("%H:%M:%S ") + str(text))
            dpg.configure_item("sb_msg", color=color or self.colors["text"])
            self._msg_seq += 1
            mine = self._msg_seq
            # a message is news, not state: it goes once read (an error stays longer)
            self.after(30 if color == ERR else 12, lambda: mine == self._msg_seq
                       and dpg.does_item_exist("sb_msg") and dpg.set_value("sb_msg", ""))

    # -- texts, permissions, the look ---------------------------------------------------
    def label(self, item, key, english, attr="label"):
        """! @brief Give `item` the locale's text for `key` (the page's t(key)), now and each
        time the server's strings are read; `attr`: label, value (a text) or hint."""
        self._labels.append((item, key, english, attr))
        self._set_label(item, key, english, attr)

    @staticmethod
    def _set_label(item, key, english, attr):
        if not dpg.does_item_exist(item):
            return
        text = schema.plain(schema.t(key, english))
        if attr == "value":
            dpg.set_value(item, text)
        else:
            dpg.configure_item(item, **{attr: text})

    def apply_strings(self):
        """! @brief Re-apply every registered text (after GET /api/i18n)."""
        self._labels = [lab for lab in self._labels if dpg.does_item_exist(lab[0])]
        for lab in self._labels:
            self._set_label(*lab)

    def may(self, feature, level="read"):
        """! @brief Whether the signed-in user has `feature` at `level` (the page's
        CIMFeatures.allowed / data-write-gate); everything while auth is off or for an admin."""
        u = self.user or {}
        if not u or not feature:
            return True
        v = (u.get("features") or {}).get(feature)
        if v is False:
            return False                    # this machine can't run it (features map), even for an admin
        if u.get("is_admin") or v is None:
            return True                     # an admin; a feature this server doesn't gate
        return int(v) >= (2 if level == "write" else 1)

    def button_theme(self, item, variant):
        """! @brief Colour a button as the page's cim-btn-<variant> (theme.py; refreshed with
        the look). "run" and "sync" are the AI Tooling's Run and Sync buttons."""
        if dpg.does_item_exist(item):
            tag = "btn_theme_" + (variant or "secondary")
            dpg.bind_item_theme(item, tag if dpg.does_item_exist(tag) else self._variant_theme(variant))

    def _variant_theme(self, variant):
        tag = "btn_theme_" + (variant or "secondary")
        look = self.look
        if variant == "run":                  # bg-indigo-600 hover:bg-indigo-500
            fill, hover, act, text = look.fill("accent2", 600), look.fill("accent2", 500), \
                look.fill("accent2", 400), (255, 255, 255)
        elif variant == "sync":               # bg-gray-700 border-sky-700 text-sky-300
            fill, hover, act, text = look.c("gray", 700), look.c("gray", 600), look.c("gray", 500), \
                look.c("accent3", 300)
        else:
            fill, hover, act, text = look.variant(variant)
        cols = [(dpg.mvThemeCol_Button, fill), (dpg.mvThemeCol_ButtonHovered, hover),
                (dpg.mvThemeCol_ButtonActive, act), (dpg.mvThemeCol_Text, text)]
        styles = []
        if variant == "sync":
            cols.append((dpg.mvThemeCol_Border, look.c("accent3", 700)))
            styles = [(dpg.mvStyleVar_FrameBorderSize, (1,))]
        return self._themed(tag, dpg.mvButton, cols, styles)

    def apply_look(self, payload=None):
        """! @brief Take the server's theming (GET /api/theme) and redraw the window's colours:
        the palette's ramps, the scheme, and the layout's desktop spec."""
        if payload is not None:
            self.look = theme.Look(payload)
            self.colors = self.look.ui()
        # the variant themes take the new palette in place (the buttons stay bound to them)
        for tag in list(self._theme_items):
            if tag.startswith("btn_theme_"):
                self._variant_theme(tag[len("btn_theme_"):])
        self._theme()
        dpg.set_global_font_scale(float(self.look.layout.get("scale") or 1.0))
        self.apply_layout()

    def apply_layout(self):
        """! @brief What the layout leaves out, and its columns (theming desktop spec)."""
        look = self.look
        for part, items in (("search_box", ("search_input", "search_tools")), ("folder", ("folder_crumbs", "folder_tree_btn")),
                            ("upload", ("btn_upload_files", "btn_upload_folder")),
                            ("view_switch", ("gallery_view_combo",)),
                            ("region_toggles", ("toggle_regions", "toggle_masks", "overlay_layers"))):
            for it in items:
                if dpg.does_item_exist(it) and look.hidden(part):
                    dpg.configure_item(it, show=False)
                elif dpg.does_item_exist(it) and part in ("search_box", "upload", "region_toggles"):
                    dpg.configure_item(it, show=True)
        if look.hidden("bulk_bar") and dpg.does_item_exist("bulk_bar"):
            dpg.configure_item("bulk_bar", show=False)
        if not look.gallery_only:
            self.viewing = self.meta_shown = False
        # (viewer_nav too: empty after hidden buttons it would take the whole row, and the file's name go out of view)
        for b in ("btn_viewer_back", "btn_viewer_meta", "viewer_nav"):
            if dpg.does_item_exist(b):
                dpg.configure_item(b, show=look.gallery_only)
        if self.gallery.crumbs:
            self.gallery.sync_row()
        self.layout_columns()
        self.run_layout_code()

    def run_layout_code(self):
        """! @brief The active layout's own desktop code (its module's desktop/*.py, ext.layout):
        the old layout's released, the new one applied. Same layout: left as it is."""
        want = self.look.layout_id if self.look.layout_id in self.ext.layouts else None
        if want == self.layout_for and (want is None or self.layout_obj is not None):
            return
        if self.layout_obj is not None:
            try:
                self.layout_obj.release()
            except Exception as e:
                self.notify("layout {}: {}".format(self.layout_for, e), ERR)
        self.layout_obj, self.layout_for = None, want
        if want is None:
            return
        try:
            self.layout_obj = self.ext.layouts[want][1](self)
            self.layout_obj.apply()
        except Exception as e:
            self.layout_obj = None
            self.notify("layout {}: {}".format(want, e), ERR)

    # -- the panes' places -------------------------------------------------------------------
    def place_panes(self, dock=None, flip=None):
        """! @brief Move the panes and remember it: the controls (DOCKS) and the columns' order."""
        self.dock = self.dock if dock is None else dock
        self.flip = self.flip if flip is None else bool(flip)
        dpg.set_value("mi_dock", DOCKS[self.dock])
        dpg.set_value("mi_flip", self.flip)
        self.keep(dock=self.dock, flip=self.flip)
        self.layout_columns()

    def reset_panes(self):
        """! @brief View > Reset the layout: the sizes, places and tab order the window came with."""
        self.sizes = dict.fromkeys(self.sizes, 0)
        self.keep(tabs={}, **self.sizes)
        self.place_panes("auto", False)
        if self.client:
            self.gallery.build_panel_tabs()
            self.controls.declared()

    def drop_pane(self, pane, side):
        """! @brief The pane dragged by its grip was let go on `side` (layout.drop_side); where
        it already is, nothing changes."""
        here = ("right" if self.flip else "left") if pane == "left" else \
            "bottom" if self.stacked else "left" if self.flip else "right"
        if side == here:
            return
        if pane == "left":
            self.place_panes(flip=side == "right")
        elif side == "bottom":
            self.place_panes(dock="bottom")
        else:
            self.place_panes(dock="side", flip=side == "left")

    def tab_under_mouse(self):
        """! @brief (tab bar, tab) of the movable tab at the pointer, or None. By its rectangle:
        nothing else counts as hovered while a tab is held."""
        x, y = dpg.get_mouse_pos(local=False)
        # a window over the panes (a dialog, a menu) takes the click, not the tab under it
        if self._tab_drag is None and not any(dpg.is_item_hovered(p) for p in ("left_pane", "controls_pane")):
            return None
        for bar, pane in zip(TAB_BARS, ("left_pane", "controls_pane")):
            if not dpg.is_item_shown(pane) or not dpg.is_item_shown(bar):
                continue
            for t in dpg.get_item_children(bar, 1) or []:
                st = dpg.get_item_state(t)
                if not dpg.get_item_type(t).endswith("mvTab") or not dpg.is_item_shown(t) or not st.get("visible"):
                    continue
                (x0, y0), (x1, y1) = st.get("rect_min", (0, 0)), st.get("rect_max", (0, 0))
                if x0 <= x < x1 and y0 <= y < y1:
                    return bar, dpg.get_item_alias(t)
        return None

    def order_tabs(self, bar):
        """! @brief Put a tab bar's tabs in the order the user dragged them to."""
        saved = (self.cfg.get("tabs") or {}).get(bar)
        if saved:
            have = {dpg.get_item_alias(t) or str(t): t for t in dpg.get_item_children(bar, 1) or []}
            dpg.reorder_items(bar, 1, [have[a] for a in layout.saved_order(list(have), saved)])

    def move_tab(self, bar, tab, target):
        """! @brief A tab was dropped on another: it takes that place, and the order is remembered."""
        have = [dpg.get_item_alias(t) or str(t) for t in dpg.get_item_children(bar, 1) or []]
        self.keep(tabs=dict(self.cfg.get("tabs") or {}, **{bar: layout.move_over(have, tab, target)}))
        self.order_tabs(bar)

    def on_release(self):
        """! @brief The left button let go: a dragged tab lands; then the gallery's own drags."""
        if self._tab_drag:
            over = self.tab_under_mouse()
            if over and over[0] == self._tab_drag[0] and over != self._tab_drag:
                self.move_tab(*self._tab_drag, over[1])
            self._tab_drag = None
        if self.client:
            self.gallery.release()

    def close_viewer(self):
        """! @brief Back to the gallery (layout columns "gallery")."""
        self.viewing = self.meta_shown = False
        self.layout_columns()
        self.events.emit("viewer_closed")

    def toggle_meta(self):
        """! @brief Meta: the layout's own (its desktop code's toggle_meta), else the controls
        beside the open file."""
        if self.layout_obj is not None and hasattr(self.layout_obj, "toggle_meta"):
            self.layout_obj.toggle_meta()
            return
        self.meta_shown = not self.meta_shown
        self.layout_columns()

    def ask(self, text, default, on_ok):
        """! @brief A one-line question (the page's prompt()): on_ok(answer) on OK / Enter."""
        if dpg.does_item_exist("ask_win"):
            dpg.delete_item("ask_win")
        vw, vh = self._viewport_size()

        def ok(*_):
            v = dpg.get_value("ask_input")
            dpg.delete_item("ask_win")
            on_ok(v)
        with dpg.window(tag="ask_win", label=schema.t("common.ok", "OK"), modal=True, no_resize=True,
                        width=440, pos=(vw // 2 - 220, vh // 2 - 70)):
            dpg.add_text(text, wrap=420)
            dpg.add_input_text(tag="ask_input", default_value=default or "", width=-1, on_enter=True, callback=ok)
            with dpg.group(horizontal=True):
                dpg.add_button(label=schema.t("common.ok", "OK"), width=80, callback=ok)
                dpg.add_button(label=schema.t("common.cancel", "Cancel"), width=80,
                               callback=lambda: dpg.delete_item("ask_win"))
        dpg.focus_item("ask_input")

    def texture(self, url, size, then):
        """! @brief Load a picture from the server (a thumbnail, /api/crop, a module's route) as a
        texture no larger than `size` px: then(texture, w, h) on the GUI thread. The caller
        deletes it (dpg.delete_item) when done with it."""
        c = self.client
        if c is None:
            return

        def work():
            status, data = c.get_bytes(url)
            im = imaging.decode(data, size) if status == 200 else None
            return imaging.to_texture(im) if im is not None else None

        def done(r):
            if r is not None:
                w, h, buf = r
                then(dpg.add_static_texture(w, h, buf, parent="texreg"), w, h)
        self.bg(work, done, lambda e: None, pool=self.thumb_pool)

    def search(self, query):
        """! @brief Show the gallery listing `query` (the search box's text), over everything open."""
        if self.viewing:
            self.close_viewer()
        self.gallery.select_tab("tab_gallery")
        dpg.set_value("search_input", query)
        self.gallery.query = query
        self.gallery.load()

    def review_count(self):
        """! @brief The Review tab's count (review.js refreshReviewCount)."""
        if not self.client or not self.may("tab.review"):
            return
        self.bg(lambda: self.client.get("/api/review_list", offset=0, limit=1),
                lambda d: self.set_review_count(int(d.get("total") or 0)), lambda e: None)

    def set_review_count(self, n):
        if dpg.does_item_exist("ltab_review"):
            label = schema.t("tabs.review", "Review")
            dpg.configure_item("ltab_review", label=label + ("  " + schema.compact_count(n) if n else ""))

    def post(self, path, payload, then=None, refresh=False, label=None):
        """! @brief POST in the background, after an edit still being saved; show the reply's
        message; optionally reload the page."""
        c, edit = self.client, self.controls.flush()

        def work():
            if edit:
                edit.result()
            r = c.post(path, payload)
            return c.await_job(r, lambda j: self.ui(lambda: self.notify(
                "{}: {}/{}".format(j.get("label") or label or "working", j.get("done", 0), j.get("total", 0)))))

        def done(r):
            if schema.reply_ok(r):
                self.report(r, label or "done", ": ok")
                if refresh:
                    self.gallery.load()
                if then:
                    then(r)
            else:
                self.notify("{} failed: {}".format(label or path, r.get("error", "")), ERR)
        self.bg(work, done)

    def report(self, r, label, done=""):
        """! @brief Say how a finished action went: its message, or how many items failed."""
        bad = schema.failures(r)
        if bad:
            self.notify(schema.t("module_ui.some_failed", "{action}: {n} failed ({error})", action=label,
                                 n=len(bad), error=bad[0]), ERR)
        else:
            self.notify(r.get("message") or r.get("note") or label + done, OK)

    def confirm(self, text, on_yes, on_no=None, yes="Yes", no="Cancel"):
        """! @brief A small yes / no dialog (on_no: run on the second button too)."""
        if dpg.does_item_exist("confirm_win"):
            dpg.delete_item("confirm_win")
        vw, vh = self._viewport_size()
        with dpg.window(tag="confirm_win", label="Confirm", modal=True, no_resize=True,
                        width=420, pos=(vw // 2 - 210, vh // 2 - 80)):
            dpg.add_text(text, wrap=400)
            with dpg.group(horizontal=True):
                dpg.add_button(label=yes, width=max(80, 9 * len(yes)),
                               callback=lambda: (dpg.delete_item("confirm_win"), on_yes()))
                dpg.add_button(label=no, width=max(80, 9 * len(no)),
                               callback=lambda: (dpg.delete_item("confirm_win"), on_no and on_no()))

    # -- window --------------------------------------------------------------------
    def build(self, viewport=True):
        """! @brief Create the context, theme, every window and (unless told not to) the viewport.
        @param viewport  False builds every widget without a window on screen (the tests)."""
        dpg.create_context()
        dpg.configure_app(manual_callback_management=True)
        self._font()
        self._theme()
        with dpg.texture_registry(tag="texreg"):
            w, h, buf = imaging.placeholder(4, 4)
            dpg.add_static_texture(w, h, buf, tag="tex_blank")
        self._file_dialogs()
        self.build_main()
        self.build_login()
        self._theme()
        if not viewport:
            return
        dpg.create_viewport(title="CIM", width=1500, height=950, min_width=1270, min_height=700)
        dpg.set_viewport_resize_callback(lambda: self.layout_columns())
        dpg.setup_dearpygui()
        dpg.show_viewport()
        dpg.set_primary_window("main", True)
        dpg.configure_item("main", no_scrollbar=True, no_scroll_with_mouse=True)     # the panes scroll, it does not
        self.layout_columns()

    def _font(self):
        """! @brief Use a system TTF when one is found (the built-in font is ASCII only), and load
        the installed fallback fonts: a label whose symbols the window's font lacks is drawn
        in the first that has them all (schema.fit_text, panels.fit)."""
        path = next((p for p in FONT_CANDIDATES if os.path.isfile(p)), None)
        if not path:
            schema.set_fonts([])
            return
        fonts = [path] + [p for p in FALLBACK_FONTS if os.path.isfile(p) and
                          os.path.normcase(os.path.abspath(p)) != os.path.normcase(os.path.abspath(path))]
        loaded = []
        with dpg.font_registry():
            for i, p in enumerate(fonts):
                tag = FONT_TAG.format(len(loaded))
                try:                       # DearPyGui 2 loads glyph ranges as text needs them
                    dpg.add_font(p, 16, tag=tag)
                    loaded.append(p)
                except Exception:          # a font it cannot read: skip it
                    continue
        schema.set_fonts(loaded)
        dpg.bind_font(FONT_TAG.format(0))

    def _themed(self, tag, component, colors, styles=()):
        """! @brief Theme `tag` with `colors` [(dpg colour constant, rgb)], made on first use and
        updated in place after (a bound theme can't be deleted and made again)."""
        items = self._theme_items.setdefault(tag, {})
        if not dpg.does_item_exist(tag):
            items.clear()
            with dpg.theme(tag=tag):
                with dpg.theme_component(component):
                    for k, v in styles:
                        dpg.add_theme_style(k, *v)
                    for k, v in colors:
                        items[k] = dpg.add_theme_color(k, v)
            return tag
        for k, v in colors:
            if k in items:
                dpg.set_value(items[k], list(v) + [255] * (4 - len(v)))
        return tag

    def _theme(self):
        """! @brief The window's theme from the look (theme.py: the page's colours in the
        palette and scheme the server chose) and the drag bars'."""
        col = self.colors
        self._themed("theme_main", dpg.mvAll, [
            (dpg.mvThemeCol_WindowBg, col["window"]), (dpg.mvThemeCol_ChildBg, col["window"]),
            (dpg.mvThemeCol_PopupBg, col["child"]), (dpg.mvThemeCol_MenuBarBg, col["child"]),
            (dpg.mvThemeCol_FrameBg, col["frame"]), (dpg.mvThemeCol_FrameBgHovered, col["frame_hover"]),
            (dpg.mvThemeCol_FrameBgActive, col["frame_hover"]),
            (dpg.mvThemeCol_Button, col["button"]), (dpg.mvThemeCol_ButtonHovered, col["button_hover"]),
            (dpg.mvThemeCol_ButtonActive, col["button_active"]), (dpg.mvThemeCol_Text, col["text"]),
            (dpg.mvThemeCol_TextDisabled, col["muted"]), (dpg.mvThemeCol_Border, col["border"]),
            (dpg.mvThemeCol_Separator, col["border"]), (dpg.mvThemeCol_Header, col["header"]),
            (dpg.mvThemeCol_HeaderHovered, col["header_hover"]), (dpg.mvThemeCol_HeaderActive, col["header_hover"]),
            (dpg.mvThemeCol_Tab, col["tab"]), (dpg.mvThemeCol_TabHovered, col["tab_hover"]),
            (dpg.mvThemeCol_TabActive, col["tab_active"]),
            (dpg.mvThemeCol_CheckMark, col["check"]), (dpg.mvThemeCol_SliderGrab, col["grab"]),
            (dpg.mvThemeCol_TitleBgActive, col["child"]), (dpg.mvThemeCol_TitleBg, col["child"]),
            (dpg.mvThemeCol_ScrollbarBg, col["window"])],
            styles=[(dpg.mvStyleVar_FrameRounding, (4,)), (dpg.mvStyleVar_WindowRounding, (6,)),
                    (dpg.mvStyleVar_ChildRounding, (4,)), (dpg.mvStyleVar_TabRounding, (3,)),
                    (dpg.mvStyleVar_ItemSpacing, (6, 6)), (dpg.mvStyleVar_FramePadding, (8, 4))])
        dpg.bind_theme("theme_main")
        self._themed("theme_splitter", dpg.mvButton, [
            (dpg.mvThemeCol_Button, col["border"]), (dpg.mvThemeCol_ButtonHovered, col["accent_text"]),
            (dpg.mvThemeCol_ButtonActive, col["accent"])], styles=[(dpg.mvStyleVar_FrameRounding, (0,))])
        for sp in SPLITTERS:
            if dpg.does_item_exist(sp):
                dpg.bind_item_theme(sp, "theme_splitter")
        # the media stage stays dark in either scheme (gen_palette_light ISLANDS: bg-black)
        self._themed("theme_stage", dpg.mvChildWindow, [(dpg.mvThemeCol_ChildBg, (0, 0, 0))])
        if dpg.does_item_exist("canvas_container"):
            dpg.bind_item_theme("canvas_container", "theme_stage")
        for item, key in (("ai_tooling_title", "ai_title"), ("brand_name", "title")):
            if dpg.does_item_exist(item):
                dpg.configure_item(item, color=col[key])

    def _file_dialogs(self):
        """! @brief The upload pickers: files, and a folder."""
        for tag, folders in (("dlg_files", False), ("dlg_folder", True)):
            with dpg.file_dialog(tag=tag, show=False, directory_selector=folders, width=760, height=480,
                                 file_count=0 if folders else 500, modal=True,
                                 callback=lambda s, a, u=folders: self.upload_chosen(a, u)):
                if not folders:
                    dpg.add_file_extension(".*")

    def build_main(self):
        """! @brief The primary window: menu bar, the three columns with their drag bars, status bar."""
        with dpg.window(tag="main"):
            with dpg.menu_bar():
                with dpg.menu(label="File"):
                    dpg.add_menu_item(label="Upload files...", callback=lambda: self.pick("dlg_files"))
                    dpg.add_menu_item(label="Upload a folder...", callback=lambda: self.pick("dlg_folder"))
                    dpg.add_separator()
                    dpg.add_menu_item(label="Sign out", callback=self.sign_out)
                    dpg.add_menu_item(label="Quit", callback=dpg.stop_dearpygui)
                with dpg.menu(label="View"):
                    dpg.add_menu_item(label="Refresh", shortcut="F5", callback=self.reload_all)
                    dpg.add_menu_item(label="Folder view", check=True, tag="mi_folder_view",
                                      default_value=self.gallery.folder_view,
                                      callback=lambda s, a: self.gallery.set_folder_view(a))
                    dpg.add_separator()
                    with dpg.menu(label="Editor pane"):
                        dpg.add_radio_button(list(DOCKS.values()), tag="mi_dock", default_value=DOCKS[self.dock],
                                             callback=lambda s, a: self.place_panes(
                                                 dock=next(k for k, v in DOCKS.items() if v == a)))
                    dpg.add_menu_item(label="Gallery on the right", check=True, tag="mi_flip", default_value=self.flip,
                                      callback=lambda s, a: self.place_panes(flip=a))
                    dpg.add_menu_item(label="Reset the layout", callback=self.reset_panes)
                with dpg.menu(label="Settings"):
                    dpg.add_menu_item(label="Settings...", callback=self.open_settings)
                    dpg.add_menu_item(label="Modules...", callback=self.open_modules)
                with dpg.menu(label="Server"):
                    dpg.add_menu(label="Saved servers", tag="menu_saved")
                    dpg.add_menu_item(label="Open the web app", callback=lambda: webbrowser.open(self.api_url))
                    dpg.add_menu_item(label="Pair this app for the encrypted link", callback=self.pair_from_app)
                    dpg.add_menu_item(label="Run this server's desktop code", check=True, tag="mi_code_trust",
                                      default_value=self.code_trusted(),
                                      callback=lambda s, a: self.set_code_trusted(a))
                    dpg.add_menu_item(label="Server log", callback=self.open_log)
                    dpg.add_menu_item(label="Restart local server", callback=self.restart_server)
                    dpg.add_menu_item(label="Keep the local server running on exit", check=True,
                                      default_value=self.keep_server,
                                      callback=lambda s, a: setattr(self, "keep_server", a))
                with dpg.menu(label="Help"):
                    dpg.add_menu_item(label="About", callback=self.about)
            # (a pane without a border has no padding unless asked: its widgets would touch the bars)
            pane = {"height": -STATUS_H, "border": False, "always_use_window_padding": True}
            with dpg.group(tag="columns", horizontal=True, horizontal_spacing=0):
                with dpg.child_window(tag="left_pane", width=layout.MIN_LEFT, **pane):
                    self.gallery.build("left_pane")
                dpg.add_button(tag="left_splitter", width=SPLIT_W, height=-STATUS_H)
                with dpg.group(tag="file_side", horizontal=True, horizontal_spacing=0):
                    with dpg.child_window(tag="editor_region", width=-layout.MIN_RIGHT, **pane):
                        self.viewer.build("editor_region")
                    dpg.add_button(tag="controls_splitter", width=SPLIT_W, height=-STATUS_H)
                    with dpg.child_window(tag="controls_pane", width=layout.MIN_RIGHT, **pane):
                        self.controls.build("controls_pane")
            for grip in GRIPS:
                with dpg.tooltip(grip):
                    dpg.add_text("", tag=grip + "_tip")
            self.label("left_grip_tip", "desktop.drag_gallery", "Drag to the other side of the window", attr="value")
            self.label("controls_grip_tip", "desktop.drag_controls",
                       "Drag to the left, the right or the bottom of the window", attr="value")
            with dpg.group(horizontal=True):
                dpg.add_text("", tag="sb_msg")
                dpg.add_spacer(width=30)
                dpg.add_text("", tag="sb_status", color=MUTED)
                dpg.add_spacer(width=30)
                dpg.add_text("not connected", tag="sb_server", color=MUTED)
        with dpg.handler_registry():
            dpg.add_key_press_handler(callback=lambda s, k: self.on_key(k))
            for used in (dpg.add_mouse_move_handler, dpg.add_mouse_wheel_handler, dpg.add_mouse_click_handler,
                         dpg.add_key_press_handler):
                used(callback=lambda: Use.touch())
            dpg.add_mouse_click_handler(button=dpg.mvMouseButton_Left, callback=lambda: self.on_click())
            dpg.add_mouse_double_click_handler(button=dpg.mvMouseButton_Left,
                                               callback=lambda: self.client and self.gallery.double_click())
            dpg.add_mouse_release_handler(button=dpg.mvMouseButton_Left, callback=lambda: self.on_release())
            dpg.add_mouse_click_handler(button=dpg.mvMouseButton_Right,
                                        callback=lambda: self.client and self.gallery.right_click())
        dpg.add_viewport_drawlist(tag="drop_marks", front=True)      # where a dragged pane or tab lands

    # -- columns and keys -------------------------------------------------------------
    def layout_columns(self):
        """! @brief Place and size the panes (layout.pane_sizes): the gallery, the picture and the
        controls beside it or, for a wide picture, under it (viewer.js applyMediaLayout)."""
        vw, vh = self._viewport_size()
        simple = self.look.gallery_only
        # Simple / Intermediate: the gallery is the window; an open file covers it, with its
        # controls while Meta is on
        folder = simple and not self.viewing and bool(self.gallery.picked)    # its controls beside the grid
        controls = not simple or folder or (self.viewing and self.meta_shown)
        self.stacked = stacked = not folder and (
            self.dock == "bottom" or (self.dock == "auto" and layout.is_wide(*self.viewer.size)))
        s = self.shown = layout.pane_sizes(self.sizes, vw - 16, vh - CHROME_H, stacked, has_left=not simple,
                                           scale=float(self.look.layout.get("scale") or 1.0), bar=SPLIT_W)
        for item, on in (("left_pane", not simple or not self.viewing), ("left_splitter", not simple),
                         ("editor_region", not simple or self.viewing), ("controls_splitter", controls),
                         ("controls_pane", controls)):
            dpg.configure_item(item, show=on)
        self._order("columns", ("left_pane", "left_splitter", "file_side"), self.flip)
        self._order("file_side", ("editor_region", "controls_splitter", "controls_pane"), self.flip and not stacked)
        dpg.configure_item("file_side", horizontal=not stacked)
        # what the last item of the file's side leaves for the gallery on the right of it
        fill = -(s["left_w"] + SPLIT_W) if self.flip and not simple else -1
        beside = -(s["right_w"] + SPLIT_W)
        dpg.configure_item("left_pane", width=s["left_w"] if not simple else beside if folder and not self.flip else -1)
        if stacked:
            under = s["bottom_h"] + SPLIT_W + 12 if controls else 0       # 12: the spacing around the bar
            dpg.configure_item("editor_region", width=fill, height=-(STATUS_H + under))
            dpg.configure_item("controls_splitter", width=fill, height=SPLIT_W)
            dpg.configure_item("controls_pane", width=fill)
        else:
            dpg.configure_item("editor_region", width=beside if controls and not self.flip else fill, height=-STATUS_H)
            dpg.configure_item("controls_splitter", width=SPLIT_W, height=-STATUS_H)
            dpg.configure_item("controls_pane", width=s["right_w"])
        self.controls.arrange(stacked, s)
        self.viewer.size_side(s["side_w"])

    @staticmethod
    def _order(group, items, mirrored):
        """! @brief Put a group's items in this order (or mirrored)."""
        want = [dpg.get_alias_id(i) for i in (reversed(items) if mirrored else items)]
        if list(dpg.get_item_children(group, 1)) != want:
            dpg.reorder_items(group, 1, want)

    def tick(self):
        """! @brief Once per frame: a drag on a bar, a grip or a tab, then the panes' own upkeep."""
        if not dpg.does_item_exist("left_splitter"):
            return
        self.drag(next((i for i in SPLITTERS + tuple(GRIPS) if dpg.is_item_active(i)), None),
                  *dpg.get_mouse_pos(local=False))
        self.gallery.tick()
        self.viewer.tick()
        if self.layout_obj is not None and hasattr(self.layout_obj, "tick"):
            self.layout_obj.tick()
        self.events.emit("tick")

    def drag(self, held, x, y):
        """! @brief Follow the pointer with the bar or grip held (None: none is, the last drag ends)."""
        if self._drag is not None and self._drag[0] != held:
            was, self._drag = self._drag[0], None
            if was in GRIPS and self._drop:
                self.drop_pane(GRIPS[was], self._drop)
            elif was in SPLITTERS:
                self.keep(**self.sizes)
            self._drop = None
        if held and self._drag is None:
            self._drag = (held, x, y, dict(self.shown))
        if held in SPLITTERS:
            _, x0, y0, start = self._drag
            out = -1 if self.flip else 1
            name, by = {
                "left_splitter": ("left_w", (x - x0) * out),
                "controls_splitter": ("bottom_h", y0 - y) if self.stacked else ("right_w", (x0 - x) * out),
                "top_splitter": ("top_w", x - x0) if self.stacked else ("top_h", y - y0),
                "side_splitter": ("side_w", x0 - x)}[held]
            if by or self.sizes[name]:
                self.sizes[name] = int(start[name] + by)
                self.layout_columns()
                self.sizes[name] = self.shown[name]        # as far as it went
        elif held in GRIPS:
            vw, vh = self._viewport_size()
            # a click on the grip is not a drag
            moved = abs(x - self._drag[1]) + abs(y - self._drag[2]) > 20
            self._drop = layout.drop_side(GRIPS[held], x, y, vw, vh) if moved else None
        self.mark_drop(held)

    def mark_drop(self, held):
        """! @brief Show where the dragged pane or tab would land."""
        dpg.delete_item("drop_marks", children_only=True)
        box = None
        if held in GRIPS and self._drop:
            vw, vh = self._viewport_size()
            w = self.shown["left_w" if held == "left_grip" else "right_w"]
            box = {"left": ((0, 30), (w, vh - STATUS_H)), "right": ((vw - w, 30), (vw, vh - STATUS_H)),
                   "bottom": ((0, vh - STATUS_H - self.shown["bottom_h"]), (vw, vh - STATUS_H))}[self._drop]
        elif self._tab_drag:
            over = self.tab_under_mouse()
            if over and over[0] == self._tab_drag[0] and over != self._tab_drag:
                box = (dpg.get_item_rect_min(over[1]), dpg.get_item_rect_max(over[1]))
        if box:
            col = tuple(self.colors["accent_text"][:3])
            dpg.draw_rectangle(*box, color=col + (255,), fill=col + (60,), thickness=2, parent="drop_marks")

    def typing(self):
        """! @brief True while a text box has the keyboard (keys are text then, not commands)."""
        try:
            # focus outlives a closed window (the sign-in box keeps it): only an input
            # that is being edited right now takes the keys
            item = dpg.get_focused_item()
            return bool(item) and "Input" in dpg.get_item_type(item) and dpg.is_item_active(item)
        except Exception:
            return False

    def on_key(self, key):
        """! @brief The web page's keys (globals.js): Left / Right / Home / End move through the
        gallery, Delete deletes the selection or the open file, Escape clears the selection."""
        focused = dpg.get_focused_item()
        if self.client and key in (dpg.mvKey_Return, dpg.mvKey_NumPadEnter) and focused \
                and dpg.get_item_alias(focused) == "search_input":
            self.gallery.search_now()
            return
        if not self.client or self.typing():
            return
        if key == dpg.mvKey_F5:
            self.reload_all()
            return
        if key == dpg.mvKey_Escape and self.gallery.press:     # a drag under way
            self.gallery.press = None
            return
        if key == dpg.mvKey_Escape and self.gallery.picked:
            self.gallery.pick_folder(None)
            return
        if key == dpg.mvKey_Escape and self.selected:
            self.set_selection(set())
            return
        if key == dpg.mvKey_Escape and self.viewing:
            self.close_viewer()
            return
        if key == dpg.mvKey_Delete:
            if self.selected:
                self.gallery.bulk_delete()
            elif self.current and not self.gallery.picked:     # not the file behind a folder's controls
                self.controls.delete_current()
            return
        ctrl = any(dpg.is_key_down(k) for k in (dpg.mvKey_LControl, dpg.mvKey_RControl, dpg.mvKey_LShift,
                                                dpg.mvKey_RShift, dpg.mvKey_LAlt, dpg.mvKey_RAlt))
        name = next((n for n, attr in NAV_KEYS.items() if key == getattr(dpg, attr)), None)
        if name and not ctrl:
            self.nav(name)
            return
        letter = next((c for c in "abcdefghijklmnopqrstuvwxyz0123456789"
                       if key == getattr(dpg, "mvKey_" + c.upper(), None)), None)
        if letter and not ctrl and not self.gallery.picked:
            panels.strip_key(self, letter)

    def nav(self, key):
        """! @brief Open the previous / next / first / last file (gallery.js CIMNav); past the
        last loaded file the next page loads first."""
        keys = self.gallery.keys()
        target = layout.step(keys, self.current, key)
        if target is None and key == "right" and self.gallery.more_to_load():
            self._nav_after_load = len(keys)
            self.gallery.load(reset=False)
            return
        if target:
            self.gallery.open_clicked(target)

    def on_click(self):
        self._tab_drag = self.tab_under_mouse()
        if self.client:
            self.gallery.click()
            self.viewer.click()

    def build_login(self):
        """! @brief The sign-in window (also where the server URL and local start are chosen)."""
        with dpg.window(tag="login", label="Connect to customimagemanager", no_close=True, no_collapse=True,
                        width=480, height=440, min_size=(480, 300), pos=(500, 200)):
            with dpg.group(tag="lg_saved_box", show=False):
                dpg.add_text("Saved servers", color=MUTED)
                dpg.add_group(tag="lg_saved")
                dpg.add_separator()
            dpg.add_input_text(tag="lg_url", label="Server", default_value=self.url, width=320)
            dpg.add_checkbox(tag="lg_local", label="Start a local server when none is running",
                             default_value=self.start_local)
            dpg.add_text("", tag="lg_boot", color=WARN, wrap=450)
            dpg.add_input_text(tag="lg_user", label="Username", default_value=self.username, width=320)
            dpg.add_input_text(tag="lg_pass", label="Password", password=True, width=320, on_enter=True,
                               callback=self.do_login)
            dpg.add_input_text(tag="lg_totp", label="Code", width=160, show=False, on_enter=True,
                               callback=self.do_login, hint="authenticator code")
            dpg.add_checkbox(tag="lg_stay", label="Stay signed in on this computer",
                             default_value=self.cfg.get("stay_signed_in", True))
            with dpg.tooltip("lg_stay"):
                dpg.add_text("Keeps this server's sign-in (not the password) until it expires or you sign out.",
                             wrap=320)
            with dpg.collapsing_header(label="Sign in with an API key instead"):
                dpg.add_input_text(tag="lg_key", label="API key", password=True, width=320,
                                   default_value=self.api_key, hint="cim_... (Settings > API keys)")
            with dpg.collapsing_header(label="Encrypted link (Remote access)", tag="lg_link_hdr",
                                       default_open=self.link_mode == "on"):
                dpg.add_combo(list(route.LABELS), tag="lg_link", label="Use", width=360,
                              default_value=route.label_of(self.link_mode), callback=self._link_mode_changed)
                dpg.add_text(route.status(self.link_file(self.url)), tag="lg_link_state", wrap=450, color=MUTED)
                with dpg.tree_node(label="Pair by code", tag="lg_code_node"):
                    dpg.add_text("1. Copy this app's code.\n2. In the web app, over HTTPS: Settings > "
                                 "My devices > Add, paste it.\n3. Paste the server's \"Code for the "
                                 "app\" below and press Pair.", wrap=430, color=MUTED)
                    with dpg.group(horizontal=True):
                        dpg.add_button(label="Show this app's code", callback=self.show_link_code)
                        dpg.add_button(label="Copy", tag="lg_link_copy", show=False,
                                       callback=lambda: dpg.set_clipboard_text(dpg.get_value("lg_link_mine")))
                    dpg.add_input_text(tag="lg_link_mine", readonly=True, width=420, show=False)
                    with dpg.group(horizontal=True):
                        dpg.add_input_text(tag="lg_link_code", width=310,
                                           hint="the server's Code for the app (fs1...)")
                        dpg.add_button(label="Pair", callback=self.pair_link)
            with dpg.group(horizontal=True):
                dpg.add_button(label="Connect", tag="lg_go", width=120, callback=self.do_login)
                dpg.add_button(label="Server log", callback=self.open_log)
            dpg.add_text("", tag="lg_msg", wrap=450)
        self.render_saved()

    @staticmethod
    def _viewport_size():
        """! @brief The window's client size (a 1500 x 950 stand-in when there is no window)."""
        try:
            w, h = dpg.get_viewport_client_width(), dpg.get_viewport_client_height()
        except Exception:
            w = h = 0
        return (w or 1500, h or 950)

    def pick(self, tag):
        """! @brief Show a file dialog once signed in."""
        if self.client:
            dpg.show_item(tag)

    def run(self):
        """! @brief Build, connect and run the render loop until the window closes."""
        self.build()
        self.start()
        try:
            while dpg.is_dearpygui_running():
                self.pump()
                self.tick()
                run_callbacks(dpg.get_callback_queue())
                dpg.render_dearpygui_frame()
        finally:
            self.shutdown()

    def shutdown(self):
        """! @brief Close the session; stop the server this app started unless told to keep it."""
        edit = self.controls.flush() if self.client else None
        if edit:
            wait([edit], timeout=10)
        if self.client and not self.remember():
            try:
                self.client.logout()
            except Exception:
                pass
        if not self.keep_server:
            self.server.stop()
        self.close_link()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.thumb_pool.shutdown(wait=False, cancel_futures=True)
        dpg.destroy_context()

    # -- connecting ----------------------------------------------------------------
    def start(self):
        """! @brief First connect: reach the server, then sign in (straight in when auth is off
        or an API key was given)."""
        self.ensure_server(then=self._after_server)

    def ensure_server(self, then):
        """! @brief Reach (or start) the server in the sign-in window's URL - directly or over
        the encrypted link, as the link setting and the server's answer decide - then run `then`."""
        url = dpg.get_value("lg_url").strip().rstrip("/") or DEFAULT_URL
        mode = route.mode_of(dpg.get_value("lg_link"))
        pinned = mode == "auto" and url in self.cfg.get("link_always", []) and url not in self.unlinked \
            and bool(upload.plain_http_warning(upload.normalize_url(url)))
        if pinned:
            mode = "on"                          # paired from here, and plain HTTP: _use_link_for
        elif mode == "auto" and url in self.unlinked:
            mode = "off"
        if url != self.server.url:
            if self.server.owned and not self.keep_server:
                self.server.stop()
            self.server = ServerManager(url)
        self.url = url
        start = dpg.get_value("lg_local")
        dpg.configure_item("lg_go", enabled=False)
        self._login_msg("looking for a server at " + url, MUTED)
        say = lambda t: self.ui(lambda: self._login_msg(t.replace("[*] ", ""), MUTED))
        old_tunnel, self.tunnel = self.tunnel, None
        self.api_url, self.link_pub = url, ""
        link_file = self.link_file(url)

        def work():
            if old_tunnel is not None:
                old_tunnel.close()
            base, tunnel, err = route.open_route(url, mode, link_file, say)
            if err:
                return {"error": err, "direct": pinned and upload.answers(upload.normalize_url(url))}
            if tunnel is not None:
                return {"tunnel": tunnel, "base": base, "boot": Client(base).needs_bootstrap()}
            ok = self.server.ensure(start=start, on_progress=say)
            return {"ok": ok, "boot": bool(ok) and Client(url).needs_bootstrap()}

        def done(r):
            dpg.configure_item("lg_go", enabled=True)
            if r.get("error"):
                dpg.set_value("lg_link_state", route.status(link_file))
                self.server.state, self.server.message = "failed", r["error"]
                self._server_label()
                self._login_msg(r["error"], ERR)
                if r.get("direct"):
                    self._offer_unlinked(url, r["error"], then)
                return
            if r.get("tunnel") is not None:
                self.tunnel, self.api_url = r["tunnel"], r["base"]
                self.server = ServerManager(r["base"])      # never started: it is the link's port
                self.server.state = "linked"
                self.server.message = "connected over the encrypted link ({})".format(r["tunnel"].via)
                self.link_pub = upload.read_link_config(link_file).get("server_pub") or ""
                dpg.set_value("lg_link_state", route.status(link_file))   # confirmed, evidently
            elif not r.get("ok"):
                self._server_label()
                self._login_msg(self.server.message, ERR)
                return
            self._server_label()
            dpg.set_value("lg_boot", "This server has no accounts yet: the name and password you "
                                     "enter now become its first admin." if r.get("boot") else "")
            self._login_msg(self.server.message, OK)
            then()
        self.bg(work, done)

    def _offer_unlinked(self, url, why, then):
        """! @brief The link to a paired server failed but its plain HTTP address answers: say so
        and let the user go on without encryption until the app closes (never on its own:
        whoever blocks the link would choose plain HTTP for them)."""
        def go():
            self.unlinked.add(url)
            self.ensure_server(then)
        self.confirm("{}\n\n{} itself answers, but over plain HTTP: anyone on the network could read "
                     "your password and photos. Connect that way until this app closes?".format(why, url),
                     go, yes="Connect unencrypted")

    def link_file(self, url, pairing=False):
        """! @brief The pairing file `url` uses: link.json holds one server, so each server paired
        after that one gets a file of its own. @param pairing  the file is about to be written."""
        own = os.path.join(os.path.dirname(self.link_path),
                           "link-{}.json".format(hashlib.sha256(url.encode()).hexdigest()[:12]))
        if route.paired(own) or (pairing and url not in self.cfg.get("link_always", [])
                                 and route.paired(self.link_path)):
            return own
        return self.link_path

    @staticmethod
    def _typed_url():
        """! @brief The sign-in window's server URL."""
        return dpg.get_value("lg_url").strip().rstrip("/") or DEFAULT_URL

    # -- saved servers (saved.py) ------------------------------------------------------
    def remember(self):
        """! @brief Save the signed-in server, with its session when the user stays signed in.
        @return True when the session was kept (closing must not end it)."""
        c = self.client
        token = c.token() if dpg.get_value("lg_stay") and not c.api_key else ""
        old = saved.find(self.saved_path, self.url, c.username) or {}
        try:
            saved.put(self.saved_path, {"url": self.url, "username": c.username, "auth": c.auth_enabled,
                                        "token": token, "link": self.link_pub or old.get("link") or ""})
        except OSError as e:
            self.notify("the server could not be saved: {}".format(e), WARN)
            return False
        self.render_saved()
        return bool(token)

    def render_saved(self):
        """! @brief The saved servers: a button each in the sign-in window and the Server menu."""
        rows = saved.load(self.saved_path)
        dpg.delete_item("lg_saved", children_only=True)
        dpg.delete_item("menu_saved", children_only=True)
        dpg.configure_item("lg_saved_box", show=bool(rows))
        dpg.configure_item("menu_saved", enabled=bool(rows))
        for s in rows:
            label = s["url"] + ("  ({})".format(s["username"]) if s.get("username") else "")
            if s.get("auth") and not s.get("token"):
                label += "  - sign in"
            dpg.add_menu_item(label=label, parent="menu_saved", callback=lambda _s, _a, u=s: self.connect_saved(u))
            with dpg.group(horizontal=True, parent="lg_saved"):
                dpg.add_button(label=label, width=-40, callback=lambda _s, _a, u=s: self.connect_saved(u))
                x = dpg.add_button(label="x", callback=lambda _s, _a, u=s: self.forget_saved(u))
                with dpg.tooltip(x):
                    dpg.add_text("Forget this server")

    def forget_saved(self, s):
        saved.forget(self.saved_path, s["url"], s.get("username"))
        self.render_saved()

    def connect_saved(self, s):
        """! @brief Go to a saved server: the one open is left (its session kept when saved), then
        the saved session is resumed, else the sign-in window waits with the name filled in."""
        if not dpg.get_item_configuration("lg_go")["enabled"]:
            return                          # still reaching the last one picked
        if self.client and self.library == (s["url"], s.get("username") or ""):
            return
        if self.client:
            c, edit, kept = self.client, self.controls.flush(), self.remember()

            def leave():
                if edit:
                    edit.result()           # the last edit is in before the session ends
                if not kept:
                    c.logout()
            self.bg(leave)
        self.show_login()
        self.api_key = ""                   # the other server's: never sent to this one
        for item in ("lg_key", "lg_pass", "lg_totp"):
            dpg.set_value(item, "")
        dpg.configure_item("lg_totp", show=False)
        dpg.set_value("lg_url", s["url"])
        dpg.set_value("lg_user", s.get("username") or "")
        dpg.set_value("lg_link_state", route.status(self.link_file(s["url"])))
        self.ensure_server(then=self._after_server)

    def _resumable(self):
        """! @brief The saved session for the server just reached, or None. It goes only to the
        server it came from (over the link: the same key) and never over plain HTTP unless the
        user accepted that for this server."""
        s = saved.find(self.saved_path, self.url, dpg.get_value("lg_user").strip())
        if not s or not s.get("token"):
            return None
        if self.tunnel is not None:
            return s if s.get("link") and s["link"] == self.link_pub else None
        if upload.plain_http_warning(self.url) and self.url not in self.cfg.get("plain_http_ok", []):
            return None
        return s

    def _resume(self, s):
        """! @brief Sign in with a saved session; one that has ended is dropped from the list."""
        client = Client(self.api_url, s.get("username") or "")
        self._login_msg("reconnecting...", MUTED)

        def failed(e):
            if isinstance(e, AuthError):
                saved.put(self.saved_path, dict(s, token=""))
                self.render_saved()
                dpg.set_value("lg_user", s.get("username") or "")
                dpg.focus_item("lg_pass")
            self._login_msg(str(e), WARN)
        self.bg(lambda: client.resume(s["token"]), lambda u: self._signed_in(client, u), failed)

    def close_link(self):
        """! @brief Take the encrypted link down (requests go to the URL again)."""
        t, self.tunnel = self.tunnel, None
        self.api_url = self.url
        if t is not None:
            t.close()

    def _link_mode_changed(self, *_):
        """! @brief A new link choice: remembered, and the next connect follows it."""
        self.link_mode = route.mode_of(dpg.get_value("lg_link"))
        self.cfg["link"] = self.link_mode
        save_config(self.cfg)
        if self.client is None:
            self.server.state = "idle"      # Connect re-routes with the new choice

    def start_code_pairing(self):
        """! @brief Open "Pair by code" in the sign-in window with this app's code showing."""
        dpg.set_value("lg_link_hdr", True)
        dpg.set_value("lg_code_node", True)
        self.show_link_code()
        dpg.focus_item("lg_link_code")

    def show_link_code(self, *_):
        """! @brief Show (making it on first use) this app's pairing code for My devices."""
        path = self.link_file(self._typed_url(), pairing=True)
        try:
            code = route.own_code(path)
        except RuntimeError as e:
            self._login_msg(str(e), ERR)
            return
        dpg.set_value("lg_link_mine", code)
        dpg.configure_item("lg_link_mine", show=True)
        dpg.configure_item("lg_link_copy", show=True)
        dpg.set_value("lg_link_state", route.status(path) + "  In the server's Settings -> My "
                      "devices, add a device with this code, then paste its \"Code for the app\" below.")

    def pair_from_app(self, *_):
        """! @brief One click while signed in: this app joins the account's My devices and keeps
        the server's code; from then on the link is used as the sign-in window's choice says."""
        if not self.client:
            self.notify("sign in first", WARN)
            return
        if self.client.api_key:
            self.notify("signed in with an API key: sign in with your password to pair this app", WARN)
            return
        if self.tunnel is None and upload.plain_http_warning(self.url):
            # the keys would travel over the very connection the link is meant to replace
            self.notify("Not over plain HTTP. Pair by code: sign out, then Encrypted link > "
                        "Pair by code.", WARN)
            return
        c, url = self.client, self.url
        path = self.link_file(url, pairing=True)

        def done(cfg):
            self._use_link_for(url)
            if self.client is c:
                self.link_pub = cfg.get("server_pub") or ""      # this very server: its session may use the link
                self.remember()
            dpg.set_value("lg_link_state", route.status(path))
            self.show_check_words(cfg.get("note"), path)

        def check(ui):
            # asked now: the declarations the library loaded with may be missing (a reload
            # that failed, or one still running) or out of date (modules switched on since)
            self.module_ui = ui or {}
            svc = schema.client_service(self.module_ui, "device_pairing")
            if not svc:
                self.notify("this server offers no device pairing (a module that provides it is off)", WARN)
                return
            self.bg(lambda: route.pair_with_server(c, path, svc), done,
                    lambda e: self.notify("pairing failed: {}".format(e), ERR))
        self.bg(lambda: c.get("/api/module_ui"), check,
                lambda e: self.notify("could not ask the server what it offers: {}".format(e), ERR))

    def show_check_words(self, note="", path=None):
        """! @brief The pairing's four check words, and what to do with them: the server holds
        this app's key until they are confirmed on its row in My devices."""
        ws = route.words(path or self.link_path)
        if not ws:
            return
        if dpg.does_item_exist("check_words_win"):
            dpg.delete_item("check_words_win")
        vw, vh = self._viewport_size()
        with dpg.window(tag="check_words_win", label="Check words", modal=True, no_resize=True,
                        width=520, pos=(vw // 2 - 260, vh // 2 - 140)):
            dpg.add_text("Paired. This app stays off until you confirm these words:", wrap=500)
            dpg.add_text("   ".join(w.upper() for w in ws), tag="check_words_text", color=OK)
            dpg.add_text("In the web app (over HTTPS): Settings > My devices. Same words? Press "
                         "\"They match\". Different words? Remove the device: someone swapped a key.",
                         wrap=500, color=MUTED)
            if note:
                dpg.add_text(note, wrap=500, color=WARN)
            dpg.add_button(label="OK", width=80, callback=lambda: dpg.delete_item("check_words_win"))
        # the words live in this dialog only: none in the status bar, where they outlived
        # the pairing until another message pushed them out

    def _use_link_for(self, url):
        """! @brief This server was paired from here: "auto" uses the link for it from now on when
        its address is plain HTTP (which the server still accepts): an error rather than no
        encryption. An HTTPS address gets the link inside it when the server offers that."""
        self.unlinked.discard(url)
        self.cfg.setdefault("link_always", [])
        if url not in self.cfg["link_always"]:
            self.cfg["link_always"].append(url)
        save_config(self.cfg)

    def pair_link(self, *_):
        """! @brief Store the server's "Code for the app": this app is paired."""
        url = self._typed_url()
        path = self.link_file(url, pairing=True)
        try:
            route.take_code(path, dpg.get_value("lg_link_code"))
        except (ValueError, RuntimeError) as e:
            self._login_msg(str(e), ERR)
            return
        dpg.set_value("lg_link_code", "")
        self._use_link_for(url)
        dpg.set_value("lg_link_state", route.status(path))
        self._login_msg("Paired. Confirm the words in the web app, then press Connect.", WARN)
        self.server.state = "idle"          # the next Connect may route over it
        self.show_check_words(path=path)

    def _after_server(self):
        """! @brief Server reachable: sign straight in when auth is off, a key is set or a saved
        session is there (saved.py), else wait for the user."""
        if self.api_key or dpg.get_value("lg_key"):
            self.do_login()
            return

        def probe():
            return Client(self.api_url).probe()

        def done(cfg):
            if not cfg.get("enabled"):
                self.do_login()
                return
            s = self._resumable()
            if s:
                self._resume(s)
            else:
                dpg.focus_item("lg_pass" if dpg.get_value("lg_user") else "lg_user")
        self.bg(probe, done)

    def _login_msg(self, text, color=None):
        """! @brief The sign-in window's message line."""
        dpg.set_value("lg_msg", text)
        dpg.configure_item("lg_msg", color=color or (220, 220, 220))

    def do_login(self, *_, confirmed=False):
        """! @brief Sign in with what the sign-in window holds (reaching the server first if needed)."""
        url = dpg.get_value("lg_url").strip().rstrip("/") or DEFAULT_URL
        self.cfg["start_local"] = dpg.get_value("lg_local")    # kept even if this connect fails
        self.cfg["stay_signed_in"] = dpg.get_value("lg_stay")
        save_config(self.cfg)
        linked_here = self.tunnel is not None and url == self.url   # server.url is the link's port
        if (url != self.server.url and not linked_here) \
                or self.server.state not in ("running", "attached", "remote", "linked"):
            self.ensure_server(then=self.do_login)
            return
        user, pw = dpg.get_value("lg_user").strip(), dpg.get_value("lg_pass")
        key, totp = dpg.get_value("lg_key").strip(), dpg.get_value("lg_totp").strip()
        warn = upload.plain_http_warning(url) if self.tunnel is None and (pw or key) else ""
        if warn and not confirmed and url not in self.unlinked and url not in self.cfg.get("plain_http_ok", []):
            # asked before the password is sent. Pairing here is by code: the codes go through
            # the web app over HTTPS, never over this plain-HTTP connection.
            self.confirm("{} is not encrypted: anyone on the network can read your password "
                         "and photos.\n\nPair this app first. You copy its code into the web app "
                         "(over HTTPS) and paste the server's code back here.".format(url),
                         self.start_code_pairing, on_no=lambda: self._plain_http_ok(url),
                         yes="Pair by code", no="Sign in anyway")
            return
        client = Client(self.api_url, user, pw, api_key=key, totp=totp)
        self._login_msg("signing in...", MUTED)

        def failed(e):
            if isinstance(e, SecondFactorRequired):
                dpg.configure_item("lg_totp", show=True)
                dpg.focus_item("lg_totp")
                self._login_msg(str(e), WARN)
            else:
                self._login_msg(str(e), ERR)
        self.bg(client.connect, lambda u: self._signed_in(client, u), failed)

    def _signed_in(self, client, user):
        """! @brief A session is there (signed in or resumed): remember it and show the library."""
        if client.base_url != self.api_url.rstrip("/"):
            return                          # another server was picked meanwhile
        self.client, self.user = client, user
        self.cfg.update(url=self.url, username=client.username, start_local=dpg.get_value("lg_local"))
        save_config(self.cfg)
        self.remember()
        dpg.set_value("lg_totp", "")
        dpg.configure_item("lg_totp", show=False)
        dpg.set_value("lg_pass", "")
        dpg.hide_item("login")
        if self.library not in (None, (self.url, client.username)):
            self._forget_library()
        self.library = (self.url, client.username)
        self._server_label()
        self.reload_all()
        self.after(1.0, lambda: self.poll_status(client))

    def _forget_library(self):
        """! @brief Another server or user: nothing of the last library stays open, so no edit,
        selection or thumbnail of its files can meet a file of the same name here."""
        for win in ("settings_win", "modules_win"):
            if dpg.does_item_exist(win):
                dpg.delete_item(win)
        self._drop_settings()
        panels.close_windows()
        self.current, self.meta, self.meta_for, self.anchor, self.opened = None, {}, None, None, None
        self.regions, self.region_idx, self.regions_saved = [], -1, "[]"
        self.state = {}
        self.viewer.clear()
        self.controls.load({})
        self.set_selection(set())
        if self.viewing:
            self.close_viewer()
        self.gallery.forget()

    def _plain_http_ok(self, url):
        """! @brief The user accepted plain HTTP to this server: remember, then sign in."""
        self.cfg.setdefault("plain_http_ok", [])
        if url not in self.cfg["plain_http_ok"]:
            self.cfg["plain_http_ok"].append(url)
            save_config(self.cfg)
        self.do_login(confirmed=True)

    def show_login(self, why=""):
        """! @brief Drop the session and show the sign-in window, saying why."""
        self.client = None
        dpg.show_item("login")
        dpg.focus_item("login")
        if why:
            self._login_msg(why, WARN)
        self._server_label()

    def sign_out(self):
        """! @brief End the server session and go back to the sign-in window."""
        if self.client:
            c, edit = self.client, self.controls.flush()
            s = saved.find(self.saved_path, self.url, c.username)
            if s:
                saved.put(self.saved_path, dict(s, token=""))
                self.render_saved()

            def leave():
                if edit:
                    edit.result()
                c.logout()
            self.bg(leave)
        self.show_login("signed out")

    def _server_label(self):
        """! @brief The status bar's server, its state and the signed-in user."""
        who = ""
        if self.user:
            who = " | " + (self.user.get("display_name") or self.user.get("username") or "")
        via = ", encrypted link" if self.tunnel is not None else ""
        if self.client and self.code_policy() is None:
            via += ", no module code"           # untrusted, or not over the link (extensions.policy)
        dpg.set_value("sb_server", "{} ({}{}){}".format(self.url, self.server.state, via, who))

    def restart_server(self):
        """! @brief Restart the local server this app started (module changes need it)."""
        if not self.server.owned:
            self.notify("only a server this app started can be restarted from here", WARN)
            return
        self.notify("restarting the local server...", WARN)

        def done(ok):
            self._server_label()
            if ok:
                self.notify("server restarted; signing in again", OK)
                self.show_login("the server restarted: sign in again")
            else:
                self.notify(self.server.message, ERR)
        self.bg(lambda: self.server.restart(lambda t: self.ui(lambda: self.notify(t, MUTED))), done)

    def await_restart(self):
        """! @brief An action restarted the server (its reply said reconnect): wait for it,
        then sign in again."""
        self.restarting = True
        self.notify("the server is restarting...", WARN)
        if self.tunnel is not None:
            # the link's far end restarts with the server: open it again once it is back
            self.close_link()
            self.server.state = "idle"

            def relink():
                self.restarting = False
                self.show_login("the server restarted")
                self.ensure_server(then=self._after_server)
            self.after(5.0, relink)
            return

        def done(ok):
            self.restarting = False
            self._server_label()
            if ok:
                self.show_login("the server restarted")
                self._after_server()          # straight back in when auth is off or a key is set
            else:
                self.notify(self.server.message, ERR)
        self.bg(lambda: self.server.await_restart(lambda t: self.ui(lambda: self.notify(t, MUTED))), done)

    def poll_status(self, c):
        """! @brief Header status line (a long job's progress), every few seconds while `c` is
        the session."""
        if self.client is not c:
            return
        again = lambda: self.poll_status(c)
        if self.restarting:
            self.after(4.0, again)
            return

        def done(st):
            if self.client is not c:
                return
            self.status_text = st.get("status_text") or ""
            dpg.set_value("sb_status", _short(self.status_text, 120))
            if st.get("thumb_v") and st.get("thumb_v") != self.state.get("thumb_v"):
                self.state["thumb_v"] = st["thumb_v"]
                self.gallery.reset_textures()
            self.after(4.0, again)

        def failed(e):
            if self.client is not c:
                return                      # a session left or ended already
            if isinstance(e, AuthError):
                self.fail(e)
            else:
                self.after(8.0, again)
        self.bg(lambda: c.get("/api/state"), done, failed)

    # -- the library ---------------------------------------------------------------------
    def code_trusted(self):
        """! @brief The user's switch for this server's module desktop code (on unless they
        turned it off: Server > Run this server's desktop code)."""
        return bool(self.cfg.get("desktop_code", {}).get(self.url, True))

    def code_policy(self):
        """! @brief Where module desktop code comes from now (extensions.policy): the
        server's over the encrypted link, this install's for a server on this machine."""
        linked = self.tunnel is not None
        return extensions.policy(linked, not linked and is_local(self.api_url), self.code_trusted())

    def set_code_trusted(self, value):
        """! @brief Switch this server's module desktop code on or off, then reload."""
        self.cfg.setdefault("desktop_code", {})[self.url] = bool(value)
        save_config(self.cfg)
        self.notify("Module desktop code from this server: {}".format("on" if value else "off"), OK)
        self.reload_all()

    def reload_all(self, *_):
        """! @brief Re-read what the page boots with, then list the gallery again."""
        if not self.client:
            return
        c = self.client

        def work():
            def opt(path):
                try:
                    return c.get(path)
                except AuthError:
                    raise
                except Exception:
                    return {}             # a server without the theming module, ...
            # module desktop code: the server's only over the encrypted link (extensions.policy)
            where = self.code_policy()
            code = None
            if where == extensions.SERVER:
                code = opt("/api/desktop_code").get("files")
                where = where if code is not None and self.tunnel is not None else None
            return {"i18n": c.get("/api/i18n"), "state": c.get("/api/state"), "ui": c.get("/api/module_ui"),
                    "modules": c.get("/api/modules"), "folders": c.get("/api/folders", tree=1),
                    "sections": c.get("/api/sections"), "theme": opt("/api/theme"),
                    "code_from": where, "code": code}

        def done(d):
            if self.client is not c:
                return                        # another server was picked meanwhile
            schema.set_strings(d["i18n"].get("strings") if d["i18n"].get("success") else None)
            self.state, self.module_ui = d["state"], d["ui"]
            self.modules = {m["id"]: m for m in d["modules"].get("modules", [])}
            # the modules' desktop code is registered again: what it listened to goes, and the
            # layout's code is made again from the fresh registration
            if self.layout_obj is not None:
                try:
                    self.layout_obj.release()
                except Exception as e:
                    self.notify("layout {}: {}".format(self.layout_for, e), ERR)
            self.layout_obj, self.layout_for = None, ""
            self.events.clear()
            enabled = [mid for mid, m in self.modules.items() if m.get("enabled")]
            self.code_from = d["code_from"]
            if dpg.does_item_exist("mi_code_trust"):
                dpg.set_value("mi_code_trust", self.code_trusted())
            if self.code_from is None:
                self.ext.unload()
            else:
                self.ext.load(enabled, self, sources=d["code"] if self.code_from == extensions.SERVER else None)
            for name, err in self.ext.errors.items():
                self.notify("{}: {}".format(name, err.strip().splitlines()[-1]), ERR)
            self.look = theme.Look(d["theme"] if d["theme"].get("success") else None)
            self.colors = self.look.ui()
            self.apply_strings()
            self.gallery.refresh_meta(d["folders"], d["sections"].get("sections", []))
            self.viewer.declared()
            self.controls.declared()
            self.apply_look()
            self.gallery.load()
        self.bg(work, done)

    def set_selection(self, keys):
        """! @brief The multi-selection (gallery.js selectedFiles)."""
        self.selected = set(keys)
        self.gallery.on_selection()

    def open_file(self, key):
        """! @brief Open a file in the viewer and the editor (gallery.js selectFile)."""
        self.controls.flush()
        self.gallery.pick_folder(None)
        self.current = key
        if self.look.gallery_only and not self.viewing:
            self.viewing = True
            self.layout_columns()
        self.meta, self.meta_for, self.regions, self.region_idx = {}, None, [], -1
        self.controls.clear_fields()
        self.gallery.dirty = True
        self.sync_when()                   # until the file's metadata is in
        self.gallery.scroll_to(key)
        self.viewer.show(key, self.gallery.entry(key))
        self.reopen(forget=False)
        self.controls.file_opened()
        self.viewer.refresh_strips()
        panels.refresh_drawers()
        self.events.emit("file_opened", key)

    def sync_when(self):
        """! @brief The when= / kinds= buttons follow the open file's metadata (add_button)."""
        meta = self.meta if self.meta_for == self.current else {}
        for item, opt, b in getattr(self, "_when", []):
            if not dpg.does_item_exist(item):
                continue
            dpg.configure_item(item, show=schema.button_fits(b, meta))
            if opt is not None:            # its select: the options for this kind of file
                labels = [lab for _, lab in schema._options([o for o in b["options"] if schema.button_fits(o, meta)])]
                dpg.configure_item(opt, items=labels)
                if labels and dpg.get_value(opt) not in labels:
                    dpg.set_value(opt, labels[0])

    def reopen(self, forget=True):
        """! @brief Read the open file's metadata again (after a module or bulk action changed it).
        @param forget  the viewer drops its overlay draw list too (what the file holds may
                       have changed); False right after opening it (the list is fresh).
        An edit not saved yet is saved first; the fields take none until the reply is in."""
        key = self.current
        if not key:
            return
        c, edit = self.client, self.controls.flush()
        self.meta_for = None
        self._reads += 1
        mine, before = self._reads, self.controls.filled
        dpg.configure_item("meta_desc", readonly=True)

        def read():
            if edit:
                edit.result()
            return c.post("/api/metadata", {"action": "read", "filename": key})

        def done(d):
            if self.current != key or mine != self._reads:
                return
            if self.controls.pending == key and self.controls.filled == before:
                self.meta_for = key
                dpg.configure_item("meta_desc", readonly=False)
                return
            self.meta = d.get("metadata") or {}
            self.meta_for = key if isinstance(d.get("metadata"), dict) else None
            self.regions = [dict(r) for r in self.meta.get("regions") or []]
            self.regions_saved = json.dumps(self.regions, sort_keys=True, default=str)
            if forget:
                self.viewer.forget()
            self.controls.load(self.meta)
            self.sync_when()
            self.events.emit("meta", key, self.meta)
        self.bg(read, done)

    ## @property _reads  Counts the metadata reads: only the last one's reply is shown.
    _reads = 0

    def after_delete(self, key, gone=()):
        """! @brief A file was deleted or moved: open its neighbour when it is the open one, list
        again.
        @param gone  the files that went with it."""
        keys = [k for k in self.gallery.keys() if k == key or k not in gone]
        self.gallery.drop({key, *gone})
        if self.current != key:
            self.gallery.load()
            return
        nxt = layout.step(keys, key, "right") or layout.step(keys, key, "left")
        self.current, self.meta, self.meta_for, self.regions = None, {}, None, []
        self.viewer.clear()
        self.controls.load({})             # nothing of the deleted file stays in the editor
        self.gallery.load()
        if nxt and nxt != key:
            self.open_file(nxt)

    def play(self, url, name=None):
        """! @brief Download a clip a module serves (a reply's `play`) and open it in the system's
        player (a motion photo's Live)."""
        c = self.client

        def work():
            status, data = c.get_bytes(url, timeout=600)
            if status != 200:
                raise RuntimeError("download failed (HTTP {})".format(status))
            folder = os.path.join(tempfile.gettempdir(), "cim-desktop")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, os.path.basename(name or url.rstrip("/").split("/")[-1]) or "clip.mp4")
            with open(path, "wb") as f:
                f.write(data)
            return path
        self.bg(work, lambda p: (open_with_system(p), self.notify("playing " + os.path.basename(p), OK)))

    def open_external(self):
        """! @brief Download the original and open it in the system's default app."""
        key, c = self.current, self.client
        if not key:
            return
        self.notify("downloading " + key)
        self.bg(lambda: download_to_temp(c, key), lambda p: (open_with_system(p), self.notify("opened " + p, OK)))

    # -- declared module buttons and dialogs ---------------------------------------------
    def open_panel(self, pid, context=None):
        """! @brief Open a declared dialog panel (add_panel place "dialog"); `context` (what
        the opening button needs: the file, the selection, a listing scope) goes with it."""
        spec = schema.panel(self.module_ui, pid)
        if spec is None:
            self.notify("{}: not available on this server".format(pid), WARN)
            return None
        if self.controls.show_panel(spec, context):      # placed in the right pane
            return None
        return panels.open_dialog(self, spec, context)

    def open_button_panel(self, b):
        """! @brief A declared button with `opens`: its dialog, given what the button needs."""
        body, err = schema.button_body(b, self.current, sorted(self.selected),
                                       dict(self.gallery.scopes, folder=self.gallery.picked or self.gallery.folder),
                                       module_ui=self.module_ui)
        if err:
            self.notify(err, WARN)
            return None
        if b.get("area") in ("gallery_tools", "search_tools"):
            body["q"] = self.gallery.query
        return self.open_panel(b["opens"], body)

    def pick_file(self, title, then):
        """! @brief Ask for a file of this computer: then(path), nothing when none is picked."""
        tag = "dlg_pick"
        if dpg.does_item_exist(tag):
            dpg.delete_item(tag)

        def chosen(_sender, data):
            path = next(iter((data.get("selections") or {}).values()), None) or data.get("file_path_name")
            if path and os.path.isfile(path):
                then(path)
        with dpg.file_dialog(tag=tag, label=title, width=760, height=480, modal=True, callback=chosen,
                             default_path=os.path.expanduser("~")):
            dpg.add_file_extension(".*")

    def declared_button(self, b, parent, block=False):
        """! @brief A host.add_button() button in its variant's colour (cimButton): an optional
        select, then the button; `block` makes it full width (the page's ai_tools size). A
        web_call button opens the module's own web UI, which has no desktop equivalent: it
        offers the web app."""
        if not self.may(b.get("feature"), b.get("level") or "write"):
            return None                     # what the page hides from the features map
        width = -1 if block else 0
        holder, opt = parent, None
        if block and b.get("options"):
            holder = dpg.add_group(horizontal=True, parent=parent)
        if b.get("tab"):
            # a left tab to show (the Trainer link)
            btn = panels.labelled(dpg.add_button, b, parent=holder, width=width,
                                 callback=lambda s, a, u=b["tab"]: self.gallery.select_tab("ltab_" + u))
            tip = b.get("title")
        elif b.get("opens"):
            # a declared dialog panel (also a web_call button's desktop counterpart)
            btn = panels.labelled(dpg.add_button, b, parent=holder, width=width,
                                 callback=lambda s, a, u=b: self.open_button_panel(u))
            tip = b.get("title")
        elif b.get("web_call") and not b.get("url"):
            btn = panels.labelled(dpg.add_button, b, parent=holder, width=width,
                                 callback=lambda: webbrowser.open(self.api_url))
            tip = "{}{}".format(b["title"] + " - " if b.get("title") else "",
                                schema.t("desktop.opens_in_web", "Opens in the web app."))
        else:
            if b.get("options"):
                spec = {"options": schema._options(b["options"])}
                opt = dpg.add_combo([lab for _, lab in spec["options"]], parent=holder, width=110,
                                    default_value=spec["options"][0][1], user_data=spec)
            btn = panels.labelled(dpg.add_button, b, parent=holder, width=width,
                                 callback=lambda s, a, u=(b, opt): self.run_button(*u, s))
            tip = b.get("title")
        if block:
            dpg.configure_item(btn, height=28)
        by_kind = opt is not None and b.get("needs") == "file" and any(
            isinstance(o, dict) and o.get("kinds") for o in b["options"])
        if b.get("when") or b.get("kinds") or by_kind:      # follows the open file
            self._when = [w for w in getattr(self, "_when", []) if dpg.does_item_exist(w[0])]
            self._when.append((btn, opt if by_kind else None, b))
            self.sync_when()
        self.button_theme(btn, b.get("variant") or "secondary")
        if tip:
            with dpg.tooltip(btn):
                dpg.add_text(tip, wrap=360)
        return btn

    def run_button(self, b, opt, sender):
        """! @brief Run a declared button and apply its reply (module_ui.js runButton)."""
        option = None
        if opt is not None:
            option = schema.option_value(dpg.get_item_user_data(opt), dpg.get_value(opt))
        body, err = schema.button_body(b, self.current, sorted(self.selected),
                                       dict(self.gallery.scopes, folder=self.gallery.picked or self.gallery.folder), option,
                                       module_ui=self.module_ui)
        if err:
            self.notify("{}: {}".format(b.get("label"), err), WARN)
            return
        if b.get("area") in ("gallery_tools", "search_tools"):
            body["q"] = self.gallery.query

        def go(path=None):
            if b.get("needs") == "upload" and path is None:
                self.pick_file(schema.plain(b.get("label") or ""), go)
                return
            label = b.get("label") or "action"
            dpg.configure_item(sender, label=b.get("busy") or label + "...", enabled=False)
            c, edit = self.client, self.controls.flush()

            def work():
                if edit:
                    edit.result()
                reply, file = (c.send_file(b["url"], path, body), None) if path else c.post_any(b["url"], body)
                reply = c.await_job(reply, lambda j: self.ui(lambda: self.notify(
                    "{}: {}/{}".format(label, j.get("done", 0), j.get("total", 0)))))
                return reply, file

            def done(r):
                reply, file = r
                if dpg.does_item_exist(sender):
                    dpg.configure_item(sender, label=label, enabled=True)
                if file:
                    self.save_download(*file)
                if not schema.reply_ok(reply):
                    self.notify("{} failed: {}".format(label, reply.get("error", "")), ERR)
                    return
                if reply.get("query") is None:
                    self.report(reply, label, ": done")
                if isinstance(reply.get("tiles"), dict):  # changed rows: those tiles only
                    for key, fields in reply["tiles"].items():
                        self.gallery.update_entry(key, **(fields or {}))
                if reply.get("show_layer"):           # the overlay layer the reply drew on
                    self.viewer.toggle_layer(reply["show_layer"], True)
                    self.viewer.forget()
                on_done = b.get("on_done")
                if on_done == "apply" and body.get("filename"):
                    if self.meta_for == self.current == body["filename"]:
                        self.controls.apply_ai(reply)
                    else:
                        self.controls.store_ai(body["filename"], reply)
                elif on_done == "refile" and self.current:
                    self.reopen()
                elif on_done == "reload":
                    self.gallery.load()
                elif on_done == "show_files":
                    self.gallery.show_files(reply.get("files"))
                if reply.get("query") is not None:
                    self.search(reply["query"])
                if reply.get("reconnect"):
                    self.await_restart()

            def failed(e):
                if dpg.does_item_exist(sender):
                    dpg.configure_item(sender, label=label, enabled=True)
                self.fail(e)
            self.bg(work, done, failed)
        def asked():
            """! @brief add_button ask=: one value, then the post."""
            ask = b["ask"]

            def got(v):
                if str(v or "").strip():
                    body[ask["field"]] = v
                    go()
            self.ask(schema.plain(ask.get("label") or ""), "", got)
        start = asked if b.get("ask") else go
        if b.get("confirm"):
            self.confirm(b["confirm"], start)
        else:
            start()

    def save_download(self, name, data):
        """! @brief Save a file a route sent back into ~/Downloads (else the temp folder)."""
        folder = os.path.join(os.path.expanduser("~"), "Downloads")
        if not os.path.isdir(folder):
            folder = tempfile.gettempdir()
        path = os.path.join(folder, name)
        stem, ext = os.path.splitext(path)
        n = 1
        while os.path.exists(path):
            path = "{} ({}){}".format(stem, n, ext)
            n += 1
        with open(path, "wb") as f:
            f.write(data)
        self.notify("saved " + path, OK)

    # -- upload -----------------------------------------------------------------------------
    def upload_chosen(self, app_data, folder_mode):
        """! @brief Upload what a file dialog picked into the open folder (a folder keeps its tree)."""
        if not self.client:
            return
        if folder_mode:
            root = app_data.get("file_path_name") or ""
            if not os.path.isdir(root):
                # the directory picker repeats the folder's name ("C:/pics/trip/trip") when
                # the dialog is inside the folder it picks; that folder is current_path
                root = app_data.get("current_path") or ""
            if not os.path.isdir(root):
                self.notify("not a folder: {}".format(app_data.get("file_path_name") or "?"), WARN)
                return
            files = [p for p in upload._walk(root)
                     if not upload.is_sidecar(os.path.basename(p)) and
                     upload._should_upload(os.path.basename(p), False)]
            base = os.path.dirname(root.rstrip("/\\"))
        else:
            files = sorted((app_data.get("selections") or {}).values())
            base = None
        if not files:
            self.notify("nothing to upload there", WARN)
            return
        c, dest = self.client, (self.gallery.folder if self.gallery.folder != "/" else "")

        def work():
            c.server_config()
            c.batch = len(files)
            counts = {}
            for i, p in enumerate(files):
                src = base if base else os.path.dirname(p)
                r = upload.upload_file(p, src, {}, "/api/upload", 3, 1.0, c, dest=dest)
                counts[r.outcome.value] = counts.get(r.outcome.value, 0) + 1
                self.ui(lambda i=i, p=p: self.notify("uploading {}/{}: {}".format(i + 1, len(files),
                                                                                    os.path.basename(p))))
            return counts

        def done(counts):
            self.notify("upload finished: " + ", ".join("{} {}".format(v, k) for k, v in sorted(counts.items())),
                        OK if not counts.get("failed") else WARN)
            self.reload_all()
        self.bg(work, done)

    # -- settings ---------------------------------------------------------------------------
    def open_settings(self):
        """! @brief Read the declared settings and open the Settings window; one with changes not
        saved yet comes forward as it is."""
        if not self.client:
            return
        if dpg.does_item_exist("settings_win") and (self.pending or self.user_pending):
            dpg.focus_item("settings_win")
            return
        self.reload_settings()

    def reload_settings(self):
        """! @brief The Settings window as the server has it: changes not saved are dropped."""
        c = self.client
        admin = bool((self.user or {}).get("is_admin", True))

        def work():
            return (c.get("/api/modules"), c.get("/api/module_ui"), c.get("/api/user/settings"),
                    c.get("/api/info"))

        def done(r):
            mods, ui, user, info = r
            self.pages = [{"id": "__user", "label": "User settings", "group": "you",
                           "fields": [schema.field_spec(f) for f in user.get("fields", [])], "sections": []}]
            self.pages += schema.settings_pages(mods, ui, is_admin=admin)
            self.pages.append({"id": "__info", "label": "Info", "group": "admin", "fields": [],
                               "sections": [], "info": info.get("sections", [])})
            self.pending, self.user_pending = {}, {}
            self._settings_window()
            self.show_page(self.page_id if any(p["id"] == self.page_id for p in self.pages)
                           else self.pages[0]["id"])
        self.bg(work, done)

    def go_tab(self, tab):
        """! @brief A row action's `tab` (ui_kit.row_action): a left tab, or "settings:<pane>"
        a Settings page (the window opens on it when it is closed)."""
        if not tab.startswith("settings:"):
            self.close_settings()
            self.gallery.select_tab("ltab_" + tab)
            return
        self.page_id = tab[len("settings:"):]
        if dpg.does_item_exist("settings_win") and any(p["id"] == self.page_id for p in self.pages):
            self.show_page(self.page_id)
        else:
            self.open_settings()

    def close_settings(self):
        """! @brief Close the Settings window; changes not saved yet are asked about."""
        if dpg.does_item_exist("settings_win"):
            dpg.delete_item("settings_win")
        if self.client and (self.pending or self.user_pending):
            self.confirm(schema.t("desktop.settings_unsaved", "Settings were changed but not saved. Save them?"),
                         self.save_settings, self._drop_settings, yes=schema.t("common.save", "Save"),
                         no=schema.t("desktop.discard", "Discard"))

    def _drop_settings(self):
        self.pending, self.user_pending = {}, {}

    def _settings_msg(self, text, color=None):
        """! @brief How a save of the settings went: in their window, or once closed the status bar."""
        if dpg.does_item_exist("settings_msg"):
            dpg.set_value("settings_msg", text)
            dpg.configure_item("settings_msg", color=color or self.colors["text"])
        else:
            self.notify(text, color)

    def _settings_window(self):
        """! @brief The Settings window: page rail, page body, Save."""
        if dpg.does_item_exist("settings_win"):
            dpg.delete_item("settings_win")
        vw, vh = self._viewport_size()
        with dpg.window(tag="settings_win", label="Settings", width=min(1100, vw - 60), height=min(760, vh - 60),
                        min_size=(760, 420), pos=(30, 30), on_close=lambda: self.close_settings()):
            with dpg.group(horizontal=True):
                with dpg.child_window(width=230, height=-36):
                    group = None
                    for p in self.pages:
                        if p["group"] != group:
                            group = p["group"]
                            dpg.add_text(group.upper(), color=MUTED)
                        dpg.add_selectable(label="  " + p["label"], tag="sp_" + p["id"],
                                           user_data=p["id"], callback=lambda s, a, u: self.show_page(u))
                dpg.add_child_window(tag="settings_body", height=-36)
            with dpg.group(horizontal=True):
                dpg.add_button(label="Save", width=110, callback=self.save_settings)
                dpg.add_button(label="Reload", width=110, callback=self.reload_settings)
                dpg.add_text("", tag="settings_msg")

    def show_page(self, pid):
        """! @brief Draw one settings page: top sections, fields, then the other sections."""
        self.page_id = pid
        for p in self.pages:
            if dpg.does_item_exist("sp_" + p["id"]):
                dpg.set_value("sp_" + p["id"], p["id"] == pid)
        page = next(p for p in self.pages if p["id"] == pid)
        body = "settings_body"
        dpg.delete_item(body, children_only=True)
        dpg.add_text(page["label"], parent=body, color=self.colors["accent_text"])
        dpg.add_separator(parent=body)
        if pid == "__info":
            self._info_page(page, body)
            return
        sink = self.user_pending if pid == "__user" else self.pending
        if pid == "storage" and self.may("library.reconcile", "write"):
            self._sync_section(body)
        if pid == "storage":
            storage.Usage(self, body)
        for s in [s for s in page["sections"] if s.get("placement") == "top"]:
            self.render_section(s, body)
        for f in page["fields"]:
            self.render_field(dict(f, value=sink[f["key"]], typed=True) if f["key"] in sink else f, body, sink)
        for s in [s for s in page["sections"] if s.get("placement") != "top"]:
            self.render_section(s, body)
        for spec in page.get("panels") or []:
            if spec["id"] != pid:
                dpg.add_separator(parent=body)
            panels.PanelView(self, spec, body, width=680).refresh()
        if not page["fields"] and not page["sections"] and not page.get("panels"):
            dpg.add_text("This page has nothing declared for other front ends yet; its controls live in "
                         "the web app (Server > Open the web app).", parent=body, wrap=640, color=MUTED)

    def _sync_section(self, body):
        """! @brief Settings > Storage: Sync with the files on disk (the page's #btn_reconcile):
        quick, or full (every file re-read), followed to its end in the section's status."""
        dpg.add_text(schema.t("storage.sync.title", "Library sync"), parent=body, color=WARN)
        with dpg.group(horizontal=True, parent=body):
            dpg.add_button(label=schema.t("editor.sync", "Sync"), tag="btn_reconcile", width=110,
                           callback=lambda: self.sync_library("quick"))
            dpg.add_button(label=schema.t("sync.mode.full", "full").capitalize(), tag="btn_reconcile_full",
                           width=110, callback=lambda: self.sync_library("full"))
            dpg.add_text("", tag="sync_status", color=MUTED)
        self.button_theme("btn_reconcile", "sync")
        # the page's hint without its "shift-click" (here the Full button runs that)
        dpg.add_text(schema.t("editor.sync_title", "Sync with the files on disk.").split(". ")[0].rstrip(".") + ".",
                     parent=body, wrap=640, color=MUTED)
        dpg.add_separator(parent=body)

    def sync_library(self, mode):
        """! @brief Start a library sync (POST /api/sync) and follow /api/sync/status until it
        ends; progress shows beside the button and in the status bar; the gallery reloads."""
        c = self.client

        def say(text):
            if dpg.does_item_exist("sync_status"):
                dpg.set_value("sync_status", text)
            self.notify(text)

        def work():
            r = c.post("/api/sync", {"mode": mode})
            if not r.get("success") and not (r.get("status") or {}).get("running"):
                return {"error": r.get("error") or "failed"}
            while True:
                s = c.get("/api/sync/status")
                if not s.get("running"):
                    return s
                self.ui(lambda s=s: say("{} {}{}...".format(
                    schema.t("sync.mode." + str(s.get("mode")), str(s.get("mode"))), s.get("phase") or "",
                    " {}/{}".format(s.get("done", 0), s.get("total")) if s.get("total") else "")))
                time.sleep(1.5)

        def done(s):
            if s.get("error"):
                say(schema.t("sync.failed", "Sync failed: {error}", error=s["error"]))
                return
            res = s.get("result") or {}
            say(schema.t("sync.done", "Sync done", mode=schema.t("sync.mode." + str(s.get("mode")),
                                                                    str(s.get("mode"))),
                         purged=res.get("purged", 0), pushed=res.get("pushed", 0), indexed=res.get("indexed", 0)))
            self.gallery.load()
        say(schema.t("sync.mode." + mode, mode) + "...")
        self.bg(work, done)

    def _info_page(self, page, body):
        """! @brief Settings > Info: search tokens and what modules report."""
        for sec in page.get("info", []):
            dpg.add_text(sec.get("title", ""), parent=body, color=WARN)
            if sec.get("description"):
                dpg.add_text(sec["description"], parent=body, wrap=700, color=MUTED)
            with dpg.table(parent=body, header_row=False, policy=dpg.mvTable_SizingStretchProp,
                           borders_innerH=True):
                dpg.add_table_column(init_width_or_weight=0.35)
                dpg.add_table_column(init_width_or_weight=0.65)
                for r in sec.get("rows", []):
                    with dpg.table_row():
                        dpg.add_text(str(r.get("token") or r.get("label") or ""))
                        dpg.add_text(str(r.get("help") or r.get("value") or ""), wrap=520)

    def render_field(self, spec, parent, sink):
        """! @brief One declared field as a widget; changes go into `sink` until Save."""
        kind, key, value = spec["kind"], spec["key"], spec["value"]
        enabled = spec.get("editable", True)

        def changed(s, a, u=None):
            sink[key] = a
        with dpg.group(parent=parent):
            if kind == "toggle":
                dpg.add_checkbox(label=spec["label"], default_value=bool(value), enabled=enabled,
                                 callback=changed)
            else:
                dpg.add_text(spec["label"])
                if kind == "text":
                    dpg.add_input_text(default_value=schema.display_value(value), width=480, enabled=enabled,
                                       callback=changed)
                elif kind == "password":        # a saved secret never comes back: only what is typed is sent
                    with dpg.group(horizontal=True):
                        box = dpg.add_input_text(password=True, width=400, enabled=enabled,
                                                 default_value=value if spec.get("typed") else "",
                                                 hint=schema.t("settings.secret_saved", "saved - type to replace it")
                                                 if spec.get("is_set") else "",
                                                 callback=lambda s, a: sink.__setitem__(key, a) if a
                                                 else sink.pop(key, None))

                        def clear():
                            """! @brief Remove the saved secret with the next Save."""
                            dpg.set_value(box, "")
                            sink[key] = ""
                        if spec.get("is_set"):
                            dpg.add_button(label=schema.t("common.remove", "Remove"), enabled=enabled, callback=clear)
                elif kind == "textarea":
                    dpg.add_input_text(default_value=schema.display_value(value), width=-20, height=110,
                                       multiline=True, enabled=enabled, callback=changed, tab_input=True)
                elif kind == "json":
                    dpg.add_input_text(default_value=value if spec.get("typed") else
                                       json.dumps(value if value is not None else {}, indent=2),
                                       width=-20, height=220, multiline=True, enabled=enabled, callback=changed,
                                       tab_input=True)
                elif kind in ("date", "time", "datetime"):
                    panels.date_input(dpg.last_container(), kind, value, lambda v: sink.__setitem__(key, v),
                                      width=220 if kind == "datetime" else 140, enabled=enabled)
                elif kind == "int":
                    dpg.add_input_int(default_value=int(value or 0), width=200, enabled=enabled,
                                      callback=changed)
                elif kind == "number":
                    dpg.add_input_double(default_value=float(value or 0), width=200, enabled=enabled,
                                         format="%.4g", callback=changed)
                elif kind == "select":
                    labels = [lab for _, lab in spec["options"]]
                    dpg.add_combo(labels, default_value=schema.option_label(spec, value), width=320,
                                  enabled=enabled,
                                  callback=lambda s, a: sink.__setitem__(key, schema.option_value(spec, a)))
                elif kind == "combo":
                    with dpg.group(horizontal=True):
                        inp = dpg.add_input_text(default_value=schema.display_value(value), width=320,
                                                 enabled=enabled, callback=changed)
                        if spec["options"]:
                            dpg.add_combo([lab for _, lab in spec["options"]], width=160, enabled=enabled,
                                          default_value="", callback=lambda s, a: (
                                              dpg.set_value(inp, schema.option_value(spec, a)),
                                              sink.__setitem__(key, schema.option_value(spec, a))))
                elif kind == "rows" and not enabled:   # a reader of the tab: the rows as text
                    cols = spec["columns"]
                    for r in spec["value"] or []:
                        dpg.add_text("  " + " | ".join(str(r.get(c["key"], "")) for c in cols), color=MUTED)
                elif kind == "rows":
                    self.rows_editor(spec, dpg.add_group(), sink)
                elif kind == "checks":
                    picked = set(value or [])

                    def toggled(s, a, u):
                        picked.add(u) if a else picked.discard(u)
                        sink[key] = [v for v, _ in spec["options"] if v in picked]
                    with dpg.group(horizontal=True):
                        for v, lab in spec["options"]:
                            dpg.add_checkbox(label=lab, default_value=v in picked, enabled=enabled,
                                             user_data=v, callback=toggled)
                else:
                    dpg.add_input_text(default_value=schema.display_value(value), multiline=True, readonly=True,
                                       width=-20, height=80)
            if spec["help"]:
                dpg.add_text(spec["help"], wrap=680, color=MUTED)
            dpg.add_spacer(height=4)

    def rows_editor(self, spec, holder, sink):
        """! @brief A small table editor for a "rows" field ([{column: text}]); the columns
        as host.add_settings_field documents them: a share of the line (`width`), a star
        toggle, a `multiline` text box under the row, `detail` columns in the row's panel
        (opened by its arrow) taking the shape of their variant (`by` / `variants`), and
        `locked` rows of text whose stars alone change."""
        rows = [dict(r) for r in (spec["value"] or [])]
        for n, r in enumerate(rows):
            r.setdefault("id", f"r{n}")
        cols = spec["columns"]
        on_line = [c for c in cols if not c.get("multiline") and not c.get("detail")]
        under = [c for c in cols if c.get("multiline") and not c.get("detail")]
        in_panel = [c for c in cols if c.get("detail")]
        opened = set()
        writable = spec.get("editable", True) is not False

        def shape(c, r):
            if not c.get("by"):
                return c
            v = (c.get("variants") or {}).get(str(r.get(c["by"])))
            return dict(c, **v) if v else None

        def keep(r):
            if r.get("locked"):
                return True
            for c in cols:
                s = shape(c, r)
                if s and not s.get("optional") and s.get("type") != "star" and not str(r.get(c["key"], "")).strip():
                    return False
            return True

        def commit():
            sink[spec["key"]] = [r for r in rows if keep(r)]

        def changed(r, c, value):
            r[c["key"]] = value
            deps = [d for d in cols if d.get("by") == c["key"]]
            if deps:                                # others take their shape from this one
                for d in deps:
                    r[d["key"]] = ""
                if any(d.get("detail") and shape(d, r) for d in deps):
                    opened.add(r["id"])
                commit()
                draw()
                return
            commit()

        def control(c, r, parent):
            s = shape(c, r)
            if s is None:
                dpg.add_text("", parent=parent)
                return
            key = c["key"]
            if s.get("type") == "star":
                dpg.add_button(label="[*]" if r.get(key) else "[ ]", parent=parent, small=True,
                               enabled=writable,
                               callback=lambda: (r.__setitem__(key, not r.get(key)), commit(), draw()))
                return
            if r.get("locked"):
                opts = {str(o[0]): str(o[1]) for o in s.get("options") or []}
                txt = r.get(key + "_text") or opts.get(str(r.get(key))) or str(r.get(key) or "")
                dpg.add_text(txt, parent=parent)
                return
            if s.get("options"):                    # a dropdown column: [[value, label]]
                opts = [(str(o[0]), str(o[1])) for o in s["options"]]
                cur = str(r.get(key) or "")
                if cur not in [v for v, _ in opts]:
                    cur = str(s.get("default") if s.get("default") not in (None, "") else (opts[0][0] if opts else ""))
                    r[key] = cur
                dpg.add_combo([lab for _, lab in opts], width=-1, parent=parent,
                              default_value=next((lab for v, lab in opts if v == cur), cur),
                              callback=lambda s_, a, u=opts: changed(r, c, next((v for v, lab in u if lab == a), a)))
                return
            if r.get(key) in (None, "") and s.get("default") not in (None, ""):
                r[key] = s["default"]
            if s.get("number"):
                n = s["number"]
                try:
                    v = float(r.get(key))
                except (TypeError, ValueError):
                    v = float(n.get("min") or 0)
                w = dpg.add_input_double(default_value=v, width=160, parent=parent, format="%.4g",
                                         step=float(n.get("step") or 1),
                                         callback=lambda s_, a: changed(r, c, ("%g" % a)))
                if n.get("min") is not None:
                    dpg.configure_item(w, min_value=float(n["min"]), min_clamped=True)
                if n.get("max") is not None:
                    dpg.configure_item(w, max_value=float(n["max"]), max_clamped=True)
                return
            multi = bool(s.get("multiline"))
            dpg.add_input_text(default_value=str(r.get(key, "")), width=-1, parent=parent,
                               multiline=multi, height=96 if multi else 0,
                               hint=s.get("placeholder") or (s.get("label", key) if multi else ""),
                               callback=lambda s_, a: changed(r, c, a))

        def draw():
            dpg.delete_item(holder, children_only=True)
            for n, r in enumerate(rows):
                t = dpg.add_table(parent=holder, header_row=(n == 0), policy=dpg.mvTable_SizingStretchProp)
                for c in on_line:
                    w = c.get("width")
                    if isinstance(w, str):             # a CSS size: narrow, about that wide
                        try:
                            px = float(w.replace("px", ""))
                        except ValueError:
                            px = 40.0
                        dpg.add_table_column(label=c.get("label", c["key"]), parent=t,
                                             width_fixed=True, init_width_or_weight=px)
                    else:
                        dpg.add_table_column(label=c.get("label", c["key"]), parent=t,
                                             init_width_or_weight=float(w or 1))
                if in_panel:
                    dpg.add_table_column(label="", parent=t, width_fixed=True, init_width_or_weight=24)
                dpg.add_table_column(label="", parent=t, width_fixed=True, init_width_or_weight=24)
                panel = [] if r.get("locked") else [c for c in in_panel if shape(c, r)]
                with dpg.table_row(parent=t) as tr_:
                    for c in on_line:
                        control(c, r, tr_)
                    if in_panel:
                        if panel:
                            dpg.add_button(label="v" if r["id"] in opened else ">", parent=tr_, small=True,
                                           callback=lambda s_, a, u=r["id"]: (
                                               opened.symmetric_difference_update({u}), draw()))
                        else:
                            dpg.add_text("", parent=tr_)
                    if r.get("locked"):
                        dpg.add_text("", parent=tr_)
                    else:
                        dpg.add_button(label="x", parent=tr_, small=True,
                                       callback=lambda s_, a, u=n: (rows.pop(u), commit(), draw()))
                for c in under:
                    if shape(c, r):
                        control(c, r, holder)
                if panel and r["id"] in opened:
                    with dpg.child_window(parent=holder, auto_resize_y=True, border=True) as box:
                        for c in panel:
                            dpg.add_text(shape(c, r).get("label", c["key"]), parent=box, color=(160, 160, 170))
                            control(c, r, box)
                dpg.add_spacer(parent=holder, height=2)

            def add_row():
                r = {"id": str(int(time.time() * 1000))}
                for c in cols:
                    r[c["key"]] = False if c.get("type") == "star" else ""
                at = next((k for k, x in enumerate(rows) if x.get("locked")), len(rows))
                rows.insert(at, r)
                if in_panel:
                    opened.add(r["id"])
                commit()
                draw()
            dpg.add_button(label="Add row", parent=holder, callback=add_row)
        draw()

    def save_settings(self):
        """! @brief Save changed fields: settings and user settings, each through its route. What
        the server refuses stays changed, with its reason shown."""
        c = self.client
        if not c:
            return
        pages = {p["id"]: p for p in self.pages}
        specs = {f["key"]: f for p in self.pages if p["id"] != "__user" for f in p["fields"]}
        uspecs = {f["key"]: f for f in pages.get("__user", {"fields": []})["fields"]}
        try:
            jobs = [(url, sink, {k: (copy.deepcopy(v), schema.coerce(known[k], v)) for k, v in sink.items()
                                 if k in known}, known)
                    for url, sink, known in (("/api/update_settings", self.pending, specs),
                                             ("/api/user/settings", self.user_pending, uspecs))]
        except (TypeError, ValueError) as e:
            self._settings_msg("not saved: " + str(e), ERR)
            return
        jobs = [j for j in jobs if j[2]]
        if not jobs:
            self._settings_msg("nothing changed")
            return

        def send(url, sent):
            """! @brief One route's save; a failed call is a reply too, so the other still counts."""
            try:
                return c.post(url, {k: v for k, (_raw, v) in sent.items()})
            except AuthError:
                raise
            except Exception as e:
                return {"success": False, "error": str(e) or e.__class__.__name__}

        def done(res):
            errs = []
            for r, (_url, sink, sent, known) in zip(res, jobs):
                ok, refused = schema.reply_ok(r), schema.refused(r)
                if not ok:
                    errs.append(r.get("error") or "failed")
                errs += ["{}: {}".format(k, v) for k, v in (r.get("errors") or {}).items()]
                for k, (raw, value) in sent.items():
                    if not ok or k in refused:
                        continue
                    if k in sink and sink[k] == raw:
                        sink.pop(k)
                    if known[k]["kind"] == "password":
                        known[k]["is_set"] = bool(value)
                    else:
                        known[k]["value"] = value
            self._settings_msg("saved" if not errs else "not saved: " + "; ".join(errs), OK if not errs else ERR)
            self.reload_all()

        def failed(e):
            self._settings_msg("not saved: " + str(e), ERR)
            self.fail(e)
        self.bg(lambda: [send(url, sent) for url, _sink, sent, _known in jobs], done, failed)

    # -- settings sections (host.add_settings_section) -------------------------------------
    def render_section(self, sec, parent):
        """! @brief A host.add_settings_section block: text, actions, state and status view."""
        sid = "sec_{}_{}".format(sec.get("module_id"), sec["id"])
        with dpg.group(parent=parent, tag=sid):
            dpg.add_separator()
            if sec.get("title"):
                dpg.add_text(sec["title"], color=WARN)
            if sec.get("text"):
                dpg.add_text(sec["text"], wrap=680, color=MUTED)
            row = None
            for i, a in enumerate(sec.get("actions") or []):
                if row is None or (a.get("newline") and i):
                    row = dpg.add_group(horizontal=True)
                if a.get("lead"):
                    dpg.add_text(a["lead"], parent=row, color=MUTED)
                combo = None
                if a.get("options_from"):
                    combo = dpg.add_combo([], parent=row, width=160, tag="{}_opt_{}".format(sid, a["id"]),
                                          user_data={"options": []})
                btn = panels.labelled(dpg.add_button, dict(a, label=a.get("label", a["id"])), parent=row,
                                     callback=lambda s, x, u=(sec, a, combo): self.section_action(*u))
                if a.get("title"):
                    with dpg.tooltip(btn):
                        dpg.add_text(a["title"], wrap=360)
            dpg.add_text("", tag=sid + "_state")
            dpg.add_group(tag=sid + "_status")
        self.refresh_section(sec)

    def refresh_section(self, sec):
        """! @brief Re-read a section's status view; poll while it is busy or live."""
        sid = "sec_{}_{}".format(sec.get("module_id"), sec["id"])
        if self.restarting or not sec.get("status_url") or not dpg.does_item_exist(sid):
            return
        c = self.client

        def done(view):
            if not dpg.does_item_exist(sid):
                return
            v = schema.status_blocks(view)
            box = sid + "_status"
            dpg.delete_item(box, children_only=True)
            dpg.set_value(sid + "_state", v["state"])
            dpg.configure_item(sid + "_state", color=schema.TONES.get(v["state_tone"], schema.TONES[None]))
            for b in v["blocks"]:
                if b[0] == "text":
                    panels.add_fitted_text(b[1], parent=box, wrap=700, color=schema.TONES.get(b[2], schema.TONES[None]))
                elif b[0] == "row":
                    with dpg.group(horizontal=True, parent=box):
                        panels.add_fitted_text(b[1] + ":", color=MUTED)
                        panels.add_fitted_text(b[2], color=schema.TONES.get(b[3], schema.TONES[None]))
                elif b[0] == "table":
                    with dpg.table(parent=box, header_row=bool(b[1]), policy=dpg.mvTable_SizingStretchProp,
                                   borders_innerH=True):
                        for h in b[1] or [""] * max((len(r[0]) for r in b[2]), default=1):
                            dpg.add_table_column(label=h)
                        for cells, tone in b[2]:
                            with dpg.table_row():
                                for cell in cells:
                                    dpg.add_text(cell, color=schema.TONES.get(tone, schema.TONES[None]))
                elif b[0] == "pre":
                    dpg.add_input_text(default_value=b[1], parent=box, multiline=True, readonly=True,
                                       width=-20, height=180)
                elif b[0] == "link":
                    dpg.add_button(label=b[2] + " (open)", parent=box, small=True,
                                   callback=lambda s, a, u=b[1]: webbrowser.open(
                                       u if "://" in u else self.api_url + u))
            for a in sec.get("actions") or []:
                tag = "{}_opt_{}".format(sid, a["id"])
                opts = v["lists"].get(a.get("options_from") or "")
                if opts and dpg.does_item_exist(tag) and not dpg.get_item_user_data(tag)["options"]:
                    dpg.configure_item(tag, items=[lab for _, lab in opts], default_value=opts[0][1],
                                       user_data={"options": opts})
            if sec.get("poll") and (v["busy"] or v["live"]):
                self.after(float(sec["poll"]), lambda: self.refresh_section(sec))
        self.bg(lambda: c.get(sec["status_url"]), done, lambda e: None)

    def section_action(self, sec, a, combo):
        """! @brief Run one of a section's actions, then refresh its status."""
        body = {}
        if combo is not None and dpg.does_item_exist(combo):
            body["option"] = schema.option_value(dpg.get_item_user_data(combo), dpg.get_value(combo))

        def then(r):
            if r.get("reconnect"):
                self.await_restart()
            else:
                self.refresh_section(sec)

        def go():
            self.notify(a.get("label", "") + "...")
            self.post(a["url"], body, then=then, label=a.get("label"))
            self.after(1.5, lambda: self.refresh_section(sec))
        if a.get("confirm"):
            self.confirm(a["confirm"], go)
        else:
            go()

    # -- modules ------------------------------------------------------------------------------
    def open_modules(self):
        """! @brief Open the Modules window."""
        if not self.client:
            return
        self.bg(lambda: self.client.get("/api/modules"), self._modules_window)

    def _modules_window(self, data):
        """! @brief The module list with on / off switches and why a module is off."""
        self.modules = {m["id"]: m for m in data.get("modules", [])}
        missing = data.get("missing_pip") or {}
        if dpg.does_item_exist("modules_win"):
            dpg.delete_item("modules_win")
        vw, vh = self._viewport_size()
        with dpg.window(tag="modules_win", label="Modules", width=min(1000, vw - 60), height=min(720, vh - 60),
                        min_size=(640, 360),
                        pos=(50, 40), on_close=lambda: dpg.delete_item("modules_win")):
            with dpg.group(horizontal=True):
                dpg.add_input_text(tag="mod_filter", hint="filter", width=240,
                                   callback=lambda s, a: dpg.set_value("mod_table", a))
                dpg.add_text("Changes take effect after the server restarts.", color=MUTED)
                if self.server.owned:
                    dpg.add_button(label="Restart local server", callback=self.restart_server)
            with dpg.table(tag="mod_table", header_row=True, resizable=True, scrollY=True, height=-1,
                           policy=dpg.mvTable_SizingStretchProp, borders_innerH=True, row_background=True):
                dpg.add_table_column(label="On", init_width_or_weight=0.06)
                dpg.add_table_column(label="Module", init_width_or_weight=0.24)
                dpg.add_table_column(label="Description", init_width_or_weight=0.5)
                dpg.add_table_column(label="State", init_width_or_weight=0.2)
                for m in sorted(self.modules.values(), key=lambda m: (not m.get("core"), m.get("name", "").lower())):
                    note = m.get("error") or ""
                    if m["id"] in missing and not note:
                        note = (note + " missing: " + ", ".join(missing[m["id"]])).strip()
                    with dpg.table_row(filter_key="{} {} {}".format(m["id"], m.get("name", ""),
                                                                    m.get("description", ""))):
                        dpg.add_checkbox(default_value=bool(m.get("enabled")), enabled=not m.get("core"),
                                         user_data=m["id"], callback=lambda s, a, u: self.toggle_module(u, a, s))
                        dpg.add_text(m.get("name", m["id"]))
                        dpg.add_text(m.get("description", ""), wrap=480)
                        dpg.add_text("core" if m.get("core") else (note or ("on" if m.get("enabled") else "off")),
                                     color=ERR if note else MUTED, wrap=200)

    def toggle_module(self, mid, on, sender):
        """! @brief Enable or disable a module (applies after a server restart)."""
        def done(r):
            if not schema.reply_ok(r):
                dpg.set_value(sender, not on)
                self.notify("{}: {}".format(mid, r.get("error", "failed")), ERR)
            else:
                self.notify("{} {}; restart the server to apply".format(mid, "enabled" if on else "disabled"), OK)
        self.bg(lambda: self.client.post("/api/modules/toggle", {"id": mid, "enabled": bool(on)}), done)

    # -- misc ---------------------------------------------------------------------------------
    def open_log(self):
        """! @brief The started server's log."""
        text = self.server.log_tail() or ("No log: this app did not start the server at {}. Its log is in "
                                          "that install's logs/ folder.".format(self.server.url))
        if dpg.does_item_exist("log_win"):
            dpg.set_value("log_text", text)
            dpg.show_item("log_win")
            return
        with dpg.window(tag="log_win", label="Server log", width=900, height=520, min_size=(480, 240), pos=(80, 80)):
            dpg.add_button(label="Refresh", callback=lambda: dpg.set_value(
                "log_text", self.server.log_tail() or "(empty)"))
            dpg.add_input_text(tag="log_text", default_value=text, multiline=True, readonly=True,
                               width=-1, height=-1)

    def about(self):
        """! @brief Version and connection."""
        if dpg.does_item_exist("about_win"):
            dpg.delete_item("about_win")
        try:
            with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERSION")) as f:
                ver = f.read().strip()
        except OSError:
            ver = "?"
        with dpg.window(tag="about_win", label="About", width=460, height=180, pos=(400, 200)):
            dpg.add_text("customimagemanager desktop " + ver)
            dpg.add_text("A front end to the server at " + self.url, color=MUTED)
            dpg.add_text("Server: " + (self.server.message or self.server.state), color=MUTED, wrap=430)