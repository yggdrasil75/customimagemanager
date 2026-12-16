"""! @file
@brief The desktop app's 360 viewer: the counterpart of static/panorama.js (a three.js
sphere on the page).

While the open file is a panorama (the enricher's `pano` field: GPano, the aspect rule,
or a spherical video's metadata) a "360" button sits in the viewer's toolbar. It opens a
floating window that shows the picture from inside the sphere: drag to look around, the
wheel zooms, 0 resets, R turns it slowly, Prev / Next keep to the gallery's order. A
partial sphere (GPano cropped area) is placed on the full sphere, the rest stays black.

The view is drawn by projecting each pixel of the window onto the equirectangular
picture (render(), numpy, nearest sample): a few milliseconds a frame at the window's size,
so it is redrawn only when the view moves. Videos open in the system player instead.
"""

import math

import dearpygui.dearpygui as dpg
import numpy as np

from desktop import imaging
from desktop.client import path_url

WIN = "pano_win"
OUT_W, OUT_H = 960, 540
MAX_SRC = 4096                 # the equirectangular picture's long side, decoded


def ray_grid(w, h, fov):
    """! @brief Unit rays through each pixel of a w x h view with horizontal field `fov`
    degrees, camera looking down +z (y up). @return float32 array (h, w, 3)."""
    t = math.tan(math.radians(fov) / 2)
    xs = (np.arange(w, dtype=np.float32) + 0.5) / w * 2 - 1
    ys = 1 - (np.arange(h, dtype=np.float32) + 0.5) / h * 2
    x, y = np.meshgrid(xs * t, ys * t * h / w)
    d = np.stack([x, y, np.ones_like(x)], axis=-1)
    return d / np.linalg.norm(d, axis=-1, keepdims=True)


def render(src, lon, lat, fov, w, h, pano=None, grid=None):
    """! @brief The view from the sphere's centre, looking at (lon, lat) degrees.
    @param src   the equirectangular picture, uint8 array (H, W, 4).
    @param pano  the enricher's pano dict: crop_* / full_* place a partial sphere.
    @return float32 RGBA 0..1, flat (w * h * 4), black outside the picture."""
    d = grid if grid is not None else ray_grid(w, h, fov)
    la, lo = math.radians(lat), math.radians(lon)
    # pitch (around x), then yaw (around y)
    rx = np.array([[1, 0, 0], [0, math.cos(la), math.sin(la)], [0, -math.sin(la), math.cos(la)]], np.float32)
    ry = np.array([[math.cos(lo), 0, math.sin(lo)], [0, 1, 0], [-math.sin(lo), 0, math.cos(lo)]], np.float32)
    v = d @ (ry @ rx).T
    plon = np.arctan2(v[..., 0], v[..., 2])
    plat = np.arcsin(np.clip(v[..., 1], -1, 1))
    sh, sw = src.shape[:2]
    p = pano or {}
    full_w, full_h = p.get("full_w"), p.get("full_h")
    if full_w and full_h and p.get("crop_w") and p.get("crop_h"):
        u = (plon / (2 * math.pi) + 0.5) * full_w - (p.get("crop_left") or 0)
        q = (0.5 - plat / math.pi) * full_h - (p.get("crop_top") or 0)
        u, q = u * sw / p["crop_w"], q * sh / p["crop_h"]
    else:
        u = (plon / (2 * math.pi) + 0.5) * sw
        q = (0.5 - plat / math.pi) * sh
    ui, qi = np.floor(u).astype(np.int64), np.floor(q).astype(np.int64)
    inside = (ui >= 0) & (ui < sw) & (qi >= 0) & (qi < sh)
    out = np.zeros((h, w, 4), np.uint8)
    out[..., 3] = 255
    out[inside] = src[qi[inside], ui[inside] % sw]
    return out.reshape(-1).astype(np.float32) / 255.0


class Pano:
    """! @brief The 360 button and window."""

    def __init__(self, app):
        self.app = app
        self.key, self.pano, self.src = None, None, None
        self.lon = self.lat = 0.0
        self.fov = 75.0
        self.rotate = False
        self.grid, self.grid_for = None, None
        self.tex = None
        self.drag = None
        self.dirty = False
        app.events.on("meta", self.on_meta)
        app.events.on("tick", self.tick)

    # -- the button ------------------------------------------------------------------------
    def on_meta(self, key, meta):
        """! @brief The open file's metadata arrived: offer 360 while it is a panorama."""
        holder = "pano_btn_holder"
        if not dpg.does_item_exist(holder):
            if not dpg.does_item_exist("viewer_toggles"):
                return
            dpg.add_group(tag=holder, horizontal=True, parent="viewer_toggles")
        dpg.delete_item(holder, children_only=True)
        pano = (meta or {}).get("pano")
        if pano:
            dpg.add_button(label="360", parent=holder, callback=lambda: self.open(key, pano))
            self.app.button_theme(dpg.last_item(), "tertiary")
        if self.key and dpg.does_item_exist(WIN) and dpg.is_item_shown(WIN) and pano and key != self.key:
            self.open(key, pano)                       # stepping keeps the 360 view

    # -- the window -------------------------------------------------------------------------
    def open(self, key, pano):
        a = self.app
        entry = a.gallery.entry(key) or {}
        if entry.get("kind") == "video":
            a.open_external()                          # a spherical video: the system player
            return
        self.key, self.pano, self.src = key, pano, None
        self.lon = float(pano.get("heading") or 0)
        self.lat = float(pano.get("pitch") or 0)
        f = pano.get("fov")
        self.fov = float(f) if f and 30 <= f <= 120 else 75.0
        self.build()
        dpg.set_value("pano_title", key.split("/")[-1] + "  (loading...)")
        c = a.client

        def work():
            status, data = c.get_bytes(path_url("/api/file/", key))
            im = imaging.decode(data, MAX_SRC) if status == 200 else None
            return None if im is None else np.asarray(im, dtype=np.uint8)

        def done(arr):
            if self.key != key or arr is None:
                return
            self.src = arr
            dpg.set_value("pano_title", key.split("/")[-1])
            self.dirty = True
        a.bg(work, done)

    def build(self):
        if dpg.does_item_exist(WIN):
            dpg.configure_item(WIN, show=True)
            dpg.focus_item(WIN)
            return
        if self.tex is None:
            self.tex = dpg.add_dynamic_texture(OUT_W, OUT_H, [0.0] * (OUT_W * OUT_H * 4), parent="texreg")
        vw, vh = self.app._viewport_size()
        with dpg.window(tag=WIN, label="360", width=OUT_W + 20, height=OUT_H + 80,
                        pos=(max(0, vw // 2 - OUT_W // 2), 60), on_close=self.close):
            with dpg.group(horizontal=True):
                dpg.add_button(label="<", callback=lambda: self.step("left"))
                dpg.add_button(label=">", callback=lambda: self.step("right"))
                dpg.add_button(label="Reset (0)", callback=self.reset)
                dpg.add_checkbox(label="Turn (R)", tag="pano_rotate", callback=lambda s, v: setattr(self, "rotate", v))
                dpg.add_text("", tag="pano_title")
            with dpg.drawlist(tag="pano_draw", width=OUT_W, height=OUT_H):
                dpg.draw_image(self.tex, (0, 0), (OUT_W, OUT_H))
        with dpg.item_handler_registry(tag="pano_handlers"):
            dpg.add_item_clicked_handler(callback=self.press)
        dpg.bind_item_handler_registry("pano_draw", "pano_handlers")
        with dpg.handler_registry(tag="pano_keys"):
            dpg.add_mouse_wheel_handler(callback=lambda s, d: self.zoom(d))
            dpg.add_key_press_handler(callback=lambda s, k: self.key_press(k))

    def close(self, *_):
        self.drag = None
        if dpg.does_item_exist(WIN):
            dpg.configure_item(WIN, show=False)

    def shown(self):
        return dpg.does_item_exist(WIN) and dpg.is_item_shown(WIN)

    # -- input ---------------------------------------------------------------------------------
    def press(self, *_):
        x, y = dpg.get_mouse_pos(local=False)
        self.drag = (x, y, self.lon, self.lat)

    def zoom(self, delta):
        if self.shown() and dpg.is_item_hovered("pano_draw"):
            self.fov = max(30.0, min(110.0, self.fov - 5 * float(delta)))
            self.dirty = True

    def key_press(self, key):
        if not self.shown() or self.app.typing():
            return
        if key == dpg.mvKey_0:
            self.reset()
        elif key == dpg.mvKey_R:
            self.rotate = not self.rotate
            dpg.set_value("pano_rotate", self.rotate)

    def reset(self, *_):
        p = self.pano or {}
        self.lon, self.lat, self.fov = float(p.get("heading") or 0), float(p.get("pitch") or 0), 75.0
        self.dirty = True

    def step(self, direction):
        """! @brief The previous / next file of the gallery; the window follows while it is a
        panorama (on_meta)."""
        self.app.nav(direction)

    # -- drawing ---------------------------------------------------------------------------------
    def tick(self):
        if not self.shown():
            return
        if self.drag is not None:
            if dpg.is_mouse_button_down(dpg.mvMouseButton_Left):
                x, y = dpg.get_mouse_pos(local=False)
                x0, y0, lon0, lat0 = self.drag
                per_px = self.fov / OUT_W            # a drag across the view turns one field of view
                self.lon = lon0 - (x - x0) * per_px
                self.lat = max(-89.0, min(89.0, lat0 + (y - y0) * per_px))
                self.dirty = True
            else:
                self.drag = None
        if self.rotate:
            self.lon += 0.15
            self.dirty = True
        if self.dirty and self.src is not None:
            self.dirty = False
            if self.grid_for != self.fov:
                self.grid, self.grid_for = ray_grid(OUT_W, OUT_H, self.fov), self.fov
            dpg.set_value(self.tex, render(self.src, self.lon, self.lat, self.fov, OUT_W, OUT_H,
                                           self.pano, self.grid))


def register(ext):
    if ext.app is not None:
        ext.provide("panorama", Pano(ext.app))
