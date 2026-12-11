"""! @file
@brief The tagging module on real files of the test app: the service's round trips
through the keyword contract (mwg-kw tree, flat leaves, legacy import), the file_tags
mirror, the search tokens, free text, the enricher, the Review queue, the web routes,
the feature actions, the tag tree and rename, and Settings -> Tags."""
import os
import shutil

import pytest
from PIL import Image

pyexiv2 = pytest.importorskip("pyexiv2")

FOLDER = "tagging_test"
_RDF = ('<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:lr="http://ns.adobe.com/lightroom/1.0/">{body}'
        '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>')


def _bag(prop, items):
    return f"<{prop}><rdf:Bag>" + "".join(f"<rdf:li>{i}</rdf:li>" for i in items) + f"</rdf:Bag></{prop}>"


@pytest.fixture
def svc(host):
    return host.get_service("tagging")


@pytest.fixture
def jpeg(app, host):
    """! @brief make(name, index=True) -> rel: a small JPEG in the test folder, indexed."""
    made = []
    os.makedirs(os.path.join(app.MEDIA_DIR, FOLDER), exist_ok=True)

    def make(name, index=True, sidecar=None):
        rel = f"{FOLDER}/{name}"
        p = os.path.join(app.MEDIA_DIR, rel)
        Image.new("RGB", (16, 12), (len(name) * 9 % 255, 10, 10)).save(p, "JPEG")
        if sidecar is not None:
            with open(os.path.splitext(p)[0] + ".xmp", "w", encoding="utf-8") as fh:
                fh.write(_RDF.format(body=sidecar))
        made.append(rel)
        if index:
            host.core.index_file(rel, force=True)
        return rel
    yield make
    for rel in made:
        app._purge_file_everywhere(rel)
    shutil.rmtree(os.path.join(app.MEDIA_DIR, FOLDER), ignore_errors=True)


def _sidecar(app, rel):
    with pyexiv2.Image(os.path.splitext(os.path.join(app.MEDIA_DIR, rel))[0] + ".xmp") as im:
        return im.read_xmp()


def _rows(host, rel):
    return [(r["tag"], r["confirmed"]) for r in host.db().execute(
        "SELECT tag, confirmed FROM file_tags WHERE rel_path=? ORDER BY rowid", (rel,)).fetchall()]


def _list(client, q):
    j = client.get("/api/list", query_string={"q": q, "folder": FOLDER, "page": 0}).get_json()
    assert j.get("success", True) is not False, j
    return sorted(f.get("filename") or f.get("rel_path") for f in j["files"])


# -- the service ---------------------------------------------------------------------------
def test_set_get_round_trip_writes_mwg_kw(app, host, svc, jpeg):
    rel = jpeg("a.jpg")
    res = svc.set(rel, [{"tag": "cat"}, {"tag": "location:usa|nc"}, {"tag": "maybe", "confirmed": False}])
    assert res["success"] and res["changed"], res
    # read back in the tree's order: grouped by namespace, then by level
    assert svc.get(rel) == [{"tag": "general:cat", "confirmed": True},
                            {"tag": "general:maybe", "confirmed": False},
                            {"tag": "location:usa|nc", "confirmed": True}]
    assert res["tags"] == svc.get(rel)
    x = _sidecar(app, rel)
    # the tree: namespace nodes interior and not applied, the suggestion's Applied False
    names = {k: v for k, v in x.items() if k.startswith("Xmp.mwg-kw.") and k.endswith("Keyword")}
    assert "general" in names.values() and "nc" in names.values()
    assert x["Xmp.dc.subject"] == ["cat", "nc"]                      # confirmed leaves only
    assert not any(str(v).startswith("?") for v in x.values() if isinstance(v, str))
    assert _rows(host, rel) == [("general:cat", 1), ("general:maybe", 0), ("location:usa|nc", 1)]
    # unchanged input: nothing written
    again = svc.set(rel, ["general:cat", "location:usa|nc", {"tag": "maybe", "confirmed": False}])
    assert again["success"] and not again["changed"]
    assert svc.leaves(rel) == ["cat", "nc"] and svc.count_unconfirmed(rel) == 1


def test_add_confirm_reject_remove(host, svc, jpeg):
    rel = jpeg("b.jpg")
    assert svc.add(rel, "cat, dog")["success"]
    res = svc.add(rel, ["DOG", "bird"], confirmed=False)          # never downgrades dog
    assert res["tags"] == [{"tag": "general:cat", "confirmed": True}, {"tag": "general:dog", "confirmed": True},
                           {"tag": "general:bird", "confirmed": False}]
    svc.add(rel, ["fish", "owl"], ns="species", confirmed=False)
    assert svc.confirm(rel, "species:fish")["tags"][3] == {"tag": "species:fish", "confirmed": True}
    assert svc.reject(rel)["tags"] == [{"tag": "general:cat", "confirmed": True},
                                       {"tag": "general:dog", "confirmed": True},
                                       {"tag": "species:fish", "confirmed": True}]
    assert svc.remove(rel, ["Cat", "species:fish"])["tags"] == [{"tag": "general:dog", "confirmed": True}]
    assert svc.add(rel, ["x"], confirmed=False)["success"]
    assert [t["confirmed"] for t in svc.confirm(rel)["tags"]] == [True, True]
    out = svc.bulk([rel], add=["artist:ann"], remove=["dog"])
    assert out == {"success": True, "updated": 1, "errors": []}
    assert svc.get(rel) == [{"tag": "general:x", "confirmed": True}, {"tag": "artist:ann", "confirmed": True}]


def test_legacy_import_and_empty_list(app, host, svc, jpeg):
    rel = jpeg("c.jpg", sidecar=_bag("dc:subject", ["?dog", "nc", "artist:ann"])
               + _bag("lr:hierarchicalSubject", ["location|usa|nc"]))
    assert svc.get(rel) == [{"tag": "location:usa|nc", "confirmed": True},
                            {"tag": "general:dog", "confirmed": False},
                            {"tag": "artist:ann", "confirmed": True}]
    assert _rows(host, rel)[0] == ("location:usa|nc", 1)          # indexed into the mirror
    assert svc.confirm(rel, "dog")["success"]
    x = _sidecar(app, rel)
    assert "?dog" not in x["Xmp.dc.subject"] and "dog" in x["Xmp.dc.subject"]
    assert x["Xmp.lr.hierarchicalSubject"] == ["location|usa|nc"]   # left alone
    # an empty list clears the tree, the flat keywords and the other hierarchies
    assert svc.set(rel, [])["success"]
    x = _sidecar(app, rel)
    assert not any(k.startswith(("Xmp.mwg-kw.", "Xmp.dc.subject", "Xmp.lr.")) for k in x), x
    assert svc.get(rel) == [] and _rows(host, rel) == []


def test_flat_keywords_setting(app, host, svc, jpeg):
    rel = jpeg("d.jpg", sidecar=_bag("dc:subject", ["old"]))
    host.set_config("tagging_flat_keywords", False, save=False)
    try:
        assert svc.set(rel, ["new"])["success"]
        assert _sidecar(app, rel)["Xmp.dc.subject"] == ["old"]      # untouched
        assert svc.get(rel) == [{"tag": "general:new", "confirmed": True}]   # the tree is the truth
    finally:
        host.set_config("tagging_flat_keywords", True, save=False)


def test_namespaces_setting(host, svc):
    old = host.config.get("tagging_namespaces")
    try:
        host.set_config("tagging_namespaces", "artist, Studio, bad:x", save=False)
        assert svc.namespaces() == ["general", "artist", "Studio"]
        assert svc.parse("studio:ghibli")["text"] == "Studio:ghibli"
        assert svc.parse("character:x")["text"] == "general:character:x"
    finally:
        host.set_config("tagging_namespaces", old, save=False)
    assert svc.format("location", ["usa", "nc"]) == "location:usa|nc"
    assert svc.format("nope", ["x"]) == "general:nope|x"


# -- search, free text, enricher, review --------------------------------------------------
def test_search_tokens_text_enricher_and_review(app, client, host, svc, jpeg):
    a, b, c = jpeg("s1.jpg"), jpeg("s2.jpg"), jpeg("s3.jpg")
    svc.set(a, ["location:usa|nc", "cat"])
    svc.set(b, ["location:usa|ny", {"tag": "zebra", "confirmed": False}])
    svc.set(c, ["location:france"])
    # tagpath: is the module's own token
    assert _list(client, "tagpath:location:usa") == sorted([a, b])
    assert _list(client, "tagpath:location:") == sorted([a, b, c])
    assert _list(client, "tagpath:LOCATION:usa|nc") == [a]
    assert _list(client, "tagpath:location:us") == []
    assert _list(client, '-tagpath:"location:usa"') == [c]
    # tag: / is: handlers (the core still answers its own until its cleanup)
    st = host.search_types
    sql, params = st["tag:"]("tag:Cat", "Cat")
    got = [r[0] for r in host.db().execute(f"SELECT rel_path FROM files WHERE {sql}", params)]
    assert got == [a]
    sql, params = st["-tag:"]("-tag:cat", "cat")
    assert a not in [r[0] for r in host.db().execute(f"SELECT rel_path FROM files WHERE {sql}", params)]
    sql, _ = st["is:"]("is:tagunconfirmed", "tagunconfirmed")
    assert [r[0] for r in host.db().execute(f"SELECT rel_path FROM files WHERE {sql} AND rel_path LIKE ?",
                                            (FOLDER + "/%",))] == [b]
    assert st["is:"]("is:whatever", "whatever") == ("", [])
    # free text finds a tag name that is nowhere else
    assert _list(client, "zebra") == [b]
    # the enricher
    rows = host.enrich_file_rows(host.db(), [{"filename": a}, {"filename": b}])
    assert rows[0]["tags"] == ["location:usa|nc", "general:cat"] and rows[0]["unconfirmed_tags"] == []
    assert rows[1]["unconfirmed_tags"] == ["general:zebra"] and rows[1]["tag_suggestions"] == 1
    assert "tag_suggestions" not in rows[0]
    # the review queue
    j = client.get("/api/review_list", query_string={"queue": "tag", "limit": 5000}).get_json()
    items = {i["filename"]: i for i in j["items"]}
    assert b in items and a not in items and items[b]["unconfirmed_tags"] == ["general:zebra"]
    assert j["counts"]["tag"] >= 1
    # service SQL for other modules
    sql, params = svc.files_with("location:usa|nc")
    assert [r[0] for r in host.db().execute(sql, params)] == [a]
    sql, params = svc.files_with("zebra", confirmed=True)
    assert [r[0] for r in host.db().execute(sql, params)] == []
    # substring match over the tag text, namespace and levels included
    sql, params = svc.files_matching("SA|NC")
    assert [r[0] for r in host.db().execute(sql, params)] == [a]
    sql, params = svc.files_matching("zeb", confirmed=False)
    assert [r[0] for r in host.db().execute(sql, params)] == [b]
    assert host.db().execute(*svc.files_matching("")).fetchall() == []
    # many files at once, from the index
    many = svc.get_many([a, b, FOLDER + "/none.jpg"])
    assert many[a] == [{"tag": "location:usa|nc", "confirmed": True},
                       {"tag": "general:cat", "confirmed": True}]
    assert {"tag": "general:zebra", "confirmed": False} in many[b] and len(many[b]) == 2
    assert many[FOLDER + "/none.jpg"] == []
    got = {c["tag"]: c for c in svc.counts([a, b])}
    assert got["general:zebra"] == {"tag": "general:zebra", "files": 1, "suggested": 1}
    assert got["general:cat"]["files"] == 1 and got["general:cat"]["suggested"] == 0
    assert [c["tag"] for c in svc.counts([a, b])] == sorted(got, key=str.casefold)


def test_mirror_follows_rename_and_delete(app, host, svc, jpeg):
    rel = jpeg("m.jpg")
    svc.set(rel, ["kept"])
    svc.repoint(rel, rel + ".moved")
    assert _rows(host, rel + ".moved") == [("general:kept", 1)] and _rows(host, rel) == []
    host.emit("file.renamed", old_rel=rel + ".moved", new_rel=rel)
    assert _rows(host, rel) == [("general:kept", 1)]
    host.emit("library.sync", direction="pull", rel_paths=[rel])
    assert _rows(host, rel) == [("general:kept", 1)]
    host.emit("file.deleted", rel_path=rel)
    assert _rows(host, rel) == []


# -- routes ---------------------------------------------------------------------------------
def test_web_routes(client, host, svc, jpeg):
    rel = jpeg("w.jpg")
    post = lambda url, **b: client.post(url, json=b)
    j = post("/api/tagging/add", filename=rel, tags="cat, character:reimu").get_json()
    assert j["success"] and j["changed"] and len(j["tags"]) == 2, j
    j = post("/api/tagging/add", filename=rel, tags=["ai"], confirmed=False).get_json()
    assert {"tag": "general:ai", "confirmed": False} in j["tags"]
    assert {"tag": "general:ai", "confirmed": True} in post("/api/tagging/confirm", filename=rel,
                                                             tags=["ai"]).get_json()["tags"]
    assert [t["tag"] for t in post("/api/tagging/remove", filename=rel, tags=["cat"]).get_json()["tags"]] == \
        ["general:ai", "character:reimu"]
    assert post("/api/tagging/set", filename=rel, tags=["x", "y"]).get_json()["tags"] == \
        [{"tag": "general:x", "confirmed": True}, {"tag": "general:y", "confirmed": True}]
    assert post("/api/tagging/add", filename=rel, tags=[]).status_code == 400
    assert post("/api/tagging/add", filename="no/such.jpg", tags=["x"]).status_code == 404
    j = client.get("/api/tagging/file", query_string={"filename": rel}).get_json()
    assert j["success"] and len(j["tags"]) == 2 and "general" in j["namespaces"]
    j = client.get("/api/tagging/suggest", query_string={"q": "Y"}).get_json()
    assert {"tag": "general:y", "files": 1} in j["tags"]
    j = post("/api/tagging/bulk", filenames=[rel], add=["z"], remove=["x"]).get_json()
    assert j["success"] and j["done"] == 1, j
    assert [t["tag"] for t in svc.get(rel)] == ["general:y", "general:z"]
    j = client.get("/api/tagging/panel", query_string={"filename": rel}).get_json()
    assert [i["title"] for i in j["view"]["items"]] == ["y", "z"]


def test_feature_actions(host, svc, jpeg):
    rel = jpeg("f.jpg")
    api = host.feature_api("tagging")
    assert api is not None
    assert api.add(rel, ["fa"])["success"]
    assert api.get(rel) == [{"tag": "general:fa", "confirmed": True}]
    assert api.bulk([rel], remove=["fa"])["updated"] == 1
    assert {a["action"] for a in host.feature_actions_for("tagging")} == \
        {"get", "set", "add", "remove", "confirm", "reject", "bulk"}


def test_tag_tree_and_rename(client, host, svc, jpeg):
    a, b = jpeg("t1.jpg"), jpeg("t2.jpg")
    svc.set(a, ["location:usa|nc", "beach"])
    svc.set(b, ["location:usa|ny"])
    j = client.get("/api/tags/tree", query_string={"folder": FOLDER}).get_json()
    assert j["success"] and j["files"] == 2, j
    loc = next(n for n in j["tree"] if n["path"] == "location:")
    usa = loc["children"][0]
    assert (loc["count"], usa["path"], usa["count"]) == (2, "location:usa", 2)
    assert [c["path"] for c in usa["children"]] == ["location:usa|nc", "location:usa|ny"]
    r = client.post("/api/tags/rename", json={"from": "location:usa", "to": "location:united states"})
    assert r.status_code == 200 and r.get_json()["changed"] == 2, r.get_json()
    assert [t["tag"] for t in svc.get(a)] == ["location:united states|nc", "general:beach"]
    assert _list(client, "tagpath:location:usa") == []
    # a tag moved under another node; a whole namespace
    assert client.post("/api/tags/rename", json={"from": "beach", "to": "location:coast|beach"}).get_json()["success"]
    assert "location:coast|beach" in [t["tag"] for t in svc.get(a)]
    assert client.post("/api/tags/rename", json={"from": "", "to": "x"}).status_code == 400
    assert client.post("/api/tags/rename", json={"from": "nothing:here", "to": "x"}).status_code == 404
    assert client.get("/api/tags/rename/status").get_json()["running"] is False


def test_settings_routes(client, host, svc, jpeg, monkeypatch):
    rel = jpeg("set.jpg")
    svc.set(rel, ["Settag", "artist:bob"])
    j = client.post("/api/tagging/settings/define", json={"tag": "settag", "description": "A test tag"}).get_json()
    assert j["success"], j
    assert client.post("/api/tagging/settings/define", json={"tag": "unused:x", "description": "d"}).get_json()["success"]
    view = client.get("/api/tagging/settings/tags", query_string={"q": "settag"}).get_json()["view"]
    rows = view["table"]["rows"]
    assert rows[0]["cells"][:3] == ["general:Settag", "1", "A test tag"], rows
    assert {a.get("fill") or a.get("url") for a in rows[0]["actions"]} == \
        {"define", "/api/tagging/settings/rename", "/api/tagging/settings/delete"}
    every = [r["tag"] for r in svc.all_tags()]
    assert every == sorted(every, key=lambda t: (t.casefold(), t)) and "general:unused:x" in every
    j = client.post("/api/tagging/settings/rename", json={"from": "settag", "to": "location:here"}).get_json()
    assert j["success"] and j["changed"] == 1, j
    assert [t["tag"] for t in svc.get(rel)] == ["location:here", "artist:bob"]
    assert host.db().execute("SELECT description FROM tag_defs WHERE tag=?", ("location:here",)).fetchone()[0] \
        == "A test tag"
    j = client.post("/api/tagging/settings/delete", json={"tag": "artist:bob"}).get_json()
    assert j["success"] and j["changed"] == 1, j
    assert svc.get(rel) == [{"tag": "location:here", "confirmed": True}]
    # the rewrite job: started by the route, its body on these files only
    seen = []
    monkeypatch.setattr(svc, "run_rewrite", lambda rels: (seen.append(len(rels)),
                                                          svc.rewrite_job.update(running=False)))
    j = client.post("/api/tagging/settings/rewrite").get_json()
    assert j["success"], j
    svc.rewrite_job["running"] = False
    monkeypatch.undo()
    svc.run_rewrite([rel])
    assert svc.rewrite_job["done"] == 1 and svc.rewrite_job["changed"] == 1
    assert client.get("/api/tagging/settings/rewrite").get_json()["view"]["busy"] is False
    host.db().execute("DELETE FROM tag_defs WHERE tag IN ('location:here', 'general:unused:x')")
    host.db().commit()


def test_ai_action_target(host, svc, jpeg, app):
    rel = jpeg("ai.jpg")
    fn = host.action_targets["tags"]
    assert fn(os.path.join(app.MEDIA_DIR, rel), None, {}, {"target": "tags", "tags": ["robot"]}) is True
    assert svc.get(rel) == [{"tag": "general:robot", "confirmed": False}]


def test_person_in_image_names_become_people_tags(host, jpeg):
    """Names another program listed as shown (IPTC PersonInImage) import as people: tags
    until the file gets its own tree; then they are not read again."""
    rel = jpeg("pii.jpg")
    assert host.update_file(rel, force=True)["success"]
    assert host.update_file(rel, xmp={"Xmp.iptcExt.PersonInImage": ["Ann Lee"]})["success"]
    svc = host.get_service("tagging")
    assert {"tag": "people:Ann Lee", "confirmed": True} in svc.get(rel)
    assert svc.remove(rel, ["people:Ann Lee"])["success"]
    assert all(t["tag"] != "people:Ann Lee" for t in svc.get(rel))
