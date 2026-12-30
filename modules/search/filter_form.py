"""! @file
@brief The filter builder and the sort menu of the search box as a declared dialog, for the desktop
app (the page draws its own: static/search_filter.js, static/search_sort.js). parse() and compose()
read and write the search tokens as search_filter.js does."""
import re

from flask import request

from modules import ui_kit as ui

DATE_FIELDS = ("date", "datetime", "dateoriginal", "capture_date", "datedigitized", "modified")
KINDS = ("photo", "video", "raw")
ORIENTS = ("portrait", "landscape", "square", "wide", "ultrawide", "tall")
SORT_KEYS = ("path", "filename", "date", "mtime", "width", "height", "pixels", "ratio", "minside", "maxside",
             "tagcount", "name", "people", "rating")
BLANK = {"text": "", "date_field": "date", "date_from": "", "date_to": "", "people": "", "tags_in": "", "tags_out": "",
         "rating": "", "media": "", "camera": "", "place": "", "near": "", "orientation": "", "short_side": "",
         "fav": False, "sort": "", "descending": False}
WORDS = re.compile(r'(?:[^\s"]+|"[^"]*"?)+')
DAY = r"\d{4}-\d{2}-\d{2}"
DATE = re.compile(rf"^({'|'.join(DATE_FIELDS)}|capturedate):(>=|<=)?({DAY})(?:\.\.({DAY}))?$", re.I)
SIZE = re.compile(r"^(width|height|min|max)(:(<=|>=|<|>|=)?\d+(\.\.\d+)?|(<=|>=|<|>|=)\d+)$", re.I)


def is_ranked(q):
    """! @brief True for a semantic search (sem: / ~): one sentence, not tokens."""
    return bool(re.match(r"\s*(sem:|~)", q or "", re.I))


def terms(text):
    """! @brief The entries of a comma separated field."""
    return [x.strip() for x in str(text or "").split(",") if x.strip()]


def take(st, tok):
    """! @brief Put one token into the form's values. @return False when the form has no field for it."""
    m = re.match(r"^min:?>=(\d+)$", tok, re.I)
    if m and not st["short_side"]:
        st["short_side"] = m[1]
        return True
    if ":" not in tok and not SIZE.match(tok):
        st["text"] = (st["text"] + " " + tok).strip()
        return True
    m = DATE.match(tok)
    if m and not st["date_from"] and not st["date_to"]:
        name, op, a, b = m[1].lower(), m[2], m[3], m[4]
        if b and op:
            return False
        st["date_field"] = "capture_date" if name == "capturedate" else name
        st["date_from"] = "" if op == "<=" else a
        st["date_to"] = b or ("" if op == ">=" else a)
        return True
    key, _, val = tok.partition(":")
    key, low = key.lower(), val.lower()
    if key == "name":
        found = terms(val)
        if not found or "|" in val or any(x.startswith("-") for x in found):
            return False
        st["people"] = ", ".join(terms(st["people"]) + [x.lstrip("+") for x in found])
        return True
    if key in ("tag", "-tag"):
        tag, field = val.strip('"').strip(), "tags_in" if key == "tag" else "tags_out"
        if not tag or "," in tag:
            return False
        st[field] = ", ".join(terms(st[field]) + [tag])
        return True
    m = re.match(r"^exif:model:(.+)$", tok, re.I)
    if m and not st["camera"]:
        st["camera"] = m[1].replace("%", " ")
        return True
    if key == "sort" and not st["sort"] and low.lstrip("-") in SORT_KEYS:
        st["sort"], st["descending"] = low.lstrip("-"), low.startswith("-")
        return True
    for field, name, ok, value in (("rating", "rating", re.match(r"^>=\d+$", val), val[2:]), ("media", "kind", low in KINDS, low),
                                   ("place", "location", val, val.strip('"').replace("*", " ")), ("near", "near", val, val),
                                   ("orientation", "ratio", low in ORIENTS, low)):
        if key == name and ok and not st[field]:
            st[field] = value
            return True
    if key == "fav" and low in ("", "yes", "me"):
        st["fav"] = True
        return True
    return False


def parse(q):
    """! @brief A search as the form's values and the tokens the form has no field for, in their order."""
    st, keep = dict(BLANK), []
    if is_ranked(q):
        return st, [q.strip()]
    for tok in WORDS.findall(q or ""):
        if not take(st, tok):
            keep.append(tok)
    return st, keep


def tokens(st):
    """! @brief The search tokens of the form's values (its text and sort apart)."""
    st = {k: st.get(k) if st.get(k) is not None else v for k, v in BLANK.items()}
    text = lambda k: str(st[k]).strip()
    joined = lambda s, by="*": re.sub(r"\s+", by, s.strip())
    quoted = lambda s: '"{}"'.format(s.replace('"', "")) if re.search(r'[\s"]', s) else s
    out, name, a, b = [], st["date_field"] or "date", text("date_from"), text("date_to")
    if a and b:
        out.append(f"{name}:{a}" if a == b else f"{name}:{a}..{b}")
    elif a or b:
        out.append(f"{name}:>={a}" if a else f"{name}:<={b}")
    if terms(st["people"]):
        out.append("name:" + ",".join(joined(x) for x in terms(st["people"])))
    out += ["tag:" + quoted(x) for x in terms(st["tags_in"])] + ["-tag:" + quoted(x) for x in terms(st["tags_out"])]
    for field, token in (("rating", "rating:>="), ("media", "kind:")):
        if text(field):
            out.append(token + text(field))
    for field, token, by in (("camera", "exif:Model:", "%"), ("place", "location:", "*"), ("near", "near:", "")):
        if text(field):
            out.append(token + joined(text(field), by))
    if st["fav"]:
        out.append("fav:yes")
    if text("orientation"):
        out.append("ratio:" + text("orientation"))
    if re.fullmatch(r"\d+", text("short_side")) and int(text("short_side")):
        out.append(f"min>={int(text('short_side'))}")
    return out


def compose(st, q):
    """! @brief The search `q` with the form's values in place of the ones it had. Filters do not
    apply to a ranked search: a filled form replaces it, an empty one leaves it."""
    own = [str(st.get("text") or "").strip()] + tokens(st)
    sort = ["sort:" + ("-" if st.get("descending") else "") + (st.get("sort") or "path")] \
        if st.get("sort") or st.get("descending") else []
    if is_ranked(q):
        return " ".join(x for x in own + sort if x) or q.strip()
    return " ".join(x for x in own[:1] + parse(q)[1] + own[1:] + sort if x)


def register(host, *, tr):
    """! @brief Declare the dialog and its button. @param tr  the module's text lookup."""
    t = lambda key, **kw: tr("ui.f." + key, **kw)

    def fields():
        """! @brief The fields whose tokens are registered, for who may search by them."""
        has = lambda p: p in host.search_types and (
            not host.search_type_features.get(p) or host.can(host.search_type_features[p]))
        pick = lambda key, label, options: ui.field(key, label, "select", default="", options=[("", t("any"))] + options)
        rows = [(None, ui.field("text", t("text"), placeholder=t("text_ph"))),
                (None, ui.field("date_field", t("date"), "select", default="date", options=[(k, t("date_field." + k)) for k in DATE_FIELDS])),
                (None, ui.field("date_from", t("from"), placeholder="2024-01-31")),
                (None, ui.field("date_to", t("to"), placeholder="2024-12-31")),
                ("name:", ui.field("people", t("people"), placeholder=t("people_ph"))),
                ("tag:", ui.field("tags_in", t("tags"), placeholder=t("tags_in_ph"))),
                ("tag:", ui.field("tags_out", t("tags_without"), placeholder=t("tags_out_ph"))),
                ("rating:", pick("rating", t("rating"), [(str(n), t("stars_min", n=n)) for n in range(1, 5)] + [("5", t("stars_5"))])),
                ("kind:", pick("media", t("media"), [(k, t("kind." + k)) for k in KINDS])),
                ("exif:", ui.field("camera", t("camera"), placeholder=t("camera_ph"))),
                ("location:", ui.field("place", t("place"), placeholder=t("place_ph"))),
                ("near:", ui.field("near", t("near"), placeholder=t("near_ph"))),
                ("ratio:", pick("orientation", t("orientation"), [(k, t("orient." + k)) for k in ORIENTS])),
                (None, ui.field("short_side", t("short_side"), placeholder=t("short_side_ph"))),
                ("fav:", ui.field("fav", t("favorites"), "toggle")),
                (None, ui.field("sort", tr("ui.sort"), "select", default="", options=[("", tr("ui.sort_key.default"))] + [
                    (k, tr("ui.sort_key." + k)) for k in SORT_KEYS if k in host.sort_keys])),
                (None, ui.field("descending", tr("ui.descending"), "toggle"))]
        return [f for need, f in rows if need is None or has(need)]

    def view():
        """! @brief The form filled from the search box."""
        q = request.args.get("q") or ""
        out = {"forms": {"filter": {"fields": fields(), "values": parse(q)[0]}}}
        if is_ranked(q):
            out["lines"] = [{"text": t("sem_note"), "tone": "warn"}]
        return out

    def apply(body):
        """! @brief The search of the form: the front end puts it into the box and lists it."""
        bad = next((v for v in (body.get("date_from"), body.get("date_to")) if v and not re.fullmatch(DAY, str(v).strip())), None)
        if bad:
            return {"success": False, "error": t("bad_date", value=bad)}
        return {"success": True, "query": compose(body, str(body.get("q") or ""))}

    def clear(body):
        q = str(body.get("q") or "")
        return {"success": True, "query": q if is_ranked(q) else " ".join(parse(q)[1])}
    host.add_panel("search_filter", t("filters_sort"), place="dialog", feature="tab.gallery", web=False, blocks=[
        ui.status(view),
        ui.form("filter", [], columns=2, actions=[
            ui.action("apply", t("search"), run=apply, level="read", variant="primary", on_done="close"),
            ui.action("clear", t("clear"), run=clear, level="read", variant="neutral", on_done="close")])])
    host.add_button("gallery_tools", "search_filter", t("filters_sort"), opens="search_filter", needs=None,
                    feature="tab.gallery", level="read", variant="neutral", web=False)
