"""! @file
@brief The desktop window (DearPyGui): the web page's layout drawn natively.
Left column: the gallery and the left tabs (gallery.py); centre: the media viewer
(viewer.py); right: the controls pane with the editor (controls.py); the columns
are resized by dragging the bars between them, as on the web page. Settings and
Modules are drawn from what the server declares (schema.py).

Threading: every HTTP call runs on a worker pool; its result comes back to the
GUI thread through a queue that the render loop drains each frame. DearPyGui
callbacks are run by that same loop (manual callback management), so all widget
work happens on one thread.
"""

import heapq
import inspect
import json
import os
import queue
import subprocess
import tempfile
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor

import dearpygui.dearpygui as dpg

import upload
from . import imaging, layout, panels, route, schema
from .client import AuthError, Client, SecondFactorRequired
from .controls import ControlsPane
from .gallery import GalleryPane
from .server import ServerManager
from .viewer import ViewerPane, download_to_temp

DEFAULT_URL = "http://127.0.0.1:8000"
PUMP_PER_FRAME = 40          # queued GUI updates applied per frame
SPLIT_W = 6                  # the drag bars between the columns (app.css .pane-splitter)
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
        self.current, self.meta, self.selected, self.anchor = None, {}, set(), None
        self.tags, self.regions, self.region_idx = [], [], -1
        # server data
        self.state, self.module_ui, self.modules, self.albums = {}, {}, {}, []
        # the three columns (sizes in pixels; 0 = the web page's defaults)
        self.left_w, self.right_w = int(self.cfg.get("left_w", 0)), int(self.cfg.get("right_w", 0))
        self._drag = None
        self._nav_after_load = None
        self.gallery, self.viewer, self.controls = GalleryPane(self), ViewerPane(self), ControlsPane(self)
        # settings
        self.pages, self.page_id, self.pending, self.user_pending = [], None, {}, {}
        self.status_text = ""

    # -- plumbing ------------------------------------------------------------------
    def bg(self, fn, then=None, fail=None, pool=None):
        """! @brief Run fn() on a worker; then(result) / fail(exc) back on the GUI thread."""
        def job():
            try:
                r = fn()
            except Exception as e:      # reported in the window, never lost
                self.q.put(lambda e=e: (fail or self.fail)(e))   # bound now: `e` is cleared after except
                return
            if then:
                self.q.put(lambda: then(r))
        (pool or self.pool).submit(job)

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
            dpg.configure_item("sb_msg", color=color or (220, 220, 220))

    def post(self, path, payload, then=None, refresh=False, label=None):
        """! @brief POST in the background; show the reply's message; optionally reload the page."""
        def work():
            r = self.client.post(path, payload)
            return self.client.await_job(r, lambda j: self.ui(lambda: self.notify(
                "{}: {}/{}".format(j.get("label") or label or "working", j.get("done", 0), j.get("total", 0)))))

        def done(r):
            if schema.reply_ok(r):
                self.notify(r.get("message") or r.get("note") or (label or "done") + ": ok", OK)
                if refresh:
                    self.gallery.load()
                if then:
                    then(r)
            else:
                self.notify("{} failed: {}".format(label or path, r.get("error", "")), ERR)
        self.bg(work, done)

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
        if not viewport:
            return
        dpg.create_viewport(title="CIM", width=1500, height=950, min_width=900, min_height=600)
        dpg.set_viewport_resize_callback(lambda: self.layout_columns())
        dpg.setup_dearpygui()
        dpg.show_viewport()
        dpg.set_primary_window("main", True)
        self.layout_columns()

    def _font(self):
        """! @brief Use a system TTF when one is found (the built-in font is ASCII only)."""
        path = next((p for p in FONT_CANDIDATES if os.path.isfile(p)), None)
        if not path:
            return
        with dpg.font_registry():
            f = dpg.add_font(path, 16)     # DearPyGui 2 loads glyph ranges as text needs them
        dpg.bind_font(f)

    def _theme(self):
        """! @brief The dark theme (close to the web page's) and the gallery tile theme."""
        with dpg.theme() as t:
            with dpg.theme_component(dpg.mvAll):
                dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 4)
                dpg.add_theme_style(dpg.mvStyleVar_WindowRounding, 6)
                dpg.add_theme_style(dpg.mvStyleVar_ChildRounding, 4)
                dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 6, 6)
                dpg.add_theme_color(dpg.mvThemeCol_WindowBg, (17, 24, 39))
                dpg.add_theme_color(dpg.mvThemeCol_ChildBg, (24, 31, 46))
                dpg.add_theme_color(dpg.mvThemeCol_FrameBg, (31, 41, 55))
                dpg.add_theme_color(dpg.mvThemeCol_Button, (55, 65, 81))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (75, 85, 99))
                dpg.add_theme_color(dpg.mvThemeCol_Header, (37, 99, 235, 120))
        dpg.bind_theme(t)
        with dpg.theme() as self.theme_amber:          # an unconfirmed tag
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, (120, 72, 8))
                dpg.add_theme_color(dpg.mvThemeCol_Text, (253, 230, 138))
        with dpg.theme(tag="theme_splitter"):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, (55, 65, 81))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (96, 165, 250))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (59, 130, 246))
                dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 0)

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
                with dpg.menu(label="Settings"):
                    dpg.add_menu_item(label="Settings...", callback=self.open_settings)
                    dpg.add_menu_item(label="Modules...", callback=self.open_modules)
                with dpg.menu(label="Server"):
                    dpg.add_menu_item(label="Open the web app", callback=lambda: webbrowser.open(self.api_url))
                    dpg.add_menu_item(label="Pair this app for the encrypted link", callback=self.pair_from_app)
                    dpg.add_menu_item(label="Server log", callback=self.open_log)
                    dpg.add_menu_item(label="Restart local server", callback=self.restart_server)
                    dpg.add_menu_item(label="Keep the local server running on exit", check=True,
                                      default_value=self.keep_server,
                                      callback=lambda s, a: setattr(self, "keep_server", a))
                with dpg.menu(label="Help"):
                    dpg.add_menu_item(label="About", callback=self.about)
            with dpg.group(horizontal=True, horizontal_spacing=0):
                with dpg.child_window(tag="left_pane", width=400, height=-26, border=False):
                    self.gallery.build("left_pane")
                dpg.add_button(tag="left_splitter", width=SPLIT_W, height=-26)
                with dpg.child_window(tag="editor_region", width=-400, height=-26, border=False):
                    self.viewer.build("editor_region")
                dpg.add_button(tag="controls_splitter", width=SPLIT_W, height=-26)
                with dpg.child_window(tag="controls_pane", width=360, height=-26, border=False):
                    self.controls.build("controls_pane")
            for sp in ("left_splitter", "controls_splitter"):
                dpg.bind_item_theme(sp, "theme_splitter")
            with dpg.group(horizontal=True):
                dpg.add_text("", tag="sb_msg")
                dpg.add_spacer(width=30)
                dpg.add_text("", tag="sb_status", color=MUTED)
                dpg.add_spacer(width=30)
                dpg.add_text("not connected", tag="sb_server", color=MUTED)
        with dpg.handler_registry():
            dpg.add_key_press_handler(callback=lambda s, k: self.on_key(k))
            dpg.add_mouse_click_handler(button=dpg.mvMouseButton_Left, callback=lambda: self.on_click())
            dpg.add_mouse_click_handler(button=dpg.mvMouseButton_Right,
                                        callback=lambda: self.client and self.gallery.right_click())

    # -- columns and keys -------------------------------------------------------------
    def layout_columns(self):
        """! @brief Size the columns: left 32% (300 px .. 60%), controls 360 px, the viewer the rest."""
        vw = self._viewport_size()[0]
        if not self.left_w:
            self.left_w = max(300, int(vw * 0.32))
        if not self.right_w:
            self.right_w = 360
        self.left_w = max(260, min(self.left_w, int(vw * 0.6)))
        self.right_w = max(240, min(self.right_w, vw - self.left_w - 200))
        dpg.configure_item("left_pane", width=self.left_w)
        dpg.configure_item("controls_pane", width=self.right_w)
        dpg.configure_item("editor_region", width=-(self.right_w + SPLIT_W))

    def tick(self):
        """! @brief Once per frame: a drag on a column bar, then the panes' own upkeep."""
        if not dpg.does_item_exist("left_splitter"):
            return
        x = dpg.get_mouse_pos(local=False)[0]
        for sp in ("left_splitter", "controls_splitter"):
            if dpg.is_item_active(sp):
                if self._drag is None or self._drag[0] != sp:
                    self._drag = (sp, x, self.left_w, self.right_w)
                _, x0, lw, rw = self._drag
                if sp == "left_splitter":
                    self.left_w = int(lw + x - x0)
                else:
                    self.right_w = int(rw - (x - x0))
                self.layout_columns()
                break
        else:
            if self._drag is not None:
                self._drag = None
                self.cfg.update(left_w=self.left_w, right_w=self.right_w)
                save_config(self.cfg)
        self.gallery.tick()
        self.viewer.tick()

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
        if not self.client or self.typing():
            return
        if key == dpg.mvKey_F5:
            self.reload_all()
            return
        if key == dpg.mvKey_Escape and self.selected:
            self.set_selection(set())
            return
        if key == dpg.mvKey_Delete:
            if self.selected:
                self.gallery.bulk_delete()
            elif self.current:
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
        if letter and not ctrl:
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
            if self.selected:
                self.set_selection(set())
            self.anchor = target
            self.open_file(target)

    def on_click(self):
        if self.client:
            self.gallery.click()
            self.viewer.click()

    def build_login(self):
        """! @brief The sign-in window (also where the server URL and local start are chosen)."""
        with dpg.window(tag="login", label="Connect to customimagemanager", no_close=True, no_collapse=True,
                        width=480, height=360, pos=(500, 200)):
            dpg.add_input_text(tag="lg_url", label="Server", default_value=self.url, width=320)
            dpg.add_checkbox(tag="lg_local", label="Start a local server when none is running",
                             default_value=self.start_local)
            dpg.add_text("", tag="lg_boot", color=WARN, wrap=450)
            dpg.add_input_text(tag="lg_user", label="Username", default_value=self.username, width=320)
            dpg.add_input_text(tag="lg_pass", label="Password", password=True, width=320, on_enter=True,
                               callback=self.do_login)
            dpg.add_input_text(tag="lg_totp", label="Code", width=160, show=False, on_enter=True,
                               callback=self.do_login, hint="authenticator code")
            with dpg.collapsing_header(label="Sign in with an API key instead"):
                dpg.add_input_text(tag="lg_key", label="API key", password=True, width=320,
                                   default_value=self.api_key, hint="cim_... (Settings > API keys)")
            with dpg.collapsing_header(label="Encrypted link (Remote access)", tag="lg_link_hdr",
                                       default_open=self.link_mode == "on"):
                dpg.add_combo(list(route.LABELS), tag="lg_link", label="Use", width=360,
                              default_value=route.label_of(self.link_mode), callback=self._link_mode_changed)
                dpg.add_text(route.status(self.link_path), tag="lg_link_state", wrap=450, color=MUTED)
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
        if self.client:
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
        if mode == "auto" and url in self.cfg.get("link_always", []):
            mode = "on"                          # paired from here: _use_link_for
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
        self.api_url = url

        def work():
            if old_tunnel is not None:
                old_tunnel.close()
            base, tunnel, err = route.open_route(url, mode, self.link_path, say)
            if err:
                return {"error": err}
            if tunnel is not None:
                return {"tunnel": tunnel, "base": base, "boot": Client(base).needs_bootstrap()}
            ok = self.server.ensure(start=start, on_progress=say)
            return {"ok": ok, "boot": bool(ok) and Client(url).needs_bootstrap()}

        def done(r):
            dpg.configure_item("lg_go", enabled=True)
            if r.get("error"):
                dpg.set_value("lg_link_state", route.status(self.link_path))
                self.server.state, self.server.message = "failed", r["error"]
                self._server_label()
                self._login_msg(r["error"], ERR)
                return
            if r.get("tunnel") is not None:
                self.tunnel, self.api_url = r["tunnel"], r["base"]
                self.server = ServerManager(r["base"])      # never started: it is the link's port
                self.server.state = "linked"
                self.server.message = "connected over the encrypted link ({})".format(r["tunnel"].via)
                dpg.set_value("lg_link_state", route.status(self.link_path))   # confirmed, evidently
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
        try:
            code = route.own_code(self.link_path)
        except RuntimeError as e:
            self._login_msg(str(e), ERR)
            return
        dpg.set_value("lg_link_mine", code)
        dpg.configure_item("lg_link_mine", show=True)
        dpg.configure_item("lg_link_copy", show=True)
        dpg.set_value("lg_link_state", route.status(self.link_path) + "  In the server's Settings -> My "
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
        c = self.client

        def done(cfg):
            self._use_link_for(self.url)
            dpg.set_value("lg_link_state", route.status(self.link_path))
            self.show_check_words(cfg.get("note"))

        def check(ui):
            # asked now: the declarations the library loaded with may be missing (a reload
            # that failed, or one still running) or out of date (modules switched on since)
            self.module_ui = ui or {}
            svc = schema.client_service(self.module_ui, "device_pairing")
            if not svc:
                self.notify("this server offers no device pairing (a module that provides it is off)", WARN)
                return
            self.bg(lambda: route.pair_with_server(c, self.link_path, svc), done,
                    lambda e: self.notify("pairing failed: {}".format(e), ERR))
        self.bg(lambda: c.get("/api/module_ui"), check,
                lambda e: self.notify("could not ask the server what it offers: {}".format(e), ERR))

    def show_check_words(self, note=""):
        """! @brief The pairing's four check words, and what to do with them: the server holds
        this app's key until they are confirmed on its row in My devices."""
        ws = route.words(self.link_path)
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
        self.notify("check words: " + " ".join(ws), WARN)

    def _use_link_for(self, url):
        """! @brief This server was paired from here: "auto" uses the link for it from now on
        (it would otherwise keep using plain HTTP, which the server still accepts)."""
        self.cfg.setdefault("link_always", [])
        if url not in self.cfg["link_always"]:
            self.cfg["link_always"].append(url)
        save_config(self.cfg)

    def pair_link(self, *_):
        """! @brief Store the server's "Code for the app": this app is paired."""
        try:
            route.take_code(self.link_path, dpg.get_value("lg_link_code"))
        except (ValueError, RuntimeError) as e:
            self._login_msg(str(e), ERR)
            return
        dpg.set_value("lg_link_code", "")
        self._use_link_for(dpg.get_value("lg_url").strip().rstrip("/") or DEFAULT_URL)
        dpg.set_value("lg_link_state", route.status(self.link_path))
        self._login_msg("Paired. Confirm the words in the web app, then press Connect.", WARN)
        self.server.state = "idle"          # the next Connect may route over it
        self.show_check_words()

    def _after_server(self):
        """! @brief Server reachable: sign straight in when auth is off or a key is set, else wait for the user."""
        if self.api_key or dpg.get_value("lg_key"):
            self.do_login()
            return

        def probe():
            return Client(self.api_url).probe()

        def done(cfg):
            if not cfg.get("enabled"):
                self.do_login()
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
        save_config(self.cfg)
        linked_here = self.tunnel is not None and url == self.url   # server.url is the link's port
        if (url != self.server.url and not linked_here) \
                or self.server.state not in ("running", "attached", "remote", "linked"):
            self.ensure_server(then=self.do_login)
            return
        user, pw = dpg.get_value("lg_user").strip(), dpg.get_value("lg_pass")
        key, totp = dpg.get_value("lg_key").strip(), dpg.get_value("lg_totp").strip()
        warn = upload.plain_http_warning(url) if self.tunnel is None and (pw or key) else ""
        if warn and not confirmed and url not in self.cfg.get("plain_http_ok", []):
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

        def done(u):
            self.client, self.user = client, u
            self.cfg.update(url=url, username=user, start_local=dpg.get_value("lg_local"))
            save_config(self.cfg)
            dpg.set_value("lg_totp", "")
            dpg.configure_item("lg_totp", show=False)
            dpg.set_value("lg_pass", "")
            dpg.hide_item("login")
            self._server_label()
            self.reload_all()
            self.after(1.0, self.poll_status)

        def failed(e):
            if isinstance(e, SecondFactorRequired):
                dpg.configure_item("lg_totp", show=True)
                dpg.focus_item("lg_totp")
                self._login_msg(str(e), WARN)
            else:
                self._login_msg(str(e), ERR)
        self.bg(client.connect, done, failed)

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
            c = self.client
            self.bg(c.logout)
        self.show_login("signed out")

    def _server_label(self):
        """! @brief The status bar's server, its state and the signed-in user."""
        who = ""
        if self.user:
            who = " | " + (self.user.get("display_name") or self.user.get("username") or "")
        via = ", encrypted link" if self.tunnel is not None else ""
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

    def poll_status(self):
        """! @brief Header status line (a long job's progress), every few seconds."""
        if not self.client:
            return
        if self.restarting:
            self.after(4.0, self.poll_status)
            return

        def done(st):
            self.status_text = st.get("status_text") or ""
            dpg.set_value("sb_status", _short(self.status_text, 120))
            if st.get("thumb_v") and st.get("thumb_v") != self.state.get("thumb_v"):
                self.state["thumb_v"] = st["thumb_v"]
                self.gallery.reset_textures()
            self.after(4.0, self.poll_status)
        self.bg(lambda: self.client.get("/api/state"), done, lambda e: self.after(8.0, self.poll_status)
                if not isinstance(e, AuthError) else self.fail(e))

    # -- the library ---------------------------------------------------------------------
    def reload_all(self, *_):
        """! @brief Re-read what the page boots with, then list the gallery from the top."""
        if not self.client:
            return
        c = self.client

        def work():
            return {"state": c.get("/api/state"), "ui": c.get("/api/module_ui"),
                    "modules": c.get("/api/modules"), "folders": c.get("/api/folders", tree=1),
                    "albums": c.get("/api/albums"), "sections": c.get("/api/sections")}

        def done(d):
            self.state, self.module_ui = d["state"], d["ui"]
            self.modules = {m["id"]: m for m in d["modules"].get("modules", [])}
            self.albums = d["albums"].get("albums", [])
            self.gallery.refresh_meta(d["folders"], self.albums, d["sections"].get("sections", []))
            self.viewer.declared()
            self.controls.declared()
            self.gallery.load()
        self.bg(work, done)

    def set_selection(self, keys):
        """! @brief The multi-selection (gallery.js selectedFiles)."""
        self.selected = set(keys)
        self.gallery.on_selection()

    def open_file(self, key):
        """! @brief Open a file in the viewer and the editor (gallery.js selectFile)."""
        self.controls.flush()
        self.current = key
        self.meta, self.regions, self.tags, self.region_idx = {}, [], [], -1
        self.gallery.dirty = True
        self.gallery.scroll_to(key)
        self.viewer.show(key, self.gallery.entry(key))
        self.reopen()
        self.controls.file_opened()
        self.viewer.refresh_strips()
        panels.refresh_drawers()

    def reopen(self):
        """! @brief Read the open file's metadata again (after a module or bulk action changed it)."""
        key = self.current
        if not key:
            return

        def done(d):
            if self.current != key:
                return
            self.meta = d.get("metadata") or {}
            self.tags = layout.tag_list(self.meta.get("tags"))
            self.regions = [dict(r) for r in self.meta.get("regions") or []]
            self.controls.load(self.meta)
        self.bg(lambda: self.client.post("/api/metadata", {"action": "read", "filename": key}), done)

    def after_delete(self, key):
        """! @brief The open file was deleted: open its neighbour, list again."""
        keys = self.gallery.keys()
        nxt = layout.step(keys, key, "right") or layout.step(keys, key, "left")
        self.current = None
        self.viewer.clear()
        self.gallery.load()
        if nxt and nxt != key:
            self.open_file(nxt)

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
        the opening button needs: the file, the selection, the album) goes with it."""
        spec = schema.panel(self.module_ui, pid)
        if spec is None:
            self.notify("{}: not available on this server".format(pid), WARN)
            return None
        return panels.open_dialog(self, spec, context)

    def open_button_panel(self, b):
        """! @brief A declared button with `opens`: its dialog, given what the button needs."""
        body, err = schema.button_body(b, self.current, sorted(self.selected), getattr(self.gallery, "album", ""))
        if err:
            self.notify(err, WARN)
            return None
        return self.open_panel(b["opens"], body)

    def declared_button(self, b, parent):
        """! @brief A host.add_button() button: an optional select, then the button. A
        web_call button opens the module's own web UI, which has no desktop equivalent:
        it offers the web app."""
        if b.get("opens"):
            # a declared dialog panel (also a web_call button's desktop counterpart)
            btn = dpg.add_button(label=schema.plain(b.get("label", "?")), parent=parent,
                                 callback=lambda s, a, u=b: self.open_button_panel(u))
            if b.get("title"):
                with dpg.tooltip(btn):
                    dpg.add_text(b["title"], wrap=360)
            return
        if b.get("web_call") and not b.get("url"):
            btn = dpg.add_button(label=schema.plain(b.get("label", "?")), parent=parent,
                                 callback=lambda: webbrowser.open(self.api_url))
            with dpg.tooltip(btn):
                dpg.add_text("{}Opens in the web app.".format(
                    b["title"] + " - " if b.get("title") else ""), wrap=360)
            return
        opt = None
        if b.get("options"):
            spec = {"options": schema._options(b["options"])}
            opt = dpg.add_combo([lab for _, lab in spec["options"]], parent=parent, width=110,
                                default_value=spec["options"][0][1], user_data=spec)
        btn = dpg.add_button(label=schema.plain(b.get("label", "?")), parent=parent,
                             callback=lambda s, a, u=(b, opt): self.run_button(*u, s))
        if b.get("title"):
            with dpg.tooltip(btn):
                dpg.add_text(b["title"], wrap=360)

    def run_button(self, b, opt, sender):
        """! @brief Run a declared button and apply its reply (module_ui.js runButton)."""
        option = None
        if opt is not None:
            option = schema.option_value(dpg.get_item_user_data(opt), dpg.get_value(opt))
        body, err = schema.button_body(b, self.current, sorted(self.selected), self.gallery.album, option)
        if err:
            self.notify("{}: {}".format(b.get("label"), err), WARN)
            return

        def go():
            label = b.get("label") or "action"
            dpg.configure_item(sender, label=b.get("busy") or label + "...", enabled=False)
            c = self.client

            def work():
                reply, file = c.post_any(b["url"], body)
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
                self.notify(reply.get("message") or reply.get("note") or label + ": done", OK)
                on_done = b.get("on_done")
                if on_done == "apply" and self.current == body.get("filename"):
                    self.controls.apply_ai(reply)          # into the editor, saved with it
                elif on_done == "refile" and self.current:
                    self.reopen()
                elif on_done == "reload":
                    self.gallery.load()
                elif on_done == "show_files":
                    self.gallery.show_files(reply.get("files"))
                if reply.get("reconnect"):
                    self.await_restart()

            def failed(e):
                if dpg.does_item_exist(sender):
                    dpg.configure_item(sender, label=label, enabled=True)
                self.fail(e)
            self.bg(work, done, failed)
        if b.get("confirm"):
            self.confirm(b["confirm"], go)
        else:
            go()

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
        """! @brief Read the declared settings and open the Settings window."""
        if not self.client:
            return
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

    def _settings_window(self):
        """! @brief The Settings window: page rail, page body, Save."""
        if dpg.does_item_exist("settings_win"):
            dpg.delete_item("settings_win")
        vw, vh = self._viewport_size()
        with dpg.window(tag="settings_win", label="Settings", width=min(1100, vw - 60), height=min(760, vh - 60),
                        pos=(30, 30), on_close=lambda: dpg.delete_item("settings_win")):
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
                dpg.add_button(label="Reload", width=110, callback=self.open_settings)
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
        dpg.add_text(page["label"], parent=body, color=(147, 197, 253))
        dpg.add_separator(parent=body)
        if pid == "__info":
            self._info_page(page, body)
            return
        sink = self.user_pending if pid == "__user" else self.pending
        for s in [s for s in page["sections"] if s.get("placement") == "top"]:
            self.render_section(s, body)
        for f in page["fields"]:
            self.render_field(f, body, sink)
        for s in [s for s in page["sections"] if s.get("placement") != "top"]:
            self.render_section(s, body)
        for spec in page.get("panels") or []:
            if spec["id"] != pid:
                dpg.add_separator(parent=body)
            panels.PanelView(self, spec, body, width=680).refresh()
        if not page["fields"] and not page["sections"] and not page.get("panels"):
            dpg.add_text("This page has nothing declared for other front ends yet; its controls live in "
                         "the web app (Server > Open the web app).", parent=body, wrap=640, color=MUTED)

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
                elif kind == "textarea":
                    dpg.add_input_text(default_value=schema.display_value(value), width=-20, height=110,
                                       multiline=True, enabled=enabled, callback=changed)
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
        """! @brief A small table editor for a "rows" field ([{column: text}])."""
        rows = [dict(r) for r in (spec["value"] or [])]
        cols = spec["columns"]

        def commit():
            sink[spec["key"]] = rows

        def draw():
            dpg.delete_item(holder, children_only=True)
            with dpg.table(parent=holder, header_row=True, policy=dpg.mvTable_SizingStretchProp):
                for c in cols:
                    dpg.add_table_column(label=c.get("label", c["key"]))
                dpg.add_table_column(label="", init_width_or_weight=0.1)
                for i, r in enumerate(rows):
                    with dpg.table_row():
                        for c in cols:
                            dpg.add_input_text(default_value=str(r.get(c["key"], "")), width=-1,
                                               hint=c.get("placeholder", ""),
                                               callback=lambda s, a, u=(i, c["key"]): (
                                                   rows[u[0]].__setitem__(u[1], a), commit()))
                        dpg.add_button(label="x", callback=lambda s, a, u=i: (rows.pop(u), commit(), draw()))
            dpg.add_button(label="Add row", parent=holder, callback=lambda: (rows.append({}), commit(), draw()))
        draw()

    def save_settings(self):
        """! @brief Save changed fields: settings and user settings, each through its route."""
        c = self.client
        if not c:
            return
        pages = {p["id"]: p for p in self.pages}
        specs = {f["key"]: f for p in self.pages if p["id"] != "__user" for f in p["fields"]}
        uspecs = {f["key"]: f for f in pages.get("__user", {"fields": []})["fields"]}
        try:
            out = {k: schema.coerce(specs[k], v) for k, v in self.pending.items() if k in specs}
            uout = {k: schema.coerce(uspecs[k], v) for k, v in self.user_pending.items() if k in uspecs}
        except (TypeError, ValueError) as e:
            dpg.set_value("settings_msg", "not saved: " + str(e))
            return
        if not out and not uout:
            dpg.set_value("settings_msg", "nothing changed")
            return

        def work():
            res = []
            if out:
                res.append(c.post("/api/update_settings", out))
            if uout:
                res.append(c.post("/api/user/settings", uout))
            return res

        def done(res):
            errs = []
            for r in res:
                if not schema.reply_ok(r):
                    errs.append(r.get("error") or "failed")
                errs += ["{}: {}".format(k, v) for k, v in (r.get("errors") or {}).items()]
            self.pending, self.user_pending = {}, {}
            dpg.set_value("settings_msg", "saved" if not errs else "; ".join(errs))
            dpg.configure_item("settings_msg", color=OK if not errs else ERR)
            self.reload_all()
        self.bg(work, done)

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
                btn = dpg.add_button(label=a.get("label", a["id"]), parent=row,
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
                    dpg.add_text(b[1], parent=box, wrap=700, color=schema.TONES.get(b[2], schema.TONES[None]))
                elif b[0] == "row":
                    with dpg.group(horizontal=True, parent=box):
                        dpg.add_text(b[1] + ":", color=MUTED)
                        dpg.add_text(b[2], color=schema.TONES.get(b[3], schema.TONES[None]))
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
        with dpg.window(tag="log_win", label="Server log", width=900, height=520, pos=(80, 80)):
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