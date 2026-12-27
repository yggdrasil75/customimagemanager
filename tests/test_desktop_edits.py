"""! @file
@brief The desktop window keeps edits: each is saved to the file it was made on, in order and
before anything else changes the file, and nothing is dropped or reported saved when it was not."""
import json
import threading
import time

import pytest

from test_desktop import _until, served, window  # noqa: F401  (fixtures)

dpg = pytest.importorskip("dearpygui.dearpygui", exc_type=ImportError)


class Server:
    """! @brief The window's client with chosen posts delayed or answered by the test."""

    def __init__(self, monkeypatch, client):
        self.real, self.posts, self.rules = client.post, [], []
        monkeypatch.setattr(client, "post", self.post)

    def post(self, path, payload=None):
        payload = json.loads(json.dumps(payload or {}))
        for rule in list(self.rules):
            r = rule(path, payload)
            if r is not None:
                self.posts.append((path, payload))
                return r
        r = self.real(path, payload)
        self.posts.append((path, payload))
        return r

    def writes(self):
        return [(p["filename"], p["description"]) for path, p in self.posts
                if path == "/api/metadata" and p.get("action") == "write"]


@pytest.fixture
def edit(window, upload, monkeypatch):  # noqa: F811
    d = window
    names = [upload("e{}.png".format(i), seed=310 + i, folder="deskedit") for i in range(2)]
    d.start()
    assert _until(d, lambda: d.client is not None and d.gallery.entries and not d.gallery.loading)
    d.srv = Server(monkeypatch, d.client)
    for n in names:
        d.srv.real("/api/metadata", {"action": "write", "filename": n, "description": "", "regions": []})
    d.names = names
    d.stored = lambda n: d.srv.real("/api/metadata", {"action": "read", "filename": n})["metadata"]
    d.open_file(names[0])
    assert _until(d, lambda: d.meta_for == names[0])
    return d


def type_text(d, text):
    dpg.set_value("meta_desc", text)
    d.controls.changed()


def settle(d, seconds=0.4):
    end = time.time() + seconds
    _until(d, lambda: time.time() > end, seconds + 1)


BOX = {"class_name": "cat", "cx": .5, "cy": .5, "w": .2, "h": .2, "confirmed": True}


def test_saves_of_a_file_arrive_in_order(edit):
    d, (a, _b) = edit, edit.names
    d.srv.rules.append(lambda path, p: time.sleep(0.4) if p.get("description") == "first" else None)
    type_text(d, "first")
    d.controls.flush()
    type_text(d, "second")
    d.controls.flush()
    assert _until(d, lambda: len(d.srv.writes()) == 2)
    assert d.stored(a)["description"] == "second"


def test_a_failed_save_is_reported_and_kept(edit):
    d, (a, b) = edit, edit.names
    fail = lambda path, p: {"success": False, "error": "disk full"} if p.get("action") == "write" else None
    d.srv.rules.append(fail)
    type_text(d, "keep me")
    d.controls.flush()
    assert _until(d, lambda: "disk full" in dpg.get_value("save_indicator"))
    assert a in dpg.get_value("sb_msg")
    d.srv.rules.remove(fail)
    d.open_file(b)
    assert _until(d, lambda: d.meta_for == b)
    assert d.stored(a)["description"] == "keep me" and d.stored(b)["description"] == ""


def test_a_failed_save_never_moves_to_the_file_opened_after_it(edit):
    d, (a, b) = edit, edit.names
    d.srv.rules.append(lambda path, p: {"success": False, "error": "no"} if p.get("filename") == a
                       and p.get("action") == "write" else None)
    type_text(d, "of a")
    d.open_file(b)
    assert _until(d, lambda: d.meta_for == b)
    settle(d)
    assert d.controls.pending is None and d.stored(b)["description"] == ""
    assert a in dpg.get_value("sb_msg")


def test_an_action_runs_after_the_waiting_edit_and_keeps_it(edit):
    d, (a, _b) = edit, edit.names
    real_any = d.client.post_any

    def post_any(path, body, **kw):
        if path != "/api/test/box":
            return real_any(path, body, **kw)
        cur = d.stored(a)
        d.srv.real("/api/metadata", {"action": "write", "filename": a, "description": cur.get("description") or "",
                                     "regions": [BOX]})
        return {"success": True}, None
    d.client.post_any = post_any
    type_text(d, "typed first")
    with dpg.window():
        btn = dpg.add_button(label="Box")
    d.run_button({"label": "Box", "url": "/api/test/box", "needs": "file", "on_done": "refile"}, None, btn)
    assert _until(d, lambda: d.meta_for == a and len(d.regions) == 1)
    settle(d, 1.3)
    assert dpg.get_value("meta_desc") == "typed first"
    got = d.stored(a)
    assert got["description"] == "typed first" and len(got["regions"]) == 1


def test_a_late_result_goes_to_its_own_file(edit):
    d, (a, b) = edit, edit.names
    go = threading.Event()

    def post_any(path, body, **kw):
        go.wait(10)
        return {"success": True, "description": "a cat", "regions": [BOX]}, None
    d.client.post_any = post_any
    with dpg.window():
        btn = dpg.add_button(label="Tag")
    d.run_button({"label": "Tag", "url": "/api/x", "needs": "file", "on_done": "apply"}, None, btn)
    d.open_file(b)
    assert _until(d, lambda: d.meta_for == b)
    go.set()
    assert _until(d, lambda: d.stored(a)["description"] == "a cat")
    settle(d, 1.3)
    assert len(d.stored(a)["regions"]) == 1
    assert d.stored(b)["description"] == "" and not d.stored(b).get("regions")


def test_moving_the_file_saves_its_edit_first(edit):
    d, (a, _b) = edit, edit.names
    d.srv.rules.append(lambda path, p: {"success": True} if path == "/api/move" else None)
    type_text(d, "before the move")
    d.post("/api/move", {"filename": a, "new_folder": "x"})
    assert _until(d, lambda: any(p == "/api/move" for p, _ in d.srv.posts))
    assert [p for p, body in d.srv.posts if p == "/api/move" or body.get("action") == "write"] == \
        ["/api/metadata", "/api/move"]


def test_deleting_leaves_a_file_opened_meanwhile_alone(edit):
    d, (a, b) = edit, edit.names
    d.open_file(b)
    assert _until(d, lambda: d.meta_for == b)
    type_text(d, "on b")
    d.after_delete(a)
    assert d.current == b and d.controls.pending == b


def test_items_a_bulk_action_failed_for_are_reported(edit):
    d = edit
    d.srv.rules.append(lambda path, p: {"success": True, "deleted": 0, "errors": ["x.png"]}
                       if path == "/api/bulk_delete" else None)
    d.post("/api/bulk_delete", {"filenames": ["x.png"]}, label="delete")
    assert _until(d, lambda: "x.png" in dpg.get_value("sb_msg"))


def test_a_panel_form_waits_for_the_open_files_values(edit):
    d, (a, b) = edit, edit.names
    from desktop import panels
    slow, real_get = threading.Event(), d.client.get

    def get(path, **q):
        if not path.startswith("/api/t/read"):
            return real_get(path, **q)
        if b.rpartition("/")[2] in path:
            slow.wait(10)
        return {"success": True, "forms": {"edit": {"values": {"artist": "of b" if slow.is_set() else "of a"}}}}
    d.client.get = get
    save = {"id": "save", "label": "Save", "url": "/api/t/save"}
    spec = {"id": "t_ed", "title": "Ed", "blocks": [
        {"type": "status", "id": "read", "url": "/api/t/read"},
        {"type": "form", "id": "edit", "fields": [{"key": "artist", "label": "Artist", "kind": "text"}], "actions": [save]}]}
    d.srv.rules.append(lambda path, p: {"success": True} if path == "/api/t/save" else None)
    sent = lambda: [(p["filename"], p["artist"]) for path, p in d.srv.posts if path == "/api/t/save"]
    with dpg.window() as win:
        pass
    view = panels.PanelView(d, spec, win, with_file=True)
    view.refresh()
    assert _until(d, lambda: view.forms["edit"][0].vals["artist"] == "of a")
    d.open_file(b)
    view.refresh()
    view.run_action("edit", save)
    settle(d)
    assert sent() == []
    slow.set()
    assert _until(d, lambda: view.forms["edit"][0].vals["artist"] == "of b")
    view.run_action("edit", save)
    assert _until(d, lambda: sent() == [(b, "of b")])


def test_refused_settings_stay_changed(edit):
    d = edit
    d.reload_all = lambda *_: None
    d.open_settings()
    assert _until(d, lambda: dpg.does_item_exist("settings_win"))
    texts = [(p["id"], f) for p in d.pages if p["id"] not in ("__user", "__info") for f in p["fields"]
             if f["kind"] == "text"]
    (page, one), (_p, two) = texts[0], texts[1]
    d.srv.rules.append(lambda path, p: {"success": True, "errors": {two["key"]: "not allowed"}}
                       if path == "/api/update_settings" else None)
    d.pending.update({one["key"]: "new one", two["key"]: "new two"})
    d.show_page(page)
    kids, shown = ["settings_body"], []
    while kids:
        i = kids.pop()
        kids += [c for slot in dpg.get_item_children(i).values() for c in slot]
        shown.append(dpg.get_value(i))
    assert "new one" in shown, "a changed field shows its change when its page is drawn again"
    sink = d.pending
    d.save_settings()
    assert _until(d, lambda: "not allowed" in (dpg.get_value("settings_msg") or ""))
    assert d.pending == {two["key"]: "new two"} and one["value"] == "new one"
    assert d.pending is sink, "the page's fields still write where Save reads"
    d.close_settings()
    assert dpg.does_item_exist("confirm_win") and d.pending
    d._drop_settings()


def test_signing_out_saves_the_waiting_edit(edit):
    d, (a, _b) = edit, edit.names
    type_text(d, "last words")
    d.sign_out()
    assert _until(d, lambda: d.stored(a)["description"] == "last words", 10)
