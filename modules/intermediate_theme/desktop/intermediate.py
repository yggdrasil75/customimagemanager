"""! @file
@brief The Intermediate layout's window: the desktop counterpart of
static/theme_intermediate.js and theme_intermediate.css.

On top of the layout's data spec (module.py: the gallery fills the window, its tabs are
Timeline / Albums / People / Music / Books, no upload box or bulk bar) this:
  - puts the left tabs in a list down the left (the page's vertical tab bar), in place of
    the tab bar along the top;
  - runs the Simple layout's shared viewer (ext.service("simple_viewer")) with Meta
    showing the editor and its tabs beside the picture;
  - turns its people chips into avatar chips: the face cut from the original, and with
    the People module on (ext.service("people")) a click lists every photo of that person
    and a pencil changes who it is.
"""

import dearpygui.dearpygui as dpg

AVATAR = 26
TABS_W = 150


class Intermediate:
    def __init__(self, app, ext):
        self.app, self.ext = app, ext
        self.sv = None
        self._subs = []

    def apply(self):
        a = self.app
        SV = self.ext.service("simple_viewer")
        if SV is not None:                    # Simple is a requirement, but its file may be missing
            self.sv = SV(a, "intermediate", meta_mode="controls", albums_strip=False)
            self.sv.decorators.append(self.avatar)
            self.sv.apply()
        dpg.configure_item("left_tabs", show=False)
        dpg.configure_item("left_side", show=True, width=TABS_W)
        for name in ("tabs", "left_tab"):
            self._subs.append((name, a.events.on(name, lambda *_: self.draw_tabs())))
        self.draw_tabs()

    def release(self):
        a = self.app
        for name, fn in self._subs:
            a.events.off(name, fn)
        self._subs = []
        if self.sv is not None:
            self.sv.release()
        dpg.delete_item("left_side", children_only=True)
        dpg.configure_item("left_side", show=False)
        dpg.configure_item("left_tabs", show=True)

    def toggle_meta(self):
        if self.sv is not None:
            self.sv.toggle_meta()

    def tick(self):
        if self.sv is not None:
            self.sv.tick()

    # -- the tabs down the left -----------------------------------------------------------------
    def draw_tabs(self):
        """! @brief Every tab the layout shows, in a column (no More menu: a column holds them all)."""
        a = self.app
        if not dpg.does_item_exist("left_side"):
            return
        dpg.delete_item("left_side", children_only=True)
        cur = a.gallery.current_tab()
        for tag, label, _tid, _more in a.gallery.tabs():
            dpg.add_selectable(label="  " + label, parent="left_side", default_value=tag == cur, height=30,
                               callback=lambda s, v, u=tag: self.pick(u))

    def pick(self, tag):
        self.app.gallery.select_tab(tag)
        self.draw_tabs()

    # -- avatar chips -------------------------------------------------------------------------------
    def avatar(self, group, button, region, idx):
        """! @brief The face cut from the original before the chip's name; with People on, the
        chip lists that person's photos and a pencil changes who it is."""
        a = self.app
        key = a.current
        people = self.ext.service("people")
        crop = people.crop_url(key, region, 1.4, AVATAR) if people else None
        if crop:
            def show(tex, w, h, g=group, b=button):
                self.sv.textures.append(tex)
                if dpg.does_item_exist(g) and dpg.does_item_exist(b) and a.current == key:
                    dpg.add_image(tex, width=AVATAR, height=AVATAR, parent=g, before=b)
            a.texture(crop, AVATAR * 2, show)
        if people is None:
            return

        def faces(fs):
            if a.current != key or not dpg.does_item_exist(button):
                return
            f = people.match_face(fs, region)
            if f and (f.get("cluster_id") if f.get("cluster_id") is not None else -1) >= 0:
                dpg.configure_item(button, callback=lambda: people.search(f["cluster_id"]))
                with dpg.tooltip(button):
                    dpg.add_text("Show every photo of {}".format(region.get("region_name") or f.get("name") or
                                                                 "this person"))
            if people.is_face(region) and a.may("tab.faces", "write"):
                dpg.add_button(label="edit", small=True, parent=group,
                               callback=lambda: people.change_region(idx))
        people.faces_in(key, faces)


def register(ext):
    ext.layout("intermediate", lambda app: Intermediate(app, ext))
