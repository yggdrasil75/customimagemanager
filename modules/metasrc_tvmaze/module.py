"""! @file
@brief TVmaze - TV show and episode metadata source (no key).

Registers a "tv" source on the metasrc service. Besides the hub's search / detail it
offers what the tv module's identify pipeline asks a tv source for:
    by_ids(ids) -> [candidate]          {imdb, tvdb} -> the show (TVmaze /lookup/shows)
    episodes(show_id, season) -> [fields]  one season's episodes (episode keys)
    episode_credits(episode_id) -> fields  guests, directors, writers of one episode
A candidate's id is the TVmaze show id, or "<show id>|<season>|<episode>" when the
query named an episode, so detail() returns that episode's fields with the show's.
"""
import re

MANIFEST = {
    "id": "metasrc_tvmaze", "name": "TVmaze (TV)", "version": "1.0.0",
    "description": "TV show and episode metadata from tvmaze.com: titles, years, plot, "
                   "genres, network, cast, posters, episode titles, air dates and guests.",
    "core": False, "requires": ["metasrc"], "pip": [], "assets": [],
}
API = "https://api.tvmaze.com"
_HTML = re.compile(r"<[^>]+>")


def strip_html(text):
    """! @brief TVmaze summaries are HTML: the plain text."""
    return re.sub(r"\s+", " ", _HTML.sub(" ", text or "")).strip()


def _image(obj):
    """! @brief The largest image URL of a TVmaze image object, or ""."""
    img = (obj or {}).get("image") or {}
    return img.get("original") or img.get("medium") or ""


def _year(date):
    """! @brief The year of a "YYYY-MM-DD" date as an int, or None."""
    return int(date[:4]) if date and date[:4].isdigit() else None


def _ids(show):
    """! @brief The external ids of a TVmaze show: {tvmaze, imdb?, tvdb?}."""
    ext = show.get("externals") or {}
    ids = {"tvmaze": str(show["id"])} if show.get("id") is not None else {}
    if ext.get("imdb"):
        ids["imdb"] = str(ext["imdb"])
    if ext.get("thetvdb"):
        ids["tvdb"] = str(ext["thetvdb"])
    return ids


def show_fields(show):
    """! @brief A TVmaze show (with optional _embedded cast / akas / seasons) as the
    metasrc "tv" kind's show fields."""
    emb = show.get("_embedded") or {}
    net = (show.get("network") or show.get("webChannel") or {}).get("name")
    actors = [{"name": (c.get("person") or {}).get("name", ""),
               "role": (c.get("character") or {}).get("name", ""), "order": i,
               "thumb": _image(c.get("person"))}
              for i, c in enumerate(emb.get("cast") or []) if (c.get("person") or {}).get("name")]
    seasons = {s["number"]: _image(s) for s in emb.get("seasons") or []
               if s.get("number") is not None and _image(s)}
    genres = list(show.get("genres") or [])
    out = {"title": show.get("name", ""), "year": _year(show.get("premiered")),
           "premiered": show.get("premiered") or "", "plot": strip_html(show.get("summary")),
           "genres": genres, "studios": [net] if net else [], "status": show.get("status") or "",
           "rating": (show.get("rating") or {}).get("average"), "runtime": show.get("runtime"),
           "ids": _ids(show), "poster": _image(show),
           "aka": [a.get("name") for a in emb.get("akas") or [] if a.get("name")],
           "tags": {"genre": genres[:5]} if genres else None}
    if actors:
        out["actors"] = actors
    if seasons:
        out["season_posters"] = seasons
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def episode_fields(ep):
    """! @brief A TVmaze episode (with optional _embedded guestcast / guestcrew) as the
    "tv" kind's episode fields."""
    emb = ep.get("_embedded") or {}
    out = {"season": ep.get("season"), "episode": ep.get("number"),
           "episode_title": ep.get("name") or "", "aired": ep.get("airdate") or "",
           "episode_plot": strip_html(ep.get("summary")), "thumb": _image(ep),
           "episode_rating": (ep.get("rating") or {}).get("average"), "_id": ep.get("id")}
    out.update(credits_fields(emb.get("guestcast"), emb.get("guestcrew")))
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def credits_fields(guestcast, guestcrew):
    """! @brief Guests, directors and writers from TVmaze guestcast / guestcrew lists."""
    out = {}
    guests = [{"name": (g.get("person") or {}).get("name", ""),
               "role": (g.get("character") or {}).get("name", ""), "order": i,
               "thumb": _image(g.get("person"))}
              for i, g in enumerate(guestcast or []) if (g.get("person") or {}).get("name")]
    if guests:
        out["guests"] = guests
    for key, words in (("directors", ("director",)), ("writers", ("writer", "teleplay", "story"))):
        names = []
        for c in guestcrew or []:
            name = (c.get("person") or {}).get("name")
            if name and any(w in (c.get("guestCrewType") or c.get("type") or "").lower() for w in words) \
                    and name not in names:
                names.append(name)
        if names:
            out[key] = names
    return out


def _candidate(show, q=None):
    """! @brief A metasrc candidate for a TVmaze show."""
    f = show_fields(show)
    cid = str(show["id"])
    if q and q.get("season") is not None and q.get("episode") is not None:
        cid = f"{cid}|{q['season']}|{q['episode']}"
    sub = " | ".join(str(x) for x in (f.get("year"), ", ".join(f.get("studios") or []),
                                       ", ".join(f.get("genres") or [])[:60]) if x)
    return {"id": cid, "title": f.get("title", ""), "subtitle": sub,
            "thumb": (show.get("image") or {}).get("medium") or f.get("poster"), "fields": f}


def register(host):
    """! @brief The TVmaze tv lookup source (no key)."""
    reg = host.get_service("metasrc")

    def by_ids(ids):
        """! @brief The show an IMDb / TVDB id names, as a list of 0 or 1 candidates."""
        for key, param in (("imdb", "imdb"), ("tvdb", "thetvdb")):
            if (ids or {}).get(key):
                try:
                    show = reg.http_json(f"{API}/lookup/shows", {param: ids[key]})
                except Exception as e:
                    host.logger.debug(f"tvmaze lookup {key}={ids[key]}: {e}")
                    continue
                if isinstance(show, dict) and show.get("id") is not None:
                    return [_candidate(show)]
        if (ids or {}).get("tvmaze"):
            show = reg.http_json(f"{API}/shows/{ids['tvmaze']}")
            if isinstance(show, dict) and show.get("id") is not None:
                return [_candidate(show)]
        return []

    def search(q):
        """! @brief Show candidates: by IMDb / TVDB id first, then by title."""
        out = by_ids(q.get("ids")) if q.get("ids") else []
        text = q.get("q") or q.get("title") or ""
        for hit in reg.http_json(f"{API}/search/shows", {"q": text}) or []:
            show = hit.get("show") or {}
            if show.get("id") is not None and all(c["id"].split("|")[0] != str(show["id"]) for c in out):
                out.append(_candidate(show, q))
        return out[:10]

    def episodes(show_id, season):
        """! @brief One season's episodes (specials included for season 0)."""
        eps = reg.http_json(f"{API}/shows/{show_id}/episodes", {"specials": 1}) or []
        return [episode_fields(e) for e in eps if e.get("season") == season and e.get("number") is not None]

    def episode_credits(episode_id):
        """! @brief Guests, directors and writers of one episode."""
        ep = reg.http_json(f"{API}/episodes/{episode_id}",
                           {"embed[]": ["guestcast", "guestcrew"]}) or {}
        emb = ep.get("_embedded") or {}
        return credits_fields(emb.get("guestcast"), emb.get("guestcrew"))

    def detail(cid):
        """! @brief The show with cast, akas and season posters; with "|s|e", that episode too."""
        parts = str(cid).split("|")
        show = reg.http_json(f"{API}/shows/{parts[0]}",
                             {"embed[]": ["cast", "akas", "seasons"]}) or {}
        fields = show_fields(show)
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            try:
                ep = reg.http_json(f"{API}/shows/{parts[0]}/episodebynumber",
                                   {"season": int(parts[1]), "number": int(parts[2])}) or {}
                ef = episode_fields(ep)
                if ef.get("_id") is not None:
                    ef.update(episode_credits(ef["_id"]))
                ef.pop("_id", None)
                fields.update(ef)
            except Exception as e:
                host.logger.debug(f"tvmaze episode {cid}: {e}")
        return fields

    reg.register({"id": "tvmaze", "label": "TVmaze", "kind": "tv", "priority": 20,
                  "search": search, "detail": detail, "by_ids": by_ids,
                  "episodes": episodes, "episode_credits": episode_credits})
