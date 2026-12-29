"""! @file
@brief With the library modules off their folders are ordinary ones: a film is a video, a song a
recording, and a book is no file of the library."""
import cimtest

SCRIPT = r'''
import io, json, os, wave
import manager
from cimtest import png_bytes
manager.state["auth"]["enabled"] = False
c = manager.app.test_client()
buf = io.BytesIO()
with wave.open(buf, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\0\0" * 8000)
for rel, data in (("music/a/song.mp3", b"ID3" + b"\0" * 400), ("movies/F (2001)/F (2001).mp4", b"\0" * 64),
                  ("books/b.epub", b"PK"), ("p.png", png_bytes(seed=1))):
    path = os.path.join(manager.MEDIA_DIR, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
manager._build_index_background()
up = c.post("/api/upload", data={"file": (io.BytesIO(buf.getvalue()), "memo.wav"), "mode": "sync"}).get_json()
kinds = {r["rel_path"]: r["media_kind"] for r in manager._db().execute("SELECT rel_path, media_kind FROM files")}
names = [f.get("filename") for f in c.get("/api/list").get_json()["files"]]
print("RESULT " + json.dumps({"kinds": kinds, "names": names, "up": up,
                              "type": c.get("/api/file/music/a/song.mp3").content_type,
                              "meta": c.post("/api/metadata", json={"action": "read", "filename": "music/a/song.mp3"}).get_json()}))
'''


def test_library_folders_are_ordinary_without_their_modules(tmp_path):
    out = cimtest.run_app(SCRIPT, tmp_path / "work", off=("music", "movies", "tv", "books", "comics"))
    memo = out["up"]["filename"]
    assert out["kinds"] == {"music/a/song.mp3": "audio", "movies/F (2001)/F (2001).mp4": "video", "p.png": "image",
                            memo: "audio"}, out
    assert set(out["names"]) == set(out["kinds"])
    assert out["type"].startswith("audio/mpeg")
    assert out["meta"]["success"] and out["meta"]["metadata"]["media_kind"] == "audio"
