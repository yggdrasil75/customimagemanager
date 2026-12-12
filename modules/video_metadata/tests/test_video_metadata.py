"""! @file
@brief Video metadata module: .nfo reading, subtitle names and SRT to VTT (pure,
moved here from the movies and tv modules), the service, and the keyword contract
for videos (delegating to the metadata module's sidecar reader / writer, stubbed)."""
from types import SimpleNamespace

import pytest

from modules.video_metadata import images, keywords, nfo, subtitles
from modules.video_metadata import module as vm_module


# -- nfo.py ------------------------------------------------------------------
def test_parse_nfo():
    got = nfo.parse_nfo('<?xml version="1.0" encoding="UTF-8"?>\n<movie><title>Heat</title><year>1995</year>'
                        '<plot>Cops and robbers.</plot><genre>Crime</genre><genre>Drama</genre>'
                        '<sorttitle>heat</sorttitle></movie>\nhttps://www.imdb.com/title/tt0113277/')
    assert got["root"] == "movie" and got["title"] == "Heat" and got["year"] == 1995
    assert got["plot"] == "Cops and robbers." and got["genres"] == ["Crime", "Drama"] and got["sorttitle"] == "heat"
    # the year falls back to the premiere date; an episode nfo carries season / episode
    ep = nfo.parse_nfo("<episodedetails><title>Pilot</title><season>1</season><episode>1</episode>"
                       "<aired>2001-05-01</aired></episodedetails><episodedetails><title>Two</title></episodedetails>")
    assert (ep["root"], ep["title"], ep["season"], ep["episode"], ep["year"]) == ("episodedetails", "Pilot", 1, 1, 2001)
    # malformed XML: the tag scan still reads the fields
    bad = nfo.parse_nfo("<movie><title>Bad & broken</title><year>2000</year><genre>Horror</genre></movie>")
    assert bad["title"] == "Bad & broken" and bad["year"] == 2000 and bad["genres"] == ["Horror"]
    assert nfo.parse_nfo("") == {} and nfo.parse_nfo("just text") == {}
    assert nfo.parse_nfo("<tvshow><title>X</title></tvshow>", roots=("movie",)) == {}


def test_parse_nfo_show_and_episode():
    show = nfo.parse_nfo("<tvshow><title>The Show</title><year>2001</year><plot>About.</plot>"
                         "<genre>Drama</genre><genre>Comedy</genre></tvshow>", roots=("tvshow",))
    assert (show["title"], show["year"], show["plot"], show["genres"]) == ("The Show", 2001, "About.", ["Drama", "Comedy"])
    ep = nfo.parse_nfo('<?xml version="1.0"?><episodedetails><title>Pilot</title><season>1</season>'
                       '<episode>1</episode><plot>It starts.</plot><aired>2001-05-01</aired></episodedetails>',
                       roots=("episodedetails",))
    assert (ep["title"], ep["season"], ep["episode"], ep["plot"], ep["aired"]) == ("Pilot", 1, 1, "It starts.", "2001-05-01")
    assert nfo.parse_nfo("<movie><title>x</title></movie>", roots=("tvshow",)) == {}
    assert nfo.parse_nfo("<movie><rating>7.5</rating></movie>")["rating"] == 7.5


# -- subtitles.py ------------------------------------------------------------
def test_parse_subtitle():
    assert subtitles.parse_subtitle("Heat (1995).en.forced.srt", "Heat (1995)") == \
        {"file": "Heat (1995).en.forced.srt", "lang": "en", "forced": True, "sdh": False}
    assert subtitles.parse_subtitle("Heat (1995).eng.sdh.srt", "Heat (1995)")["sdh"] is True
    assert subtitles.parse_subtitle("Heat (1995).srt", "Heat (1995)")["lang"] == ""
    assert subtitles.parse_subtitle("Heat (1995)-trailer.en.srt", "Heat (1995)") is None
    assert subtitles.parse_subtitle("Heat (1995).nfo", "Heat (1995)") is None


def test_find_subtitles():
    names = ["Heat (1995).mkv", "poster.jpg", "fanart.jxl", "Heat (1995).nfo", "Heat (1995).en.srt",
             "Heat (1995).en.forced.srt", "Heat (1995).srt", "Heat (1995)-trailer.en.srt", "notes.txt"]
    subs = subtitles.find_subtitles(names, "Heat (1995)")
    assert [s["file"] for s in subs] == ["Heat (1995).en.forced.srt", "Heat (1995).en.srt", "Heat (1995).srt"]
    assert subs[0] == {"file": "Heat (1995).en.forced.srt", "lang": "en", "forced": True, "sdh": False}
    assert subs[2]["lang"] == ""
    ep = subtitles.find_subtitles(["Show - s01e01 - Pilot.mkv", "Show - s01e01 - Pilot.nfo",
                                   "Show - s01e01 - Pilot.en.srt", "Show - s01e01 - Pilot-thumb.jpg",
                                   "Show - s01e02 - Two.en.srt"], "Show - s01e01 - Pilot")
    assert [s["file"] for s in ep] == ["Show - s01e01 - Pilot.en.srt"]


def test_srt_to_vtt():
    vtt = subtitles.srt_to_vtt("1\r\n00:00:01,000 --> 00:00:02,500\r\nHi\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\nThere\r\n")
    assert vtt.startswith("WEBVTT\n\n00:00:01.000 --> 00:00:02.500\nHi\n\n00:00:03.000")
    assert subtitles.srt_to_vtt("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nx").startswith("WEBVTT")
    assert subtitles.srt_to_vtt("1\n00:00:01,000 --> 00:00:02,000\nHi\n").startswith("WEBVTT\n\n00:00:01.000")


# -- keywords.py: the contract, with a stub metadata service -----------------
class _StubSidecar:
    """! @brief Records read_sidecar / write_sidecar calls and answers in the contract shapes."""

    def __init__(self):
        self.calls = []
        self.data = {"tree": [{"path": ["general", "cat"], "applied": True}], "has_tree": True,
                     "keywords": ["cat", "?dog"], "hierarchies": [["a", "b"]]}

    def read_sidecar(self, rel):
        self.calls.append(("read", rel))
        return self.data

    def write_sidecar(self, rel, tree=None, keywords=None, hierarchies=None):
        self.calls.append(("write", rel, tree, keywords, hierarchies))
        return {"success": True, "changed": True}


def _stub_host(sidecar):
    services = {"metadata": SimpleNamespace(keywords=sidecar) if sidecar is not None else None}
    return SimpleNamespace(get_service=services.get,
                           media=SimpleNamespace(is_video=lambda p: p.lower().endswith((".mkv", ".mp4"))),
                           core=SimpleNamespace(t=lambda key, lang=None, **kw: key))


def test_keywords_applies_to_videos_only():
    kw = keywords.make(_stub_host(_StubSidecar()))
    assert kw.applies("movies/Heat (1995)/Heat (1995).mkv") and kw.applies("/abs/clip.MP4")
    assert not kw.applies("a.jpg") and not kw.applies("song.flac") and not kw.applies("")


def test_keywords_read_and_write_delegate_to_the_sidecar_verbatim():
    side = _StubSidecar()
    kw = keywords.make(_stub_host(side))
    got = kw.read("v/clip.mkv")
    assert got == side.data and got["keywords"] == ["cat", "?dog"]       # "?" kept verbatim
    tree = [{"path": ["general"], "applied": False}, {"path": ["general", "x"], "applied": False}]
    assert kw.write("v/clip.mkv", tree=tree, keywords=["?x"]) == {"success": True, "changed": True}
    assert side.calls[-1] == ("write", "v/clip.mkv", tree, ["?x"], None)
    assert kw.write("v/clip.mkv", hierarchies=[]) == {"success": True, "changed": True}
    assert side.calls[-1] == ("write", "v/clip.mkv", None, None, [])
    # nothing to change: no write at all
    n = len(side.calls)
    assert kw.write("v/clip.mkv") == {"success": True, "changed": False} and len(side.calls) == n


def test_keywords_without_the_metadata_sidecar_api():
    kw = keywords.make(_stub_host(None))
    assert kw.read("v/clip.mkv") == {"tree": [], "has_tree": False, "keywords": [], "hierarchies": []}
    r = kw.write("v/clip.mkv", keywords=["a"])
    assert r["success"] is False and r["changed"] is False and r["error"]


# -- the module --------------------------------------------------------------
def test_service_is_published(host):
    vm = host.get_service("video_metadata")
    assert vm is not None
    for name in ("parse_nfo", "parse_subtitle", "find_subtitles", "srt_to_vtt"):
        assert callable(getattr(vm, name))
    assert ".srt" in vm.SUBTITLE_EXTS
    kw = vm.keywords
    assert kw.applies("movies/x.mkv") and not kw.applies("photos/x.jpg")


# -- nfo.py: the full parse and build_nfo ------------------------------------------
_KODI = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<movie>
  <title>Heat</title><originaltitle>Heat</originaltitle><tagline>A Los Angeles crime saga</tagline>
  <runtime>170 min</runtime><mpaa>Rated R</mpaa><premiered>1995-12-15</premiered>
  <ratings><rating name="imdb" default="true" max="10"><value>8.3</value><votes>700000</votes></rating></ratings>
  <thumb aspect="poster">https://img/poster.jpg</thumb><thumb aspect="banner">https://img/banner.jpg</thumb>
  <uniqueid type="imdb" default="true">tt0113277</uniqueid><uniqueid type="tmdb">949</uniqueid>
  <studio>Warner Bros.</studio><studio>Regency</studio><country>United States</country>
  <director>Michael Mann</director><credits>Michael Mann</credits>
  <actor><name>Al Pacino</name><role>Vincent Hanna</role><order>0</order><thumb>https://img/al.jpg</thumb></actor>
  <actor><name>Robert De Niro</name><role>Neil McCauley</role><order>1</order></actor>
  <lockdata>true</lockdata>
</movie>"""


def test_parse_nfo_reads_cast_crew_and_ids():
    got = nfo.parse_nfo(_KODI)
    assert got["rating"] == 8.3 and got["runtime"] == 170 and got["mpaa"] == "Rated R"
    assert got["tagline"] == "A Los Angeles crime saga" and got["premiered"] == "1995-12-15"
    assert got["studios"] == ["Warner Bros.", "Regency"] and got["countries"] == ["United States"]
    assert got["directors"] == ["Michael Mann"] and got["writers"] == ["Michael Mann"]
    assert got["actors"][0] == {"name": "Al Pacino", "role": "Vincent Hanna", "order": 0, "thumb": "https://img/al.jpg"}
    assert got["actors"][1]["name"] == "Robert De Niro" and got["thumb"] == "https://img/poster.jpg"
    assert got["ids"] == {"imdb": "tt0113277", "tmdb": "949"} and got["lockdata"] is True
    # older scrapers: <id> / <imdbid>, no lockdata
    old = nfo.parse_nfo("<movie><title>X</title><id>tt0000001</id><tmdbid>5</tmdbid></movie>")
    assert old["ids"] == {"imdb": "tt0000001", "tmdb": "5"} and old["lockdata"] is False
    assert nfo.parse_nfo("<tvshow><title>S</title><id>81189</id><status>Ended</status></tvshow>")["ids"] == {"tvdb": "81189"}
    # the tag scan still gives every key (an IMDb id from the text)
    bad = nfo.parse_nfo("<movie><title>A & B</title><tagline>t</tagline></movie>\nhttps://www.imdb.com/title/tt0113277/")
    assert bad["tagline"] == "t" and bad["ids"] == {"imdb": "tt0113277"} and bad["actors"] == []


def test_build_nfo_roundtrips_a_movie():
    fields = {"title": "Heat", "originaltitle": "Heat", "year": 1995, "plot": "Cops & robbers <LA>.",
              "tagline": "t", "genres": ["Crime", "Drama"], "runtime": 170, "rating": 8.3, "mpaa": "R",
              "premiered": "1995-12-15", "studios": ["Warner Bros."], "directors": ["Michael Mann"],
              "writers": ["Michael Mann"], "countries": ["United States"],
              "actors": [{"name": "Al Pacino", "role": "Vincent Hanna", "thumb": "https://img/al.jpg"}, "Val Kilmer"],
              "ids": {"imdb": "tt0113277", "tmdb": 949}, "poster": "https://img/p.jpg", "fanart": "https://img/f.jpg",
              "lockdata": True}
    text = nfo.build_nfo("movie", fields)
    assert text.startswith("<?xml") and "<uniqueid type=\"tmdb\" default=\"true\">949</uniqueid>" in text
    assert "Cops &amp; robbers &lt;LA&gt;." in text and '<thumb aspect="fanart">' in text
    got = nfo.parse_nfo(text)
    for k in ("title", "year", "plot", "genres", "runtime", "rating", "mpaa", "premiered", "studios",
              "directors", "writers", "countries"):
        assert got[k] == fields[k], k
    assert [a["name"] for a in got["actors"]] == ["Al Pacino", "Val Kilmer"] and got["actors"][1]["order"] == 1
    assert got["ids"] == {"imdb": "tt0113277", "tmdb": "949"} and got["lockdata"] is True
    assert "<lockdata>" not in nfo.build_nfo("movie", {"title": "X"})


def test_build_nfo_show_and_episode():
    show = nfo.parse_nfo(nfo.build_nfo("tvshow", {"title": "Dark Matter", "year": 2015, "status": "Ended",
                                                  "ids": {"tvdb": "292174", "imdb": "tt4159076"}}))
    assert show["root"] == "tvshow" and show["status"] == "Ended" and show["ids"]["tvdb"] == "292174"
    ep_text = nfo.build_nfo("episodedetails", {"title": "Dark Matter", "episode_title": "Episode One",
                                               "episode_plot": "They wake up.", "season": 1, "episode": 1,
                                               "aired": "2015-06-12", "directors": ["T. J. Scott"],
                                               "guests": [{"name": "Guest", "role": "Someone"}]})
    ep = nfo.parse_nfo(ep_text)
    assert (ep["root"], ep["title"], ep["plot"], ep["season"], ep["episode"], ep["aired"]) == \
        ("episodedetails", "Episode One", "They wake up.", 1, 1, "2015-06-12")
    assert ep["actors"][0]["name"] == "Guest" and ep["directors"] == ["T. J. Scott"]
    assert "<year>" not in ep_text and "<premiered>" not in ep_text


def test_build_nfo_refuses_an_unknown_root():
    with pytest.raises(ValueError):
        nfo.build_nfo("song", {})


# -- images.py ---------------------------------------------------------------------
class _Resp:
    def __init__(self, data):
        self.data = data

    def read(self, n=-1):
        return self.data if n < 0 else self.data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_download_image_is_atomic_and_only_keeps_pictures(tmp_path, monkeypatch):
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 64
    monkeypatch.setattr(images, "opener", lambda req, timeout=30: _Resp(jpeg))
    dest = tmp_path / "Heat (1995)" / "poster.jpg"
    assert images.download_image("https://img/p.jpg", str(dest)) is True
    assert dest.read_bytes() == jpeg and [p.name for p in dest.parent.iterdir()] == ["poster.jpg"]
    monkeypatch.setattr(images, "opener", lambda req, timeout=30: _Resp(b"<html>not found</html>"))
    assert images.download_image("https://img/p.jpg", str(dest)) is False
    assert dest.read_bytes() == jpeg                     # untouched
    assert images.download_image("file:///etc/passwd", str(dest)) is False

    def boom(req, timeout=30):
        raise OSError("down")
    monkeypatch.setattr(images, "opener", boom)
    assert images.download_image("https://img/p.jpg", str(tmp_path / "x.jpg")) is False
    assert images.looks_like_image(b"RIFF\x00\x00\x00\x00WEBPVP8 ") and not images.looks_like_image(b"RIFF\x00\x00\x00\x00WAVE")
    assert images.looks_like_image(b"\x89PNG\r\n\x1a\n")


def test_service_publishes_the_writers():
    svc = vm_module.make_service(SimpleNamespace(get_service=lambda n: None))
    assert svc.build_nfo is nfo.build_nfo and svc.download_image is images.download_image
    assert svc.looks_like_image is images.looks_like_image and svc.MAX_IMAGE_BYTES == images.MAX_BYTES
