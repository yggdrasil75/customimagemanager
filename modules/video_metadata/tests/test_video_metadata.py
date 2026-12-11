"""! @file
@brief Video metadata module: .nfo reading, subtitle names and SRT to VTT (pure,
moved here from the movies and tv modules), the service, and the keyword contract
for videos (delegating to the metadata module's sidecar reader / writer, stubbed)."""
from types import SimpleNamespace

from modules.video_metadata import keywords, nfo, subtitles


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
