"""! @file
@brief API documentation: an OpenAPI 3.1 document of every /api/ route, and Swagger UI.
======================================================================
GET /api/openapi.json   the document (spec.py says what it holds and where each
                        part comes from: the URL map, the views' doxygen
                        docstrings, what their source reads, their permission gates)
GET /docs               Swagger UI over it: browse, and "Try it out" with your own
                        session (the page adds the CSRF token to changing requests)

Only the routes of enabled modules exist, so the document matches this server.
It is built in the background at startup (routes do not change while the server
runs); the translated parts (description, module names on the tags) are filled in
per request.

The page's own script is static/api_docs_page.js (not a main-page asset: only
/docs loads it). Swagger UI (swagger-ui-dist, Apache-2.0) is vendored into static/vendor/ by
install.sh / install.bat, the Dockerfile and the portable build, like three.js.
Without it the page still links the raw document.

Settings > Info gets a link to both. Gated by the "api_docs" permission (read).

Plugged into core through host.add_route, host.register_feature,
host.add_settings_section, host.routes and core.auth.is_public.
"""
import os
import threading

from flask import jsonify, render_template

from . import spec

MANIFEST = {
    "id":          "api_docs",
    "name":        "API documentation (OpenAPI)",
    "version":     "1.0.0",
    "description": "An OpenAPI document of every API route on this server, browsable with Swagger UI at /docs.",
    "core":        False,
    "requires":    ["auth"],
    "pip":         [],
    "assets":      [],
}

FEATURE = "api_docs"
DOC_URL = "/api/openapi.json"
PAGE_URL = "/docs"
VENDOR = ("swagger-ui-bundle.js", "swagger-ui.css")


def register(host):
    """! @brief The document and page routes, the permission and the Settings > Info link."""
    core = host.core

    def tr(key, **params):
        """! @brief This module's text `key` ("api_docs.<key>" in locales/) in the request's language."""
        return host.core.t("api_docs." + key, None, **params)

    host.register_feature(FEATURE, "API documentation", section="account", section_label="Account",
                          default="read")

    built = {}       # "doc": the document without its translated texts
    lock = threading.Lock()

    def version():
        """! @brief The VERSION file beside the app, else "dev"."""
        try:
            with open(os.path.join(host.app.root_path, "VERSION"), encoding="utf-8") as fh:
                return fh.read().strip() or "dev"
        except OSError:
            return "dev"

    def structure():
        """! @brief The document, built on first use (routes do not change while running)."""
        with lock:
            if "doc" not in built:
                owners = {r["endpoint"]: r["module_id"] for r in host.routes if r.get("module_id")}
                built["doc"] = spec.build(
                    host.app,
                    title=str(host.config.get("brand_name") or "Custom Image Manager") + " API",
                    version=version(),
                    owners=owners,
                    tag_label=lambda mid: "",
                    is_public=core.auth.is_public,
                    bearer=core.module_loaded("api_keys"),
                )
            return built["doc"]

    def document():
        """! @brief The document with its texts in the request's language: the description,
        and each module tag described by the module's name."""
        doc = structure()
        tags = [dict(t, description=host.core.t(f"{t['name']}.module.name", None) or t["name"])
                if not t["name"].startswith("core: ") else t for t in doc["tags"]]
        return dict(doc, tags=tags, info=dict(doc["info"], description=tr("doc.description")))

    def warm():
        """! @brief Build the document in the background once the server is up, so the
        first visit to /docs does not wait for it (a few seconds on a full install)."""
        threading.Thread(target=structure, name="api_docs_warm", daemon=True).start()

    host.on_startup(warm)

    def vendored():
        """! @brief Swagger UI's files are in static/vendor/."""
        folder = os.path.join(host.app.static_folder or "", "vendor")
        return all(os.path.isfile(os.path.join(folder, f)) for f in VENDOR)

    @host.route(DOC_URL, feature=FEATURE)
    def openapi_json():
        """! @brief The OpenAPI 3.1 document of this server's API.
        @return the document (application/json)
        """
        resp = jsonify(document())
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @host.route(PAGE_URL, feature=FEATURE)
    def docs_page():
        """! @brief Swagger UI over /api/openapi.json (an HTML page)."""
        return render_template("api_docs.html", doc_url=DOC_URL, vendored=vendored())

    def view(_body=None):
        """! @brief Settings > Info: where the document and the page are."""
        return {"rows": [{"label": tr("ui.page"), "value": PAGE_URL},
                         {"label": tr("ui.document"), "value": DOC_URL}],
                "link": {"url": PAGE_URL, "label": tr("ui.open")}}

    host.add_settings_section("info", "api_docs", title="API documentation",
                              text="Every API route on this server, with what it reads and the "
                                   "permission it needs. Try it out with your own session.",
                              status=view, feature=FEATURE)