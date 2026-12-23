"""! @file
@brief API keys: a user's permissions, or a subset, for another app.
======================================================================
A key authenticates a request as its owner with `Authorization: Bearer
cim_<prefix>_<secret>` (no cookie, no CSRF). What it may do is the
intersection of the owner's permissions *right now* and the levels stored on
the key, so a key can never exceed its owner and shrinks with them. A key is
never an admin, however its owner logs in: it holds features only (an admin's
"all" key gets settings.users as a feature, nothing bypasses access
policies), and keys cannot create or list keys.

scope 'all' is the owner's view of the library; scope 'personal' confines the
key to the owner's own users/<name>/ tree - uploads land there whatever the
form says, and nothing public or shared is visible or writable. The
ownership module reads g.api_key["scope"] for that.

Only the SHA-256 of a key is stored; the clear key is shown once, on create.
Plugged into core through host.register_authenticator (runs before the
session cookie), host.route, host.add_settings_tab and host.add_panel.
"""
import hashlib
import json
import secrets
import time

from flask import g, jsonify, request

from modules import ui_kit as ui

MANIFEST = {
    "id":          "api_keys",
    "name":        "API keys",
    "version":     "1.0.2",
    "description": "Bearer keys for other apps, each carrying at most its owner's permissions.",
    "core":        False,
    "requires":    ["auth"],
    "pip":         [],
    "assets":      [],
}

## @brief The core's permission catalog and audit log (host.core.features / host.core.audit),
## set in register().
features = None
audit = None

PREFIX = "cim"
SCOPES = ("all", "personal")
## @brief The longest expiry a key takes, in days.
MAX_DAYS = 36500
## @brief The permission managing one's own keys needs (read lists them, write creates / revokes).
FEATURE = "api_keys"


def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _clamp(key_perms, owner_perms):
    """! @brief Feature map = min(level on the key, owner's current level)."""
    return {k: min(features.level_of(key_perms.get(k, features.BLOCK)), features.level_of(v))
            for k, v in owner_perms.items()}


def _public(r):
    return {"id": r["id"], "user_id": r["user_id"], "name": r["name"], "prefix": r["prefix"],
            "perms": json.loads(r["perms"]), "scope": r["scope"], "created_at": r["created_at"],
            "expires_at": r["expires_at"], "last_used": r["last_used"]}


def register(host):
    global features, audit
    features, audit = host.core.features, host.core.audit
    host.add_table("""
        CREATE TABLE IF NOT EXISTS auth_api_keys (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     INTEGER NOT NULL,
            name        TEXT NOT NULL,
            prefix      TEXT NOT NULL,
            key_hash    TEXT NOT NULL UNIQUE,
            perms       TEXT NOT NULL,          -- JSON {feature: level}
            scope       TEXT NOT NULL DEFAULT 'all',
            created_at  REAL NOT NULL,
            expires_at  REAL,
            last_used   REAL,
            FOREIGN KEY(user_id) REFERENCES auth_users(id) ON DELETE CASCADE
        );""", kind="state")
    db, authmgr = host.db, host.core.authmgr

    # -- authentication ---------------------------------------------------
    def user_for_request():
        """! @brief None when no Bearer header; False when one is sent but is unknown,
        expired or its owner is gone (the request then stays anonymous rather
        than falling back to a cookie); else (user, info) with the clamped
        feature map and is_admin=False."""
        hdr = request.headers.get("Authorization", "")
        if not hdr.startswith("Bearer "):
            return None
        row = db().execute("SELECT * FROM auth_api_keys WHERE key_hash=?",
                           (_hash(hdr[7:].strip()),)).fetchone()
        if row is None or (row["expires_at"] and row["expires_at"] < time.time()):
            return False
        owner = db().execute("SELECT * FROM auth_users WHERE id=?", (row["user_id"],)).fetchone()
        if owner is None or owner["disabled"]:
            return False
        u = authmgr._row_to_user(owner)
        u["is_admin"] = False
        u["features"] = _clamp(json.loads(row["perms"]), u["features"])
        db().execute("UPDATE auth_api_keys SET last_used=? WHERE id=?", (time.time(), row["id"]))
        db().commit()
        return u, {"id": row["id"], "name": row["name"], "scope": row["scope"]}

    host.register_authenticator(user_for_request)

    # -- routes -----------------------------------------------------------
    def _signed_in():
        return g.get("user") and g.user.get("id") and not g.get("api_key")   # keys don't manage keys

    host.register_feature(FEATURE, "API keys (write=create / revoke)", section="account",
                          section_label="Account", default="write",
                          role_defaults={"viewer": "write", "uploader": "write"})

    @host.route("/api/auth/keys", feature=FEATURE)
    def _list():
        if not _signed_in():
            return jsonify({"error": "authentication required"}), 401
        uid = request.args.get("user_id", type=int)
        if uid is not None and uid != g.user["id"] and not host.is_admin():
            return jsonify({"error": "admin required"}), 403
        rows = db().execute("SELECT * FROM auth_api_keys WHERE user_id=? ORDER BY created_at",
                            (uid if uid is not None else g.user["id"],)).fetchall()
        return jsonify({"success": True, "keys": [_public(r) for r in rows],
                        "max": {k: features.LEVEL_NAMES[features.level_of(v)]
                                for k, v in g.user["features"].items()},
                        "scopes": SCOPES, "catalog": features.catalog()})

    @host.route("/api/auth/keys/create", methods=["POST"], feature=FEATURE, level="write")
    def _create():
        return _create_from(request.get_json(silent=True) or {})

    def _create_from(d):
        """! @brief Create a key from {name, scope, perms, expires_days}. @return a Flask reply."""
        if not _signed_in():
            return jsonify({"error": "authentication required"}), 401
        name = str(d.get("name", "")).strip()[:80]
        if not name:
            return jsonify({"success": False, "error": host.core.t("api_keys.ui.name_required", None)}), 400
        scope = d.get("scope") or "all"
        if scope not in SCOPES:
            return jsonify({"success": False, "error": f"scope must be one of {SCOPES}"}), 400
        wanted = d.get("perms")
        if wanted == "all":
            # the user's own map may carry keys no loaded module registers (a
            # capability gate whose module is off): "all" means the known ones
            wanted = {k: v for k, v in g.user["features"].items() if k in features.ALL_KEYS}
        if not isinstance(wanted, dict):
            return jsonify({"success": False, "error": 'perms: {feature: level} or "all"'}), 400
        if any(k not in features.ALL_KEYS or not isinstance(v, (str, int)) or features.level_of(v, None) is None
               for k, v in wanted.items()):
            return jsonify({"success": False, "error": "unknown feature or level in perms"}), 400
        perms = {k: features.LEVEL_NAMES[v] for k, v in
                 _clamp(wanted, g.user["features"]).items() if v > features.BLOCK}
        if not perms:           # it could do nothing: left empty by mistake
            return jsonify({"success": False, "error": host.core.t("api_keys.ui.perms_required", None)}), 400
        try:
            days = float(d.get("expires_days") or 0)       # empty or 0: never
        except (TypeError, ValueError):
            days = -1
        if not 0 <= days <= MAX_DAYS:                      # also false for nan
            return jsonify({"success": False, "error": host.core.t("api_keys.ui.bad_expiry", None, max=MAX_DAYS)}), 400
        expires = time.time() + 86400 * days if days else None
        key = f"{PREFIX}_{secrets.token_hex(4)}_{secrets.token_urlsafe(32)}"
        cur = db().execute(
            "INSERT INTO auth_api_keys(user_id,name,prefix,key_hash,perms,scope,created_at,expires_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (g.user["id"], name, key.split("_")[1], _hash(key), json.dumps(perms), scope,
             time.time(), expires))
        db().commit()
        audit("api_key_create", f"id={cur.lastrowid} name={name!r} scope={scope}")
        row = db().execute("SELECT * FROM auth_api_keys WHERE id=?", (cur.lastrowid,)).fetchone()
        return jsonify({"success": True, "key": key, **_public(row)})

    @host.route("/api/auth/keys/delete", methods=["POST"], feature=FEATURE, level="write")
    def _delete():
        if not _signed_in():
            return jsonify({"error": "authentication required"}), 401
        kid = str((request.get_json(silent=True) or {}).get("id") or "")
        row = db().execute("SELECT * FROM auth_api_keys WHERE id=?", (kid,)).fetchone()
        if row is None:
            return jsonify({"success": False, "error": host.core.t("api_keys.ui.no_such_key", None)}), 404
        if row["user_id"] != g.user["id"] and not host.is_admin():
            return jsonify({"error": "admin required"}), 403
        db().execute("DELETE FROM auth_api_keys WHERE id=?", (kid,))
        db().commit()
        audit("api_key_delete", f"id={kid} name={row['name']!r}")
        return jsonify({"success": True})

    _declare_ui(host, _signed_in, _list, _create_from)


def _declare_ui(host, signed_in, list_route, create_from):
    """! @brief Settings > API keys as a declared panel (no script ships): the account's
    keys with Revoke, and a form for a new key - one level per permission the account
    holds, worked out by the server - whose new key shows once in a popup."""
    def T(key, **p):
        """! @brief A translated UI string."""
        return host.core.t("api_keys.ui." + key, None, **p)

    def Tn(key, n):
        """! @brief A translated count string (one / other)."""
        return T("{}.{}".format(key, "one" if n == 1 else "other"), n=n)

    def when(ts):
        """! @brief A date for a timestamp, or "never"."""
        return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else T("never")

    def mine():
        """! @brief The signed-in user's keys as the list route returns them."""
        r = list_route()
        return r.get_json() if not isinstance(r, tuple) else None

    def view():
        """! @brief The API keys panel: the user's keys and the create form."""
        if not signed_in():
            return {"lines": [T("sign_in")], "forms": {"new": {"hidden": True}}}
        d = mine() or {}
        items = []
        for k in d.get("keys") or []:
            facts = [T("scope_personal" if k["scope"] == "personal" else "scope_all"), Tn("features", len(k["perms"])),
                     T("created", when=when(k["created_at"])), T("last_used", when=when(k["last_used"]))]
            if k.get("expires_at"):
                facts.append(T("expires", when=when(k["expires_at"])))
            items.append({"title": "{}  cim_{}_...".format(k["name"], k["prefix"]), "lines": [" | ".join(facts)],
                          "actions": [ui.row_action(T("revoke"), url="/api/auth/keys/delete", body={"id": k["id"]},
                                                    variant="danger", confirm=T("revoke_confirm", name=k["name"]))]})
        return {"items": items, "empty": T("none")}

    def perm_fields(values=None, changed=None):
        """! @brief One level select per permission the account holds above block."""
        d = mine() or {}
        mx, fields = d.get("max") or {}, []
        for sec in (d.get("catalog") or {}).get("sections") or []:
            for f in sec["features"]:
                top = mx.get(f["key"], "block")
                if top == "block":
                    continue
                opts = [["", "-"], ["read", T("level_read")]] + ([["write", T("level_write")]] if top == "write" else [])
                fields.append(ui.field("perm:" + f["key"], "{} {}".format(f["label"], T("you_have", level=T("level_" + top))),
                                       "select", options=opts, group=sec["label"]))
        return {"fields": fields}

    def create(body):
        """! @brief Create a key with the permissions ticked in the form."""
        perms = {k[5:]: v for k, v in body.items() if k.startswith("perm:") and v}
        r = create_from({"name": body.get("name"), "scope": body.get("scope") or "all", "perms": perms,
                         "expires_days": body.get("expires_days")})
        resp = r[0] if isinstance(r, tuple) else r
        d = resp.get_json() or {}
        if not d.get("success"):
            return {"success": False, "error": d.get("error") or T("create_failed")}
        # shown in the form, once, as before (not a window over it)
        return {"form": {"id": "new", "result": {"state": T("copy_now"), "state_tone": "warn", "pre": d["key"]}}}

    def fill(level):
        """! @brief An action that ticks every permission at `level`."""
        def run(_body):
            """! @brief Tick every permission at the chosen level."""
            d = mine() or {}
            mx = d.get("max") or {}
            vals = {"perm:" + f["key"]: (mx.get(f["key"]) if level == "all" else "")
                    for sec in (d.get("catalog") or {}).get("sections") or [] for f in sec["features"]
                    if mx.get(f["key"], "block") != "block"}
            return {"form": {"id": "new", "values": vals}}
        return run

    host.add_panel("api_keys", "API keys", place="settings", group="you", icon="\U0001f511", blocks=[
        ui.text(T("intro", header="Authorization: Bearer <key>"), id="intro"),
        ui.status(view, id="keys"),
        ui.form("new", [
            ui.field("name", T("new_key"), placeholder=T("name_placeholder")),
            ui.field("scope", "Scope", "select", options=[["all", T("opt_all")], ["personal", T("opt_personal")]],
                     default="all"),
            ui.field("expires_days", "{} ({})".format(T("expires_in"), T("days")), "number", min=1,
                     placeholder=T("never_placeholder")),
        ], fields_url=perm_fields, depends=["__never__"], columns=2, actions=[
            ui.action("create", T("create"), run=create, variant="primary", on_done="clear"),
            ui.action("all", T("all_perms"), run=fill("all"), level="read"),
            ui.action("none", T("clear"), run=fill(""), level="read"),
        ]),
    ])
