"""! @file
@brief Wikidata - movie metadata source (query.wikidata.org SPARQL, no key).

Search: the film with an IMDb id (P345) or a Wikidata item id when the query carries
one, else Wikidata's entity search for the title, kept to films (feature, animated,
television, silent and documentary films). Detail: genres, directors, screenwriters,
the cast with their character roles, production companies, countries of origin,
publication date, duration, original title, IMDb / TMDb ids and the poster on Wikimedia
Commons. The no-key fallback behind TMDb: thinner plots (Wikidata's one-line
description), no ratings."""
MANIFEST = {
    "id": "metasrc_wikidata", "name": "Wikidata (movies)", "version": "1.0.0",
    "description": "Movie metadata from Wikidata (no key): title, year, cast with roles, directors, "
                   "writers, genres, studios, countries, runtime, IMDb / TMDb ids and the poster.",
    "core": False, "requires": ["metasrc"], "pip": [], "assets": [],
}
_SPARQL = "https://query.wikidata.org/sparql"
## @brief The kinds of film an item may be an instance of.
_FILM_TYPES = "wd:Q11424 wd:Q24869 wd:Q202866 wd:Q506240 wd:Q226730 wd:Q93204"
_FIND = """SELECT ?item ?itemLabel ?itemDescription (MIN(?date) AS ?d) (SAMPLE(?imdb) AS ?imdbid) WHERE {
  %s
  ?item wdt:P31 ?t . VALUES ?t { %s }
  OPTIONAL { ?item wdt:P577 ?date } OPTIONAL { ?item wdt:P345 ?imdb }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
} GROUP BY ?item ?itemLabel ?itemDescription LIMIT 10"""
_BY_TITLE = """SERVICE wikibase:mwapi { bd:serviceParam wikibase:endpoint "www.wikidata.org";
    wikibase:api "EntitySearch"; mwapi:search %s; mwapi:language "en".
    ?item wikibase:apiOutputItem mwapi:item. }"""
_DETAIL = """SELECT ?p ?v ?vLabel ?role WHERE {
  VALUES ?item { wd:%s }
  { ?item wdt:P136 ?v . BIND("genre" AS ?p) } UNION { ?item wdt:P57 ?v . BIND("director" AS ?p) } UNION
  { ?item wdt:P58 ?v . BIND("writer" AS ?p) } UNION { ?item wdt:P272 ?v . BIND("studio" AS ?p) } UNION
  { ?item wdt:P495 ?v . BIND("country" AS ?p) } UNION
  { ?item p:P161 ?st . ?st ps:P161 ?v . BIND("cast" AS ?p)
    OPTIONAL { ?st pq:P453 ?r . ?r rdfs:label ?role . FILTER(LANG(?role) = "en") }
    OPTIONAL { ?st pq:P4633 ?role } } UNION
  { ?item wdt:P577 ?v . BIND("date" AS ?p) } UNION { ?item wdt:P345 ?v . BIND("imdb" AS ?p) } UNION
  { ?item wdt:P4947 ?v . BIND("tmdb" AS ?p) } UNION { ?item wdt:P2047 ?v . BIND("duration" AS ?p) } UNION
  { ?item wdt:P3383 ?v . BIND("poster" AS ?p) } UNION { ?item wdt:P1476 ?v . BIND("originaltitle" AS ?p) } UNION
  { ?item schema:description ?v . FILTER(LANG(?v) = "en") BIND("description" AS ?p) } UNION
  { ?item rdfs:label ?v . FILTER(LANG(?v) = "en") BIND("label" AS ?p) }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}"""


def literal(text):
    """! @brief A SPARQL string literal (quotes, backslashes and line breaks escaped)."""
    t = str(text or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")
    return f'"{t}"'


def _val(b, k):
    """! @brief The value of one SPARQL result binding, "" when absent."""
    return ((b or {}).get(k) or {}).get("value") or ""


def _qid(uri):
    """! @brief "http://www.wikidata.org/entity/Q123" -> "Q123"."""
    return str(uri or "").rsplit("/", 1)[-1]


def is_qid(text):
    """! @brief True for a Wikidata item id ("Q42")."""
    t = str(text or "").strip()
    return len(t) > 1 and t[0] in "Qq" and t[1:].isdigit()


def find_query(q):
    """! @brief The SPARQL that finds the candidate films for a metasrc query, or ""."""
    ids = q.get("ids") or {}
    imdb = str(q.get("imdb") or ids.get("imdb") or "").strip()
    qid = str(q.get("wikidata") or ids.get("wikidata") or "").strip()
    if is_qid(qid):
        where = f"VALUES ?item {{ wd:{qid.upper()} }}"
    elif imdb.lower().startswith("tt") and imdb[2:].isdigit():
        where = f"?item wdt:P345 {literal(imdb.lower())} ."
    else:
        title = (q.get("title") or q.get("q") or "").strip()
        if not title:
            return ""
        where = _BY_TITLE % literal(title)
    return _FIND % (where, _FILM_TYPES)


def candidates(data):
    """! @brief The bindings of find_query as metasrc candidates."""
    out = []
    for b in ((data or {}).get("results") or {}).get("bindings") or []:
        qid = _qid(_val(b, "item"))
        if not is_qid(qid):
            continue
        title = _val(b, "itemLabel")
        date = _val(b, "d")[:10]
        year = int(date[:4]) if date[:4].isdigit() else None
        ids = {"wikidata": qid}
        if _val(b, "imdbid"):
            ids["imdb"] = _val(b, "imdbid")
        out.append({"id": qid, "title": title,
                    "subtitle": " | ".join(x for x in (str(year or ""), _val(b, "itemDescription")) if x),
                    "thumb": None,
                    "fields": {"title": title, "year": year, "premiered": date, "ids": ids}})
    return out


def details(data):
    """! @brief The bindings of the detail query as metasrc movie fields."""
    out = {"genres": [], "directors": [], "writers": [], "studios": [], "countries": [], "actors": [], "ids": {}}
    lists = {"genre": "genres", "director": "directors", "writer": "writers", "studio": "studios",
             "country": "countries"}
    cast = {}
    for b in ((data or {}).get("results") or {}).get("bindings") or []:
        p, v, label = _val(b, "p"), _val(b, "v"), _val(b, "vLabel") or _val(b, "v")
        if p in lists:
            if label and label not in out[lists[p]] and not is_qid(label):
                out[lists[p]].append(label)
        elif p == "cast":
            if label and not is_qid(label):
                row = cast.setdefault(label, {"name": label, "role": "", "order": len(cast), "thumb": ""})
                if _val(b, "role") and not row["role"]:
                    row["role"] = _val(b, "role")
        elif p == "date":
            if not out.get("premiered") or v[:10] < out["premiered"]:
                out["premiered"] = v[:10]
        elif p in ("imdb", "tmdb"):
            out["ids"][p] = v
        elif p == "duration":
            try:
                out["runtime"] = int(float(v))
            except ValueError:
                pass
        elif p == "poster":
            out["poster"] = v.replace("http://", "https://", 1)
        elif p == "originaltitle":
            out["originaltitle"] = v
        elif p == "description":
            out["plot"] = v
        elif p == "label":
            out["title"] = v
    out["actors"] = list(cast.values())
    if out.get("premiered", "")[:4].isdigit():
        out["year"] = int(out["premiered"][:4])
    if out["genres"]:
        out["tags"] = {"genre": out["genres"][:5]}
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def register(host):
    """! @brief The Wikidata movie lookup source (no key)."""
    reg = host.get_service("metasrc")

    def _sparql(query):
        """! @brief Run a SPARQL query on the Wikidata endpoint and return its JSON results."""
        return reg.http_json(_SPARQL, {"query": query, "format": "json"},
                             headers={"Accept": "application/sparql-results+json"}, timeout=25)

    def search(q):
        """! @brief Film candidates for a query (by IMDb id, item id or title)."""
        query = find_query(q)
        return candidates(_sparql(query)) if query else []

    def detail(qid):
        """! @brief A film's full fields by its item id ({} for anything else)."""
        if not is_qid(qid):
            return {}
        got = details(_sparql(_DETAIL % str(qid).upper()))
        got.setdefault("ids", {})["wikidata"] = str(qid).upper()
        return got

    reg.register({"id": "wikidata", "label": "Wikidata", "kind": "movie", "priority": 5,
                  "search": search, "detail": detail})
