"""! @file
@brief The public figures gallery: famous people's face vectors (the file, matching,
Wikidata, the builder). No app imports; module.py is the app's side.

The gallery comes from Wikidata: humans with a picture (P18, on Wikimedia Commons),
ordered by how many Wikipedia language editions have an article on them (sitelinks, the
notability measure), with their IMDb id (P345) when they have one. The builder fetches
each picture once, keeps it only when exactly one face is found in it (a group photo
could put the name on the wrong face), embeds that face with the face identity model in
use and stores the vector; the pictures themselves are not kept.

Face vectors only compare within one model, so a gallery belongs to the face identity
model it was built with (the embed.faces provider and its recognition pack, recorded in
the file): Settings > Models > Public figures builds one for the current model, or
downloads a prebuilt one (a file another install exported) from a URL. Files live in
<media>/.cim/public_figures/<model>.npz:

    vecs  float16 [N, D], L2-normalised
    meta  utf-8 JSON {"format", "model": {"provider", "recognition", "mode", "dim"},
          "built", "source", "people": [{"name", "qid", "imdb", "sitelinks"}]}
"""
import io
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
import urllib.request

import numpy as np
from optional_deps import optional_import

cv2, _HAVE_CV2 = optional_import("cv2")

## @brief The gallery file format tag.
FORMAT = "cim-public-figures/1"
SPARQL = "https://query.wikidata.org/sparql"
USER_AGENT = ("customimagemanager/1.0 (+https://github.com/yggdrasil75/customimagemanager) "
              "public-figures gallery builder")
## @brief Humans with a picture and at least %(sl)d sitelinks, most known first.
_QUERY = """SELECT ?item ?itemLabel ?img ?imdb ?sl WHERE {
  ?item wdt:P31 wd:Q5 ; wdt:P18 ?img ; wikibase:sitelinks ?sl .
  FILTER(?sl >= %(sl)d)
  OPTIONAL { ?item wdt:P345 ?imdb . }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,mul". }
} ORDER BY DESC(?sl) ?item LIMIT %(limit)d OFFSET %(offset)d"""
_PAGE = 500
_SLUG = re.compile(r"[^0-9A-Za-z._-]+")


# -- the gallery --------------------------------------------------------------------
def model_tag(model):
    """! @brief A file-name-safe name for a face model ({"provider", "recognition"})."""
    parts = [str(model.get("provider") or "default"), str(model.get("recognition") or "")]
    return _SLUG.sub("_", "-".join(p for p in parts if p)).strip("_") or "default"


def gallery_dir(media_dir):
    """! @brief Where the galleries live: <media>/.cim/public_figures."""
    return os.path.join(os.path.abspath(media_dir), ".cim", "public_figures")


class Gallery:
    """! @brief Famous people's face vectors for one face model."""

    def __init__(self, model, people=(), vecs=None, built=None, source="wikidata"):
        """! @brief A gallery of `people` ([{"name", "qid", "imdb", "sitelinks"}]) with one
        L2-normalised vector each (`vecs` [N, D])."""
        self.model = dict(model)
        self.people = list(people)
        self.vecs = (np.zeros((0, int(model.get("dim") or 0)), np.float32) if vecs is None
                     else np.asarray(vecs, np.float32))
        self.built = built or time.time()
        self.source = source

    def __len__(self):
        """! @brief The number of people."""
        return len(self.people)

    def qids(self):
        """! @brief The Wikidata ids already in the gallery."""
        return {p.get("qid") for p in self.people if p.get("qid")}

    def add(self, person, vec):
        """! @brief One more person with their (normalised here) face vector."""
        v = np.asarray(vec, np.float32).reshape(1, -1)
        n = float(np.linalg.norm(v))
        if not n:
            return
        if self.vecs.shape[0] == 0:
            self.vecs = np.zeros((0, v.shape[1]), np.float32)
            self.model["dim"] = int(v.shape[1])
        self.vecs = np.vstack([self.vecs, v / n])
        self.people.append(dict(person))

    def same_model(self, model):
        """! @brief True when `model` makes vectors this gallery can be compared with."""
        return (str(self.model.get("provider") or "") == str(model.get("provider") or "") and
                str(self.model.get("recognition") or "") == str(model.get("recognition") or "") and
                str(self.model.get("mode") or "") == str(model.get("mode") or ""))

    def match(self, vec, min_sim=0.55, margin=0.08):
        """! @brief The person a face vector is, or None: the best match must reach
        `min_sim` (cosine) and beat the runner-up by `margin` (lookalikes stay unnamed).
        @return {"name", "qid", "imdb", "sim"} or None."""
        if not len(self) or vec is None:
            return None
        v = np.asarray(vec, np.float32).ravel()
        n = float(np.linalg.norm(v))
        if not n or v.shape[0] != self.vecs.shape[1]:
            return None
        sims = self.vecs @ (v / n)
        order = np.argsort(-sims)[:2]
        best = float(sims[order[0]])
        second = float(sims[order[1]]) if len(order) > 1 else -1.0
        if best < min_sim or best - second < margin:
            return None
        p = self.people[int(order[0])]
        return {"name": p.get("name"), "qid": p.get("qid"), "imdb": p.get("imdb"), "sim": round(best, 4)}

    def to_bytes(self):
        """! @brief The gallery as an .npz file's bytes."""
        meta = {"format": FORMAT, "model": self.model, "built": self.built, "source": self.source,
                "people": self.people}
        buf = io.BytesIO()
        np.savez_compressed(buf, vecs=self.vecs.astype(np.float16),
                            meta=np.frombuffer(json.dumps(meta).encode("utf-8"), np.uint8))
        return buf.getvalue()

    @classmethod
    def from_bytes(cls, data):
        """! @brief A gallery from an .npz file's bytes. @throws ValueError when it is not one."""
        try:
            with np.load(io.BytesIO(data), allow_pickle=False) as z:
                meta = json.loads(bytes(z["meta"]).decode("utf-8"))
                vecs = z["vecs"].astype(np.float32)
        except (OSError, KeyError, ValueError) as e:
            raise ValueError(f"not a public figures gallery: {e}")
        if meta.get("format") != FORMAT:
            raise ValueError(f"not a public figures gallery (format {meta.get('format')!r})")
        people = meta.get("people") or []
        if vecs.ndim != 2 or vecs.shape[0] != len(people):
            raise ValueError("the gallery's vectors and people do not line up")
        return cls(meta.get("model") or {}, people, vecs, meta.get("built"), meta.get("source") or "")

    def save(self, path):
        """! @brief Write the gallery to `path` (a temporary file beside it, then a rename)."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".part")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(self.to_bytes())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    @classmethod
    def load(cls, path):
        """! @brief The gallery in `path`, None when there is none."""
        if not os.path.exists(path):
            return None
        with open(path, "rb") as fh:
            return cls.from_bytes(fh.read())


# -- Wikidata ------------------------------------------------------------------------
def parse_sparql(data):
    """! @brief A SPARQL JSON reply as [{"qid", "name", "img", "imdb", "sitelinks"}]
    (rows without a name or a picture dropped, one row per person)."""
    out, seen = [], set()
    for b in ((data or {}).get("results") or {}).get("bindings") or []:
        uri = (b.get("item") or {}).get("value") or ""
        qid = uri.rsplit("/", 1)[-1]
        name = ((b.get("itemLabel") or {}).get("value") or "").strip()
        img = ((b.get("img") or {}).get("value") or "").strip()
        if not qid or qid in seen or not img or not name or name == qid:
            continue
        seen.add(qid)
        try:
            sl = int((b.get("sl") or {}).get("value") or 0)
        except ValueError:
            sl = 0
        out.append({"qid": qid, "name": name, "img": img,
                    "imdb": ((b.get("imdb") or {}).get("value") or "").strip(), "sitelinks": sl})
    return out


def thumb_url(img, width=640):
    """! @brief A Commons picture's URL (Special:FilePath) at `width` pixels."""
    url = str(img or "").replace("http://", "https://", 1)
    return url + ("&" if "?" in url else "?") + "width=" + str(int(width))


def _http(url, params=None, accept="application/json", timeout=60):
    """! @brief GET `url` with the builder's User-Agent (Wikimedia asks for one); bytes."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def query_people(min_sitelinks, limit, offset, http=_http):
    """! @brief One page of famous people from Wikidata (see _QUERY)."""
    q = _QUERY % {"sl": int(min_sitelinks), "limit": int(limit), "offset": int(offset)}
    raw = http(SPARQL, {"query": q, "format": "json"}, "application/sparql-results+json", 120)
    return parse_sparql(json.loads(raw.decode("utf-8")))


def one_face(boxes, img_w, img_h, min_px=48):
    """! @brief The single face of a reference picture, or None: exactly one detected
    face at least `min_px` wide (a smaller second face, a poster in the background,
    still disqualifies when it is at least half that size)."""
    big = [b for b in boxes or [] if float(b.get("w") or 0) * img_w >= min_px / 2]
    if len(big) != 1 or float(big[0].get("w") or 0) * img_w < min_px:
        return None
    return big[0]


# -- the builder ----------------------------------------------------------------------
JOB = {"running": False, "phase": "", "done": 0, "added": 0, "skipped": 0, "total": 0,
       "started": None, "finished": None, "error": "", "log": [], "stop": False}
_lock = threading.Lock()


def _say(text):
    """! @brief A line in the job's log."""
    JOB["log"].append({"at": time.time(), "text": text})
    del JOB["log"][:-100]


def build(ctx, limit, min_sitelinks, http=_http, pause=0.1):
    """! @brief Grow the current model's gallery to `limit` people from Wikidata (people
    it has already are skipped, so a stopped build continues where it was).
    @param ctx  {"model": fn() -> model, "path": fn(model) -> file, "detect": fn(img) ->
                boxes, "embed": fn(img, boxes) -> (vecs, mode)}."""
    model = ctx["model"]()
    path = ctx["path"](model)
    g = Gallery.load(path) or Gallery(model)
    if not g.same_model(model):
        g = Gallery(model)
    have = g.qids()
    JOB.update(total=int(limit), added=len(g), phase="querying Wikidata")
    offset, since_save = 0, 0
    while len(g) < limit and not JOB["stop"]:
        page = query_people(min_sitelinks, _PAGE, offset, http)
        offset += _PAGE
        if not page:
            break
        JOB["phase"] = "embedding pictures"
        for p in page:
            if len(g) >= limit or JOB["stop"]:
                break
            JOB["done"] += 1
            if p["qid"] in have:
                continue
            try:
                buf = np.frombuffer(http(thumb_url(p["img"]), accept="image/*", timeout=30), np.uint8)
                img = cv2.imdecode(buf, cv2.IMREAD_COLOR) if _HAVE_CV2 else None
                if img is None:
                    raise ValueError("not a picture")
                face = one_face(ctx["detect"](img), img.shape[1], img.shape[0])
                if face is None:
                    JOB["skipped"] += 1
                    continue
                vecs, mode = ctx["embed"](img, [face])[:2]
                if mode != model.get("mode") or not len(vecs):
                    JOB["skipped"] += 1
                    continue
                g.add({k: p[k] for k in ("name", "qid", "imdb", "sitelinks")}, vecs[0])
                have.add(p["qid"])
                JOB["added"] = len(g)
                since_save += 1
                if since_save >= 200:
                    g.save(path)
                    since_save = 0
            except Exception as e:
                JOB["skipped"] += 1
                _say(f"{p['name']}: {e}")
            if pause:
                time.sleep(pause)
    g.built = time.time()
    g.save(path)
    return g


def _run_build(ctx, limit, min_sitelinks):
    """! @brief The build on its own thread, with the job's state kept current."""
    try:
        g = build(ctx, limit, min_sitelinks)
        _say(f"gallery holds {len(g)} people")
    except Exception as e:
        JOB["error"] = str(e)
        _say(f"build failed: {e}")
    finally:
        JOB.update(running=False, finished=time.time(), phase="")


def start_build(ctx, limit, min_sitelinks):
    """! @brief Start a build on a background thread. @return False when one is running."""
    with _lock:
        if JOB["running"]:
            return False
        JOB.update(running=True, phase="starting", done=0, added=0, skipped=0, total=int(limit),
                   started=time.time(), finished=None, error="", log=[], stop=False)
    threading.Thread(target=_run_build, args=(ctx, limit, min_sitelinks), name="public-figures",
                     daemon=True).start()
    return True
