"""! @file
@brief Settings > Fetch sites as a declared panel (host.add_panel): every site
gallery-dl knows here, and one site's login, field mapping and extra options in a
form - drawn by the web page and the desktop app alike.

A field's mapping is a select (ignore, tags, description, regions, an EXIF tag, an
XMP property) with a tagging namespace shown for "tags" (saved as "tags:<ns>") and a
token for "XMP property". The namespaces are the tagging module's; while it is off the
"tags" mapping is kept but writes nothing.
"""
from flask import jsonify, request

from modules import ui_kit as ui

from . import gdl

BASE_TARGETS = [["ignore", "Ignore"], ["tags", "Tags"], ["description", "Description"],
                ["regions", "Regions (translation/note boxes)"]]
XMP = "__xmp__"
AUTH = [["none", "No login"], ["userpass", "Username and password"],
        ["cookies_text", "Cookies (paste a cookies.txt)"], ["cookies_browser", "Cookies from a browser"]]
BROWSERS = ["firefox", "chrome", "chromium", "edge", "brave", "vivaldi", "opera", "safari"]


def guess(field):
    """! @brief A first target for a field of a site with no mapping yet."""
    f = field.lower()
    if f.endswith((".notes", ".note")) or f in ("notes", "note"):
        return "regions"
    if "tag" in f:
        return "tags"
    if any(w in f for w in ("desc", "caption", "title", "body", "comment")):
        return "description"
    return "ignore"


def ns_options(namespaces, mapping=None):
    """! @brief The namespace choices of a "tags" mapping: as the source wrote them (a known
    namespace prefix kept, else general), each tagging namespace, and any namespace a saved
    mapping names that the tagging module does not list (so a save keeps it).
    @param namespaces  the tagging module's namespaces ([] while it is off)."""
    opts = [["", "As written (general)"]] + [[n, n] for n in namespaces]
    have = {o[0].casefold() for o in opts}
    for t in (mapping or {}).values():
        ns = gdl.tag_namespace(t)
        if ns and ns.casefold() not in have:
            have.add(ns.casefold())
            opts.append([ns, ns])
    return opts


def mapping_fields(rec, exif_tags, namespaces=(), mapping=None):
    """! @brief The mapping inputs for a site's known, not hidden, fields.
    @param namespaces  the tagging module's namespaces, for the "tags" target's namespace.
    @param mapping     the site's saved mapping {field: target}."""
    targets = BASE_TARGETS + [["exif:" + t, "EXIF " + t] for t in exif_tags] + [[XMP, "XMP property..."]]
    spaces = ns_options(namespaces, mapping)
    out = []
    hide = set(rec.get("hidden") or [])
    for f in rec.get("fields") or []:
        if f in hide:
            continue
        out.append(ui.field("map:" + f, f, "select", options=targets, group="Field mapping"))
        out.append(ui.field("ns:" + f, "  tag namespace", "select", options=spaces, default="",
                            group="Field mapping", show={"map:" + f: ["tags"]}))
        out.append(ui.field("xmp:" + f, "  XMP property", placeholder="Xmp.dc.creator", group="Field mapping",
                            show={"map:" + f: [XMP]}))
    return out


def mapping_values(rec, saved, offered):
    """! @brief The form values for a site's mapping (saved targets, else guesses)."""
    vals = {}
    for f in rec.get("fields") or []:
        t = saved.get(f) or ("ignore" if saved else guess(f))
        if t.startswith("xmp:"):
            vals.update({"map:" + f: XMP, "xmp:" + f: t[4:]})
        elif t == "tags" or t.startswith("tags:"):
            vals.update({"map:" + f: "tags", "ns:" + f: gdl.tag_namespace(t)})
        else:
            vals["map:" + f] = t if t in offered else "ignore"
    return vals


def read_mapping(body):
    """! @brief {field: target} from the form ("ignore" said explicitly: the server merges)."""
    out = {}
    for k, v in body.items():
        if not k.startswith("map:"):
            continue
        f = k[4:]
        if v == XMP:
            tok = str(body.get("xmp:" + f) or "").strip()
            out[f] = "xmp:" + tok if tok else "ignore"
        elif v == "tags":
            ns = gdl.tag_namespace("tags:" + str(body.get("ns:" + f) or ""))
            out[f] = "tags:" + ns if ns else "tags"
        else:
            out[f] = v or "ignore"
    return out


def register(host, k):
    """! @brief Declare the panel. `k`: cfg, site_public, known_sites, fields_rec, save_config,
    site_of(url), discover(url) -> {site, fields}, learn_fields(site, fields)."""
    T = lambda key, default, **p: host.core.t("gallerydl." + key, default, **p)

    def exif_tags():
        """! @brief The EXIF tags the metadata schema offers for mapping."""
        schemas = host.get_service("metadata_schema") or {}
        try:
            return [f["name"] for g in schemas.get("exif", lambda: {})().get("groups", [])
                    for f in g.get("fields", []) if f.get("writable")]
        except Exception:
            return []

    def site_form(site, note=""):
        """! @brief A form reply holding one site: its login, mapping, hidden list and options."""
        pub = k.site_public(site)
        a = pub["auth"]
        tags = exif_tags()
        offered = {t[0] for t in BASE_TARGETS} | {"exif:" + t for t in tags}
        fields = [ui.field("hidden", "Hide fields", "checks",
                           options=[[f, f] for f in pub["fields"]], group="Fields")] if pub["fields"] else []
        tg = host.get_service("tagging")
        fields += mapping_fields({"fields": pub["fields"], "hidden": pub["hidden"]}, tags,
                                 tg.namespaces() if tg is not None else [], pub["mapping"])
        vals = {"site": site, "method": a["method"], "username": a["username"], "password": "",
                "cookies_text": "", "browser": a["browser"] or "firefox", "opts": "\n".join(pub["opts"]),
                "hidden": list(pub["hidden"]), **mapping_values(pub, pub["mapping"], offered)}
        state = []
        if a["has_password"]:
            state.append(T("ui.password_on_file", "a password is on file (blank keeps it)"))
        if a["has_cookies"]:
            state.append(T("ui.cookies_on_file", "cookies are on file (blank keeps them)"))
        if not pub["fields"]:
            state.append(T("ui.no_fields", "No fields known yet: Check fields with a post's URL."))
        return {"id": "site", "fields": fields, "values": vals, "note": " ".join([note] + state).strip()}

    def resolve(text):
        """! @brief The site a typed name or URL refers to."""
        text = str(text or "").strip()
        if text.startswith(("http://", "https://")):
            site = k.site_of(text) or ""
            if site:
                k.learn_fields(site, [])
            return site
        return text

    def sites_view():
        """! @brief The configured sites list."""
        items = []
        for s in k.known_sites():
            rec = k.fields_rec(s)
            mapped = len(k.cfg.get("gdl_sites", {}).get(s, {}))
            login = k.site_public(s)["auth"]["method"] != "none"
            items.append({"title": s, "badge": T("ui.login", "login") if login else "",
                          "lines": [T("ui.mapped_n", "{m}/{n} fields mapped", m=mapped, n=len(rec["fields"]))],
                          "actions": [
                              ui.row_action(T("ui.edit", "Edit"), url="/api/gdl/site_form", body={"site": s}),
                              ui.row_action(T("ui.forget", "Forget"), url="/api/gdl/config",
                                            body={"site": s, "forget": True}, variant="danger",
                                            confirm=T("ui.forget_confirm", "Forget everything about {site}?",
                                                      site=s))]})
        return {"items": items, "empty": T("ui.no_sites", "No sites yet: add one by a URL of it.")}

    def load(body):
        """! @brief Load a site's settings into the form."""
        site = resolve(body.get("site"))
        if not site:
            return {"success": False, "error": T("ui.unknown_site", "No gallery-dl extractor knows that site.")}
        return {"form": site_form(site)}

    def check(body):
        """! @brief Check which site a URL belongs to."""
        url = str(body.get("url") or "").strip()
        if not url:
            return {"success": False, "error": T("msg.no_url", "Give a URL of one post of the site.")}
        try:
            found = k.discover(url)
        except Exception as e:  # gallery-dl could not read the post
            return {"success": False, "error": str(e)}
        site = found.get("site") or ""
        k.learn_fields(site, found.get("fields") or [])
        return {"form": site_form(site, T("ui.fields_found", "{n} fields in that post.",
                                          n=len(found.get("fields") or [])))}

    def save(body):
        """! @brief Save a site's settings."""
        site = resolve(body.get("site"))
        if not site:
            return {"success": False, "error": T("ui.pick_site", "Name the site (or load one) first.")}
        auth = {"method": body.get("method") or "none"}
        for key in ("username", "password", "cookies_text", "browser"):
            if body.get(key) not in (None, ""):
                auth[key] = body[key]
        out = k.save_config({"site": site, "auth": auth, "mapping": read_mapping(body),
                             "hidden": list(body.get("hidden") or []), "opts": body.get("opts") or ""})
        if not out.get("success"):
            return out
        msg = T("ui.saved", "Saved {site}.", site=site)
        if out.get("cookies"):
            msg += " " + T("ui.cookies_read", "gallery-dl reads {n} cookie(s) from it.", n=out["cookies"])
        return {"message": msg, "form": site_form(site)}

    def api_site_form():
        """! @brief POST the site form's fields for a site."""
        site = resolve((request.get_json(silent=True) or {}).get("site"))
        if not site:
            return jsonify({"success": False, "error": T("ui.unknown_site", "unknown site")}), 400
        return jsonify({"success": True, "form": site_form(site)})
    host.add_route("/api/gdl/site_form", api_site_form, methods=["POST"], endpoint="gdl_site_form",
                   feature="fetch", level="write")

    host.add_panel("gdl_sites", "Fetch sites", place="settings", feature="fetch", icon="\u2b07",
                   admin_only=False, blocks=[
                       ui.text(T("ui.intro", "gallery-dl per site: the login it fetches with, where each field "
                                             "of a post goes (tags, description, regions, EXIF, XMP), and extra "
                                             "gallery-dl options.")),
                       ui.status(sites_view, id="sites"),
                       ui.form("site", [
                           ui.field("site", "Site (or a URL on it)", placeholder="danbooru"),
                           ui.field("method", "Login", "select", options=AUTH, default="none", group="Login"),
                           ui.field("username", "Username", group="Login", show={"method": ["userpass"]}),
                           ui.field("password", "Password", "password", group="Login",
                                    show={"method": ["userpass"]}),
                           ui.field("cookies_text", "Cookies (Netscape cookies.txt)", "textarea", rows=3,
                                    group="Login", show={"method": ["cookies_text"]}),
                           ui.field("browser", "Browser", "select", options=[[b, b.title()] for b in BROWSERS],
                                    default="firefox", group="Login", show={"method": ["cookies_browser"]}),
                           ui.field("opts", "Extra gallery-dl options (one key=value per line)", "textarea",
                                    rows=2, placeholder="extractor.timeout=30", group="Advanced"),
                       ], actions=[
                           ui.action("load", "Load", run=load, level="write"),
                           ui.action("check", "Check fields", run=check,
                                     ask={"label": "A URL of one post on the site", "field": "url"}),
                           ui.action("save", "Save", run=save, variant="primary"),
                       ]),
                   ])
    # the Fetch dialog says where gallery-dl's per-site settings are
    host.extend_panel("fetch", [ui.text(T("ui.dialog_hint", "gallery-dl site logins and field mapping: "
                                                            "Settings > Fetch sites."), id="gdl_hint")])
