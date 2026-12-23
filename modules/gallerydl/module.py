"""! @file
@brief gallery-dl fetcher module.
======================================================================
Registers gallery-dl as a FETCHER into the fetch module's registry (found
via host.get_service("fetch")). The generic queue/worker/ingestion lives
in modules/fetch; this module only supplies gallery-dl's fetch operation,
its per-site auth/opts config, and the gallery-dl-specific config UI
endpoints (sites, field discovery, auth). yt-dlp will be an analogous
module that registers its own fetcher and needs none of this.

The fetch contract this satisfies:
    id="gallerydl", label, available(), handles(url), target_key(url)->site,
    fetch(url, tmpdir, on_file), map_meta(meta).
"""

import os
import json
import tempfile
from types import SimpleNamespace

from flask import request, jsonify
from werkzeug.utils import secure_filename

from . import gdl, panels

MANIFEST = {
    "id":          "gallerydl",
    "name":        "gallery-dl fetcher",
    "version":     "1.0.3",
    "description": "Fetch images/galleries from boorus and many sites via "
                   "gallery-dl. Registers as a fetcher in the download queue.",
    "core":        False,
    "requires":    ["fetch"],       # needs the fetch module's registry service
    "after":       ["tagging"],
    "pip":         ["gallery-dl"],
    "pip_optional": ["cryptography"],
    "assets":      [],
}


def register(host):
    def tr(key, **params):
        """! @brief This module's text `key` ("gallerydl.<key>" in locales/) in the request's language."""
        return host.core.t("gallerydl." + key, None, **params)

    fetch = host.get_service("fetch")
    if fetch is None:
        host.logger.info("gallerydl: fetch service unavailable; not registering")
        return

    cfg = host.config
    # {site: {"fields": [every field ever discovered], "hidden": [...]}}.
    # Discovery only ever ADDS fields (a video post exposes keys an image post
    # doesn't); the user hides what they don't want to see.
    host.add_config_key("gdl_fields", default={})
    # {site: {field: target}}, {site: [gallery-dl option lines]}, {site: auth blob}; "" = every site
    for _k in ("gdl_sites", "gdl_opts", "gdl_auth"):
        # an option line can hold a password or a token as well as the login can
        host.add_config_key(_k, default={}, tab="gdl_sites", secret=_k != "gdl_sites")

    def _put(key, change):
        """! @brief Change one of the dict settings through set_config: `change(copy)`
        edits a copy, which replaces the setting (saved by the caller's save_config)."""
        cur = json.loads(json.dumps(cfg.get(key) or {}))
        change(cur)
        host.set_config(key, cur, save=False)

    # -- per-site auth -> gallery-dl opt strings --------------------------
    def _write_cookie_file(folder, key, text):
        """! @brief Cookies as the file gallery-dl reads, in `folder`: a temporary one that goes
        with the job. They are kept only in gdl_auth, which is sealed on disk."""
        path = os.path.join(folder, f"{secure_filename(key) or 'site'}.cookies.txt")
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def _drop_old_cookie_files():
        """! @brief Delete the cookies.txt copies earlier versions left in gdl_cookies/."""
        old = os.path.join(os.path.dirname(os.path.abspath(host.media_dir)), "gdl_cookies")
        for site, auth in (cfg.get("gdl_auth") or {}).items():
            path = os.path.join(old, f"{secure_filename(site or '_global') or 'site'}.txt")
            if (auth or {}).get("cookies_text") and os.path.exists(path):
                os.remove(path)
        if os.path.isdir(old) and not os.listdir(old):
            os.rmdir(old)
    host.on_startup(_drop_old_cookie_files)

    def _cookiestring_to_dict(s):
        out = {}
        for pair in s.replace("\n", ";").split(";"):
            name, eq, value = pair.strip().partition("=")
            if eq and name.strip():
                out[name.strip()] = value.strip()
        return out

    def _compile_auth(site, folder):
        auth = cfg.get("gdl_auth", {}).get(site) or {}
        method = auth.get("method", "none")
        ns = f"extractor.{site}" if site else "extractor"
        opts = []
        if method == "userpass":
            u, p = (auth.get("username") or "").strip(), auth.get("password") or ""
            if u:
                opts += [f"{ns}.username={u}", f"{ns}.password={p}"]
        elif method == "cookies_text":
            text = auth.get("cookies_text") or ""
            if "\t" in text or text.lstrip().startswith("#"):
                # a cookies.txt export: its lines carry their own domains
                opts.append(f"{ns}.cookies={json.dumps(_write_cookie_file(folder, site or '_global', text))}")
            elif text.strip():
                # a pasted "name=value; ..." string has no domain: as a dict, gallery-dl
                # sets the cookies on the site's own domain (a cookies.txt line needs one,
                # and one for "." is sent to no site at all)
                jar = _cookiestring_to_dict(text)
                if jar:
                    opts.append(f"{ns}.cookies={json.dumps(jar)}")
        elif method == "cookies_browser":
            br = (auth.get("browser") or "").strip()
            if br:
                opts.append(f"{ns}.cookies={json.dumps([br])}")
        return opts

    def _resolve_opts(url, folder):
        """! @brief The saved options and login for a URL. @param folder  where a cookie file goes."""
        all_opts = cfg.get("gdl_opts", {})
        dl_opts = list(all_opts.get("", [])) + _compile_auth("", folder)
        has_site = ({k: v for k, v in all_opts.items() if k} or
                    {k: v for k, v in cfg.get("gdl_auth", {}).items() if k})
        if has_site:
            try:
                cat = gdl.site_of(url, opts=dl_opts)
            except gdl.GdlError:
                cat = ""
            if cat:
                dl_opts += list(all_opts.get(cat, [])) + _compile_auth(cat, folder)
        return dl_opts

    def _discover(url):
        """! @brief The fields of one post, read with the site's saved login."""
        with tempfile.TemporaryDirectory(prefix="cim-gdl-") as folder:
            return gdl.discover_fields(url, opts=_resolve_opts(url, folder))

    def _auth_public(site):
        a = cfg.get("gdl_auth", {}).get(site) or {}
        return {"method": a.get("method", "none"), "username": a.get("username", ""),
                "browser": a.get("browser", ""),
                "has_password": bool(a.get("password")),
                "has_cookies": bool(a.get("cookies_text"))}

    def _fields_rec(site):
        """! @brief A copy of the site's {fields, hidden} (change it with _put)."""
        rec = (cfg.get("gdl_fields") or {}).get(site) or {}
        return {"fields": list(rec.get("fields") or []), "hidden": list(rec.get("hidden") or [])}

    def _learn_fields(site, fields):
        """! @brief Union newly discovered fields into the site's known list (never
        removes). Saves only if something actually changed."""
        if not site:
            return
        rec = _fields_rec(site)
        new = [f for f in fields if f not in rec["fields"]]
        if new or site not in cfg.get("gdl_sites", {}):
            rec["fields"] = sorted(rec["fields"] + new)
            _put("gdl_fields", lambda d: d.update({site: rec}))
            _put("gdl_sites", lambda d: d.setdefault(site, {}))
            host.save_config()

    def _site_public(site):
        rec = _fields_rec(site)
        return {"site": site, "fields": rec["fields"], "hidden": rec["hidden"],
                "mapping": cfg.get("gdl_sites", {}).get(site, {}),
                "opts": cfg.get("gdl_opts", {}).get(site, []),
                "auth": _auth_public(site)}

    def _known_sites():
        keys = set()
        for k in ("gdl_fields", "gdl_sites", "gdl_opts", "gdl_auth"):
            keys.update(s for s in cfg.get(k, {}) if s)
        return sorted(keys)

    # -- per-download options (the Fetch dialog / Settings > Fetch defaults) --
    _ARCHIVE = os.path.join(os.path.dirname(host.media_dir), "gdl_archive.sqlite3")
    _IMG = "('jpg', 'jpeg', 'png', 'webp', 'gif', 'avif', 'jxl', 'bmp', 'tif', 'tiff', 'heic')"
    _VID = "('mp4', 'webm', 'mkv', 'mov', 'm4v', 'avi')"
    OPTIONS = [
        {"key": "media", "label": "Files", "kind": "select", "default": "all",
         "options": [{"value": "all", "label": "Everything"},
                     {"value": "images", "label": "Images only"},
                     {"value": "videos", "label": "Videos only"}],
         "help": "Which of the post's files to keep."},
        {"key": "range", "label": "Items", "kind": "text", "default": "",
         "placeholder": "1-50", "group": "Range",
         "help": "Which files of a gallery / search: 1-50 | 1,3,5 | 10-. Empty: all."},
        {"key": "filter", "label": "Filter", "kind": "text", "default": "", "group": "Range",
         "placeholder": "width >= 1000",
         "help": "A gallery-dl image-filter expression over the file's fields "
                 "(see Check fields): width >= 1000 and rating == 's'."},
        {"key": "archive", "label": "Skip files fetched before", "kind": "toggle",
         "default": False, "group": "Library",
         "help": "A download archive, so a watched gallery only pulls new posts "
                 "(duplicates are caught at ingest either way)."},
        {"key": "store_as_is", "label": "Store videos exactly as downloaded", "kind": "toggle",
         "default": False, "group": "Library",
         "help": "Skip the Settings > Media conversion for downloaded videos and audio "
                 "(images still follow it)."},
        {"key": "extra", "label": "Extra gallery-dl options", "kind": "textarea", "default": "",
         "group": "Advanced", "placeholder": "extractor.timeout=30",
         "help": "One key=value per line, for this download, after the site's saved options."},
    ]

    def _job_opts(o):
        """! @brief gallery-dl key=value options for one download's choices."""
        out = []
        flt = [f"({o['filter'].strip()})"] if (o.get("filter") or "").strip() else []
        if o.get("media") == "images":
            flt.append(f"extension in {_IMG}")
        elif o.get("media") == "videos":
            flt.append(f"extension in {_VID}")
        if flt:
            out.append("extractor.image-filter=" + " and ".join(flt))
        if (o.get("range") or "").strip():
            out.append("extractor.image-range=" + o["range"].strip())
        if o.get("archive"):
            out.append("extractor.archive=" + json.dumps(_ARCHIVE))
        out += [l.strip() for l in str(o.get("extra") or "").splitlines() if "=" in l]
        return out

    # -- the fetcher ------------------------------------------------------
    def _fetch(url, tmpdir, on_file=None, options=None):
        # A sidecar that never landed (or a site that omits "category") would
        # otherwise map to no site and lose all metadata: pin the category
        # from the extractor so the saved mapping still applies.
        o = dict(options or {})
        cat = _target_key(url)
        def _on(mpath, meta):
            meta = dict(meta or {})
            meta.setdefault("category", cat)
            if o.get("store_as_is"):
                meta["_store_as_is"] = True     # the core applies it to video / audio only
            if on_file:
                on_file(mpath, meta)
        return gdl.download(url, tmpdir, opts=_resolve_opts(url, tmpdir) + _job_opts(o), on_file=_on)

    def _target_key(url):
        try:
            return gdl.site_of(url)
        except Exception:
            return ""

    def _map_meta(meta):
        cat = (meta or {}).get("category", "")
        mapping = cfg.get("gdl_sites", {}).get(cat, {})
        return gdl.apply_mapping(meta, mapping)

    fetch.register({
        "id": "gallerydl", "label": "gallery-dl", "install": "pip install gallery-dl",
        "available": gdl.available,
        # Only claim URLs an extractor actually matches, so hosts served by
        # another fetcher (yt-dlp for YouTube) aren't swallowed here.
        "handles": lambda t: bool(t) and t.strip().startswith(("http://", "https://"))
                             and gdl._find_extractor(t.strip()) is not None,
        "target_key": _target_key,
        "fetch": _fetch,
        "map_meta": _map_meta,
        "options": OPTIONS,
    })

    # -- gallery-dl-specific config endpoints -----------------------------
    m = host.core

    def api_available():
        return jsonify({"available": gdl.available()})

    def api_fields():
        d = request.get_json(force=True, silent=True) or {}
        url = (d.get("url") or "").strip()
        if not url:
            return jsonify({"success": False, "error": tr("msg.no_url")})
        try:
            found = _discover(url)   # {"site", "fields": [...]}
        except gdl.GdlError as e:
            return jsonify({"success": False, "error": str(e)})
        site = found.get("site") or ""
        _learn_fields(site, found.get("fields") or [])
        # Same shape as /api/gdl/site: `fields` is the site's full known list
        # (this discovery unioned with every earlier one), plus `hidden`.
        return jsonify({"success": True, **_site_public(site),
                        "new_fields": found.get("fields") or []})

    def api_config():
        if request.method == "GET":
            return jsonify({"success": True,
                            "sites": cfg.get("gdl_sites", {}),
                            "fields": cfg.get("gdl_fields", {}),
                            "opts": cfg.get("gdl_opts", {}),
                            "auth": {s: _auth_public(s) for s in cfg.get("gdl_auth", {})}})
        return jsonify(_save_config(request.get_json(force=True, silent=True) or {}))

    def _save_config(d):
        """! @brief Save a site's settings (see api_config) -> {"success": True}."""
        # Two shapes: the modal/settings tab save ONE site - {site,
        # auth:{method,...}, mapping:{...}, hidden:[...], opts:"one per line"} -
        # while a whole-config client sends the maps {sites:{site:mapping},
        # opts:{site:[...]}, auth:{site:blob}}.
        site = (d.get("site") or "").strip()
        if "sites" in d:
            host.set_config("gdl_sites", d["sites"] or {}, save=False)
        if "mapping" in d and site:
            # MERGE: only fields the client mentions change ("ignore" drops
            # one). Fields it didn't render (hidden, or not shown by this
            # post) keep their saved target instead of being wiped.
            def _merge(sites):
                cur = sites.setdefault(site, {})
                for f, t in (d["mapping"] or {}).items():
                    if not t or t == "ignore":
                        cur.pop(f, None)
                    else:
                        cur[f] = t
            _put("gdl_sites", _merge)
        if "hidden" in d and site:
            rec = _fields_rec(site)
            rec["hidden"] = [str(f) for f in (d["hidden"] or [])]
            _put("gdl_fields", lambda fields: fields.update({site: rec}))
        if d.get("forget") and site:
            for k in ("gdl_fields", "gdl_sites", "gdl_opts", "gdl_auth"):
                _put(k, lambda m: m.pop(site, None))
            host.save_config()
            return {"success": True}
        if "opts" in d:
            if isinstance(d["opts"], dict):
                host.set_config("gdl_opts", d["opts"], save=False)
            elif site:                                   # textarea: one option per line
                lines = d["opts"] if isinstance(d["opts"], list) else str(d["opts"] or "").splitlines()
                _put("gdl_opts", lambda m: m.update({site: [l.strip() for l in lines if l.strip()]}))
        if "auth" in d:
            auth = d["auth"] or {}
            per_site = {site: auth} if site and "method" in auth else auth   # flat blob vs {site: blob}
            # pasted cookies: repaired when the tabs of a cookies.txt became spaces, refused
            # when gallery-dl would read none (it would log in without them, silently)
            counted = {}
            for s_, blob in per_site.items():
                if isinstance(blob, dict) and str(blob.get("cookies_text") or "").strip():
                    fixed, n, err = gdl.check_cookies(blob["cookies_text"])
                    if err:
                        return {"success": False, "error": tr("msg.bad_cookies", err=err)}
                    blob["cookies_text"], counted[s_] = fixed, n
            # merge, preserving secrets when the client sends redacted blobs
            existing = json.loads(json.dumps(cfg.get("gdl_auth") or {}))
            for s_, blob in per_site.items():
                if not isinstance(blob, dict):
                    continue
                cur = dict(existing.get(s_, {}))
                # a blank secret is "keep what's on file" (the forms never get the
                # saved one back to resend), never an erase
                cur.update({k: v for k, v in blob.items()
                            if k not in ("has_password", "has_cookies")
                            and not (k in ("password", "cookies_text") and not str(v or "").strip())})
                existing[s_] = cur
            host.set_config("gdl_auth", existing, save=False)
            if counted:
                host.save_config()
                return {"success": True, "cookies": counted.get(site, sum(counted.values()))}
        host.save_config()
        return {"success": True}

    def api_site():
        url = (request.get_json(force=True, silent=True) or {}).get("url", "").strip()
        if not url:
            return jsonify({"success": False, "error": tr("msg.url_required")}), 400
        try:
            site = gdl.site_of(url) or ""
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 400
        if not site:
            return jsonify({"success": False,
                            "error": tr("msg.no_gallery_dl_extractor_matches_that_url")}), 400
        _learn_fields(site, [])          # a URL for a new site registers it
        return jsonify({"success": True, **_site_public(site)})

    def api_sites():
        """! @brief Every site we know anything about, for the settings tab's list."""
        if request.method == "POST":     # {site} -> full record
            site = (request.get_json(force=True, silent=True) or {}).get("site", "").strip()
            if not site:
                return jsonify({"success": False, "error": tr("msg.site_required")}), 400
            return jsonify({"success": True, **_site_public(site)})
        return jsonify({"success": True, "sites": [
            {"site": s, "fields": len(_fields_rec(s)["fields"]),
             "mapped": len(cfg.get("gdl_sites", {}).get(s, {})),
             "auth": _auth_public(s)["method"]} for s in _known_sites()]})

    def api_targets():
        schemas = host.get_service("metadata_schema") or {}
        exif_groups, xmp_groups = [], []
        try:
            for grp in schemas.get("exif", lambda: {})().get("groups", []):
                tags = [f["name"] for f in grp.get("fields", []) if f.get("writable")]
                if tags:
                    exif_groups.append({"group": grp.get("title") or grp.get("name") or "EXIF",
                                        "tags": tags})
        except Exception as e:
            host.logger.error(f"gdl targets exif: {e}")
        try:
            for ns in schemas.get("xmp", lambda: {})().get("namespaces", []):
                toks = [f"Xmp.{ns['ns']}.{f['name']}" for f in ns.get("fields", [])]
                if toks:
                    xmp_groups.append({"group": ns.get("title") or ns["ns"],
                                       "ns": ns["ns"], "tokens": toks})
        except Exception as e:
            host.logger.error(f"gdl targets xmp: {e}")
        return jsonify({"success": True, "exif_groups": exif_groups,
                        "xmp_groups": xmp_groups})

    # the Fetch dialog belongs to the fetch module (it works without gallery-dl);
    # its gallery-dl sections show when this fetcher is registered
    host.add_route("/api/gdl/site", api_site, methods=["POST"], endpoint="gdl_site",
                   feature="fetch", level="write")
    host.add_route("/api/gdl/sites", api_sites, methods=["GET", "POST"], endpoint="gdl_sites",
                   feature="fetch", level="write")
    host.add_route("/api/gdl/targets", api_targets, endpoint="gdl_targets", feature="fetch")
    host.add_route("/api/gdl/available", api_available, endpoint="gdl_available", feature="fetch")
    host.add_route("/api/gdl/fields", api_fields, methods=["POST"], endpoint="gdl_fields",
                   feature="fetch", level="write")
    host.add_route("/api/gdl/config", api_config, methods=["GET", "POST"], endpoint="gdl_config",
                   feature="fetch", level="write")

    # Settings > Fetch sites, declared for every front end (panels.py)
    panels.register(host, SimpleNamespace(
        cfg=cfg, site_public=_site_public, known_sites=_known_sites, fields_rec=_fields_rec,
        save_config=_save_config, site_of=gdl.site_of, learn_fields=_learn_fields,
        discover=_discover))
    host.logger.info("gallerydl: registered fetcher + config endpoints")