"""! @file
@brief MusicBrainz by id: credits from a recording (performers, producers, the work's
composers / lyricists), the track's place on a release, an artist's Wikidata link, the
Wikidata picture and Wikipedia summary, and the combined fields - HTTP stubbed."""
from modules.metasrc_musicbrainz_detail import mb_core
from modules.metasrc_musicbrainz_detail import module as mod

REC = {"id": "rec", "title": "Song", "length": 241500, "first-release-date": "2001-03-04",
       "isrcs": ["GBAAA0100001"],
       "artist-credit": [{"name": "Band", "joinphrase": " & ", "artist": {"id": "a1", "name": "Band"}},
                         {"name": "Guest", "artist": {"id": "a2", "name": "Guest"}}],
       "genres": [{"name": "rock", "count": 3}, {"name": "pop", "count": 5}],
       "releases": [{"id": "rel"}],
       "relations": [
           {"type": "vocal", "target-type": "artist", "attributes": ["lead vocals"], "artist": {"name": "Ann"}},
           {"type": "instrument", "target-type": "artist", "attributes": [], "artist": {"name": "Bob"}},
           {"type": "producer", "target-type": "artist", "artist": {"name": "Pro"}},
           {"type": "performance", "target-type": "work", "work": {"id": "w1", "relations": [
               {"type": "composer", "artist": {"name": "Cee"}},
               {"type": "lyricist", "artist": {"name": "Dee"}},
               {"type": "composer", "artist": {"name": "Cee"}}]}}]}
REL = {"id": "rel", "title": "Album", "date": "2001-03-04", "country": "US", "status": "Official",
       "artist-credit": [{"name": "Band", "artist": {"id": "a1"}}],
       "label-info": [{"catalog-number": "CAT1", "label": {"name": "Label"}}],
       "release-group": {"id": "rg", "primary-type": "Album", "first-release-date": "2001"},
       "media": [{"position": 1, "track-count": 10, "tracks": [{"position": 1, "recording": {"id": "x"}}]},
                 {"position": 2, "track-count": 9, "tracks": [{"position": 4, "recording": {"id": "rec"}}]}]}
ART = {"name": "Band", "sort-name": "Band, The", "type": "Group", "country": "GB",
       "life-span": {"begin": "1990"}, "genres": [{"name": "rock", "count": 1}],
       "relations": [{"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q42"}}]}
WD = {"entities": {"Q42": {"sitelinks": {"enwiki": {"title": "Band (band)"}},
                           "claims": {"P18": [{"mainsnak": {"datavalue": {"value": "Band live.jpg"}}}]}}}}


def test_parse_recording_credits():
    r = mb_core.parse_recording(REC)
    assert r["artist"] == "Band & Guest" and r["artist_ids"] == ["a1", "a2"] and r["length"] == 241.5
    assert r["genres"] == ["pop", "rock"]
    assert r["performers"] == [{"name": "Ann", "role": "lead vocals"}, {"name": "Bob", "role": "instrument"}]
    assert r["producers"] == [{"name": "Pro", "role": "producer"}]
    assert r["composers"] == ["Cee"] and r["lyricists"] == ["Dee"] and r["work_ids"] == ["w1"]


def test_parse_release_finds_the_track():
    r = mb_core.parse_release(REL, "rec")
    assert (r["track"], r["disc"], r["track_count"], r["disc_count"]) == (4, 2, 9, 2)
    assert r["labels"] == ["Label"] and r["catalog_numbers"] == ["CAT1"] and r["release_group_id"] == "rg"
    assert mb_core.parse_release(REL, "nope")["track"] is None


def test_parse_artist_and_wikidata():
    a = mb_core.parse_artist(ART)
    assert a["wikidata"] == "Q42" and a["sort_name"] == "Band, The" and a["begin"] == "1990"
    w = mb_core.parse_wikidata(WD, "Q42")
    assert w == {"wiki_title": "Band (band)", "wiki_lang": "en", "image": "Band live.jpg"}
    assert mb_core.commons_file_url("Band live.jpg", 500).endswith("/Band_live.jpg?width=500")
    assert mb_core.wikipedia_title("https://de.wikipedia.org/wiki/Die_%C3%84rzte") == ("de", "Die Ärzte")


def _http(url, params=None, **k):
    if "/recording/" in url:
        return REC
    if "/release/" in url:
        return REL
    if "/artist/" in url:
        return ART
    if "wikidata" in url:
        return WD
    if "wikipedia" in url:
        return {"extract": "A band.", "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/B"}}}
    raise AssertionError(url)


def test_service_fields_and_artist_wiki():
    svc = mod.Service(_http, interval=0)
    f = svc.fields("rec", "rel")
    assert f["title"] == "Song" and f["album"] == "Album" and f["track"] == 4 and f["disc"] == 2
    assert f["composer"] == "Cee" and f["year"] == "2001" and f["tags"] == {"genre": ["pop", "rock"]}
    assert f["extra"]["ids"]["musicbrainz_releasegroupid"] == "rg"
    a = svc.artist("a1", wiki=True)
    assert a["bio"] == "A band." and a["image_url"].startswith("https://commons.wikimedia.org/")
    assert svc.fields("", "") == {}
