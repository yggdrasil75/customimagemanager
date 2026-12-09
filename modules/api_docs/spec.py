"""! @file
@brief An OpenAPI 3.1 document from a Flask app's URL map, with nothing to maintain by hand.

What each operation carries, and where it comes from:
  * path and its parameters: the URL rule (int / float converters typed, a path
    converter noted as "may contain /");
  * methods: the rule's (HEAD and OPTIONS left out);
  * summary / description / parameter descriptions: the view's doxygen docstring
    (`@brief`, the text after it, `@param name ...`, `@return ...`);
  * query parameters, JSON body keys and form fields / files: read from the view's
    source with `ast` (request.args.get("x", type=int), body.get("k"), int(d["n"]),
    request.files["file"], ...). The source file is parsed, never imported, so it
    works on a native (Cython) build too, where the .py stays beside the .so;
  * permission: the feature gate require_feature left on the view (`_cim_gate`), an
    admin-only route (`_cim_admin`), or no session needed (a public path);
  * tag: the module that registered the route, else "core: <first path segment>".

The keys found are what the code reads, so a key read only by a helper the view
calls (beyond two levels of same-file helpers) is not listed; the JSON body
schema leaves additional properties allowed for that.
"""
import ast
import inspect
import os
import re
import sys
import threading

## @brief Converter class name -> schema of the path parameter.
CONVERTERS = {
    "IntegerConverter": {"type": "integer"},
    "FloatConverter": {"type": "number"},
    "UUIDConverter": {"type": "string", "format": "uuid"},
}
## @brief A cast around a read value -> its schema type.
CASTS = {"int": "integer", "float": "number", "bool": "boolean", "str": "string",
         "list": "array", "dict": "object"}
_RULE_ARG = re.compile(r"<(?:[A-Za-z_]\w*(?:\([^)]*\))?:)?([A-Za-z_]\w*)>")

_AST_CACHE = {}
_AST_LOCK = threading.Lock()


def openapi_path(rule):
    """! @brief "/api/x/<int:id>/<path:rel>" -> "/api/x/{id}/{rel}"."""
    return _RULE_ARG.sub(r"{\1}", rule)


def parse_docstring(doc):
    """! @brief A doxygen docstring as {summary, description, params: {name: text}, returns}."""
    out = {"summary": "", "description": "", "params": {}, "returns": ""}
    if not doc:
        return out
    text = inspect.cleandoc(doc)
    if text.startswith("!"):
        text = text[1:].lstrip()
    body, cur = [], None          # cur: ("param", name) / ("return",) while a tag continues
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"@param(?:\[[^\]]*\])?\s+(\w+)\s*(.*)", s)
        if m:
            cur = ("param", m.group(1))
            out["params"][m.group(1)] = m.group(2).strip()
            continue
        if s.startswith(("@return", "@returns")):
            cur = ("return",)
            out["returns"] = s.split(None, 1)[1] if " " in s else ""
            continue
        if s.startswith("@brief"):
            cur = None
            body.append(s[len("@brief"):].strip())
            continue
        if s.startswith("@"):     # @note, @throws, ...: kept as text
            cur = None
            body.append(s[1:])
            continue
        if cur and s:
            if cur[0] == "param":
                out["params"][cur[1]] = (out["params"][cur[1]] + " " + s).strip()
            else:
                out["returns"] = (out["returns"] + " " + s).strip()
            continue
        cur = None
        body.append(s)
    paras = re.split(r"\n\s*\n", "\n".join(body).strip())
    first = paras[0] if paras else ""
    # the summary is the first sentence of the first paragraph; the rest is the description
    m = re.match(r"(.+?\.)(\s|$)", " ".join(first.split()))
    out["summary"] = (m.group(1) if m else " ".join(first.split()))[:200]
    rest = " ".join(first.split())[len(out["summary"]):].strip()
    out["description"] = "\n\n".join(p for p in [rest] + [" ".join(p.split()) for p in paras[1:]] if p)
    return out


# -- finding a view's source -------------------------------------------------------
def _source_file(fn):
    """! @brief The .py file a function was defined in (also for a compiled module)."""
    mod = sys.modules.get(getattr(fn, "__module__", "") or "")
    path = getattr(mod, "__file__", None) if mod else None
    if not path:
        code = getattr(fn, "__code__", None)
        path = getattr(code, "co_filename", None)
    if not path:
        return None
    if not path.endswith(".py"):  # x.cpython-312-x86_64-linux-gnu.so -> x.py
        base = os.path.basename(path).split(".", 1)[0]
        path = os.path.join(os.path.dirname(path), base + ".py")
    return path if os.path.isfile(path) else None


def _parsed(path):
    """! @brief (tree, {function name: [nodes]}, json helper names) of a file, cached."""
    with _AST_LOCK:
        hit = _AST_CACHE.get(path)
    if hit is not None:
        return hit
    try:
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
    except (OSError, SyntaxError, ValueError):
        tree = None
    defs, helpers = {}, set()
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs.setdefault(node.name, []).append(node)
                # def body(): return request.get_json(silent=True) or {}
                if any(isinstance(n, ast.Return) and n.value is not None and _has_get_json(n.value, set())
                       for n in ast.walk(node)):
                    helpers.add(node.name)
    hit = (tree, defs, helpers)
    with _AST_LOCK:
        _AST_CACHE[path] = hit
    return hit


def _first_line(fn):
    """! @brief The line a function's code starts on (its first decorator), or None."""
    code = getattr(fn, "__code__", None)
    return getattr(code, "co_firstlineno", None)


def find_def(fn):
    """! @brief (FunctionDef node, the file's json helper names, the file's defs by name)
    for a function, or (None, set(), {})."""
    path = _source_file(fn)
    if not path:
        return None, set(), {}
    _tree, defs, helpers = _parsed(path)
    nodes = defs.get(getattr(fn, "__name__", ""), [])
    line = _first_line(fn)
    for n in nodes:
        starts = {n.lineno} | {d.lineno for d in n.decorator_list}
        if line in starts:
            return n, helpers, defs
    return (nodes[0] if len(nodes) == 1 else None), helpers, defs


def target_of(view):
    """! @brief The function that holds a view's logic, and the name its JSON body has
    when it is passed in rather than read (host-made routes: fn(body)).
    @return (function, body argument name or None)
    """
    fn = inspect.unwrap(view)
    cells = dict(zip(getattr(getattr(fn, "__code__", None), "co_freevars", ()) or (),
                     [c.cell_contents for c in (fn.__closure__ or ())]))
    inner = cells.get("fn")
    if getattr(fn, "__name__", "").startswith("ui_") and callable(inner):
        inner = inspect.unwrap(inner)
        try:
            first = next(iter(inspect.signature(inner).parameters), None)
        except (TypeError, ValueError):
            first = None
        return inner, first
    return fn, None


# -- reading what a view reads ------------------------------------------------------
def _attr_chain(node):
    """! @brief "request.args.get" for an attribute chain, else ""."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _has_get_json(node, helpers):
    """! @brief The expression reads the JSON body: request.json, request.get_json(), or a
    helper that returns it."""
    for n in ast.walk(node):
        if isinstance(n, ast.Attribute) and _attr_chain(n) == "request.json":
            return True
        if isinstance(n, ast.Call):
            chain = _attr_chain(n.func)
            if chain.endswith("get_json") or (isinstance(n.func, ast.Name) and n.func.id in helpers):
                return True
    return False


def _const_str(node):
    """! @brief The string of a string literal node, else None."""
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _kw(call, name):
    """! @brief The value node of keyword `name` in a call, or None."""
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


def reads(node, helpers, body_arg=None, defs=None, depth=2):
    """! @brief What a view reads from the request.
    @param defs   the file's functions by name: a helper the JSON body is passed to
                  (`_album_edit_target(d)`) is read too, `depth` levels down.
    @return {"query": {name: schema}, "json": {name: schema}, "form": {name: schema},
             "files": {name: schema}, "json_body": bool}
    """
    out = {"query": {}, "json": {}, "form": {}, "files": {}, "json_body": False}
    if node is None:
        return out
    defs = defs or {}
    # keys the audit decorator logs: @require_feature(..., fields=("album", "sort"))
    for dec in getattr(node, "decorator_list", []):
        fields = _kw(dec, "fields") if isinstance(dec, ast.Call) else None
        if isinstance(fields, (ast.Tuple, ast.List)):
            for e in fields.elts:
                if _const_str(e):
                    out["json"].setdefault(_const_str(e), {})
    parents = {}
    for p in ast.walk(node):
        for c in ast.iter_child_nodes(p):
            parents[c] = p
    json_vars = {body_arg} if body_arg else set()
    if body_arg:
        out["json_body"] = True
    # names bound to the JSON body: d = request.get_json(silent=True) or {}
    for n in ast.walk(node):
        if isinstance(n, ast.Assign) and _has_get_json(n.value, helpers):
            out["json_body"] = True
            json_vars |= {t.id for t in n.targets if isinstance(t, ast.Name)}
        elif isinstance(n, ast.Call) and _has_get_json(n, helpers):
            out["json_body"] = True

    def cast_of(n):
        """! @brief The schema a read value is cast to (int(d["n"]) -> integer)."""
        p = parents.get(n)
        if isinstance(p, ast.Call) and isinstance(p.func, ast.Name) and p.func.id in CASTS and n in p.args:
            return {"type": CASTS[p.func.id]}
        return {}

    def is_json_source(src):
        """! @brief `src` is the JSON body (a name bound to it, or a get_json call)."""
        return (isinstance(src, ast.Name) and src.id in json_vars) or _has_get_json(src, helpers)

    def put(where, key, schema):
        """! @brief Record a read; a typed sighting beats an untyped one."""
        if key and (key not in out[where] or (schema and not out[where][key])):
            out[where][key] = schema

    for n in ast.walk(node):
        # a helper in the same file the view calls reads the request too (_face_request(),
        # or _album_edit_target(d) with the body handed over): its reads are the view's
        if (depth > 0 and isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and len(defs.get(n.func.id, [])) == 1 and defs[n.func.id][0] is not node):
            helper = defs[n.func.id][0]
            names = [x.arg for x in helper.args.args]
            passed = next((names[i] for i, x in enumerate(n.args)
                           if i < len(names) and isinstance(x, ast.Name) and x.id in json_vars), None)
            sub = reads(helper, helpers, passed, defs, depth - 1)
            if sub["json_body"] and not passed:
                out["json_body"] = True
            for where in ("query", "json", "form", "files"):
                for k, v in sub[where].items():
                    put(where, k, v)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.args:
            key = _const_str(n.args[0])
            src, meth = n.func.value, n.func.attr
            chain = _attr_chain(src)
            if key is None or meth not in ("get", "getlist"):
                continue
            if chain in ("request.args", "request.values"):
                t = _kw(n, "type")
                schema = {"type": CASTS[t.id]} if isinstance(t, ast.Name) and t.id in CASTS else cast_of(n)
                put("query", key, {"type": "array", "items": {"type": "string"}} if meth == "getlist" else schema)
            elif chain == "request.form":
                put("form", key, {"type": "array", "items": {"type": "string"}} if meth == "getlist" else cast_of(n))
            elif chain == "request.files":
                put("files", key, {"type": "string", "format": "binary"})
            elif meth == "get" and is_json_source(src):
                put("json", key, cast_of(n))
        elif isinstance(n, ast.Subscript):
            key = _const_str(n.slice)
            if key is None or not isinstance(n.ctx, ast.Load):
                continue
            chain = _attr_chain(n.value)
            if chain in ("request.args", "request.values"):
                put("query", key, cast_of(n))
            elif chain == "request.form":
                put("form", key, cast_of(n))
            elif chain == "request.files":
                put("files", key, {"type": "string", "format": "binary"})
            elif is_json_source(n.value):
                put("json", key, cast_of(n))
        elif isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.In, ast.NotIn)):
            key = _const_str(n.left)
            if key is not None and is_json_source(n.comparators[0]):
                put("json", key, {})
    return out


# -- permissions -------------------------------------------------------------------
def gate_of(view):
    """! @brief {"feature", "level"} of the require_feature gate on a view, {"admin": True}
    for an admin-only one, or {} for "any signed-in user"."""
    fn, out = view, {}
    seen = set()
    while fn is not None and id(fn) not in seen:
        seen.add(id(fn))
        g = getattr(fn, "_cim_gate", None)
        if g and "feature" not in out:
            out["feature"], out["level"] = g[0], g[1]
        if getattr(fn, "_cim_admin", False):
            out["admin"] = True
        fn = getattr(fn, "__wrapped__", None)
    return out


# -- the document ----------------------------------------------------------------------
def build(app, *, title, version, owners, tag_label, is_public, prefix="/api/",
          bearer=False, description=""):
    """! @brief The OpenAPI document for every rule of `app` under `prefix`.
    @param owners     {endpoint: module id} of the routes modules registered.
    @param tag_label  fn(module id) -> the module's display name (tag description).
    @param is_public  fn(path) -> True when the path needs no session.
    @param bearer     document the API keys' Authorization: Bearer scheme.
    """
    paths, tags, op_ids = {}, {}, set()
    rules = sorted((r for r in app.url_map.iter_rules() if r.rule.startswith(prefix)),
                   key=lambda r: (r.rule, r.endpoint))
    for rule in rules:
        view = app.view_functions.get(rule.endpoint)
        if view is None:
            continue
        mid = owners.get(rule.endpoint)
        if mid:
            tag = mid
            tags.setdefault(tag, tag_label(mid) or mid)
        else:
            seg = rule.rule[len(prefix):].split("/", 1)[0] or "root"
            seg = re.sub(r"<[^>]*>", "", seg) or "root"
            tag = f"core: {seg}"
            tags.setdefault(tag, "")
        target, body_arg = target_of(view)
        node, helpers, defs = find_def(target)
        doc = parse_docstring(inspect.getdoc(target) or (ast.get_docstring(node) if node else None))
        got = reads(node, helpers, body_arg, defs)
        gate = gate_of(view)
        public = is_public(re.sub(r"<[^>]*>.*$", "", rule.rule) or rule.rule)
        path = openapi_path(rule.rule)
        converters = getattr(rule, "_converters", {}) or {}

        path_params = []
        for name in rule.arguments:
            conv = type(converters.get(name)).__name__ if name in converters else ""
            p = {"name": name, "in": "path", "required": True,
                 "schema": dict(CONVERTERS.get(conv, {"type": "string"}))}
            text = doc["params"].get(name, "")
            if conv == "PathConverter":
                text = (text + " " if text else "") + "(may contain /)"
            if text:
                p["description"] = text
            path_params.append(p)

        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            op_id = re.sub(r"\W", "_", f"{rule.endpoint}_{method.lower()}")
            while op_id in op_ids:
                op_id += "_"
            op_ids.add(op_id)
            op = {"operationId": op_id, "tags": [tag]}
            if doc["summary"]:
                op["summary"] = doc["summary"]
            notes = [doc["description"]] if doc["description"] else []
            if public:
                op["security"] = []
                notes.append("No session needed.")
            elif gate.get("admin"):
                notes.append("Admins only.")
            if gate.get("feature"):
                op["x-cim-permission"] = {"feature": gate["feature"], "level": gate["level"]}
                notes.append(f"Needs **{gate['level']}** on the `{gate['feature']}` permission.")
            if notes:
                op["description"] = "\n\n".join(notes)
            params = list(path_params)
            for name, schema in sorted(got["query"].items()):
                q = {"name": name, "in": "query", "required": False, "schema": schema or {"type": "string"}}
                if doc["params"].get(name):
                    q["description"] = doc["params"][name]
                params.append(q)
            if params:
                op["parameters"] = params
            if method not in ("GET", "DELETE"):
                body = _request_body(got, doc)
                if body:
                    op["requestBody"] = body
            ok = {"description": doc["returns"] or "Success"}
            op["responses"] = {"200": ok}
            if not public:
                op["responses"]["401"] = {"$ref": "#/components/responses/Unauthorized"}
                if gate:
                    op["responses"]["403"] = {"$ref": "#/components/responses/Forbidden"}
            paths.setdefault(path, {})[method.lower()] = op

    security = [{"sessionCookie": [], "csrfToken": []}]
    schemes = {
        "sessionCookie": {"type": "apiKey", "in": "cookie", "name": "cim_session",
                          "description": "Set by POST /api/auth/login (or a sign-in provider)."},
        "csrfToken": {"type": "apiKey", "in": "header", "name": "X-CSRF-Token",
                      "description": "The session's CSRF token (csrf in the login reply or "
                                     "GET /api/auth/me), needed on every request that is not "
                                     "GET / HEAD / OPTIONS."},
    }
    if bearer:
        schemes["bearerAuth"] = {"type": "http", "scheme": "bearer",
                                 "description": "An API key (Settings > API keys); no CSRF token needed."}
        security.append({"bearerAuth": []})
    return {
        "openapi": "3.1.0",
        "info": {"title": title, "version": version, "description": description},
        "servers": [{"url": "/"}],
        "security": security,
        "tags": [{"name": t, **({"description": d} if d else {})} for t, d in sorted(tags.items())],
        "paths": paths,
        "components": {
            "securitySchemes": schemes,
            "responses": {
                "Unauthorized": {"description": "Not signed in (no or an expired session / key)."},
                "Forbidden": {"description": "Signed in, but the permission (or the CSRF token) is missing."},
            },
        },
    }


def _request_body(got, doc):
    """! @brief The requestBody for what a view reads: JSON keys, or form fields and files."""
    def props(items):
        """! @brief Schema properties, with their @param descriptions."""
        out = {}
        for name, schema in sorted(items.items()):
            s = dict(schema)
            if doc["params"].get(name):
                s["description"] = doc["params"][name]
            out[name] = s
        return out
    content = {}
    if got["json_body"] or got["json"]:
        # extra keys stay allowed (the JSON Schema default): a helper may read more
        content["application/json"] = {"schema": {"type": "object", "properties": props(got["json"])}}
    if got["form"] or got["files"]:
        content["multipart/form-data"] = {"schema": {"type": "object",
                                                     "properties": props({**got["form"], **got["files"]})}}
    return {"required": False, "content": content} if content else None