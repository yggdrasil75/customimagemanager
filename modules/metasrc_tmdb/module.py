"""! @file
@brief TMDb - movie metadata source (themoviedb.org; an API key or read access token).

Search: by IMDb id (/find) when the query carries one, by TMDb id (/movie/<id>), else by
title and year (/search/movie, then without the year when nothing matched). Detail:
/movie/<id> with credits, release dates and external ids: genres, runtime, rating,
tagline, studios, countries, directors, writers, the cast with roles and photos, the US
certification, the IMDb / Wikidata ids, poster and fanart URLs. Kind "movie" only (TV
shows are the tv module's sources)."""

from common import clean_api_key

MANIFEST = {
    "id": "metasrc_tmdb", "name": "TMDb (movies)", "version": "1.0.1",
    "description": "Movie metadata from themoviedb.org: title, year, plot, cast and crew, genres, "
                   "rating, runtime, studios, ids, poster and fanart. Needs a TMDb API key or read "
                   "access token.",
    "core": False, "requires": ["metasrc"], "pip": [], "pip_optional": ["cryptography"], "assets": [],
    "default_enabled": False,
}
_API = "https://api.themoviedb.org/3"
_IMG = "https://image.tmdb.org/t/p/"
## @brief Crew jobs that count as writers.
_WRITER_JOBS = {"screenplay", "writer", "story", "novel", "author", "teleplay"}


def _year(date):
    """! @brief The year of a TMDb date ("1999-03-31" -> 1999), None when it has none."""
    s = str(date or "")[:4]
    return int(s) if s.isdigit() else None


def _img(path, size="original"):
    """! @brief The full image URL of a TMDb image path at `size`, None without a path."""
    return _IMG + size + path if path else None


def uniq(xs):
    """! @brief The non-empty values in order, repeats dropped."""
    out = []
    for x in xs:
        if x and x not in out:
            out.append(x)
    return out


def candidate(m):
    """! @brief A /search/movie (or /find, /movie) result as a metasrc candidate."""
    fields = {"title": m.get("title") or "", "originaltitle": m.get("original_title") or "",
              "year": _year(m.get("release_date")), "premiered": m.get("release_date") or "",
              "plot": m.get("overview") or "", "ids": {"tmdb": str(m["id"])},
              "poster": _img(m.get("poster_path")), "fanart": _img(m.get("backdrop_path"))}
    if m.get("vote_average"):
        fields["rating"] = round(float(m["vote_average"]), 1)
    return {"id": str(m["id"]), "title": fields["title"],
            "subtitle": " | ".join(x for x in (str(fields["year"] or ""), fields["originaltitle"]
                                               if fields["originaltitle"] != fields["title"] else "") if x),
            "thumb": _img(m.get("poster_path"), "w185"), "fields": fields}


def details(m):
    """! @brief /movie/<id>?append_to_response=credits,release_dates,external_ids -> fields."""
    out = candidate(m)["fields"]
    genres = [g["name"] for g in m.get("genres") or [] if g.get("name")]
    crew = (m.get("credits") or {}).get("crew") or []
    cast = sorted((m.get("credits") or {}).get("cast") or [], key=lambda c: c.get("order", 999))
    cert = ""
    for r in (m.get("release_dates") or {}).get("results") or []:
        if r.get("iso_3166_1") == "US":
            cert = next((x.get("certification") for x in r.get("release_dates") or [] if x.get("certification")), "")
    ext = m.get("external_ids") or {}
    ids = {"tmdb": str(m["id"])}
    if m.get("imdb_id") or ext.get("imdb_id"):
        ids["imdb"] = m.get("imdb_id") or ext["imdb_id"]
    if ext.get("wikidata_id"):
        ids["wikidata"] = ext["wikidata_id"]
    out.update(genres=genres, runtime=m.get("runtime") or None, tagline=m.get("tagline") or "",
               studios=uniq(c.get("name") for c in m.get("production_companies") or []),
               countries=uniq(c.get("name") for c in m.get("production_countries") or []),
               directors=uniq(c.get("name") for c in crew if c.get("job") == "Director"),
               writers=uniq(c.get("name") for c in crew if str(c.get("job") or "").lower() in _WRITER_JOBS),
               actors=[{"name": c.get("name"), "role": c.get("character") or "", "order": i,
                        "thumb": _img(c.get("profile_path"), "w185") or ""}
                       for i, c in enumerate(cast[:30]) if c.get("name")],
               mpaa=cert, ids=ids, tags={"genre": genres[:5]} if genres else None)
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def register(host):
    """! @brief The TMDb key / token settings and the movie lookup source."""
    reg = host.get_service("metasrc")
    host.add_config_key("metasrc_tmdb_key", default="", validate=clean_api_key, secret=True)
    host.add_config_key("metasrc_tmdb_token", default="", validate=clean_api_key, secret=True)
    host.add_settings_field(key="metasrc_tmdb_key", label="TMDb API key (v3)", kind="text", pane="module")
    host.add_settings_field(key="metasrc_tmdb_token", label="TMDb read access token (v4)", kind="text",
                            pane="module")

    def _call(path, **p):
        """! @brief GET a TMDb v3 path with the read token (Bearer) or the API key."""
        token = host.config.get("metasrc_tmdb_token", "")
        headers = {"Authorization": f"Bearer {token}"} if token else None
        if not token:
            p["api_key"] = host.config.get("metasrc_tmdb_key", "")
        p.setdefault("language", "en-US")
        return reg.http_json(_API + path, p, headers=headers) or {}

    def search(q):
        """! @brief Movie candidates: by TMDb id, by IMDb id, else by title and year."""
        imdb = str(q.get("imdb") or (q.get("ids") or {}).get("imdb") or "").strip()
        tmdb = str(q.get("tmdb") or (q.get("ids") or {}).get("tmdb") or "").strip()
        if tmdb.isdigit():
            return [candidate(_call(f"/movie/{tmdb}"))]
        if imdb:
            found = _call(f"/find/{imdb}", external_source="imdb_id").get("movie_results") or []
            if found:
                return [candidate(m) for m in found]
        title = (q.get("title") or q.get("q") or "").strip()
        if not title:
            return []
        p = {"query": title, "include_adult": "false"}
        if q.get("year"):
            p["year"] = q["year"]
        res = _call("/search/movie", **p).get("results") or []
        if not res and q.get("year"):
            res = _call("/search/movie", query=title, include_adult="false").get("results") or []
        return [candidate(m) for m in res[:10] if m.get("id")]

    def detail(mid):
        """! @brief A movie's full fields: details, credits, release dates and external ids."""
        return details(_call(f"/movie/{mid}", append_to_response="credits,release_dates,external_ids"))

    reg.register({"id": "tmdb", "label": "TMDb", "kind": "movie", "priority": 20,
                  "available": lambda: bool(host.config.get("metasrc_tmdb_key") or host.config.get("metasrc_tmdb_token")),
                  "search": search, "detail": detail})
