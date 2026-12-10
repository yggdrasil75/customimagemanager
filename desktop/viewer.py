"""! @file
@brief The centre pane (templates/partials/_viewer_macro.html): the open file's
name and save state, the media fitted to the pane with the region boxes drawn
over it (static/viewer.js drawCanvas), the boxes toggle and the modules' viewer
buttons (ext area viewer_toggles).

Video and audio do not play here; they show their poster and open in the
system's player.
"""

import os
import tempfile

import dearpygui.dearpygui as dpg

from . import imaging, layout, panels, schema
from .client import path_url

CONFIRMED = (59, 130, 246, 255)      # viewer.js box colours
UNCONFIRMED = (245, 158, 11, 255)
DEBUG = (156, 163, 175, 255)
MUTED = (140, 146, 158)
VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")


class ViewerPane:
    """! @brief The centre pane; regions and the selected region live on the app (shared with the editor)."""

    def __init__(self, app):
        self.app = app
        self.tex = None
        self.size = (0, 0)
        self.box = (0, 0)
        self.dirty = True
        self.key = None

    def build(self, parent):
        a = self.app
        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                dpg.add_text("No file selected", tag="selected_filename")
                dpg.add_text("", tag="save_indicator", color=MUTED)
            with dpg.child_window(tag="canvas_container", border=False, height=-34, no_scrollbar=True):
                with dpg.drawlist(tag="media_draw", width=10, height=10):
                    dpg.add_draw_layer(tag="media_image")
                    dpg.add_draw_layer(tag="media_boxes")
            with dpg.group(horizontal=True):
                dpg.add_checkbox(label="Boxes", tag="toggle_regions", default_value=True,
                                 callback=lambda: self.redraw())
                dpg.add_group(tag="viewer_toggles", horizontal=True)
                dpg.add_button(label="Open in system viewer", tag="btn_open_external", callback=a.open_external)
                dpg.add_text("", tag="viewer_note", color=MUTED)

    def declared(self):
        dpg.delete_item("viewer_toggles", children_only=True)
        for b in schema.buttons_for(self.app.module_ui, ("viewer_toggles",), needs="file"):
            self.app.declared_button(b, "viewer_toggles")
        self.strips = panels.build_strips(self.app, "viewer_toggles", "viewer_toggles")

    def refresh_strips(self):
        """! @brief The file or album changed: the viewer_toggles strips re-read."""
        for v in getattr(self, "strips", []):
            v.refresh()

    def show(self, key, entry):
        """! @brief Load a file's picture (the file itself for stills, the poster otherwise)."""
        a = self.app
        self.key = key
        dpg.set_value("selected_filename", key)
        video = key.lower().endswith(VIDEO_EXT) or (entry or {}).get("kind") in ("video", "audio")
        dpg.set_value("viewer_note", "plays in the system player" if video else "")
        c, v = a.client, a.state.get("thumb_v", "")

        def work():
            if not video:
                status, data = c.get_bytes(path_url("/api/file/", key))
                im = imaging.decode(data, 4096) if status == 200 else None
                if im is not None:
                    return imaging.to_texture(im)
            t = schema.entry_thumb(entry or {}) or key
            status, data = c.get_bytes(t if t.startswith("/api/") else path_url("/api/thumb/", t, v=v))
            im = imaging.decode(data, 1024) if status == 200 else None
            return imaging.to_texture(im) if im is not None else None

        def done(r):
            if self.key != key or r is None:
                return
            w, h, buf = r
            old, self.tex, self.size = self.tex, dpg.add_static_texture(w, h, buf, parent="texreg"), (w, h)
            self.dirty = True
            if old:
                dpg.delete_item(old)
        a.bg(work, done)

    def clear(self):
        self.key = None
        dpg.set_value("selected_filename", "No file selected")
        dpg.delete_item("media_image", children_only=True)
        dpg.delete_item("media_boxes", children_only=True)

    def redraw(self):
        self.dirty = True

    def placement(self):
        """! @brief (x, y, w, h) of the picture inside the pane."""
        return layout.fit(self.size[0], self.size[1], *self.box)

    def tick(self):
        """! @brief Once per frame: follow the pane's size; redraw when anything changed."""
        if not dpg.does_item_exist("canvas_container"):
            return
        w, h = (int(v) for v in dpg.get_item_rect_size("canvas_container"))
        if (w, h) != self.box and w > 10 and h > 10:
            self.box = (w, h)
            dpg.configure_item("media_draw", width=w, height=h)
            self.dirty = True
        if self.dirty:
            self.draw()

    def draw(self):
        self.dirty = False
        dpg.delete_item("media_image", children_only=True)
        dpg.delete_item("media_boxes", children_only=True)
        if not self.tex or not self.key:
            return
        fx, fy, fw, fh = self.placement()
        dpg.draw_image(self.tex, (fx, fy), (fx + fw, fy + fh), parent="media_image")
        if not dpg.get_value("toggle_regions"):
            return
        sel = self.app.region_idx
        for i, b in enumerate(self.app.regions):
            x0, y0, x1, y1 = layout.region_rect(b, fx, fy, fw, fh)
            col = DEBUG if b.get("debug") else (CONFIRMED if b.get("confirmed") is not False else UNCONFIRMED)
            dpg.draw_rectangle((x0, y0), (x1, y1), color=col, thickness=3 if i == sel else 1.5, parent="media_boxes")
            label = b.get("class_name") or "region"
            dpg.draw_rectangle((x0, y0 - 16), (x0 + 7 * len(label) + 8, y0), fill=col, color=col, parent="media_boxes")
            dpg.draw_text((x0 + 4, y0 - 15), label, size=13, color=(255, 255, 255), parent="media_boxes")

    def click(self):
        """! @brief A click on a box selects that region in the editor."""
        if not dpg.is_item_hovered("media_draw") or not self.tex or not dpg.get_value("toggle_regions"):
            return
        x, y = dpg.get_drawing_mouse_pos()
        i = layout.region_at(self.app.regions, x, y, *self.placement())
        if i is not None:
            self.app.controls.select_region(i)


def download_to_temp(client, key):
    """! @brief The original file in a temp folder (for the system's own viewer). @return its path."""
    status, data = client.get_bytes(path_url("/api/file/", key, original=1), timeout=600)
    if status != 200:
        raise RuntimeError("download failed (HTTP {})".format(status))
    folder = os.path.join(tempfile.gettempdir(), "cim-desktop")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, os.path.basename(key))
    with open(path, "wb") as f:
        f.write(data)
    return path