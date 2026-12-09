"""! @file
@brief API documentation: the docstring parser, what the source reader finds (query
args with types, JSON keys through request.json / get_json / helpers / the audit
decorator, form fields and files, host-made routes), path parameters, permissions,
and the served document (valid OpenAPI 3.1, module tags) and page."""
import functools

import pytest
from flask import Flask, request

from modules.api_docs import spec


# -- the parser ------------------------------------------------------------------
def test_docstring():
    d = spec.parse_docstring('''! @brief Set an album's order. Longer words follow.
        More text here.

        @param album  the album's name,
                      spanning two lines
        @return {success}
        ''')
    assert d["summary"] == "Set an album's order."
    assert "Longer words follow." in d["description"] and "More text here." in d["description"]
    assert d["params"]["album"] == "the album's name, spanning two lines"
    assert d["returns"] == "{success}"
    assert spec.parse_docstring(None)["summary"] == ""


def test_openapi_path():
    assert spec.openapi_path("/api/x/<int:id>/<path:rel>/<name>") == "/api/x/{id}/{rel}/{name}"


# -- a small app with every kind of read -------------------------------------------
def gate(feature, level="read", fields=()):
    """! @brief Stands in for require_feature: marks the wrapper as the core's does."""
    def deco(fn):
        @functools.wraps(fn)
        def wrap(*a, **k):
            return fn(*a, **k)
        wrap._cim_gate = (feature, level)
        return wrap
    return deco


def body():
    """! @brief A module's body helper."""
    return request.get_json(silent=True) or {}


def _target(d):
    return d.get("album"), d.get("extra_from_helper")


def _reads_itself():
    return request.json.get("face_id")


@pytest.fixture(scope="module")
def mini():
    app = Flask("mini")

    @app.route("/api/items/<int:item_id>/<path:rel>", methods=["GET", "POST"])
    @gate("tab.items", "write", fields=("note",))
    def item(item_id, rel):
        """! @brief Change an item.
        @param item_id  the item
        @param page     which page
        """
        page = request.args.get("page", 1, type=int)
        tags = request.args.getlist("tag")
        d = request.json or {}
        n = int(d.get("count", 0))
        _target(d)
        _reads_itself()
        if "flag" in d:
            pass
        return {"page": page, "tags": tags, "n": n}

    @app.route("/api/upload", methods=["POST"])
    def upload():
        f = request.files["file"]
        folder = request.form.get("folder", "")
        return {"ok": bool(f) and folder is not None}

    @app.route("/api/helper", methods=["POST"])
    def helper_body():
        """! @brief Reads through body()."""
        return {"x": body().get("x")}

    @app.route("/api/open")
    def open_route():
        return {}

    def ui_section_x_run(b):
        return {"y": b.get("y")}

    def make_view(fn):
        def view():
            return fn(request.get_json(silent=True) or {})
        view.__name__ = "ui_section_x_run"
        return view
    app.add_url_rule("/api/ui/mod/section/x/run", "ui", make_view(ui_section_x_run), methods=["POST"])

    def admin_only(fn):
        @functools.wraps(fn)
        def wrap():
            return fn()
        wrap._cim_admin = True
        return wrap
    app.add_url_rule("/api/admin_thing", "admin_thing", admin_only(open_route), methods=["POST"])

    return spec.build(app, title="t", version="1", owners={"ui": "mod"}, tag_label=lambda m: m,
                      is_public=lambda p: p == "/api/open", bearer=True)


def test_reads_and_types(mini):
    post = mini["paths"]["/api/items/{item_id}/{rel}"]["post"]
    params = {p["name"]: p for p in post["parameters"]}
    assert params["item_id"]["in"] == "path" and params["item_id"]["schema"] == {"type": "integer"}
    assert params["item_id"]["description"] == "the item"
    assert "may contain /" in params["rel"]["description"]
    assert params["page"]["schema"] == {"type": "integer"} and params["page"]["description"] == "which page"
    assert params["tag"]["schema"]["type"] == "array"
    props = post["requestBody"]["content"]["application/json"]["schema"]["properties"]
    assert props["count"] == {"type": "integer"}                     # int(d.get("count"))
    assert {"note", "flag", "album", "extra_from_helper", "face_id"} <= set(props)
    assert post["x-cim-permission"] == {"feature": "tab.items", "level": "write"}
    assert set(post["responses"]) == {"200", "401", "403"}
    get = mini["paths"]["/api/items/{item_id}/{rel}"]["get"]
    assert "requestBody" not in get and get["summary"] == "Change an item."
    assert get["operationId"] != post["operationId"]


def test_form_files_helpers_and_host_routes(mini):
    up = mini["paths"]["/api/upload"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert up["properties"]["file"] == {"type": "string", "format": "binary"} and "folder" in up["properties"]
    assert "x" in mini["paths"]["/api/helper"]["post"]["requestBody"]["content"]["application/json"]["schema"]["properties"]
    ui = mini["paths"]["/api/ui/mod/section/x/run"]["post"]
    assert ui["tags"] == ["mod"]
    assert "y" in ui["requestBody"]["content"]["application/json"]["schema"]["properties"]


def test_public_admin_and_security(mini):
    op = mini["paths"]["/api/open"]["get"]
    assert op["security"] == [] and "401" not in op["responses"] and op["tags"] == ["core: open"]
    adm = mini["paths"]["/api/admin_thing"]["post"]
    assert "Admins only." in adm["description"] and "403" in adm["responses"]
    assert {"sessionCookie", "csrfToken", "bearerAuth"} == set(mini["components"]["securitySchemes"])


def test_mini_document_is_valid_openapi(mini):
    validator = pytest.importorskip("openapi_spec_validator")
    validator.validate(mini)


# -- the served document and page ---------------------------------------------------
def test_served_document(client):
    r = client.get("/api/openapi.json")
    assert r.status_code == 200
    doc = r.get_json()
    assert doc["openapi"] == "3.1.0" and len(doc["paths"]) > 100
    tags = {t["name"]: t.get("description") for t in doc["tags"]}
    assert tags["api_docs"] == "API documentation (OpenAPI)"            # the module's catalog name
    me = doc["paths"]["/api/openapi.json"]["get"]
    assert me["x-cim-permission"] == {"feature": "api_docs", "level": "read"} and me["tags"] == ["api_docs"]
    assert doc["paths"]["/api/auth/login"]["post"]["security"] == []
    login_body = doc["paths"]["/api/auth/login"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    assert {"username", "password"} <= set(login_body["properties"])
    validator = pytest.importorskip("openapi_spec_validator")
    validator.validate(doc)


def test_page(client):
    r = client.get("/docs")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "/api/openapi.json" in html
    assert ("swagger-ui-bundle.js" in html) or ("Swagger UI is not installed" in html)