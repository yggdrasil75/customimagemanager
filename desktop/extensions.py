"""! @file
@brief Modules' own desktop code: modules/<id>/desktop/*.py, the window's counterpart of a
module's static/*.js on the page.

Most module UI reaches the window as declarations (host.add_panel and friends: panels.py
draws them). A pane that needs real drawing code (a map, a reader, a player) can ship it
in the module's desktop/ folder instead. Each file there defines

    def register(ext):                       # ext.app: the window
        ext.left_tab("map", build)           # the left tab the module registered
        ext.controls_tab("person", build)    # a controls tab (register_controls_pane)
        ext.centre("book", build)            # what opens a gallery entry of that kind
        ext.area("ai_tools", build)          # in a button area, ahead of its declared buttons
                                             # (the page's registerControlButton)
        ext.layout("intermediate", Layout)   # a theming layout's window: Layout(app) with
                                             # apply() / release(), optional toggle_meta(), tick()
        ext.provide("people", helpers)       # an object other modules' desktop code uses
                                             # (ext.service("people")), as window.CIMPeople
`build(app, parent)` draws into `parent` (a DearPyGui container) and may return an object
with refresh() (run when the tab shows or the open file changes) and close().

A layout's desktop code is what its static/*.js and *.css are on the page: it gets the
window (`app`) and reshapes it through the window's slots (left_side, gallery_top,
viewer_nav, viewer_side - see desktop/readme.md) and events (app.events: file_opened,
meta, listed, left_tab, tabs, viewer_closed, people_changed, tick - once a frame), and
puts it back in release(). Every listener is dropped when the server's UI is read again
(Events.clear) and the desktop code registers anew. The layout's
data spec (theming.register(..., desktop=)) does the plain part (columns, hidden parts,
tabs) before apply() runs.

Where the code comes from (policy()):
  * over the end-to-end encrypted link (desktop/route.py) the server is trusted: its
    enabled modules' desktop code (/api/desktop_code) runs, unless the user switched that
    server's code off (Server > Run this server's desktop code: "linked, but untrusted");
  * a server on this machine, reached without the link: this install's own modules/<id>/
    desktop files of the modules the server has enabled (the same switch turns them off);
  * any other server (plain HTTP or HTTPS to another machine): no module code at all.
Without module code the window still draws every declared panel and button; a module
pane that needs code keeps its "open it in the web app" offer.
"""

import hashlib
import os
import sys
import traceback
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


## @brief policy(): where module desktop code comes from (None: run none).
SERVER, LOCAL = "server", "local"


def policy(linked, local, trusted):
    """! @brief Where the window takes module desktop code from.
    @param linked   the requests go over the end-to-end encrypted link right now
    @param local    the server is on this machine (and not reached over the link)
    @param trusted  the user's switch for this server (on unless they turned it off)
    @return SERVER (the server's code, only over the link), LOCAL (this install's own
            files, for a server on this machine) or None."""
    if not trusted:
        return None
    if linked:
        return SERVER
    return LOCAL if local else None


class Ext:
    """! @brief What one module's desktop file registers (passed to its register())."""

    def __init__(self, registry, module_id, app=None):
        self._r, self.module_id, self.app = registry, module_id, app

    def left_tab(self, tab_id, build):
        self._r.left[str(tab_id)] = (self.module_id, build)

    def controls_tab(self, tab_id, build):
        self._r.controls[str(tab_id)] = (self.module_id, build)

    def centre(self, kind, build):
        self._r.centre[str(kind)] = (self.module_id, build)

    def area(self, area, build):
        self._r.areas.setdefault(str(area), []).append((self.module_id, build))

    def layout(self, layout_id, factory):
        self._r.layouts[str(layout_id)] = (self.module_id, factory)

    def provide(self, name, obj):
        self._r.services[str(name)] = obj

    def service(self, name):
        """! @brief What another module's desktop code provided, or None (that module is off
        or not in this install)."""
        return self._r.services.get(str(name))


class Registry:
    """! @brief Every loaded module's desktop views, by place and id."""

    def __init__(self, root=ROOT):
        self.root = root
        self.left, self.controls, self.centre, self.layouts, self.services = {}, {}, {}, {}, {}
        self.areas = {}              # button area -> [(module id, build)]
        self.loaded, self.errors = [], {}
        self._mods = {}

    def files(self, module_id):
        """! @brief The module's desktop/*.py files in this install (sorted)."""
        d = os.path.join(self.root, "modules", module_id, "desktop")
        if not os.path.isdir(d):
            return []
        return sorted(os.path.join(d, f) for f in os.listdir(d)
                      if f.endswith(".py") and not f.startswith("_"))

    def load(self, module_ids, app=None, sources=None):
        """! @brief (Re)register the desktop code of `module_ids` (the server's enabled ones);
        a module switched off since is dropped. A file that fails is reported, not fatal.
        @param sources  None: this install's own files (policy LOCAL); else the server's
                        /api/desktop_code files [{module, name, source, sha256}] (policy
                        SERVER) - only the listed modules' files run, and a file whose
                        sha256 does not match its source is refused."""
        self.left, self.controls, self.centre, self.layouts, self.services = {}, {}, {}, {}, {}
        self.areas = {}
        self.loaded, self.errors = [], {}
        wanted = set(module_ids)
        for mid, base, origin, text in self._code(module_ids, sources):
            name = "cim_desktop_ext.{}.{}".format(mid, base)
            if mid not in wanted:
                continue
            try:
                key = (name, origin, hashlib.sha256(text.encode("utf-8")).hexdigest())
                mod = self._mods.get(key)
                if mod is None:
                    mod = types.ModuleType(name)
                    mod.__file__ = origin
                    sys.modules[name] = mod
                    exec(compile(text, origin, "exec"), mod.__dict__)
                    self._mods[key] = mod
                mod.register(Ext(self, mid, app))
                self.loaded.append(name)
            except Exception:
                self.errors[name] = traceback.format_exc(limit=3)
        return self

    def unload(self):
        """! @brief Register nothing (policy None): every module view goes."""
        return self.load([])

    def _code(self, module_ids, sources):
        """! @brief (module, file stem, origin, source) of what load() runs."""
        if sources is None:
            for mid in module_ids:
                for path in self.files(mid):
                    with open(path, encoding="utf-8") as f:
                        yield mid, os.path.splitext(os.path.basename(path))[0], path, f.read()
            return
        for f in sources:
            mid, fname, text = str(f.get("module", "")), str(f.get("name", "")), f.get("source")
            stem = os.path.splitext(fname)[0]
            if not isinstance(text, str) or not stem.isidentifier() or not fname.endswith(".py"):
                continue
            if f.get("sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest():
                self.errors["cim_desktop_ext.{}.{}".format(mid, stem)] = "checksum does not match: not run"
                continue
            yield mid, stem, "<server>/modules/{}/desktop/{}".format(mid, fname), text

    def has_left(self, tab_id):
        return tab_id in self.left

    def has_controls(self, tab_id):
        return tab_id in self.controls

    def service(self, name):
        return self.services.get(str(name))


class Events:
    """! @brief The window's events for modules' desktop code (the page's window events and
    wrapped globals): on(name, fn), off(name, fn), emit(name, *args). A listener that fails
    is reported through `report` and the others still run."""

    def __init__(self, report=None):
        self._fns = {}
        self.report = report

    def on(self, name, fn):
        self._fns.setdefault(name, []).append(fn)
        return fn

    def off(self, name, fn):
        if fn in self._fns.get(name, []):
            self._fns[name].remove(fn)

    def clear(self):
        """! @brief Drop every listener (the modules' desktop code registers again)."""
        self._fns.clear()

    def emit(self, name, *args):
        for fn in list(self._fns.get(name, [])):
            try:
                fn(*args)
            except Exception as e:
                if self.report:
                    self.report("{} listener: {}".format(name, e))