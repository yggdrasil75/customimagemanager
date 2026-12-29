"""! @file
@brief What a request is for (client_use.py): somebody at work pauses the jobs, a page left open
does not; a video goes before music and uploads, bulk uploads after them."""
import io

import numpy as np
import pytest
from PIL import Image

from modules.threading import client_use

WEB = {"User-Agent": "Mozilla/5.0"}


@pytest.fixture
def held(app, monkeypatch):
    """! @brief held() -> the priorities the last request held the jobs at."""
    got = []
    monkeypatch.setattr(app, "_clients", client_use.Requests(lambda p=0, *a: got.append(p), app.mt.kind))

    def read():
        out = sorted(set(got))
        got.clear()
        return out
    return read


@pytest.fixture
def visitor(app):
    """! @brief A client without cookies of its own."""
    return app.app.test_client()


@pytest.mark.parametrize("headers,want", [({}, 2), ({"X-Upload-Count": "99"}, 2), ({"X-Upload-Count": "100"}, 4)])
def test_upload_priority_of_the_web_page_and_by_count(headers, want):
    assert client_use.upload_priority({**WEB, **headers}) == want


def test_a_script_that_gives_no_count_is_bulk():
    assert client_use.upload_priority({"User-Agent": "Python-urllib/3.12"}) == 4


def test_only_a_page_in_use_holds_up_the_jobs(visitor, held):
    visitor.get("/api/list?page=0")
    assert held() == []
    visitor.set_cookie("cim_active", "1")
    visitor.get("/api/list?page=0")
    assert held() == [0]
    visitor.get("/api/list?page=1")
    assert held() == [0]


def test_a_page_refreshing_itself_is_not_use(visitor, held):
    visitor.set_cookie("cim_active", "1")
    visitor.get("/api/list?page=0&t=1")
    held()
    visitor.get("/api/list?page=0&t=22")
    visitor.get("/api/state")
    assert held() == []


def test_a_video_is_1_and_music_2(visitor, held):
    visitor.set_cookie("cim_active", "1")
    visitor.get("/api/file/none.mp4", headers={"Range": "bytes=0-"})
    assert held() == [1]
    visitor.get("/api/music/stream/none.mp3", headers={"Range": "bytes=0-"})
    assert held() == [2]


def test_a_playing_video_holds_with_the_polls(visitor, held):
    visitor.set_cookie("cim_video", "1")
    visitor.get("/api/state")
    assert held() == [1]


def test_the_desktop_and_phone_say_it_in_a_header(visitor, held):
    visitor.get("/api/list?page=3", headers={client_use.HEADER: "idle"})
    assert held() == []
    visitor.get("/api/list?page=3", headers={client_use.HEADER: "active"})
    assert held() == [0]


def test_an_idle_page_is_no_activity(app, visitor, monkeypatch):
    monkeypatch.setattr(app, "_last_activity", 0.0)
    monkeypatch.setattr(app.thread_manager.MANAGER, "_last_hold", 0.0)
    visitor.get("/api/list?page=4")
    assert app._activity() == 0
    visitor.get("/api/list?page=4", headers={client_use.HEADER: "active"})
    assert app._activity() > 0
    app.thread_manager.MANAGER._holds.clear()


@pytest.mark.parametrize("headers,bulk", [(WEB, 0), ({"X-Upload-Count": "5"}, 0), ({"X-Upload-Count": "500"}, 1), ({}, 1)])
def test_uploads_queue_by_their_run(app, visitor, monkeypatch, headers, bulk):
    monkeypatch.setattr(app, "_upload_workers_wake", lambda: None)
    b = io.BytesIO()
    Image.fromarray(np.full((8, 8, 3), 90 + bulk, "uint8")).save(b, "PNG")
    name = "use_%d_%d.png" % (bulk, len(headers))
    r = visitor.post("/api/upload", data={"file": (io.BytesIO(b.getvalue()), name), "mode": "spool"}, headers=headers)
    assert r.status_code == 202, r.get_data(as_text=True)
    with app.app.app_context():
        db = app._db()
        row = db.execute("SELECT id, bulk FROM upload_queue WHERE id=?", (r.get_json()["queue_id"],)).fetchone()
        db.execute("DELETE FROM upload_queue WHERE id=?", (row["id"],))
        db.commit()
    assert row["bulk"] == bulk


def test_an_upload_queues_while_something_more_urgent_runs(app, visitor, monkeypatch):
    monkeypatch.setattr(app, "_upload_workers_wake", lambda: None)
    monkeypatch.setattr(app.thread_manager, "would_wait", lambda name, prio: prio == 4)
    b = io.BytesIO()
    Image.fromarray(np.random.default_rng(5).integers(0, 255, (32, 32, 3), "uint8")).save(b, "PNG")

    def send(name, headers):
        return visitor.post("/api/upload", data={"file": (io.BytesIO(b.getvalue()), name)}, headers=headers)
    r = send("use_later.png", {"X-Upload-Count": "500"})
    assert r.status_code == 202
    with app.app.app_context():
        app._db().execute("DELETE FROM upload_queue WHERE id=?", (r.get_json()["queue_id"],))
        app._db().commit()
    assert send("use_now.png", WEB).status_code == 200


def test_the_cli_sends_its_count():
    import upload
    s = upload.Session("http://127.0.0.1:1")
    assert "X-Upload-Count" not in s.headers()
    s.batch = 120
    assert s.headers()["X-Upload-Count"] == "120"


def test_the_desktop_app_says_whether_it_is_used(monkeypatch):
    from desktop.client import Use
    monkeypatch.setattr(Use, "last", -1e9)
    assert Use.headers() == {client_use.HEADER: "idle"}
    Use.touch()
    assert Use.headers() == {client_use.HEADER: "active"}


def test_the_kobold_tab_left_open_holds_up_nothing(visitor, held, host):
    if not host.core.module_loaded("kobold"):
        pytest.skip("kobold module off")
    visitor.set_cookie("cim_active", "1")
    visitor.get("/api/kobold/status")
    assert held() == []
