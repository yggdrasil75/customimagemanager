"""! @file
@brief The Movie Database (TMDb) - TV show and episode metadata source (key required).

Registers a "tv" source on the metasrc service with the hub's search / detail and the
identify pipeline's by_ids / episodes (see metasrc_tvmaze for the shapes; TMDb's season
reply already carries each episode's guests and crew, so there is no episode_credits).
Authenticates with a v4 read access token (Bearer) when one is set, else a v3 API key;
either may come from this module's settings or a TMDb movie source's
(metasrc_tmdb_key / metasrc_tmdb_token), so one TMDb account serves both.
"""

from common import clean_api_key

MANIFEST = {
    "id": "metasrc_tmdb_tv", "name": "TMDb (TV)", "version": "1.0.1",
    "description": "TV show and episode metadata from themoviedb.org: titles, plot, genres, "
                   "networks, cast, posters, fanart, season posters, episode titles, guests and "
                   "crew. Needs a TMDb API key or read access token.",
    "core": False, "requires": ["metasrc"], "pip": [], "pip_optional": ["cryptography"], "assets": [],
    "default_enabled": False,
}
API = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/original"
IMG_SMALL = "https://image.tmdb.org/t/p/w185"


def _img(path, base=IMG):
    """! @brief The URL of a TMDb image path, or ""."""
    return base + path if path else ""


def _year(date):
    """! @brief The year of a "YYYY-MM-DD" date as an int, or None."""
    return int(date[:4]) if date and date[:4].isdigit() else None


def _people(items, role_of):
    """! @brief TMDb cast entries as [{name, role, order, thumb}]."""
    return [{"name": p.get("name", ""), "role": role_of(p), "order": p.get("order", i),
             "thumb": _img(p.get("profile_path"), IMG_SMALL)}
            for i, p in enumerate(items or []) if p.get("name")]


def _aggregate_role(p):
    """! @brief The character(s) of an aggregate_credits cast entry."""
    return " / ".join(r.get("character", "") for r in p.get("roles") or [] if r.get("character")) \
        or p.get("character", "")


def show_fields(tv):
    """! @brief A TMDb tv object (search result or details with append_to_response
    aggregate_credits / external_ids / alternative_titles) as the "tv" kind's show fields."""
    ext = tv.get("external_ids") or {}
    ids = {"tmdb": str(tv["id"])} if tv.get("id") is not None else {}
    if ext.get("imdb_id"):
        ids["imdb"] = str(ext["imdb_id"])
    if ext.get("tvdb_id"):
        ids["tvdb"] = str(ext["tvdb_id"])
    genres = [g["name"] for g in tv.get("genres") or [] if g.get("name")]
    cast = (tv.get("aggregate_credits") or tv.get("credits") or {}).get("cast")
    seasons = {s["season_number"]: _img(s.get("poster_path")) for s in tv.get("seasons") or []
               if s.get("season_number") is not None and s.get("poster_path")}
    runtime = (tv.get("episode_run_time") or [None])[0]
    out = {"title": tv.get("name", ""), "originaltitle": tv.get("original_name", ""),
           "year": _year(tv.get("first_air_date")), "premiered": tv.get("first_air_date") or "",
           "plot": tv.get("overview") or "", "genres": genres,
           "studios": [n["name"] for n in tv.get("networks") or [] if n.get("name")],
           "status": tv.get("status") or "", "rating": tv.get("vote_average") or None,
           "runtime": runtime, "ids": ids, "poster": _img(tv.get("poster_path")),
           "fanart": _img(tv.get("backdrop_path")),
           "aka": [a["title"] for a in (tv.get("alternative_titles") or {}).get("results") or []
                   if a.get("title")],
           "actors": _people(cast, _aggregate_role), "season_posters": seasons,
           "tags": {"genre": genres[:5]} if genres else None}
    if out["originaltitle"] == out["title"]:
        out["originaltitle"] = ""
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def episode_fields(ep):
    """! @brief A TMDb season episode as the "tv" kind's episode fields."""
    crew = ep.get("crew") or []
    out = {"season": ep.get("season_number"), "episode": ep.get("episode_number"),
           "episode_title": ep.get("name") or "", "aired": ep.get("air_date") or "",
           "episode_plot": ep.get("overview") or "", "thumb": _img(ep.get("still_path")),
           "episode_rating": ep.get("vote_average") or None,
           "directors": [c["name"] for c in crew if c.get("job") == "Director" and c.get("name")],
           "writers": [c["name"] for c in crew if c.get("department") == "Writing" and c.get("name")],
           "guests": _people(ep.get("guest_stars"), lambda p: p.get("character", ""))}
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def register(host):
    """! @brief The TMDb TV key / token settings and the tv lookup source."""
    reg = host.get_service("metasrc")
    for key in ("metasrc_tmdb_tv_key", "metasrc_tmdb_tv_token"):
        host.add_config_key(key, default="", validate=clean_api_key, secret=True)
    host.add_config_key("metasrc_tmdb_tv_language", default="en-US")
    host.add_settings_field(key="metasrc_tmdb_tv_key", label="TMDb API key (v3)", kind="text", pane="module")
    host.add_settings_field(key="metasrc_tmdb_tv_token", label="TMDb read access token (v4)", kind="text",
                            pane="module", help="Used instead of the API key when set.")
    host.add_settings_field(key="metasrc_tmdb_tv_language", label="TMDb language", kind="text",
                            pane="module", help="The language of titles and plots, e.g. en-US or de-DE.")

    def _cred(name):
        """! @brief This module's setting, else the TMDb movie source's."""
        return (host.config.get(f"metasrc_tmdb_tv_{name}") or host.config.get(f"metasrc_tmdb_{name}") or "").strip()

    def available():
        """! @brief True when a key or read token is set (this module's, else metasrc_tmdb's)."""
        return bool(_cred("key") or _cred("token"))

    def _get(path, **params):
        """! @brief GET an API path with the credentials and language."""
        headers = {}
        if _cred("token"):
            headers["Authorization"] = f"Bearer {_cred('token')}"
        else:
            params["api_key"] = _cred("key")
        params.setdefault("language", host.config.get("metasrc_tmdb_tv_language") or "en-US")
        return reg.http_json(API + path, params, headers=headers) or {}

    def _candidate(tv, q=None):
        """! @brief A TMDb show as a candidate; with the query's season / episode its id names that episode too."""
        f = show_fields(tv)
        cid = str(tv["id"])
        if q and q.get("season") is not None and q.get("episode") is not None:
            cid = f"{cid}|{q['season']}|{q['episode']}"
        sub = " | ".join(str(x) for x in (f.get("year"), f.get("originaltitle")) if x)
        return {"id": cid, "title": f.get("title", ""), "subtitle": sub,
                "thumb": _img(tv.get("poster_path"), IMG_SMALL) or None, "fields": f}

    def by_ids(ids):
        """! @brief The show an IMDb / TVDB / TMDb id names, as 0 or 1 candidates."""
        ids = ids or {}
        if ids.get("tmdb"):
            tv = _get(f"/tv/{ids['tmdb']}", append_to_response="external_ids")
            return [_candidate(tv)] if tv.get("id") is not None else []
        for key, source in (("imdb", "imdb_id"), ("tvdb", "tvdb_id")):
            if ids.get(key):
                hits = _get(f"/find/{ids[key]}", external_source=source).get("tv_results") or []
                if hits:
                    return [_candidate(hits[0])]
        return []

    def search(q):
        """! @brief Show candidates: by external ids first, then by title (and year)."""
        out = by_ids(q.get("ids")) if q.get("ids") else []
        params = {"query": q.get("q") or q.get("title") or "", "include_adult": "false"}
        r = _get("/search/tv", **params)
        for tv in r.get("results") or []:
            if tv.get("id") is not None and all(c["id"].split("|")[0] != str(tv["id"]) for c in out):
                out.append(_candidate(tv, q))
        return out[:10]

    def episodes(show_id, season):
        """! @brief One season's episodes with their guests and crew."""
        r = _get(f"/tv/{show_id}/season/{int(season)}")
        return [episode_fields(e) for e in r.get("episodes") or [] if e.get("episode_number") is not None]

    def detail(cid):
        """! @brief The show with cast, ids and alternative titles; with "|s|e", that episode too."""
        parts = str(cid).split("|")
        fields = show_fields(_get(f"/tv/{parts[0]}",
                                  append_to_response="aggregate_credits,external_ids,alternative_titles"))
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            try:
                ep = _get(f"/tv/{parts[0]}/season/{int(parts[1])}/episode/{int(parts[2])}",
                          append_to_response="credits")
                if ep.get("credits", {}).get("guest_stars") and not ep.get("guest_stars"):
                    ep["guest_stars"] = ep["credits"]["guest_stars"]
                fields.update(episode_fields(ep))
            except Exception as e:
                host.logger.debug(f"tmdb episode {cid}: {e}")
        return fields

    reg.register({"id": "tmdb_tv", "label": "TMDb", "kind": "tv", "priority": 15,
                  "available": available, "search": search, "detail": detail,
                  "by_ids": by_ids, "episodes": episodes})
