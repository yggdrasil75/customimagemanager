"""! @file
@brief AcoustID: reading a lookup reply into matches, picking the release a song is on,
the fields a match gives, the lookup's form body, and the service's status / lookup
with the HTTP call stubbed (no network)."""
import urllib.parse

import pytest

from modules.metasrc_acoustid import acoustid_core as core
from modules.metasrc_acoustid import module as mod

REPLY = {"status": "ok", "results": [
    {"id": "aid-1", "score": 0.97, "recordings": [{
        "id": "rec-1", "title": "Dark Matter", "duration": 241,
        "artists": [{"id": "art-1", "name": "Band", "joinphrase": " feat. "},
                    {"id": "art-2", "name": "Guest"}],
        "releasegroups": [
            {"id": "rg-best", "title": "Greatest Hits", "type": "Album", "secondarytypes": ["Compilation"],
             "releases": [{"id": "rel-best", "title": "Greatest Hits", "date": {"year": 2010},
                           "medium_count": 1, "mediums": [{"position": 1, "track_count": 20,
                                                           "tracks": [{"position": 7}]}]}]},
            {"id": "rg-studio", "title": "Night Sky", "type": "Album",
             "artists": [{"id": "art-1", "name": "Band"}],
             "releases": [{"id": "rel-2", "title": "Night Sky", "date": {"year": 2003, "month": 5, "day": 2},
                           "country": "GB", "medium_count": 2,
                           "mediums": [{"position": 2, "track_count": 11, "tracks": [{"position": 3}]}]},
                          {"id": "rel-1", "title": "Night Sky", "date": {"year": 2001},
                           "mediums": [{"position": 1, "track_count": 11, "tracks": [{"position": 3}]}]}]}]}]},
    {"id": "aid-2", "score": 0.4, "recordings": [{"id": "rec-1", "title": "Dark Matter"},
                                                {"id": "rec-2", "title": "Other"}]}]}


def test_parse_lookup_best_first_one_per_recording():
    m = core.parse_lookup(REPLY)
    assert [x["recording_id"] for x in m] == ["rec-1", "rec-2"]
    first = m[0]
    assert first["score"] == 0.97 and first["acoustid"] == "aid-1"
    assert first["artist"] == "Band feat. Guest" and first["artist_ids"] == ["art-1", "art-2"]
    rel = {r["id"]: r for r in first["releases"]}
    assert rel["rel-2"]["date"] == "2003-05-02" and rel["rel-2"]["disc"] == 2 and rel["rel-2"]["track"] == 3
    assert rel["rel-2"]["albumartist"] == "Band" and rel["rel-best"]["secondary_types"] == ["Compilation"]


def test_parse_lookup_error_reply_raises():
    with pytest.raises(RuntimeError, match="invalid API key"):
        core.parse_lookup({"status": "error", "error": {"message": "invalid API key"}})
    assert core.parse_lookup(None) == []


def test_pick_release_prefers_the_tagged_album_then_the_earliest_studio_album():
    m = core.parse_lookup(REPLY)[0]
    assert core.pick_release(m, album="night sky!")["id"] == "rel-1"          # earliest of that name
    assert core.pick_release(m, album="Night Sky", year="2003")["id"] == "rel-2"
    assert core.pick_release(m)["id"] == "rel-1"                               # no compilation
    assert core.pick_release({"releases": []}) is None


def test_match_fields():
    m = core.parse_lookup(REPLY)[0]
    f = core.match_fields(m, core.pick_release(m))
    assert f["title"] == "Dark Matter" and f["album"] == "Night Sky" and f["year"] == "2001"
    assert f["track"] == 3 and f["musicbrainz_recordingid"] == "rec-1" and f["musicbrainz_albumid"] == "rel-1"
    assert f["musicbrainz_releasegroupid"] == "rg-studio" and f["acoustid_id"] == "aid-1"


def test_lookup_body_is_a_form():
    q = urllib.parse.parse_qs(core.lookup_body("KEY", 240.6, "AQAA").decode())
    assert q["client"] == ["KEY"] and q["duration"] == ["241"] and q["fingerprint"] == ["AQAA"]
    assert "recordings" in q["meta"][0]


class _Host:
    def __init__(self, key):
        self.config = {"metasrc_acoustid_key": key}


class _Reg:
    def __init__(self):
        self.calls = []

    def http_json(self, url, params=None, headers=None, timeout=12, data=None, method=None):
        self.calls.append((url, data, headers))
        return REPLY


def test_service_status_and_lookup(monkeypatch):
    reg = _Reg()
    svc = mod.Service(_Host(""), reg)
    monkeypatch.setattr(core, "fpcalc_path", lambda: None)
    monkeypatch.setattr(svc, "_pyacoustid_ok", lambda: False)
    assert not svc.status()["ok"] and "fingerprinter" in svc.status()["reason"]
    monkeypatch.setattr(core, "fpcalc_path", lambda: "/usr/bin/fpcalc")
    assert not svc.status()["ok"] and "key" in svc.status()["reason"]
    svc.host.config["metasrc_acoustid_key"] = "K"
    assert svc.status()["ok"]
    monkeypatch.setattr(core, "fingerprint_fpcalc", lambda p: (200.0, "FP"))
    got = svc.identify("/x.flac")
    assert got[0]["recording_id"] == "rec-1"
    url, data, headers = reg.calls[0]
    assert url == core.LOOKUP_URL and b"client=K" in data
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"
