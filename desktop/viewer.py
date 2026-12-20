"""! @file
@brief The centre pane (templates/partials/_viewer_macro.html): the open file's
name and save state, the media fitted to the pane with the region boxes drawn
over it (static/viewer.js drawCanvas), the boxes toggle and the modules' viewer
buttons (ext area viewer_toggles).

What is drawn over the picture is the core image overlay: the draw list of every
module's overlay provider, asked through the "overlay" client service when what is drawn
changes (the file's saved state at once when it opens, the regions once they are
edited) and drawn by desktop/overlay.py, which highlights the selected region and
hit-tests clicks on the items. With more than one provider a checkbox per provider
switches its layer. With no provider registered nothing is drawn over the picture.

Video and audio do not play here; they show their poster and open in the
system's player.
"""

import base64
import json
import os
import tempfile

import dearpygui.dearpygui as dpg

from . import imaging, layout, overlay, panels, schema
from .client import path_url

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
        self.items = []             # the draw list drawn last
        self.hidden = set()         # overlay providers whose layer is switched off
        self.providers = []         # [{name, label, layer}] the last reply listed
        self._ov, self._ov_want = None, None   # the service's last draw list / what was asked
        self._ov_got = None         # what the last draw list answers
        self.side = False           # a layout's panel shows beside the picture

    def build(self, parent):
        a = self.app
        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                # the Simple / Intermediate layouts: the file opens over the gallery
                dpg.add_button(label="Back", tag="btn_viewer_back", show=False, callback=lambda: a.close_viewer())
                dpg.add_button(label="Meta", tag="btn_viewer_meta", show=False, callback=lambda: a.toggle_meta())
                dpg.add_group(tag="viewer_nav", horizontal=True)    # a layout's prev / next
                dpg.add_text("No file selected", tag="selected_filename")
                dpg.add_text("", tag="save_indicator", color=MUTED)
            a.label("btn_viewer_back", "common.back", "Back")
            a.label("btn_viewer_meta", "desktop.meta", "Meta")
            with dpg.group(horizontal=True, tag="viewer_row"):
                with dpg.child_window(tag="canvas_container", border=False, height=-64, no_scrollbar=True):
                    with dpg.drawlist(tag="media_draw", width=10, height=10):
                        dpg.add_draw_layer(tag="media_image")
                        dpg.add_draw_layer(tag="media_boxes")
                # a layout's side panel beside the picture (the shared viewer's people / Meta)
                dpg.add_button(tag="side_splitter", width=6, height=-64, show=False)
                dpg.add_child_window(tag="viewer_side", width=300, height=-64, show=False)
            with dpg.group(horizontal=True):
                # the master switch: off hides everything drawn over the picture
                dpg.add_checkbox(label="Overlays", tag="toggle_regions", default_value=True,
                                 callback=lambda: self.redraw())
                a.label("toggle_regions", "viewer.overlays", "Overlays")
                with dpg.tooltip("toggle_regions"):
                    dpg.add_text("Show or hide everything drawn over the picture", tag="toggle_regions_tip")
                a.label("toggle_regions_tip", "viewer.overlays_title",
                        "Show or hide everything drawn over the picture", attr="value")
                # the core's toggle for every provider's "mask" items (the page's toggle_masks)
                dpg.add_checkbox(label="Masks", tag="toggle_masks", default_value=True,
                                 callback=lambda: self.redraw())
                a.label("toggle_masks", "viewer.masks", "Masks")
                with dpg.tooltip("toggle_masks"):
                    dpg.add_text("Show segmentation masks", tag="toggle_masks_tip")
                a.label("toggle_masks_tip", "viewer.masks_title", "Show segmentation masks", attr="value")
                dpg.add_group(tag="overlay_layers", horizontal=True)
            # the modules' buttons on a second row (the page wraps its toolbar)
            with dpg.group(horizontal=True):
                dpg.add_button(label="Open in system viewer", tag="btn_open_external", callback=a.open_external)
                dpg.add_text("", tag="viewer_note", color=MUTED)
                dpg.add_group(tag="viewer_toggles", horizontal=True)

    def set_side(self, width):
        """! @brief Show the side panel beside the picture, `width` px wide until the user drags
        its bar (0 hides it)."""
        self.side = width > 0
        self.size_side(self.app.sizes["side_w"] or width)

    def size_side(self, width):
        """! @brief Give the side panel its width, when a layout shows one (app.layout_columns)."""
        for item in ("viewer_side", "side_splitter"):
            dpg.configure_item(item, show=self.side)
        dpg.configure_item("viewer_side", width=int(width))
        dpg.configure_item("canvas_container", width=-(int(width) + 18) if self.side else -1)   # the bar and its spacing

    def declared(self):
        dpg.delete_item("viewer_toggles", children_only=True)
        for b in schema.buttons_for(self.app.module_ui, ("viewer_toggles",), needs="file"):
            self.app.declared_button(b, "viewer_toggles")
        self.strips = panels.build_strips(self.app, "viewer_toggles", "viewer_toggles")

    def refresh_strips(self):
        """! @brief The file or a listing scope changed: the viewer_toggles strips re-read."""
        for v in getattr(self, "strips", []):
            v.refresh()

    def show(self, key, entry):
        """! @brief Load a file's picture (the file itself for stills, the poster otherwise)."""
        a = self.app
        self.key = key
        self.forget()
        dpg.set_value("selected_filename", key)
        video = key.lower().endswith(VIDEO_EXT) or (entry or {}).get("kind") in ("video", "audio")
        dpg.set_value("viewer_note", schema.t("desktop.plays_in_system_player", "plays in the system player")
                      if video else "")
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
            if self.key != key:
                return
            # nothing to show: the last file's picture must not stay up under this one's name
            old, self.tex, self.size = self.tex, None, (0, 0)
            if r is not None:
                w, h, buf = r
                self.tex, self.size = dpg.add_static_texture(w, h, buf, parent="texreg"), (w, h)
            self.dirty = True
            if old:
                dpg.delete_item(old)
            a.layout_columns()            # a wide picture has its controls under it
        a.bg(work, done)

    def clear(self):
        self.key = None
        dpg.set_value("selected_filename", schema.t("viewer.no_file_selected", "No file selected"))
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
        self.items = self.draw_list()
        sel = self.app.region_idx
        masks = not dpg.does_item_exist("toggle_masks") or dpg.get_value("toggle_masks")
        for op in overlay.plan(self.items, fx, fy, fw, fh, hidden=self.hidden, masks=masks,
                               highlight=[{"region": sel}] if sel is not None and sel >= 0 else []):
            kind, args = op[0], op[1:]
            if kind == "image":
                tex = self.mask_texture(args[0])
                if tex:
                    dpg.draw_image(tex, args[1], args[2], color=(255, 255, 255, int(255 * args[3])),
                                   parent="media_boxes")
            elif kind == "polyline":
                dpg.draw_polyline(args[0], color=args[1], thickness=args[2], parent="media_boxes")
            elif kind == "polygon":
                dpg.draw_polygon(args[0], color=(0, 0, 0, 0), fill=args[1], parent="media_boxes")
            elif kind == "rect":
                dpg.draw_rectangle(args[0], args[1], color=args[2], fill=args[2], parent="media_boxes")
            elif kind == "circle":
                dpg.draw_circle(args[0], args[1], color=args[2], fill=args[3], thickness=args[4],
                                parent="media_boxes")
            elif kind == "ellipse":
                dpg.draw_ellipse(args[0], args[1], color=args[2], fill=args[3], thickness=args[4],
                                 parent="media_boxes")
            elif kind == "text":
                dpg.draw_text(args[0], args[1], size=args[2], color=args[3], parent="media_boxes")

    def mask_texture(self, src):
        """! @brief A raster mask's texture (an overlay image item's src: a module route or a
        data: URL), loaded once per file; None until it is in (the viewer redraws then)."""
        cache = self.__dict__.setdefault("_masks", {})
        if src in cache:
            return cache[src]
        cache[src] = None
        if src.startswith("data:"):
            try:
                im = imaging.decode(base64.b64decode(src.split(",", 1)[1]), 2048)
                w, h, buf = imaging.to_texture(im)
                cache[src] = dpg.add_static_texture(w, h, buf, parent="texreg")
            except Exception:
                pass
            return cache[src]

        def got(tex, w, h, key=self.key):
            if self.key != key:
                dpg.delete_item(tex)
                return
            cache[src] = tex
            self.dirty = True
        self.app.texture(src, 2048, got)
        return None

    def forget(self):
        """! @brief Drop the draw list: the next draw asks again (another file, or the open
        one read again after an action changed it)."""
        self._ov, self._ov_want, self._ov_got = None, None, None
        for tex in (self.__dict__.pop("_masks", None) or {}).values():
            if tex and dpg.does_item_exist(tex):
                dpg.delete_item(tex)

    def overlay_context(self):
        """! @brief What the providers draw from: the regions once they differ from the
        file's saved ones ({} until then: the file's saved state)."""
        a = self.app
        if a.meta_for == self.key and a.regions_saved != json.dumps(a.regions, sort_keys=True, default=str):
            return {"regions": [dict(r) for r in a.regions]}
        return {}

    def draw_list(self):
        """! @brief The overlay draw list: the "overlay" service's reply, asked in the
        background only when what is drawn changes (another file: its saved state with a
        GET at once; edited regions: a POST), never for the selection, which plan()
        highlights. The last list is drawn meanwhile; a new file drops it. [] while no
        module registers an overlay provider."""
        a = self.app
        svc = schema.client_service(a.module_ui, "overlay")
        if not svc or not svc.get("url") or not a.client:
            return []
        context = self.overlay_context()
        want = (self.key, json.dumps(context, sort_keys=True, default=str))
        if want != self._ov_want:
            if self._ov_want and self._ov_want[0] != self.key:
                self._ov = None
            self._ov_want = want
            key, url = self.key, svc["url"]

            def ask():
                if not context:
                    return a.client.get(path_url(url.rstrip("/") + "/", key))
                return a.client.post(url, {"filename": key, "context": context})

            def done(r):
                if self._ov_want == want:
                    self._ov, self._ov_got = (r.get(svc.get("items") or "items") if r.get("success") else None), want
                    self.set_providers(r.get("providers") if r.get("success") else None)
                    self.dirty = True

            def failed(_e):
                if self._ov_want == want:
                    self._ov, self.dirty = None, True
            a.bg(ask, done, failed)
        return self._ov or []

    def set_providers(self, providers):
        """! @brief The layer toggles: a checkbox per overlay provider (its translated label)
        while more than one draws; a cleared one leaves that provider's items out."""
        providers = [p for p in providers or [] if isinstance(p, dict) and p.get("name")]
        if [(p["name"], p.get("label")) for p in providers] == [(p["name"], p.get("label")) for p in self.providers]:
            return
        self.providers = providers
        dpg.delete_item("overlay_layers", children_only=True)
        if len(providers) < 2:
            return
        for p in providers:
            cb = panels.labelled(dpg.add_checkbox, dict(p, label=p.get("label") or p["name"]), parent="overlay_layers",
                                  default_value=p["name"] not in self.hidden,
                                  callback=lambda s, on, u=p["name"]: self.toggle_layer(u, on))
            with dpg.tooltip(cb):
                dpg.add_text(schema.t("viewer.layers_title", "Show or hide what each module draws over the picture"))

    def toggle_layer(self, name, on):
        """! @brief Show or hide one provider's items (a layer toggle)."""
        if on:
            self.hidden.discard(name)
        else:
            self.hidden.add(name)
        self.dirty = True

    def click(self):
        """! @brief A click on an item standing for a region (the overlay's hit test) selects
        that region in the editor; nothing while the list drawn is not yet the one for the
        regions held (an edit is on its way), so a stale index is never selected."""
        if not dpg.is_item_hovered("media_draw") or not self.tex or not dpg.get_value("toggle_regions") \
                or self._ov_got != self._ov_want:
            return
        x, y = dpg.get_drawing_mouse_pos()
        h = overlay.hit_at(self.items, x, y, *self.placement(), hidden=self.hidden)
        if h and isinstance(h.get("region"), int) and 0 <= h["region"] < len(self.app.regions):
            self.app.controls.select_region(h["region"])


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