"""! @file
@brief Integrity module, the media walk: files put in the media folder outside the
app are adopted (indexed in place, never converted); zero-byte, partial, mislabeled,
undecodable, unsupported files and raws / HEIF without a decoder are reported
(orphan sidecars are left alone) with their reason; manual purge moves them to the trash bin or the
quarantine folder; auto purge only takes old leftovers; invalid rows."""
import io
import os
import shutil
import time

import cv2
import numpy as np
import pytest
from PIL import Image

from cimtest import media_path

from modules.integrity import checks

WEEK = 8 * 86400


def _svc(host):
    return host.get_service("integrity")


def _issue(host, rel):
    row = host.db().execute("SELECT * FROM integrity_issues WHERE rel_path=?", (rel,)).fetchone()
    return dict(row) if row else None


def _row(host, rel):
    return host.db().execute("SELECT * FROM files WHERE rel_path=?", (rel,)).fetchone()


def _img(seed, w=48, h=32):
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, (h, w, 3), dtype=np.uint8)


def _jpeg(seed):
    return cv2.imencode(".jpg", _img(seed))[1].tobytes()


def _png(seed):
    return cv2.imencode(".png", _img(seed))[1].tobytes()


def _avif(seed):
    buf = io.BytesIO()
    Image.fromarray(_img(seed)).save(buf, format="AVIF")
    return buf.getvalue()


def _put(folder, name, data, age=0.0):
    """! @brief Write a file into the media folder as an outside tool would; `age` backdates it."""
    rel = folder + "/" + name
    fp = media_path(rel)
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with open(fp, "wb") as f:
        f.write(data)
    if age:
        t = time.time() - age
        os.utime(fp, (t, t))
    return rel


@pytest.fixture
def stray_dir(host):
    """! @brief A fresh folder for strays; rows, issues and files are cleaned after."""
    folder = "ig_strays_%d" % int(time.time() * 1000)
    yield folder
    for (rel,) in host.db().execute("SELECT rel_path FROM files WHERE rel_path LIKE ?",
                                    (folder + "/%",)).fetchall():
        host.core.purge_file_everywhere(rel)
    host.update_file(table="integrity_issues", where=("rel_path LIKE ?", (folder + "/%",)),
                     remove=True, dont_write=True)
    shutil.rmtree(media_path(folder), ignore_errors=True)
    # sidecar backups made while fixing broken .xmp files live outside the folder
    shutil.rmtree(media_path(os.path.join(".cim", "xmp-backup", folder)), ignore_errors=True)


@pytest.fixture
def no_trash(host):
    """! @brief The trash module's file.trash handler out of the way (quarantine path)."""
    saved = list(host.event_hooks.get("file.trash", []))
    host.event_hooks["file.trash"] = []
    yield
    host.event_hooks["file.trash"] = saved


def test_jpeg_and_avif_adopted_in_place(host, client, stray_dir):
    jpg = _put(stray_dir, "camera.jpg", _jpeg(1))
    avif = _put(stray_dir, "phone.avif", _avif(2))
    got = _svc(host)["scan"](stray_dir)
    assert got["adopted"] == 2 and sorted(got["recent"]) == sorted([jpg, avif])
    for rel, (w, h) in ((jpg, (48, 32)), (avif, (48, 32))):
        r = _row(host, rel)
        assert r is not None and (r["width"], r["height"]) == (w, h) and r["media_kind"] == "image"
        assert os.path.exists(media_path(rel))                       # never converted
        assert not os.path.exists(os.path.splitext(media_path(rel))[0] + ".jxl")
        assert _issue(host, rel) is None
        assert client.get("/api/thumb/" + rel).status_code == 200
        assert client.get("/api/file/" + rel).status_code == 200
    st = client.get("/api/integrity/issues").get_json()["status"]["walk"]
    assert st["adopted_total"] >= 2 and jpg in st["recent_adopted"]
    # a second walk finds them indexed: nothing adopted twice
    assert _svc(host)["scan"](stray_dir).get("adopted", 0) == 0


def test_invalid_files_reported_with_reasons(host, client, stray_dir):
    rels = {
        "zero_byte": _put(stray_dir, "empty.jpg", b""),
        "temp": _put(stray_dir, "movie.mp4.part", b"partial bytes"),
        "mislabeled": _put(stray_dir, "lie.jpg", _png(3)),
        "undecodable": _put(stray_dir, "broken.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 64),
        "unsupported": _put(stray_dir, "notes.psd", b"8BPS" + b"\0" * 32),
    }
    kept = _put(stray_dir, "kept.jpg", _jpeg(4))
    _put(stray_dir, "kept.xmp", b"<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")  # has its owner
    _put(stray_dir, "info.json", b"{}")                                     # benign
    got = _svc(host)["scan"](stray_dir)
    assert got["adopted"] == 1 and got["invalid"] == len(rels)
    for code, rel in rels.items():
        i = _issue(host, rel)
        assert i is not None and i["kind"] == "invalid" and i["resolved"] is None, (code, i)
        assert checks.reason_code(i["detail"]) == code, (code, i["detail"])
        assert _row(host, rel) is None                                # never indexed
    assert _issue(host, kept) is None and _issue(host, stray_dir + "/kept.xmp") is None
    assert _issue(host, stray_dir + "/info.json") is None
    # an .xmp without its file is left alone: the file may come back and pick it up
    orphan = _put(stray_dir, "gone.xmp", b"<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")
    _svc(host)["scan"](stray_dir)
    assert _issue(host, orphan) is None and os.path.exists(media_path(orphan))
    j = client.get("/api/integrity/issues").get_json()
    assert j["status"]["counts"].get("invalid", 0) >= len(rels)
    # a reported file that disappears is resolved by the next walk
    os.remove(media_path(rels["unsupported"]))
    _svc(host)["scan"](stray_dir)
    assert _issue(host, rels["unsupported"])["resolved"] is not None


def test_heic_without_decoder_skipped(host, stray_dir):
    if host.media._HAVE_PILLOW_HEIF:
        pytest.skip("pillow-heif installed: HEIC is a library kind here")
    heic = _put(stray_dir, "iphone.heic", b"\0\0\0\x18ftypheic\0\0\0\0mif1heic" + b"\0" * 64)
    assert not host.media.is_library_file(heic)
    got = _svc(host)["scan"](stray_dir)
    assert got.get("adopted", 0) == 0 and _row(host, heic) is None
    i = _issue(host, heic)
    assert checks.reason_code(i["detail"]) == "no_decoder" and "pillow-heif" in i["detail"]


def test_raw_without_decoder_reported(host, stray_dir):
    if host.media._HAVE_RAWPY:
        pytest.skip("rawpy installed: raws are indexed here")
    raw = _put(stray_dir, "DSC_0001.NEF", b"II*\0" + b"\0" * 64)
    _svc(host)["scan"](stray_dir)
    assert _row(host, raw) is None
    assert checks.reason_code(_issue(host, raw)["detail"]) == "no_decoder"


def test_manual_purge_to_trash(host, client, stray_dir):
    if not host.has_service("trash"):
        pytest.skip("trash module off")
    part = _put(stray_dir, "dl.jpg.crdownload", b"xx")
    side = _put(stray_dir, "art.psd", b"8BPS" + b"\0" * 32)
    _svc(host)["scan"](stray_dir)
    j = client.post("/api/integrity/purge", json={"rel_paths": [part, side]}).get_json()
    assert j["success"] and sorted(p["rel_path"] for p in j["purged"]) == sorted([part, side])
    assert all(p["to"] == "trash" for p in j["purged"])
    assert not os.path.exists(media_path(part)) and not os.path.exists(media_path(side))
    rows = host.db().execute("SELECT rel_path FROM trash_items WHERE rel_path IN (?, ?)",
                             (part, side)).fetchall()
    assert len(rows) == 2
    assert _issue(host, part)["resolved"] is not None
    # only invalid issues are purgeable
    assert client.post("/api/integrity/purge", json={"rel_paths": [part]}).get_json()["skipped"] == [part]


def test_manual_purge_to_quarantine(host, client, stray_dir, no_trash):
    bad = _put(stray_dir, "x.jpg", b"")
    sib = _put(stray_dir, "x.jxl", b"\xff\x0a")      # a same-stem sibling must stay put
    _svc(host)["scan"](stray_dir)
    assert checks.reason_code(_issue(host, bad)["detail"]) == "zero_byte"
    j = client.post("/api/integrity/purge", json={"rel_paths": [bad]}).get_json()
    assert j["success"] and j["purged"][0]["to"].startswith(".cim/quarantine/")
    q = os.path.join(host.media_dir, j["purged"][0]["to"], "x.jpg")
    assert os.path.exists(q) and not os.path.exists(media_path(bad))
    assert os.path.exists(media_path(sib))
    os.remove(q)


def test_auto_purge_only_eligible_leftovers(host, stray_dir, no_trash):
    old_tmp = _put(stray_dir, "old.tmp", b"x", age=WEEK)
    new_tmp = _put(stray_dir, "new.tmp", b"x", age=3600)
    old_empty = _put(stray_dir, "old_empty.png", b"", age=WEEK)
    old_side = _put(stray_dir, "old_orphan.xmp", b"<x/>", age=WEEK)  # left alone: never purged
    old_lie = _put(stray_dir, "old_lie.jpg", _png(5), age=WEEK)       # mislabeled: report only
    old_psd = _put(stray_dir, "old.psd", b"8BPS", age=WEEK)          # unsupported: report only
    host.set_config("integrity_auto_purge", True, save=False)
    try:
        got = _svc(host)["scan"](stray_dir)
    finally:
        host.set_config("integrity_auto_purge", False, save=False)
    assert got["auto_purged"] == 2
    for rel in (old_tmp, old_empty):
        assert not os.path.exists(media_path(rel))
    assert os.path.exists(media_path(old_side)) and _issue(host, old_side) is None
    for rel in (new_tmp, old_lie, old_psd):
        assert os.path.exists(media_path(rel))
        assert _issue(host, rel)["resolved"] is None
    shutil.rmtree(os.path.join(host.media_dir, ".cim", "quarantine", time.strftime("%Y-%m-%d"), stray_dir),
                  ignore_errors=True)


def test_invalid_rows(host, client, stray_dir):
    rel = _put(stray_dir, "flat.png", _png(6))
    assert host.core.index_file(rel, force=True)
    host.update_file(rel, db={"width": 0, "height": 0}, dont_write=True)
    svc = _svc(host)
    new = {}
    svc["check_cheap"](rel, _row(host, rel), new, time.time(), 0)
    i = _issue(host, rel)
    assert i["kind"] == "invalid_row" and checks.reason_code(i["detail"]) == "bad_dims"
    # purge drops the row only; the walk indexes the file again with real dimensions
    j = client.post("/api/integrity/purge", json={"kind": "invalid_row"}).get_json()
    assert any(p["rel_path"] == rel and p["to"] == "rows" for p in j["purged"])
    assert _row(host, rel) is None and os.path.exists(media_path(rel))
    svc["scan"](stray_dir)
    assert (_row(host, rel)["width"], _row(host, rel)["height"]) == (48, 32)
    # a row whose file is no library kind any more
    odd = _put(stray_dir, "odd.psd", b"8BPS")
    db = host.db()                                    # a row left from an older install
    db.execute("INSERT INTO files (rel_path, mtime, width, height) VALUES (?, ?, 1, 1)",
               (odd, os.path.getmtime(media_path(odd))))
    db.commit()
    svc["check_cheap"](odd, _row(host, odd), {}, time.time(), 0)
    i = _issue(host, odd)
    assert i["kind"] == "invalid_row" and checks.reason_code(i["detail"]) == "not_library"


def test_walk_runs_in_the_cheap_cycle(host, stray_dir):
    rel = _put(stray_dir, "cycle.jpg", _jpeg(7), age=3600)
    svc = _svc(host)
    old = host.config.get("integrity_cheap_batch")
    host.set_config("integrity_cheap_batch", 10000, save=False)
    try:
        svc["run_cheap"](True)
        for _ in range(500):
            if not svc["status"]()["cheap"]["in_cycle"]:
                break
            svc["run_cheap"](False)
    finally:
        host.set_config("integrity_cheap_batch", old or 200, save=False)
    assert not svc["status"]()["cheap"]["in_cycle"]
    assert _row(host, rel) is not None
    assert svc["status"]()["walk"]["last"]["finished"]


def test_rules():
    assert checks.temp_reason("a.JPG.part") and checks.temp_reason("~$doc.docx")
    assert checks.temp_reason("x.!qB") and not checks.temp_reason("a.jpg")
    assert checks.is_orphan_sidecar("a.xmp", {"a.xmp", "b.jpg"})
    assert not checks.is_orphan_sidecar("a.xmp", {"a.xmp", "a.jxl"})
    assert not checks.is_orphan_sidecar("a.jpg.xmp", {"a.jpg.xmp", "a.jpg"})
    assert checks.is_orphan_sidecar("a.xmp", {"a.xmp", "a.txt"})
    now = 10 * 86400.0
    assert checks.auto_purge_ok("temp", 0, now) and not checks.auto_purge_ok("temp", now - 60, now)
    assert not checks.auto_purge_ok("mislabeled", 0, now)
    assert checks.reason_code(checks.detail("zero_byte", "x")) == "zero_byte"
    assert checks.reason_code("free text") == ""


def test_unsupported_issue_goes_once_a_module_handles_the_extension(host, client, stray_dir):
    """An .mp3 flagged "unsupported extension" while the music module was off (no
    librosa) is resolved once music handles .mp3, without waiting for a full walk to
    pass the file again."""
    if not host.media.is_audio("x.mp3"):
        pytest.skip("music module off: .mp3 really is unsupported here")
    rel = _put(stray_dir, "song_from_before.mp3", b"ID3" + b"\0" * 64)
    host.db().execute(
        "INSERT OR REPLACE INTO integrity_issues (rel_path, kind, detail, first_seen, last_seen) "
        "VALUES (?, 'invalid', ?, ?, ?)",
        (rel, checks.detail("unsupported", "unsupported extension .mp3"), time.time(), time.time()))
    host.db().commit()
    assert _issue(host, rel)["resolved"] is None
    j = client.get("/api/integrity/issues").get_json()
    assert rel not in [i["rel_path"] for i in j["issues"]]
    assert _issue(host, rel)["resolved"] is not None


_XMP = ('<?xml version="1.0"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
        'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
        'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:subject><rdf:Bag><rdf:li>beach</rdf:li>'
        '</rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>')


def test_orphan_sidecar_found_and_attached(host, client, stray_dir):
    # the picture was moved into a subfolder without its sidecar
    pic = _put(stray_dir + "/moved", "IMG_0042.jpg", _jpeg(7))
    near = _put(stray_dir, "IMG_0041.jpg", _jpeg(8))   # a neighbour with a similar name
    side = _put(stray_dir, "IMG_0042.xmp", _XMP.encode())
    _svc(host)["scan"](stray_dir)
    assert _row(host, pic) is not None
    assert _issue(host, side) is None                  # not reported, but can still be matched
    got = client.get("/api/integrity/match?rel_path=" + side).get_json()
    assert got["success"] and got["candidates"][0]["rel_path"] == pic
    assert "same name" in got["candidates"][0]["reason"]
    assert any(c["rel_path"] == near for c in got["candidates"])
    host.get_service("tagging").set(near, ["beach"])   # shares the sidecar's keyword: raised
    got = client.get("/api/integrity/match?rel_path=" + side).get_json()
    assert "1 of 1 tags shared" in next(c for c in got["candidates"] if c["rel_path"] == near)["reason"]
    r = client.post("/api/integrity/attach", json={"rel_path": side, "target": pic}).get_json()
    assert r["success"] and r["sidecar"] == stray_dir + "/moved/IMG_0042.xmp"
    assert not os.path.exists(media_path(side)) and os.path.exists(media_path(r["sidecar"]))
    # a file that has its own sidecar is not overwritten
    other = _put(stray_dir, "IMG_0041.xmp", _XMP.encode())
    stray = _put(stray_dir, "spare.xmp", _XMP.encode())
    _svc(host)["scan"](stray_dir)
    r = client.post("/api/integrity/attach", json={"rel_path": stray, "target": stray_dir + "/IMG_0041.jpg"})
    assert r.status_code == 409 and os.path.exists(media_path(stray)) and os.path.exists(media_path(other))


def test_dismissed_issue_stays_dismissed_and_any_row_can_be_deleted(host, client, stray_dir, no_trash):
    side = _put(stray_dir, "lonely.psd", b"8BPS" + b"\0" * 32)
    _svc(host)["scan"](stray_dir)
    assert client.post("/api/integrity/accept", json={"rel_path": side}).get_json()["dismissed"]
    _svc(host)["scan"](stray_dir)                      # the next walk sees it again
    assert _issue(host, side)["resolved"]
    open_ = [i["rel_path"] for i in client.get("/api/integrity/issues").get_json()["issues"]]
    assert side not in open_
    # a file gone from disk: the check itself drops its rows (no issue left to purge)
    pic = _put(stray_dir, "gone.jpg", _jpeg(9))
    _svc(host)["scan"](stray_dir)
    os.remove(media_path(pic))
    client.post("/api/integrity/recheck", json={"rel_path": pic})
    assert _row(host, pic) is None and _issue(host, pic) is None
    # an unreachable file's issue (a dangling link): Delete drops its rows
    pic = _put(stray_dir, "offline.jpg", _jpeg(11))
    _svc(host)["scan"](stray_dir)
    os.remove(media_path(pic))
    os.symlink(media_path(pic) + ".nowhere", media_path(pic))
    client.post("/api/integrity/recheck", json={"rel_path": pic})
    assert _issue(host, pic)["kind"] == "missing"
    r = client.post("/api/integrity/purge", json={"rel_paths": [pic]}).get_json()
    assert r["success"] and _row(host, pic) is None


def test_broken_sidecar_fixed(host, client, stray_dir):
    pic = _put(stray_dir, "tagged.jpg", _jpeg(10))
    _svc(host)["scan"](stray_dir)
    assert host.get_service("tagging").set(pic, ["kept", "people:ann"])["success"]
    assert host.get_service("metadata").description.write(pic, "kept caption")["success"]
    side = media_path(os.path.splitext(pic)[0] + ".xmp")
    with open(side, "w") as f:
        f.write("")                                     # "no element found: line 1, column 0"
    client.post("/api/integrity/recheck", json={"rel_path": pic})
    issue = next(i for i in client.get("/api/integrity/issues").get_json()["issues"] if i["rel_path"] == pic)
    assert issue["kind"] == "sidecar" and issue["indexed"]
    r = client.post("/api/integrity/fix", json={"rel_path": pic}).get_json()
    assert r["success"], r
    assert checks.sidecar_error(side) == "" and _issue(host, pic)["resolved"]
    assert "kept" in open(side).read()                  # rebuilt with the library's tags
    assert host.get_service("tagging").get(pic) == [{"tag": "general:kept", "confirmed": True},
                                                   {"tag": "people:ann", "confirmed": True}]
    # every module put its own part back (core rebuild_sidecar): the description too
    assert host.get_service("metadata").description.read(pic) == "kept caption"

def test_categories_separate_empty_from_damaged_and_unreadable():
    c = checks.category
    assert c("invalid", "zero_byte: the file is empty (0 bytes)") == "empty"
    assert c("invalid", "temp: partial / temporary file (.part)") == "leftover"
    assert c("invalid", "undecodable: the image does not decode") == "damaged"
    # recorded before read errors had their own code: a timeout / I/O error is no damage
    assert c("invalid", "undecodable: ffprobe timed out") == "read_error"
    assert c("invalid", "undecodable: ffprobe: /mnt/x.mp4: Input/output error") == "read_error"
    assert c("invalid", "read_error: OSError: [Errno 5] Input/output error") == "read_error"
    assert c("sidecar", "unreadable: [Errno 13] Permission denied") == "read_error"
    assert c("sidecar", "XML parse error: mismatched tag") == "sidecar"
    assert c("corrupt", "content differs") == "changed" and c("missing", "file not found") == "missing"
    # damaged files are never bulk purged; empty ones are
    assert "purge" not in checks.category_actions("damaged")
    assert "purge" not in checks.category_actions("read_error")
    assert "purge" in checks.category_actions("empty") and "recheck" in checks.category_actions("read_error")


def test_read_error_probe(tmp_path):
    ok = tmp_path / "ok.bin"
    ok.write_bytes(b"x" * (3 << 20))
    assert checks.read_error(str(ok)) == ""
    assert "FileNotFoundError" in checks.read_error(str(tmp_path / "gone.bin"))
    assert checks.read_error(str(tmp_path))  # a directory does not read as a file


def test_bulk_purge_empty_keeps_unreadable_and_damaged(host, client, stray_dir, no_trash, monkeypatch):
    empty = _put(stray_dir, "empty.jpg", b"")
    empty2 = _put(stray_dir, "empty2.png", b"")
    damaged = _put(stray_dir, "broken.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    offline = _put(stray_dir, "offline.png", b"\x89PNG\r\n\x1a\n" + b"\1" * 64)
    real_read_error = checks.read_error
    # the drive holding offline.png drops out while it is checked
    monkeypatch.setattr(checks, "read_error", lambda p, *a, **k: "OSError: [Errno 5] Input/output error"
                        if p.endswith("offline.png") else real_read_error(p, *a, **k))
    _svc(host)["scan"](stray_dir)
    assert checks.reason_code(_issue(host, offline)["detail"]) == "read_error"
    assert checks.reason_code(_issue(host, damaged)["detail"]) == "undecodable"

    j = client.get("/api/integrity/issues").get_json()
    cats = {g["key"]: g for g in j["categories"]}
    assert cats["empty"]["open"] >= 2 and cats["read_error"]["open"] >= 1 and cats["damaged"]["open"] >= 1
    mine = {i["rel_path"]: i["category"] for i in j["issues"] if i["rel_path"].startswith(stray_dir)}
    assert mine == {empty: "empty", empty2: "empty", damaged: "damaged", offline: "read_error"}

    # no bulk purge for damaged or unreadable files
    assert client.post("/api/integrity/bulk", json={"category": "damaged", "action": "purge"}).status_code == 400
    assert client.post("/api/integrity/bulk", json={"category": "read_error", "action": "purge"}).status_code == 400

    r = client.post("/api/integrity/bulk", json={"category": "empty", "action": "purge"}).get_json()
    assert r["success"] and r["done"] >= 2 and r["remaining"] == 0
    assert not os.path.exists(media_path(empty)) and not os.path.exists(media_path(empty2))
    assert os.path.exists(media_path(damaged)) and os.path.exists(media_path(offline))

    # the drive is back: Re-check all on the unreadable group sorts the file out
    monkeypatch.setattr(checks, "read_error", real_read_error)
    r = client.post("/api/integrity/bulk", json={"category": "read_error", "action": "recheck"}).get_json()
    assert r["success"] and r["done"] >= 1
    assert checks.category("invalid", _issue(host, offline)["detail"]) == "damaged"  # really broken after all


def test_fix_renames_a_mislabeled_file_and_adopts_it(host, client, stray_dir):
    lie = _put(stray_dir, "lie.jpg", _png(30))
    _put(stray_dir, "lie.xmp", _XMP.encode())
    taken = _put(stray_dir, "taken.jpg", _png(31))
    _put(stray_dir, "taken.png", _png(32))            # the right name is in use already
    _svc(host)["scan"](stray_dir)
    assert checks.category("invalid", _issue(host, lie)["detail"]) == "mislabeled"
    r = client.post("/api/integrity/bulk", json={"category": "mislabeled", "action": "fix"}).get_json()
    assert r["success"] and r["done"] >= 2, r
    fixed = stray_dir + "/lie.png"
    assert not os.path.exists(media_path(lie)) and _row(host, fixed) is not None
    assert os.path.exists(media_path(stray_dir + "/lie.xmp"))       # same stem: still its sidecar
    assert _issue(host, lie)["resolved"]
    assert _row(host, stray_dir + "/taken (1).png") is not None and not os.path.exists(media_path(taken))
    assert _row(host, stray_dir + "/taken.png") is not None


def test_fix_removes_temporary_leftovers(host, client, stray_dir, no_trash):
    tmp = _put(stray_dir, "dl.mp4.part", b"partial")
    _svc(host)["scan"](stray_dir)
    assert checks.category("invalid", _issue(host, tmp)["detail"]) == "leftover"
    r = client.post("/api/integrity/fix", json={"rel_path": tmp}).get_json()
    assert r["success"] and "removed" in r["how"] and not os.path.exists(media_path(tmp))


def test_fix_on_an_unreadable_format_says_what_is_missing(host, client, stray_dir):
    psd = _put(stray_dir, "art.psd", b"8BPS" + b"\0" * 32)
    _svc(host)["scan"](stray_dir)
    assert checks.category("invalid", _issue(host, psd)["detail"]) == "unsupported"
    r = client.post("/api/integrity/fix", json={"rel_path": psd}).get_json()
    assert not r["success"] and "no reader" in r["error"] and ".psd" in r["error"]
    assert os.path.exists(media_path(psd))


def test_read_from_file_replaces_the_library_data(host, client, stray_dir):
    pic = _put(stray_dir, "edited.jpg", _jpeg(40))
    _svc(host)["scan"](stray_dir)
    fp = media_path(pic)
    st = os.stat(fp)
    with open(fp, "wb") as f:                          # same size, same date, new content
        f.write(_jpeg(40)[:-64] + b"\0" * 64)
    os.utime(fp, ns=(st.st_atime_ns, st.st_mtime_ns))
    _svc(host)["check_deep"](pic, {}, time.time(), mb_per_s=0, decode=False)
    assert _issue(host, pic)["kind"] == "corrupt"
    j = client.get("/api/integrity/issues").get_json()
    g = next(g for g in j["categories"] if g["key"] == "changed")
    assert g["open"] >= 1 and "fix" in g["actions"]
    r = client.post("/api/integrity/fix", json={"rel_path": pic}).get_json()
    assert r["success"], r
    assert _issue(host, pic)["resolved"] and _row(host, pic)["sha256"] == checks.hash_file(fp)


def test_texts_are_in_the_locale_file():
    """Every category, and every text the scripts and fixes use, is in locales/en.json."""
    import json, re
    here = os.path.dirname(os.path.dirname(os.path.abspath(checks.__file__)))
    with open(os.path.join(here, "integrity", "locales", "en.json")) as f:
        cat = json.load(f)

    def has(key):
        d = cat
        for part in key.split("."):
            if not isinstance(d, dict) or part not in d:
                return False
            d = d[part]
        return isinstance(d, str)
    for c in checks.CATEGORIES:
        assert has("category.%s.label" % c["key"]) and has("category.%s.about" % c["key"]), c["key"]
        if "fix" in c["actions"]:
            assert has("category.%s.fix" % c["key"]) and has("category.%s.fix_all" % c["key"]), c["key"]
    folder = os.path.join(here, "integrity")
    for name, pat in (("module.py", r'\btr\("([a-z_.]+)"'), ("static/health.js", r'\bT\("([a-z_.]+[a-z_])"'),
                      ("module.py", r'\bT\("([a-z_.]+[a-z_])"')):   # the Settings tab's tools
        with open(os.path.join(folder, name)) as f:
            for key in re.findall(pat, f.read()):
                assert has(key), (name, key)


def test_fix_messages_follow_the_language(host, client, stray_dir, monkeypatch):
    tmp = _put(stray_dir, "x.tmp", b"partial")
    _svc(host)["scan"](stray_dir)
    seen = []
    real = host.core.t
    monkeypatch.setattr(host.core, "t", lambda key, default=None, **p: seen.append(key) or real(key, default, **p))
    r = client.post("/api/integrity/fix", json={"rel_path": tmp}).get_json()
    assert r["success"] and "integrity.msg.removed" in seen


def test_background_pass_waits_for_a_sidecar_being_written(host, stray_dir):
    """A sidecar written seconds ago that does not parse may still be being written by
    another tool: the background pass (settle=True) looks again next cycle; any other
    caller (Re-check, the API) gets the finding at once."""
    pic = _put(stray_dir, "fresh.jpg", _jpeg(50))
    _svc(host)["scan"](stray_dir)
    side = media_path(os.path.splitext(pic)[0] + ".xmp")
    with open(side, "w") as f:
        f.write("<x:xmpmeta><rdf:RDF>half written")
    st = os.stat(side)
    os.utime(side, (st.st_atime, st.st_mtime + 20))
    check = _svc(host)["check_cheap"]
    assert check(pic, _row(host, pic), {}, time.time(), 0, settle=True) == "skipped"
    assert _issue(host, pic) is None
    assert check(pic, _row(host, pic), {}, time.time(), 0) == "sidecar"
    assert _issue(host, pic)["kind"] == "sidecar"


def _epub(title="t"):
    """! @brief A minimal EPUB: its stored "mimetype" first, as the format requires."""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:'
                   'opendocument:xmlns:container"><rootfiles><rootfile full-path="c.opf" '
                   'media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("c.opf", '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
                            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>%s'
                            '</dc:title></metadata><manifest/><spine/></package>' % title)
    return buf.getvalue()


_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[]/Count 0>>"
        b"endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")


def test_a_book_named_as_another_book_format_is_mislabeled(host, client, stray_dir):
    """An EPUB named .pdf (PK..mimetypeapplication/epub+zip in its header) is reported as
    mislabeled and the fix renames it to .epub; right-named books are no issue."""
    if ".epub" not in host.media.registered_exts("exts"):
        pytest.skip("books module off")
    lie = _put(stray_dir, "book.pdf", _epub())
    lie2 = _put(stray_dir, "paper.epub", _PDF)
    ok = [_put(stray_dir, "real.pdf", _PDF), _put(stray_dir, "real.epub", _epub())]
    _svc(host)["scan"](stray_dir)
    for rel, real in ((lie, ".epub"), (lie2, ".pdf")):
        i = _issue(host, rel)
        assert i is not None and i["resolved"] is None, (rel, i)
        assert checks.reason_code(i["detail"]) == "mislabeled" and real in i["detail"], i
    for rel in ok:
        assert _issue(host, rel) is None, rel
    # answered "it is a book" in the books triage: it is on the shelf under the old name
    r = client.post("/api/books/triage/decide", json={"rel_path": lie, "decision": "book"}).get_json()
    assert r["success"], r
    shelf = lambda rel: host.db().execute("SELECT fmt FROM books WHERE rel_path=?", (rel,)).fetchone()
    assert shelf(lie) is not None and shelf(lie)["fmt"] == "epub"
    r = client.post("/api/integrity/fix", json={"rel_path": lie}).get_json()
    assert r["success"], r
    new = stray_dir + "/book.epub"
    assert not os.path.exists(media_path(lie)) and os.path.exists(media_path(new))
    assert shelf(lie) is None and shelf(new) is not None        # the shelf followed the rename
    assert _issue(host, new) is None or _issue(host, new)["resolved"] is not None
    # a mislabeled report whose file was put right some other way is closed by the next walk
    with open(media_path(lie2), "wb") as f:
        f.write(_epub())
    _svc(host)["scan"](stray_dir)
    assert _issue(host, lie2)["resolved"] is not None


def _ffmpeg(tmp_path, name, *opts):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    p = str(tmp_path / name)
    import subprocess
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1", *opts, p], check=True)
    with open(p, "rb") as f:
        return f.read()


def test_mislabeled_songs_are_caught_and_put_right(host, client, stray_dir, tmp_path):
    """A FLAC named .mp3 is mislabeled; a FLAC with an ID3 tag in front (what some taggers
    write) is no issue. Fix renames it to .flac."""
    if not host.media.is_audio("x.mp3") or not host.media.is_audio("x.flac"):
        pytest.skip("music module off")
    flac = _ffmpeg(tmp_path, "s.flac", "-c:a", "flac")
    tag = b"ID3\x04\x00\x00\x00\x00\x00\x10" + b"\x00" * 16
    lie = _put(stray_dir, "song.mp3", flac)
    ok = [_put(stray_dir, "tagged.flac", tag + flac), _put(stray_dir, "real.flac", flac)]
    _svc(host)["scan"](stray_dir)
    i = _issue(host, lie)
    assert i and i["resolved"] is None and checks.reason_code(i["detail"]) == "mislabeled", i
    assert i["detail"].endswith("content is .flac"), i["detail"]
    for rel in ok:
        assert _issue(host, rel) is None or _issue(host, rel)["resolved"], (rel, _issue(host, rel))
    r = client.post("/api/integrity/fix", json={"rel_path": lie}).get_json()
    assert r["success"], r
    assert os.path.exists(media_path(stray_dir + "/song.flac")) and not os.path.exists(media_path(lie))


def test_a_web_page_saved_as_a_song(host, client, stray_dir):
    """An HTML error page saved as .mp3 (the books module knows HTML) is mislabeled; put
    right, no module keeps a song row for it."""
    media = host.media
    if not media.is_audio("x.mp3") or ".html" not in media.registered_exts("exts"):
        pytest.skip("music or books module off")
    page = _put(stray_dir, "download.mp3", b"<!DOCTYPE html><html><body>Rate limited</body></html>")
    _svc(host)["scan"](stray_dir)
    assert _issue(host, page)["detail"].endswith("content is .html")
    host.emit("file.index", rel_path=page, abs_path=media_path(page), force=True)
    r = client.post("/api/integrity/fix", json={"rel_path": page}).get_json()
    assert r["success"], r
    html = stray_dir + "/download.html"
    assert os.path.exists(media_path(html))
    for rel in (page, html):
        assert host.db().execute("SELECT 1 FROM music WHERE rel_path=?", (rel,)).fetchone() is None, rel


def test_an_indexed_book_with_another_formats_bytes(host, client, stray_dir, monkeypatch):
    """A .epub the library already indexed (a sync gives books a stub row) whose bytes are a
    PDF is reported by the row pass and renamed by Fix; its verdict is read once per change."""
    if ".epub" not in host.media.registered_exts("exts"):
        pytest.skip("books module off")
    rel = _put(stray_dir, "paper.epub", _PDF)
    host.core.index_file(rel, force=True)
    assert _row(host, rel) is not None                         # indexed: the walk passes it by
    calls = []
    real = host.media.mislabeled
    monkeypatch.setattr(host.media, "mislabeled", lambda p, e: calls.append(p) or real(p, e))
    client.post("/api/integrity/recheck", json={"rel_path": rel})
    i = _issue(host, rel)
    assert i and i["resolved"] is None and i["detail"].endswith("content is .pdf"), i
    n = len(calls)
    client.post("/api/integrity/recheck", json={"rel_path": rel})
    assert len(calls) == n and _issue(host, rel)["resolved"] is None   # unchanged: not read again
    r = client.post("/api/integrity/fix", json={"rel_path": rel}).get_json()
    assert r["success"], r
    new = stray_dir + "/paper.pdf"
    assert os.path.exists(media_path(new)) and not os.path.exists(media_path(rel))
    assert _row(host, new) is None                              # a PDF book has no files row
    assert "renamed to" in _issue(host, rel)["detail"] and _issue(host, rel)["resolved"]
    _svc(host)["scan"](stray_dir)
    assert _issue(host, new) is None or _issue(host, new)["resolved"]


def test_a_mislabeled_comic_keeps_a_comic_name(host, client, stray_dir):
    if ".cbz" not in host.media.registered_exts("exts"):
        pytest.skip("comics off")
    rel = _put(stray_dir, "issue1.cbz", b"Rar!\x1a\x07\x01\x00" + b"\x00" * 200)
    _svc(host)["scan"](stray_dir)
    assert _issue(host, rel)["detail"].endswith("content is .cbr")
    assert client.post("/api/integrity/fix", json={"rel_path": rel}).get_json()["success"]
    assert os.path.exists(media_path(stray_dir + "/issue1.cbr"))