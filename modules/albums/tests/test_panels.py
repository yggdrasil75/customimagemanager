"""! @file
@brief The albums module's declared UI (panels.py): which panels it places where, and
what their views and actions answer - the Albums tab (list, filter, create, rename,
delete), the open album's banner (remove selected, cover, reorder), the Edit and Add to
album dialogs, the editor's strip and the bulk bar's button. Both front ends draw these
declarations, so the routes are the whole behaviour."""
import json

import pytest


def _panel(host, pid):
    return next(p for p in host.ui["panels"] if p["id"] == pid)


def _url(host, pid, bid, action=None):
    """! @brief A panel block's status route, or the route of one of its form actions."""
    b = next(x for x in _panel(host, pid)["blocks"] if x["id"] == bid)
    return b["url"] if action is None else next(a["url"] for a in b["actions"] if a["id"] == action)


def _view(client, host, pid, bid, **ctx):
    args = {k: json.dumps(v) if isinstance(v, list) else v for k, v in ctx.items()}
    j = client.get(_url(host, pid, bid), query_string=args).get_json()
    assert j["success"], j
    return j


@pytest.fixture
def two(client, upload):
    """! @brief An album "PanelAlb" holding two files, deleted afterwards."""
    a, b = upload("pan_a.png", seed=601), upload("pan_b.png", seed=602)
    assert client.post("/api/albums/create", json={"name": "PanelAlb", "files": [a, b]}).status_code == 200
    yield a, b
    client.post("/api/albums/delete", json={"name": "PanelAlb"})
    client.post("/api/albums/delete", json={"name": "PanelAlb2"})


def test_panels_are_declared_where_the_front_ends_draw_them(host, client):
    where = {p["id"]: p["where"] for p in host.ui["panels"] if p["module_id"] == "albums"}
    assert where["albums"]["kind"] == "left"
    assert where["album_bar"] == {"kind": "scope", "arg": "album", "host": None}
    assert where["album_edit"]["kind"] == where["album_add"]["kind"] == "dialog"
    assert where["album_file"] == {"kind": "area", "arg": "editor_fields", "host": None}
    b = next(x for x in host.ui["buttons"] if x["id"] == "album_add")
    assert b["area"] == "bulk_primary" and b["opens"] == "album_add" and b["needs"] == "selection"
    served = {p["id"] for p in client.get("/api/module_ui").get_json()["panels"]}
    assert {"albums", "album_bar", "album_edit", "album_add", "album_file"} <= served
    assert not any(c.get("module_id") == "albums" for c in host.ui.get("custom_ui", []))


def test_albums_tab_lists_filters_creates_and_offers_row_actions(host, client, two):
    create = _url(host, "albums", "new", "create")
    assert create == "/api/albums/create"
    assert client.post(create, json={"name": "PanelAlb2", "description": "second"}).status_code == 200
    v = _view(client, host, "albums", "list")
    items = {i["title"]: i for i in v["items"]}
    assert {"PanelAlb", "PanelAlb2"} <= set(items)
    it = items["PanelAlb"]
    assert it["image"].startswith("/api/thumb/")
    assert any("2 files" in (ln["text"] if isinstance(ln, dict) else ln) for ln in it["lines"])
    acts = {a["label"]: a for a in it["actions"]}
    assert acts["Open"]["scope"] == {"album": "PanelAlb"}
    assert acts["Rename"]["url"] == "/api/albums/rename" and acts["Rename"]["ask"]["field"] == "new_name"
    assert acts["Delete"]["confirm"] and acts["Delete"]["body"] == {"name": "PanelAlb"}
    assert "second" in items["PanelAlb2"]["lines"]
    assert v["forms"]["new"]["hidden"] is False
    only = _view(client, host, "albums", "list", q="alb2")
    assert [i["title"] for i in only["items"]] == ["PanelAlb2"]
    none = _view(client, host, "albums", "list", q="no such album at all")
    assert none["items"] == [] and none["lines"] == ["No albums match."]
    # the rename row action as the front ends post it: its body, the asked value
    r = client.post("/api/albums/rename", json={**acts["Rename"]["body"], "new_name": "PanelAlb3"})
    assert r.get_json()["success"]
    client.post("/api/albums/rename", json={"name": "PanelAlb3", "new_name": "PanelAlb"})


def test_banner_removes_selected_sets_the_cover_and_reorders(host, client, two):
    a, b = two
    v = _view(client, host, "album_bar", "bar", album="PanelAlb")
    assert v["lines"][0] == "Album: PanelAlb" and v["reorder"] == "/api/albums/order"
    acts = {x["label"]: x for x in v["actions"]}
    assert acts["Edit"]["open"] == "album_edit"
    assert acts["Set cover"]["needs"] == acts["Remove selected"]["needs"] == "selection"
    cover = acts["Set cover"]
    assert client.post(cover["url"], json={**cover["body"], "filenames": [a, b]}).status_code == 400
    assert client.post(cover["url"], json={**cover["body"], "filenames": [b]}).get_json()["cover"] == b
    r = client.post(v["reorder"], json={"album": "PanelAlb", "rel_paths": [b, a]}).get_json()
    assert r["success"] and r["relist"] and r["sort"] == "manual"
    assert "Manual" in _view(client, host, "album_bar", "bar", album="PanelAlb")["lines"][-1]
    rm = acts["Remove selected"]
    r = client.post(rm["url"], json={**rm["body"], "filenames": [a]}).get_json()
    assert r["removed"] == 1 and r["relist"]
    assert _view(client, host, "album_bar", "bar")["lines"] == [""]


def test_edit_dialog_saves_description_and_order(host, client, two):
    v = _view(client, host, "album_edit", "info", album="PanelAlb")
    assert v["forms"]["edit"]["values"] == {"description": "", "sort": ""}
    toks = [o[0] for o in v["options"]["sorts"]]
    assert toks[:3] == ["", "taken", "-taken"] and toks[-2:] == ["-path", "manual"]
    if host.has_service("rating"):
        assert toks.index("-rating") < toks.index("-path")      # rating's sorts, registered with the service
    save = _url(host, "album_edit", "edit", "save")
    r = client.post(save, json={"album": "PanelAlb", "description": "Beach days", "sort": "-added"}).get_json()
    assert r["success"] and r["relist"]
    al = {x["name"]: x for x in client.get("/api/albums").get_json()["albums"]}["PanelAlb"]
    assert al["description"] == "Beach days" and al["sort"] == "-added"
    assert not client.post(save, json={"album": "PanelAlb", "sort": "bogus"}).get_json()["success"]
    assert not client.post(save, json={"album": "Nope"}).get_json()["success"]


def test_add_dialog_and_editor_strip(host, client, upload, two):
    a, _b = two
    c = upload("pan_c.png", seed=603)
    v = _view(client, host, "album_add", "info", filenames=[c, a])
    assert v["lines"] == ["Add 2 files to an album (a new name creates one)."]
    assert ["PanelAlb", "PanelAlb"] in v["options"]["albums"]
    add = _url(host, "album_add", "add", "add")
    assert client.post(add, json={"filenames": [c], "album": "PanelAlb"}).get_json()["message"] == \
        'Added 1 file to "PanelAlb".'
    assert client.post(add, json={"filename": c, "album": "PanelAlb", "new_name": "PanelAlb2"}).get_json()["success"]
    assert not client.post(add, json={"filenames": [c]}).get_json()["success"]          # no album named
    strip = _view(client, host, "album_file", "chips", filename=c)
    assert strip["lines"] == ["Albums (2)"]
    opens = [x for x in strip["actions"] if x.get("scope")]
    assert [x["scope"] for x in opens] == [{"album": "PanelAlb"}, {"album": "PanelAlb2"}]
    rm = next(x for x in strip["actions"] if x.get("url"))
    assert rm["body"] == {"album": "PanelAlb", "files": [c]}
    assert strip["actions"][-1]["open"] == "album_add"
    assert client.post(rm["url"], json={"filename": c, **rm["body"]}).get_json()["removed"] == 1
    assert _view(client, host, "album_file", "chips", filename=c)["lines"] == ["Albums (1)"]
    assert _view(client, host, "album_file", "chips")["hidden"] is True
