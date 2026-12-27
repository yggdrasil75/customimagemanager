"""! @file
@brief The People helpers for the desktop app: the counterpart of static/people_pick.js
(window.CIMPeople), provided to other modules' desktop code as ext.service("people").

    faces_in(filename, then)          then([{id, cx, cy, w, h, cluster_id, name, ...}])
    match_face(faces, region)         the cached face for a region (same box, else name)
    is_face(region)
    crop_url(rel, box, pad, px)       /api/crop of the padded box, cut from the original
    pick(then, title, allow_remove)   a person picker; then({person_id|cluster_id|name} |
                                      {remove: True} | None)
    change_region(i, then)            pick + assign for app.regions[i] of the open file
    search(cluster_id)                the gallery filtered to person:<id>

A change emits app.events "people_changed" (filename, result), as people_pick.js fires
cim:people-changed.
"""

from urllib.parse import quote

import dearpygui.dearpygui as dpg


def _clamp01(v):
    return 0.0 if v < 0 else 1.0 if v > 1 else v


class People:
    def __init__(self, app):
        self.app = app
        self.cache = {}          # filename -> faces
        self.recent = []         # this window's recent picks (people_pick.js keeps them per browser)

    # -- faces ----------------------------------------------------------------------------
    def faces_in(self, filename, then):
        if not filename:
            then([])
            return
        if filename in self.cache:
            then(self.cache[filename])
            return
        a = self.app

        def done(d):
            faces = (d or {}).get("faces") or [] if (d or {}).get("success") else []
            self.cache[filename] = faces
            then(faces)
        a.bg(lambda: a.client.get("/api/faces/in_file", filename=filename), done, lambda e: then([]))

    @staticmethod
    def is_face(r):
        return bool(r) and any(str(r.get(k) or "").lower() == "face" for k in ("class_name", "region_type", "type"))

    @staticmethod
    def match_face(faces, r):
        if not r:
            return None
        for f in faces or []:
            if abs(f.get("cx", -9) - r.get("cx", 0)) < 2e-3 and abs(f.get("cy", -9) - r.get("cy", 0)) < 2e-3:
                return f
        name = str(r.get("region_name") or "").strip().lower()
        if name:
            return next((f for f in faces or [] if (f.get("cluster_id") or -1) >= 0
                         and str(f.get("name") or "").lower() == name), None)
        return None

    @staticmethod
    def crop_url(rel, f, pad=1.6, px=56):
        """! @brief people_pick.js cropUrl: the padded box shifted inside the picture."""
        bw = min(1.0, max(float(f.get("w") or 0), 0.01) * pad)
        bh = min(1.0, max(float(f.get("h") or 0), 0.01) * pad)
        cx = min(1 - bw / 2, max(bw / 2, float(f.get("cx") or 0.5)))
        cy = min(1 - bh / 2, max(bh / 2, float(f.get("cy") or 0.5)))
        size = min(512, -(-px * 2 // 64) * 64)
        return "/api/crop?file={}&cx={:.4f}&cy={:.4f}&w={:.4f}&h={:.4f}&size={}".format(
            quote(rel or "", safe=""), cx, cy, bw, bh, int(size))

    # -- picking a person ---------------------------------------------------------------------
    def pick(self, then, title="Who is this?", allow_remove=False):
        """! @brief A person picker (people_pick.js pick): type to filter, Enter takes the first
        row, a name nobody has makes a new person."""
        a = self.app
        if dpg.does_item_exist("people_pick_win"):
            dpg.delete_item("people_pick_win")
        state = {"people": [], "shown": []}

        def done(v):
            if dpg.does_item_exist("people_pick_win"):
                dpg.delete_item("people_pick_win")
            then(v)

        def choose(p):
            if p.get("new_name"):
                done({"name": p["new_name"]})
                return
            key = p.get("uuid") or p.get("cluster_id")
            self.recent = [key] + [k for k in self.recent if k != key][:11]
            done({"person_id": p["uuid"], "name": p["name"]} if p.get("uuid")
                 else {"cluster_id": p["cluster_id"], "name": p["name"]})

        def render(*_):
            if not dpg.does_item_exist("people_pick_list"):
                return
            t = (dpg.get_value("people_pick_q") or "").strip().lower()
            shown = [p for p in state["people"] if not t or t in p["name"].lower()]
            if t and not any(p["name"].lower() == t for p in state["people"]):
                shown.append({"new_name": dpg.get_value("people_pick_q").strip()})
            state["shown"] = shown
            dpg.delete_item("people_pick_list", children_only=True)
            for p in shown:
                label = 'New person "{}"'.format(p["new_name"]) if p.get("new_name") else \
                    ("* " if p.get("favorite") else "  ") + p["name"]
                dpg.add_selectable(label=label, parent="people_pick_list", callback=lambda s, v, u=p: choose(u))
            if not shown:
                dpg.add_text("Nobody yet.", parent="people_pick_list", color=a.colors["muted"])

        vw, vh = a._viewport_size()
        with dpg.window(tag="people_pick_win", label=title, modal=True, width=340, height=420,
                        pos=(vw // 2 - 170, vh // 2 - 210), on_close=lambda: done(None)):
            dpg.add_input_text(tag="people_pick_q", hint="Search or type a new name", width=-1,
                               callback=render, on_enter=False)
            with dpg.child_window(tag="people_pick_list", height=-34):
                dpg.add_text("Loading...", color=a.colors["muted"])
            with dpg.group(horizontal=True):
                if allow_remove:
                    b = dpg.add_button(label="Not this person", callback=lambda: done({"remove": True}))
                    a.button_theme(b, "danger")
                dpg.add_button(label="Take the first", callback=lambda: state["shown"] and choose(state["shown"][0]))
                dpg.add_button(label="Cancel", callback=lambda: done(None))
        dpg.focus_item("people_pick_q")

        def got(d):
            people = (d or {}).get("people") or []
            rank = lambda p: -1000 if p.get("favorite") else (
                self.recent.index(p.get("uuid") or p.get("cluster_id")) - 100
                if (p.get("uuid") or p.get("cluster_id")) in self.recent else 0)
            state["people"] = [p for _, p in sorted(enumerate(people), key=lambda ip: (rank(ip[1]), ip[0]))]
            render()
        a.bg(lambda: a.client.get("/api/persons/directory"), got, lambda e: got({}))

    def change_face(self, target, then=None):
        """! @brief Pick a person for one face and apply it (people_pick.js changeFace).
        @param target  {filename, face_id} or {filename, region: {cx, cy, w, h}}."""
        a = self.app

        def picked(choice):
            if not choice:
                then and then(None)
                return
            body = {"filename": target["filename"], "face_id": target.get("face_id"), "region": target.get("region")}
            url = "/api/faces/unassign" if choice.get("remove") else "/api/faces/assign"
            if not choice.get("remove"):
                body.update(choice)

            def done(res):
                if res and res.get("success"):
                    if choice.get("remove"):
                        res["name"] = ""
                    self.cache.pop(target["filename"], None)
                    a.events.emit("people_changed", target["filename"], res)
                else:
                    a.notify((res or {}).get("error") or "Could not change the person.", (248, 113, 113))
                then and then(res)
            c, edit = a.client, a.controls.flush()

            def work():
                if edit:
                    edit.result()
                return c.post(url, body)
            a.bg(work, done)
        self.pick(picked, allow_remove=True)

    def change_region(self, i, then=None):
        """! @brief "Change person" on app.regions[i] of the open file; the region takes the name
        so the editor's next save writes what the server just wrote."""
        a = self.app
        if not (0 <= i < len(a.regions)) or not a.current:
            return
        r, fn = a.regions[i], a.current

        def done(res):
            if res and res.get("success") and a.current == fn and i < len(a.regions) and a.regions[i] is r:
                r["region_name"] = res.get("name") or ""
                if res.get("name"):
                    r["confirmed"] = True
                a.controls.render_regions()
                a.viewer.redraw()
            then and then(res)
        self.change_face({"filename": fn, "region": {k: r.get(k) for k in ("cx", "cy", "w", "h")}}, done)

    def search(self, cluster_id):
        """! @brief Every photo of a person in the gallery (person:<cluster>)."""
        if cluster_id is None or int(cluster_id) < 0:
            return
        self.app.search("person:{}".format(int(cluster_id)))


def register(ext):
    ext.provide("people", People(ext.app))
