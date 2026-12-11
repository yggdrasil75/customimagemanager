"""! @file
@brief The two module hooks the core offers for a field of a module's own:
host.register_text_match (the gallery's free text also matches it) and
host.register_review_queue (a queue of the Review tab, served by /api/review_list)."""
import os
from types import SimpleNamespace

import pytest
from PIL import Image

from modules.host import Host

FOLDER = "hooks_test"


def _bare_host():
    """! @brief A Host with just enough core for the hooks."""
    log = SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, errors=[])
    log.error = lambda msg: log.errors.append(msg)
    return Host(app=None, db=lambda: None, config={}, logger=log, thread_manager=None, media_dir="/tmp",
                safe_path=lambda r, p: None, save_config=lambda: None, core=SimpleNamespace())


def test_text_match_clauses_or_together_and_skip_failures():
    h = _bare_host()
    h._current_module = "m1"
    h.register_text_match(lambda text: ("a = ?", [text]))
    h.register_text_match(lambda text: ("", []))                  # nothing to add
    h._current_module = "m2"
    h.register_text_match(lambda text: 1 / 0)                      # a broken matcher
    h.register_text_match(lambda text: ("b LIKE ?", ["%" + text + "%"]))
    sqls, params = h.text_match_clauses("x")
    assert sqls == ["(a = ?)", "(b LIKE ?)"] and params == ["x", "%x%"]
    assert len(h.logger.errors) == 1 and "m2" in h.logger.errors[0]


def test_review_queue_takes_sql_or_sql_with_params():
    h = _bare_host()
    h._current_module = "mod"
    h.register_review_queue("Mine", "x = 1")
    h.register_review_queue("other", ("y = ?", (2,)))
    assert h.review_queues == {"mine": {"where": "x = 1", "params": [], "module_id": "mod"},
                               "other": {"where": "y = ?", "params": [2], "module_id": "mod"}}


@pytest.fixture
def two_files(app, host):
    """! @brief Two indexed JPEGs in their own folder."""
    os.makedirs(os.path.join(app.MEDIA_DIR, FOLDER), exist_ok=True)
    rels = []
    for i in range(2):
        rel = f"{FOLDER}/hook{i}.jpg"
        Image.new("RGB", (8, 8), (i * 80, 0, 0)).save(os.path.join(app.MEDIA_DIR, rel), "JPEG")
        host.core.index_file(rel, force=True)
        rels.append(rel)
    yield rels
    for rel in rels:
        app._purge_file_everywhere(rel)
        try:
            os.remove(os.path.join(app.MEDIA_DIR, rel))
        except OSError:
            pass


def test_free_text_matches_a_module_field(client, host, two_files):
    a, _b = two_files
    entry = {"fn": lambda text: ("rel_path = ?", [a]) if text == "hookmagicword" else ("", []),
             "module_id": "test"}
    host.text_matches.append(entry)
    try:
        j = client.get("/api/list", query_string={"q": "hookmagicword", "folder": FOLDER}).get_json()
        assert [f["filename"] for f in j["files"]] == [a]
        # the file name still matches as before
        j = client.get("/api/list", query_string={"q": "hook1", "folder": FOLDER}).get_json()
        assert [f["filename"] for f in j["files"]] == [two_files[1]]
    finally:
        host.text_matches.remove(entry)
    j = client.get("/api/list", query_string={"q": "hookmagicword", "folder": FOLDER}).get_json()
    assert j["files"] == []


def test_a_module_review_queue_is_served_and_counted(client, host, two_files):
    a, b = two_files
    keep = dict(host.review_queues)
    enricher = {"fn": lambda db, rels: {r: {"hook_badge": 7} for r in rels}, "module_id": "test"}
    host.register_review_queue("hookq", ("rel_path = ?", [b]))
    host.file_enrichers.append(enricher)
    try:
        j = client.get("/api/review_list", query_string={"queue": "hookq"}).get_json()
        assert j["success"] and j["queue"] == "hookq" and j["total"] == 1, j
        assert [i["filename"] for i in j["items"]] == [b]
        assert j["items"][0]["hook_badge"] == 7                     # enriched for its group's badge
        head = client.get("/api/review_list", query_string={"limit": 5000}).get_json()
        assert head["counts"]["hookq"] == 1 and b in [i["filename"] for i in head["items"]]
        assert a not in [i["filename"] for i in head["items"]]
    finally:
        host.review_queues.clear()
        host.review_queues.update(keep)
        host.file_enrichers.remove(enricher)
    head = client.get("/api/review_list", query_string={"limit": 5000}).get_json()
    assert "hookq" not in head["counts"]
