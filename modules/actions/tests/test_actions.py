"""! @file
@brief Actions module: the list (registered actions, presets of a kind, the older
register_ai_actions), the button specs the front ends run, favorites (the admin's, a
user's own, reset), the run route on a file and on a selection, `requires`, the image
tools (a new version, a copy, orientation kept), the takeover of the vision LLM's old
list and the routes kept for API clients."""
import contextlib
import os
import shutil
import time
import zipfile

import numpy as np
import pyexiv2
import pytest
from PIL import Image

from cimtest import png_bytes, post_json, signed_in_as
from modules.actions import module as am, tools
from modules.books import book_routes as br

FOLDER = "actions_test"


@pytest.fixture(autouse=True)
def _on(host):
    if host.get_service("actions") is None:
        pytest.skip("actions module off")


@pytest.fixture
def png(app, host):
    """! @brief An indexed PNG of four color bands: (rel, abs path)."""
    os.makedirs(os.path.join(app.MEDIA_DIR, FOLDER), exist_ok=True)
    rel = f"{FOLDER}/bands.png"
    fp = os.path.join(app.MEDIA_DIR, rel)
    a = np.zeros((24, 32, 3), np.uint8)
    for i, c in enumerate([(250, 20, 20), (20, 240, 30), (30, 40, 230), (200, 200, 60)]):
        a[:, i * 8:(i + 1) * 8] = c
    a[:, :, 1] = np.clip(a[:, :, 1].astype(int) + np.arange(32)[None, :] * 3, 0, 255)   # a gradient too
    Image.fromarray(a).save(fp, "PNG")
    host.core.index_file(rel, force=True)
    yield rel, fp
    for name in os.listdir(os.path.join(app.MEDIA_DIR, FOLDER)):
        app._purge_file_everywhere(f"{FOLDER}/{name}")
    shutil.rmtree(os.path.join(app.MEDIA_DIR, FOLDER), ignore_errors=True)


@pytest.fixture
def action(host):
    """! @brief Register test actions for one test: register(uid, **kw) -> id."""
    made = []

    def register(uid, label="Test action", **kw):
        kw.setdefault("group", "describe")
        aid = host.register_action(uid, label, **kw)
        made.append(aid)
        return aid
    yield register
    for aid in made:
        host.actions.pop(aid, None)


def _listing(client):
    j = client.get("/api/actions").get_json()
    assert j["success"], j
    return j, {a["id"]: a for a in j["actions"]}


def test_listing_has_the_core_detector_and_the_tool_presets(client, ungated):
    """! @brief (ungated: an action whose feature this machine can't run is not offered.)"""
    j, acts = _listing(client)
    det = acts["core.detect"]
    assert det["group"] == "boxes"
    assert det["file"]["url"] == "/api/actions/run" and det["file"]["body"] == {"action": "core.detect"}
    assert det["file"]["needs"] == "file" and det["selection"]["needs"] == "selection"
    tools_ = [a for a in j["actions"] if a["group"] == "image" and a["id"].startswith("preset.")]
    assert {"Posterize (4 levels)", "Sepia", "Black & white"} <= {a["label"] for a in tools_}
    # groups in the fixed order, each listed once
    ids = [g["id"] for g in j["groups"]]
    assert len(ids) == len(set(ids)) and ids.index("boxes") < ids.index("image")


def test_requires_hides_an_action_whose_service_is_missing(client, action):
    action("needs_x", file_fn=lambda *a: {}, requires=("no_such_service",))
    _, acts = _listing(client)
    assert "core.needs_x" not in acts
    action("needs_nothing", file_fn=lambda *a: {})
    _, acts = _listing(client)
    assert "core.needs_nothing" in acts


def test_register_action_checks_its_arguments(host, action):
    with pytest.raises(ValueError):
        host.register_action("bad", "x", group="g")                       # nothing runs it
    with pytest.raises(ValueError):
        host.register_action("bad2", "x", group="g", file_fn=lambda *a: {}, on_done="explode")
    action("dup", file_fn=lambda *a: {})
    with pytest.raises(ValueError):
        host.register_action("dup", "x", group="g", file_fn=lambda *a: {})


def test_single_run_returns_the_result_and_a_selection_writes_it(client, host, png, action):
    rel, fp = png
    seen = []

    def fn(f, bgr, meta, params):
        seen.append((os.path.basename(f), bgr.shape))
        return {"description": "described by the test", "note": "ok"}
    aid = action("describe_test", file_fn=fn)
    j = post_json(client, "/api/actions/run", {"action": aid, "filename": rel})
    assert j["success"] and j["description"] == "described by the test" and j["note"] == "ok"
    assert seen == [("bands.png", (24, 32, 3))]
    # nothing written for the open file: the editor applies it
    assert "described by the test" not in (host.get_service("metadata").description.read(fp) or "")
    j = post_json(client, "/api/actions/run", {"action": aid, "filenames": [rel, f"{FOLDER}/missing.png"]})
    assert j["success"] and j["done"] == 1 and len(j["errors"]) == 1, j
    assert "described by the test" in host.get_service("metadata").description.read(fp)


def test_handlers_and_unknown_actions(client, png, action):
    rel, _ = png
    aid = action("handled", run=lambda body: {"success": True, "message": "single " + body["filename"]},
                 bulk=lambda body: {"success": True, "message": "bulk %d" % len(body["filenames"])})
    assert post_json(client, "/api/actions/run", {"action": aid, "filename": rel})["message"] == "single " + rel
    assert post_json(client, "/api/actions/run", {"action": aid, "filenames": [rel, rel]})["message"] == "bulk 2"
    j = post_json(client, "/api/actions/run", {"action": "core.nope", "filename": rel})
    assert j["success"] is False and j["error"] == am.tr("msg.unknown")
    # a selection-only action is not offered on the open file, nor the other way round
    only = action("only_bulk", bulk=lambda body: {"success": True}, single=False)
    _, acts = _listing(client)
    assert acts[only]["file"] is None and acts[only]["selection"]["needs"] == "selection"


def test_a_dialog_action_is_a_web_call(client, action):
    aid = action("dialog", web_call="openThing()", bulk_web_call="openThing('selection')", desktop="thing_dialog")
    _, acts = _listing(client)
    b = acts[aid]["file"]
    assert b["web_call"] == "openThing()" and b["opens"] == "thing_dialog" and not b.get("url")
    assert acts[aid]["selection"]["web_call"] == "openThing('selection')"


def test_favorites_admin_then_own_then_reset(client, host, action, ungated):
    aid = action("fav_test", file_fn=lambda *a: {})
    am._ensure()
    # the core suggests detect and startup offered it (other tests may have edited the list since)
    assert "core.detect" in host.config.get("actions_fav_offered")
    host.set_config("actions_favorites", [{"action": "core.detect"}], save=False)
    post_json(client, "/api/user/settings", {"actions_favorites": None})
    j, _ = _listing(client)
    assert j["starred"] == ["core.detect"] and j["own"] is False   # the admin's list
    mine = ["core.fav_test"]
    r = post_json(client, "/api/user/settings", {"actions_favorites": mine})
    assert r["success"], r
    j, acts = _listing(client)
    assert j["starred"] == mine and acts[aid]["starred"] and not acts["core.detect"]["starred"]
    assert j["own"] is True
    assert post_json(client, "/api/user/settings", {"actions_favorites": None})["success"]
    j, _ = _listing(client)
    assert j["starred"] == [i for i in am.admin_favorites() if i in {a["id"] for a in j["actions"]}]


def test_older_api_actions_are_offered(client, host, png):
    rel, _ = png
    host.register_ai_actions("oldsrc", lambda: [{"id": "a", "label": "Old style", "target": "regions"}],
                             lambda aid, fp, bgr, meta: {"regions": [], "note": "old ran " + aid})
    try:
        _, acts = _listing(client)
        assert acts["legacy.oldsrc.a"]["group"] == "boxes"
        j = post_json(client, "/api/actions/run", {"action": "legacy.oldsrc.a", "filename": rel})
        assert j["note"] == "old ran a"
    finally:
        host.ai_action_groups[:] = [g for g in host.ai_action_groups if g["source"] != "oldsrc"]


def _preset(host, name):
    return next(p for p in host.config["actions_presets"] if p["name"] == name)


def test_posterize_saves_a_new_version(client, host, png):
    if host.get_service("revisions") is None:
        pytest.skip("revisions module off")
    rel, fp = png
    before = np.asarray(Image.open(fp).convert("RGB")).copy()
    pid = _preset(host, "Posterize (4 levels)")["id"]
    j = post_json(client, "/api/actions/run", {"action": "preset." + pid, "filename": rel})
    assert j["success"], j
    after = np.asarray(Image.open(fp).convert("RGB"))
    assert after.shape == before.shape and not np.array_equal(after, before)
    assert all(np.unique(after[:, :, c]).size <= 4 for c in range(3))
    versions = client.get("/api/revisions", query_string={"path": rel}).get_json()["versions"]
    assert [v["comment"] for v in versions][:2] == ["Posterize (4 levels)", "original"]


def test_a_tool_can_save_a_copy_and_keeps_the_orientation(client, host, app, png, monkeypatch):
    rel, fp = png
    monkeypatch.setitem(host.config, "actions_tool_output", "copy")
    # a JPEG turned by its EXIF: the result is written in the stored frame, same turn
    jrel = f"{FOLDER}/turned.jpg"
    jfp = os.path.join(app.MEDIA_DIR, jrel)
    im = Image.fromarray(np.asarray(Image.open(fp).convert("RGB")))
    exif = Image.Exif()
    exif[0x0112] = 6
    im.save(jfp, "JPEG", exif=exif.tobytes(), quality=95)
    host.core.index_file(jrel, force=True)
    pid = _preset(host, "Black & white")["id"]
    j = post_json(client, "/api/actions/run", {"action": "preset." + pid, "filename": jrel})
    assert j["success"], j
    copies = [n for n in os.listdir(os.path.join(app.MEDIA_DIR, FOLDER)) if n.startswith("turned_black")]
    assert copies, os.listdir(os.path.join(app.MEDIA_DIR, FOLDER))
    out = Image.open(os.path.join(app.MEDIA_DIR, FOLDER, copies[0]))
    assert out.size == im.size and out.getexif().get(0x0112) == 6
    a = np.asarray(out.convert("RGB")).astype(int)
    assert np.abs(a[:, :, 0] - a[:, :, 1]).max() <= 3, "black & white"
    # the original is untouched
    assert np.asarray(Image.open(jfp).convert("RGB")).std(axis=2).max() > 20


def test_tools_refuse_what_they_cannot_change(host, app):
    w = tools.Writer(host, am.tr)
    assert w.check(os.path.join(app.MEDIA_DIR, "x.mp4"))
    assert w.check(os.path.join(app.MEDIA_DIR, "x.svg"))
    assert w.check(os.path.join(app.MEDIA_DIR, "x.png")) is None


def test_the_old_prompt_list_is_taken_over_once(host, monkeypatch):
    cfg = host.config
    monkeypatch.setitem(cfg, "actions_presets", None)
    monkeypatch.setitem(cfg, "actions_offered", [])
    monkeypatch.setitem(cfg, "oai_actions", [{"id": "9", "name": "Mine", "prompt": "say hi", "target": "flag"}])
    monkeypatch.setitem(cfg, "oai_actions_offered", ["6"])
    monkeypatch.setattr(host, "save_config", lambda: None)
    am._startup()
    got = {p["id"]: p for p in cfg["actions_presets"]}
    assert got["9"] == {"id": "9", "name": "Mine", "kind": "prompt", "option": "flag", "value": "say hi"}
    # the vision LLM's defaults were offered before: not added again
    assert not any(p["kind"] == "prompt" and p["id"] != "9" for p in cfg["actions_presets"])
    # the image tools were never offered: they are
    assert any(p["kind"] == "posterize" for p in cfg["actions_presets"])
    # a second start adds nothing; a deleted default stays deleted
    cfg["actions_presets"] = [p for p in cfg["actions_presets"] if p["name"] != "Sepia"]
    n = len(cfg["actions_presets"])
    am._startup()
    assert len(cfg["actions_presets"]) == n


def test_presets_are_cleaned(host):
    rows = am._clean_presets([{"name": "a", "kind": "color", "option": "sepia", "value": 50},
                              {"name": "no kind"}, {"id": "x", "name": "b", "kind": "posterize"},
                              {"id": "x", "name": "c", "kind": "posterize"}])
    assert [r["name"] for r in rows] == ["a", "b", "c"]
    assert len({r["id"] for r in rows}) == 3 and rows[0]["value"] == "50"


def test_old_routes_answer(client, host, png, ungated):
    rel, _ = png
    j = client.get("/api/ai/actions").get_json()
    assert j["success"] and any(a["id"] == "core.detect" for g in j["groups"] for a in g["actions"])
    if host.action_kinds.get("prompt") and host.get_service("llm"):
        prompts = client.get("/api/ai_actions").get_json()["actions"]
        assert prompts and {"id", "name", "prompt", "target"} <= set(prompts[0])
    j = post_json(client, "/api/bulk_llm", {"action_id": "no-such", "filenames": [rel]})
    assert j["success"] is False


def _list_field(client):
    f = next(x for x in client.get("/api/modules").get_json()["settings_fields"] if x["key"] == "actions_list")
    return f, {r["id"]: r for r in f["value"]}


def test_settings_list_has_every_action_a_star_each_and_the_tools_own_fields(client, host, action, ungated):
    """! @brief Settings -> Actions is one list: the presets (editable), then every other
    action (locked); the tool column's variants give each tool its own option and value."""
    am._ensure()
    aid = action("list_test", "Listed", file_fn=lambda *a: {})
    host.set_config("actions_favorites", [{"action": aid}], save=False)
    f, rows = _list_field(client)
    keys = [c["key"] for c in f["columns"]]
    assert keys == ["name", "kind", "star", "option", "value"]
    cols = {c["key"]: c for c in f["columns"]}
    assert cols["star"]["type"] == "star"
    assert cols["option"]["detail"] and cols["option"]["by"] == "kind"
    assert cols["option"]["variants"]["color"]["label"] == "Filter"
    assert ["sepia", "Sepia"] in cols["option"]["variants"]["color"]["options"]
    assert "posterize" not in cols["option"]["variants"]               # no option: not there
    lv = cols["value"]["variants"]["posterize"]
    assert lv["number"]["max"] == 64 and lv["default"] == 4
    assert rows[aid]["locked"] and rows[aid]["star"] and rows[aid]["name"] == "Listed"
    bw = next(p for p in am.presets() if p["name"] == "Black & white")
    assert rows[bw["id"]]["kind"] == "color" and not rows[bw["id"]].get("locked")
    assert not rows[bw["id"]]["star"]
    order = [r.get("locked", False) for r in f["value"]]
    assert order == sorted(order), "the presets first"


def test_saving_the_list_splits_it_into_presets_and_favorites(client, host, action, ungated):
    am._ensure()
    keep = action("keep_me", "Keep", file_fn=lambda *a: {})
    gone = action("star_me", "Star", file_fn=lambda *a: {})
    host.set_config("actions_favorites", [{"action": keep}, {"action": "offmodule.thing"}], save=False)
    before = am.presets()
    f, rows = _list_field(client)
    value = [dict(r) for r in f["value"]]
    for r in value:
        if r["id"] == keep:
            r["star"] = False
        if r["id"] == gone:
            r["star"] = True
    # a new preset, starred, and the first old one removed
    value.insert(0, {"id": "9001", "name": "Posterize 6", "kind": "posterize", "option": "", "value": "6",
                     "star": True})
    first = before[0]["id"]
    value = [r for r in value if r["id"] != first]
    r = post_json(client, "/api/update_settings", {"actions_list": value})
    assert r.get("success") and not r.get("errors"), r
    pres = {p["id"]: p for p in am.presets()}
    assert pres["9001"]["name"] == "Posterize 6" and pres["9001"]["value"] == "6"
    assert first not in pres and len(pres) == len(before)
    favs = am.admin_favorites()
    assert keep not in favs
    assert gone in favs and "preset.9001" in favs
    assert "offmodule.thing" in favs, "a favorite not in the list (its module off) stays"
    # the desktop's way (schema.coerce: text, stars true / false, the locked flag kept), and
    # a preset of a tool whose module is off: not listed, kept
    from desktop import schema
    host.set_config("actions_presets", am.presets() + [{"id": "offp", "name": "Off", "kind": "nokind",
                                                         "option": "", "value": ""}], save=False)
    f, rows = _list_field(client)
    assert "offp" not in rows
    value = schema.coerce(schema.field_spec(f), f["value"])
    for r in value:
        if r["id"] == gone:
            r["star"] = False
    assert post_json(client, "/api/update_settings", {"actions_list": value}).get("success")
    assert gone not in am.admin_favorites() and "preset.9001" in am.admin_favorites()
    pres = {p["id"]: p for p in am.presets()}
    assert "offp" in pres and pres["9001"]["kind"] == "posterize"
    assert not any(p["kind"] == "module" for p in pres.values()), "module actions never become presets"
    # put things back for the other tests
    host.set_config("actions_presets", before, save=False)
    host.set_config("actions_favorites", None, save=False)


@pytest.mark.parametrize("ext,profile", [("jpg", None), ("jpg", b"no profile " * 20), ("png", b"no profile " * 20),
                                         ("webp", None), ("webp", b"no profile " * 20), ("tif", None)])
def test_a_tool_keeps_the_files_metadata_whatever_its_color_profile(app, host, client, png, ext, profile):
    """! @brief Artist, orientation and the shown picture survive a tool on every format."""
    rel = f"{FOLDER}/meta.{ext}"
    fp = os.path.join(app.MEDIA_DIR, rel)
    exif = Image.Exif()
    exif[315], exif[274] = "Ann", 6
    kw = {"icc_profile": profile} if profile else {}
    Image.open(png[1]).save(fp, exif=exif if ext == "tif" else exif.tobytes(), **kw)
    host.core.index_file(rel, force=True)
    before = host.core.read_image(fp)
    host.set_config("actions_tool_output", "copy", save=False)
    try:
        j = post_json(client, "/api/actions/run", {"filename": rel, "action": "preset.invert"})
    finally:
        host.set_config("actions_tool_output", "version", save=False)
    assert j["success"], j
    made = next(n for n in os.listdir(os.path.dirname(fp)) if n.startswith("meta_") and n.endswith("." + ext))
    out = os.path.join(os.path.dirname(fp), made)
    with pyexiv2.Image(out) as img:
        got = img.read_exif()
    assert got["Exif.Image.Artist"] == "Ann" and got["Exif.Image.Orientation"] == "6"
    after = host.core.read_image(out)
    assert after.shape == before.shape
    assert np.abs(255 - after.astype(int) - before.astype(int)).mean() < 12


@pytest.fixture
def five(app, host, png):
    """! @brief Five indexed PNGs (more than a request handles itself)."""
    rels = []
    for i in range(5):
        rel = f"{FOLDER}/five{i}.png"
        Image.fromarray(np.random.default_rng(i).integers(0, 255, (24, 32, 3), np.uint8)).save(
            os.path.join(app.MEDIA_DIR, rel), "PNG")
        host.core.index_file(rel, force=True)
        rels.append(rel)
    return rels


def _finished(app, reply):
    """! @brief A background reply's job once it has ended."""
    assert reply["background"], reply
    for _ in range(400):
        job = app.job_status(reply["job"]["id"])
        if not job["running"]:
            return job
        time.sleep(.02)
    raise AssertionError("the job did not end")


def test_an_image_tool_on_more_files_than_a_request_takes(app, host, client, five):
    if host.get_service("revisions") is None:
        pytest.skip("revisions module off")
    for user, done in ((None, 5), ({"username": "ann", "id": 7, "is_admin": False, "features": {
            "ai_tooling": 2, "image_tools": 2, "revisions": 1}}, 0)):
        with (signed_in_as(app, user) if user else contextlib.nullcontext()):
            j = post_json(client, "/api/actions/run", {"action": "preset.invert", "filenames": five})
        job = _finished(app, j)
        assert (job["done"], len(job["errors"])) == (done, 5 - done), job


def test_a_job_runs_as_the_user_who_started_it(app, host, client, five, action):
    seen = set()
    aid = action("who", file_fn=lambda *a: seen.add(host.current_user()) or {})
    with signed_in_as(app, {"username": "ann", "id": 7, "is_admin": True, "features": {}}):
        j = post_json(client, "/api/actions/run", {"action": aid, "filenames": five})
    _finished(app, j)
    assert seen == {"ann"} and host.current_user() == ""


def test_an_action_on_the_pages_of_a_comic_archive(app, host, client, action):
    if host.get_service("comic_pages") is None or host.get_service("tagging") is None:
        pytest.skip("comics or tagging module off")
    rel = "actions_comic.cbz"
    path = os.path.join(app.MEDIA_DIR, rel)
    with zipfile.ZipFile(path, "w") as z:
        for n in range(5):
            z.writestr(f"{n}.png", png_bytes(seed=700 + n))
    seen = []

    def fn(f, bgr, meta, params):
        seen.append(bgr.shape)
        return {"description": f"seen {len(seen)}", "tags": ["ink"]}
    aid = action("page_test", file_fn=fn, group="ocr")
    boxes = action("page_boxes", file_fn=fn, group="boxes")
    try:
        br.index_one(rel)
        acts = _listing(client)[1]
        assert acts[aid]["pages"] and not acts[boxes]["pages"] and not acts["preset.sepia"]["pages"]
        j = post_json(client, "/api/actions/run", {"action": aid, "comic": rel, "pages": [2]})
        assert j["success"] and j["done"] == 1 and j["message"] == "seen 1" and seen == [(32, 48, 3)], j
        job = _finished(app, post_json(client, "/api/actions/run", {"action": aid, "comic": rel}))
        assert job["done"] == 5 and not job["errors"], job
        text = host.get_service("metadata").description.read(path)
        assert "Page 3: seen 1" in text and "Page 5: seen 6" in text
        assert [t["tag"] for t in host.get_service("tagging").get(rel)] == ["general:ink"]
        for bad in ({"action": boxes, "comic": rel}, {"action": aid, "comic": rel, "pages": [99]},
                    {"action": aid, "comic": "none.cbz"}):
            assert not post_json(client, "/api/actions/run", bad)["success"]
    finally:
        app._purge_file_everywhere(rel)
        host.db().execute("DELETE FROM books WHERE rel_path=?", (rel,))
        host.db().commit()
