"""! @file
@brief Radio flow: tracks are joined end to start. Each track is embedded three ways -
its first, middle and last 20 s of sound, the silence at either end cut away - and a
round is ordered so each track's ending leads into the next one's opening."""
import os
import shutil
import subprocess

import numpy as np
import pytest

from modules.music import music_lib as ml

pytestmark = pytest.mark.skipif(not ml.HAVE_LIBROSA, reason="librosa not installed")


def _wav(path, lead_s, tone_s, tail_s, sr=22050, freq=440.0):
    import soundfile
    t = np.arange(int(sr * tone_s)) / sr
    y = np.concatenate([np.zeros(int(sr * lead_s)), 0.5 * np.sin(2 * np.pi * freq * t),
                        np.zeros(int(sr * tail_s))]).astype(np.float32)
    soundfile.write(path, y, sr)


def test_bounds_cut_the_silence_at_both_ends(tmp_path):
    p = str(tmp_path / "padded.wav")
    _wav(p, 7.0, 120.0, 12.0)
    start, end, total = ml.audio_bounds(p)
    assert abs(start - 7.0) < 0.3 and abs(end - 127.0) < 0.3 and abs(total - 139.0) < 0.1
    spans = ml.segment_spans((start, end, total))
    assert spans["intro"][0] == start and abs(spans["outro"][0] + spans["outro"][1] - end) < 1e-6
    assert all(abs(d - 20.0) < 1e-6 for _o, d in spans.values())
    # a track shorter than a segment gives its whole sound to all three
    short = ml.segment_spans((1.0, 9.0, 10.0))
    assert set(short.values()) == {(1.0, 8.0)}


def test_all_silence_has_no_bounds(tmp_path):
    p = str(tmp_path / "quiet.wav")
    _wav(p, 5.0, 0.0, 5.0)
    assert ml.audio_bounds(p) is None


def test_route_follows_the_joins():
    """Tracks whose ending matches another's opening are played in that order, though
    their overall sound (middles) says nothing about it."""
    rng = np.random.default_rng(3)
    n, dim = 40, 24
    mids = [rng.normal(size=dim) * 0.05 + 1.0 for _ in range(n)]       # one style: middles alike
    links = [rng.normal(size=dim) for _ in range(n + 1)]               # the hidden chain
    intros = [links[i] for i in range(n)]
    outros = [links[i + 1] for i in range(n)]
    paths = [f"t{i}" for i in range(n)]
    perm = rng.permutation(n)
    order = ml.route_transitions([paths[i] for i in perm], [mids[i] for i in perm],
                                 [intros[i] for i in perm], [outros[i] for i in perm],
                                 start_vec=links[0], zscore=False, seed=1)
    idx = [int(p[1:]) for p in order]
    assert sorted(idx) == list(range(n)), "every track once"
    follows = sum(1 for a, b in zip(idx, idx[1:]) if b == a + 1)
    assert idx[0] == 0, "the round starts at the track that follows the last ending"
    assert follows >= n - 3, f"only {follows} of {n - 1} joins followed: {idx}"


def test_tracks_without_segments_fall_back_to_their_middle():
    rng = np.random.default_rng(5)
    mids = [rng.normal(size=8) for _ in range(6)]
    order = ml.route_transitions([f"p{i}" for i in range(6)], mids, [None] * 6, [None] * 6, seed=2)
    assert sorted(order) == [f"p{i}" for i in range(6)]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_segments_are_embedded_and_drive_the_round(app, host, client, fake_model):
    """Embedding a track stores its three segment vectors (through the picked model, from
    clips of the sound); the radio then routes by them."""
    import soundfile
    seen = []

    def fn(path, *a, **k):
        y, sr = soundfile.read(path) if path.endswith(".wav") else (None, None)
        seen.append((os.path.basename(path), None if y is None else round(len(y) / sr, 1)))
        return np.random.default_rng(abs(hash(path)) % (1 << 31)).normal(size=16).astype(np.float32)
    fn.space = "test-seg"
    fake_model("embed.audio", fn)
    rels = []
    for i in range(3):
        rel = f"music/Flow/Album/t{i}.mp3"
        ap = os.path.join(app.MEDIA_DIR, rel)
        os.makedirs(os.path.dirname(ap), exist_ok=True)
        # 3 s of silence, 70 s of tone, 4 s of silence
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"sine=frequency={300 + 100 * i}:duration=70", "-af",
                        "adelay=3000|3000,apad=pad_dur=4", ap], check=True)
        app._index_file(rel, force=True)
        rels.append(rel)
    try:
        svc = host.get_service("music")
        db = app.module_host.db()
        for rel in rels:
            db.execute("UPDATE music SET emb=NULL WHERE rel_path=?", (rel,))
        db.commit()
        # the background pass over what is missing
        sweep = app.module_host.background_sweeps["music.pipeline"]
        for rel in sweep["pending"](db, 50):
            sweep["run"](rel, os.path.join(app.MEDIA_DIR, rel), None)
        rows = {r_["rel_path"]: r_ for r_ in db.execute("SELECT * FROM music_segments WHERE sig='test-seg'")}
        assert set(rels) <= set(rows)
        for rel in rels:
            row = rows[rel]
            assert abs(row["start_s"] - 3.0) < 0.4 and abs(row["end_s"] - 73.0) < 0.6, dict(row)
            assert all(row[n] is not None for n in ("intro", "middle", "outro"))
        clips = [s for s in seen if s[0] in ("intro.wav", "middle.wav", "outro.wav")]
        assert clips and all(abs(d - 20.0) < 0.2 for _n, d in clips)
        assert not sweep["pending"](db, 50), "nothing left to embed"
        songs, info, err = svc["radio_round"]()
        assert not err and info["joined"] >= 3
        # the sweep's last track ended the library run: the clusters were made again
        assert db.execute("SELECT COUNT(*) FROM music_clusters").fetchone()[0] >= 1
        assert db.execute("SELECT COUNT(*) FROM music WHERE rel_path LIKE 'music/Flow/%' "
                          "AND cluster IS NOT NULL AND cluster>=0").fetchone()[0] == 3
        # every new round is saved as a playlist; only the newest saved rounds are kept
        host.set_config("music_radio_keep_playlists", 2)
        made = []
        for _ in range(3):
            j = client.post("/api/music/radio/next", json={}).get_json()
            assert j["success"], j
            made.append(j["info"]["playlist"])
            assert made[-1]["name"].startswith("Radio ")
        lists = {p_["id"]: p_ for p_ in client.get("/api/music/playlists").get_json()["playlists"]}
        assert made[0]["id"] not in lists and made[1]["id"] in lists and made[2]["id"] in lists
        assert lists[made[2]["id"]]["radio"] and lists[made[2]["id"]]["count"] == len(j["songs"])
        # renamed: the listener's own, never pruned
        assert client.post("/api/music/playlists/save", json={"id": made[1]["id"], "name": "Keeper"}).get_json()["success"]
        for _ in range(2):
            client.post("/api/music/radio/next", json={})
        lists = {p_["id"]: p_ for p_ in client.get("/api/music/playlists").get_json()["playlists"]}
        assert made[1]["id"] in lists and not lists[made[1]["id"]]["radio"]
        assert sum(1 for p_ in lists.values() if p_["radio"]) == 2
        host.set_config("music_radio_keep_playlists", 0)
        assert client.post("/api/music/radio/next", json={}).get_json()["info"]["playlist"] is None
    finally:
        host.set_config("music_radio_keep_playlists", 10)
        db = app.module_host.db()
        db.execute("DELETE FROM music_playlist_items")
        db.execute("DELETE FROM music_playlists")
        db.commit()
        for rel in rels:
            host.emit("file.deleted", rel_path=rel)
        db = app.module_host.db()
        db.execute("DELETE FROM music_radio"); db.commit()
        shutil.rmtree(os.path.join(app.MEDIA_DIR, "music"), ignore_errors=True)