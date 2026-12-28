"""! @file
@brief Family share.
======================================================================
Push selected photos to the instances of people you trust, with hard checks
on WHAT leaves and WHERE it goes.

  * PEERS: the other instances (mom & dad, sister, cousins). Each peer has
    a base URL, a key we send them and a key they must send us. Both sides
    add each other; nothing is implicit.
  * RULES decide, per file and per peer, whether it goes:
      share  folder|album|tag  value  -> [peers]      a file matching goes to those peers
      block  folder|album|tag  value  -> [peers|all]  a file matching never goes to those peers
    A file is sent to a peer only if a share rule for that peer matches AND
    no block rule vetoes it. So "share album 'Beach 2026' with sister and
    cousins", "share tag 'family' with everyone", "block folder 'work' for
    everyone", "block tag 'sister' for cousins".
  * PREVIEW lists exactly what a peer would get before anything is sent.
  * A file that STOPS matching (rule edited, tag removed, moved out of a
    folder) is revoked on the peer, and a deleted file is revoked too - both
    optional, both default on.
  * Received files land under <incoming folder>/<peer name>/..., get a
    "from:<peer>" tag, keep the sender's tags/description/regions/albums,
    and are never re-shared onward unless you opt in (no loops, no leaks
    through a cousin's instance).

Only ONE instance needs a public URL. Routes per peer: direct (POST to its
URL), mailbox (it has no URL and polls us), via (both of us poll a gateway
that has "Act as a gateway" on). Items are sealed to the final recipient, so
a gateway stores ciphertext it cannot open; an outer ticket sealed to the
gateway proves who handed it over. Mailbox items carry a replay guard.

Everything on the wire is END-TO-END ENCRYPTED (crypto.py): each instance
has an X25519 key pair, peers pin each other's public key through a pairing
code, and every push/revoke is sealed to the recipient and authenticated to
the sender (ephemeral + static ECDH, HKDF, AES-256-GCM, chunked stream).
Plaintext pushes are refused; a peer without a pinned key never gets sent
anything. The inbound endpoints are open to the login gate but check the
peer key on every request; TLS on top is still a good idea (it hides who
talks to whom) but nothing depends on it.

A paired PHONE also browses its owner's library through the same sealed
channel (PHONE_API.md): timeline / thumb / media for the gallery, and v2's
caps, ranged frames and an allowlisted proxy to the web API (music, tv,
movies, books), all run as the phone's account.
"""

import base64
import hmac
import io
import json
import os
import secrets
import socket
import tempfile
import threading
import time
import uuid
from urllib.parse import quote, unquote

from flask import g, has_request_context, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

from . import share_core as sc
from . import peer_client as pc
from . import pairing
from . import crypto

from modules.threading import client_use
from optional_deps import optional_import

# the device pairing code as a QR on the server's screen, for the phone's camera
qrcode, HAVE_QRCODE = optional_import("qrcode", quiet=True)

MANIFEST = {
    "id":          "family_share",
    "name":        "Peer share",
    "version":     "1.2.2",
    "description": "Share folders, albums and tags with other instances and paired devices. End-to-"
                   "end encrypted.",
    "core":        False,
    "requires":    [],
    "after":       ["transport", "albums", "model_share", "tagging"],
    "pip":         ["requests", "cryptography"],
    "pip_optional": ["qrcode"],   # "Code for the app" as a QR the phone scans
    "assets":      ["row_drafts.js", "family_share.js", "family_devices.js", "family_share.css"],
}

FEATURE = "family_share"


## @brief What a device's QR holds: the pairing code as a link the app opens, so a phone
## camera's own QR reader hands it straight to the app (the app reads the bare code too).
APP_PAIR_LINK = "cimfamily://pair?code="

## @brief Pixels per QR module in the PNG; the page shows it at that size (or a whole
## multiple), so every module is the same number of screen pixels: a scaled-down code
## of ~85 modules in 240 px (under 3 px each, uneven) needs the phone almost touching it.
QR_BOX = 5


def _qr_data_url(text):
    """! @brief (data: URL of a QR PNG for text, its modules across) or (None, 0) without
    the qrcode package. Error correction M: a photo of a screen has glare and moire."""
    if not HAVE_QRCODE:
        return None, 0
    try:
        buf = io.BytesIO()
        q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=QR_BOX, border=4)
        q.add_data(text)
        q.make(fit=True)
        q.make_image().save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"), q.modules_count + 8
    except Exception:
        return None, 0
DEVICES_TAB = "family_devices"
DEVICES_FEATURE = "settings." + DEVICES_TAB      # Settings -> My devices: pair your own phones
SCOPES = ("personal", "all")                     # what a phone sees of its owner's library
LINK_ACCESS = ("", "full")                       # over the link: phone/uploader API | the whole app
_EVERYONE = {"viewer": "write", "uploader": "write", "custom": "write"}
INBOUND_PREFIX = "/api/family_share/inbound/"
## @brief The inbound routes a phone's screens use, and those of them its player reports to by itself.
SCREEN_STEPS = ("caps", "timeline", "thumb", "media", "frames", "api/")
QUIET_STEPS = ("api/music/radio/played", "api/music/radio/position", "api/books/progress")
MAX_ATTEMPTS = 6
PLAN_CHUNK = 500            # per-path plans bigger than this become a full pass
_ADMIN_ONLY = {"viewer": "block", "uploader": "block", "custom": "block"}

# -- phone API v2 (PHONE_API.md) ------------------------------------------------
PHONE_API = 2
FRAMES_MAX, FRAMES_DEFAULT = 64, 4
PROXY_MAX_BYTES = 20 << 20      # a proxied non-JSON body bigger than this must come through frames
## @brief What the phone sees as tabs: caps key -> (module id or None for core, feature).
CAPS_MODULES = (("gallery", None, "tab.gallery"), ("music", "music", "tab.music"),
                ("radio", "music", "tab.music"), ("playlists", "music", "tab.music"),
                ("tv", "tv", "tab.tv"), ("movies", "movies", "tab.movies"), ("books", "books", "tab.books"),
                ("models", "model_share", "model_share"))
## @brief Features of the modules whose files `inbound/frames` serves (any one suffices).
FRAMES_FEATURES = ("tab.gallery", "tab.music", "tab.tv", "tab.movies", "tab.books")
## @brief The web API a phone reaches through `inbound/api/<path>` (relative to /api/).
# A trailing "/<path>" matches any non-empty remainder. Nothing else is reachable;
# the route's own feature/level gate still applies, as the phone's account.
PROXY_GET = (
    "music/status", "music/artists", "music/albums", "music/songs", "music/genres",
    "music/track", "music/cover/<path>", "music/radio/status", "music/playlists", "music/playlist",
    "tv/status", "tv/shows", "tv/seasons", "tv/episodes", "tv/episode", "tv/subtitle/<path>",
    "movies", "movies/item", "movies/genres", "movies/status", "movies/subtitle/<path>",
    "books/status", "books/list", "books/authors", "books/series", "books/detail", "books/cover/<path>",
    "books/sync",
    # the gallery list: the app's Photos search ("sem:<text>" = semantic, as the account)
    "list",
    # detection models for devices that box things themselves (modules/model_share)
    "model_share/yolo", "model_share/yolo/find", "model_share/yolo/download",
)
PROXY_POST = (
    "music/radio/next", "music/radio/played", "music/radio/position", "music/shuffle", "music/similar",
    "music/playlists/save", "music/playlists/delete",
    "books/progress", "books/bookmarks", "books/bookmarks/delete",
)


def proxy_allowed(sub, method):
    """! @brief Is /api/<sub> on the phone allowlist for this method?"""
    sub = str(sub or "").strip("/")
    if not sub or ".." in sub.split("/"):
        return False
    for pat in (PROXY_POST if method == "POST" else PROXY_GET if method == "GET" else ()):
        if pat.endswith("/<path>"):
            head = pat[:-len("<path>")]
            if sub.startswith(head) and len(sub) > len(head):
                return True
        elif sub == pat:
            return True
    return False


# the core's module_loaded(module_id), bound in register()
_loaded_check = None


def _module_loaded(module_id):
    """! @brief Is this plugin registered on this server (core when module_id is None)?"""
    if module_id is None:
        return True
    return bool(_loaded_check and _loaded_check(module_id))


def _backoff(attempts):
    return min(3600.0, 60.0 * (2 ** max(0, attempts - 1)))


## @property KEEP_LOCAL
# Sidecar properties that are each library's own, never sent nor overwritten: the album
# store (albums travel as names the share rules allow), modules' per-file data, and the
# file's identity (xmpMM DocumentID).
KEEP_LOCAL = ("Xmp.mwg-coll.*", "Xmp.cim.*", "Xmp.xmpMM.*")


def register(host):
    global _loaded_check
    core = host.core
    log = host.logger
    _loaded_check = getattr(core, "module_loaded", None)

    def _meta_stamp(rel_path):
        """! @brief The sidecar's size and mtime: any metadata edit changes it."""
        fp = host.safe_path(host.media_dir, rel_path)
        try:
            st = os.stat(os.path.splitext(fp)[0] + ".xmp") if fp else None
        except OSError:
            st = None
        return f"{st.st_mtime_ns}:{st.st_size}" if st else ""
    sc.META_STAMP = _meta_stamp

    def tr(key, **params):
        """! @brief This module's text `key` ("family_share.<key>" in locales/) in the request's
        language."""
        return core.t("family_share." + key, None, **params)

    # -- tables -------------------------------------------------------------
    def _migrate(db):
        cols = {r["name"] for r in db.execute("PRAGMA table_info(fs_received)").fetchall()}
        if "duplicate" not in cols:
            db.execute("ALTER TABLE fs_received ADD COLUMN duplicate INTEGER DEFAULT 0")
        cols = {r["name"] for r in db.execute("PRAGMA table_info(fs_peers)").fetchall()}
        if "pub_key" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN pub_key TEXT DEFAULT ''")
        if "instance_id" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN instance_id TEXT DEFAULT ''")
        if "kind" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN kind TEXT DEFAULT 'peer'")
        if "folder" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN folder TEXT DEFAULT ''")
        if "my_name" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN my_name TEXT DEFAULT ''")
        if "route" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN route TEXT DEFAULT ''")
        if "via_peer" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN via_peer INTEGER DEFAULT 0")
        # a phone acts as its owner's account (0 = not assigned yet), with an API-key-like scope
        if "user_id" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN user_id INTEGER DEFAULT 0")
        if "scope" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN scope TEXT DEFAULT ''")
        if "owner_auto" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN owner_auto INTEGER DEFAULT 0")
        # what a device reaches over the remote_access link: '' the phone / uploader API,
        # 'full' the whole app (the desktop app), behind the same login as on the LAN
        if "link_access" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN link_access TEXT DEFAULT ''")
        # 0 while a device's key waits for its check words to be confirmed (a client that shows
        # them: the desktop app); a pending key reaches neither the link nor the device API
        if "confirmed" not in cols:
            db.execute("ALTER TABLE fs_peers ADD COLUMN confirmed INTEGER DEFAULT 1")
        rcols = {r["name"] for r in db.execute("PRAGMA table_info(fs_received)").fetchall()}
        if "replaces" not in rcols:
            db.execute("ALTER TABLE fs_received ADD COLUMN replaces TEXT DEFAULT '[]'")
        # the sender's sidecar of a file whose ingest is still queued (applied when it lands)
        if "sidecar" not in rcols:
            db.execute("ALTER TABLE fs_received ADD COLUMN sidecar TEXT DEFAULT ''")
        db.commit()
        n = _assign_unowned(db)
        if n:
            log.warning(f"family_share: {n} phone(s) without an owner were assigned to the first admin; "
                        "confirm or change the owner in Settings -> Peer share")
        _purge_orphans(db)
    host.add_table(sc.DDL, kind="state", check=_migrate)  # peers, rules and transfer ledgers

    def _first_admin_id(db):
        """! @brief The lowest-id enabled admin account, or 0 when there is none."""
        try:
            r = db.execute("SELECT id FROM auth_users WHERE is_admin=1 AND disabled=0 "
                           "ORDER BY id LIMIT 1").fetchone()
        except Exception:
            return 0
        return int(r["id"]) if r else 0

    def _assign_unowned(db):
        """! @brief Give every phone without an owner to the first admin, flagged
        (owner_auto) until an admin confirms. It keeps where its uploads landed
        (folder phone/<name>) and its whole-library view (scope all), so an app
        paired before phones had owners keeps working unchanged.
        @return the number of phones assigned."""
        aid = _first_admin_id(db)
        if not aid:
            return 0
        cur = db.execute(
            "UPDATE fs_peers SET user_id=?, owner_auto=1, "
            "scope=CASE WHEN COALESCE(scope,'')='' THEN 'all' ELSE scope END, "
            "folder=CASE WHEN COALESCE(folder,'')='' THEN 'phone/' || name ELSE folder END "
            "WHERE kind='device' AND COALESCE(user_id,0)=0", (aid,))
        db.commit()
        return cur.rowcount or 0

    def _purge_orphans(db):
        """! @brief Delete the phones of accounts that no longer exist (account ids are
        never reused: auth_users is AUTOINCREMENT). A phone is its owner's
        credential; the photos it uploaded stay in the library."""
        try:
            rows = db.execute("SELECT id, name FROM fs_peers WHERE kind='device' AND COALESCE(user_id,0)>0 "
                              "AND user_id NOT IN (SELECT id FROM auth_users)").fetchall()
        except Exception:
            return 0
        for r in rows:
            _delete_peer(r["id"])
            core.audit("family_share_peer_delete", f"id={r['id']} name={r['name']!r} why=owner account deleted")
        return len(rows)

    def _on_user_deleted(user_id=None, username=None, **_):
        """! @brief An account was deleted: its phones go with it, right away."""
        _purge_orphans(host.db())
    host.on("user.deleted", _on_user_deleted)

    # -- settings -----------------------------------------------------------
    def _bool(v):
        return bool(v) if not isinstance(v, str) else v.strip().lower() in ("1", "true", "yes", "on")

    host.add_config_key("family_share_instance_id", default="",
                        validate=lambda v: str(v or "")[:64])
    host.add_config_key("family_share_name", default="",
                        validate=lambda v: str(v or "").strip()[:64])
    host.add_config_key("family_share_my_url", default="",
                        validate=lambda v: str(v or "").strip()[:512])
    host.add_config_key("family_share_private_key", default="",
                        validate=lambda v: str(v or "")[:128], secret=True)
    host.add_config_key("family_share_incoming_folder", default="family",
                        validate=lambda v: sc.norm_folder(v) or "family")
    host.add_config_key("family_share_outbound", default=True, validate=_bool)
    host.add_config_key("family_share_inbound", default=True, validate=_bool)
    host.add_config_key("revoke_on_unshare", default=True, validate=_bool)
    host.add_config_key("revoke_on_delete", default=True, validate=_bool)
    host.add_config_key("honor_revoke", default=True, validate=_bool)
    host.add_config_key("reshare_received", default=False, validate=_bool)
    host.add_config_key("match_unconfirmed_tags", default=False, validate=_bool)
    host.add_config_key("share_all_albums", default=False, validate=_bool)
    host.add_config_key("share_regions", default=True, validate=_bool)
    host.add_config_key("family_share_tag_received", default="from:{peer}",
                        validate=lambda v: str(v or "")[:64])
    host.add_config_key("family_share_relay", default=False, validate=_bool)
    host.add_config_key("family_share_mailbox_gb", default=20,
                        validate=lambda v: max(1, min(10000, int(float(v or 20)))))
    host.add_config_key("family_share_mailbox_days", default=30,
                        validate=lambda v: max(1, min(365, int(float(v or 30)))))
    host.add_config_key("family_share_poll_sec", default=60,
                        validate=lambda v: max(15, min(86400, int(float(v or 60)))))
    host.add_config_key("family_share_interval_min", default=10,
                        validate=lambda v: max(1, min(1440, int(float(v or 10)))))

    host.add_settings_tab("family_share", "Peer share", icon="\U0001f517", admin_only=True)
    host.register_feature(FEATURE, "Peer share (peers, rules, preview, outbox)",
                          section="family_share", section_label="Peer share",
                          default="block", role_defaults=_ADMIN_ONLY)
    # Every role may pair its own phones (an admin can block it per user / group);
    # the tab's feature gates the /api/family_share/devices routes.
    host.add_settings_tab(DEVICES_TAB, "My devices", icon="\U0001f4f1", group="you")
    host.register_feature(DEVICES_FEATURE, "Settings: My devices tab (pair your own devices)",
                          section="settings", section_label="Settings", default="write",
                          role_defaults=_EVERYONE)
    host.add_asset("row_drafts.js")
    host.add_asset("family_share.js")
    host.add_asset("family_devices.js")
    host.add_asset("family_share.css")
    host.add_public_prefix(INBOUND_PREFIX)
    # sealed end to end (phones and family peers): served whatever plain-HTTP policy the
    # transport module enforces (it is optional: None while off)
    transport = host.get_service("transport")
    if transport is not None:
        transport["exempt"](INBOUND_PREFIX)

    def _my_id():
        iid = host.config.get("family_share_instance_id") or ""
        if not iid:
            iid = uuid.uuid4().hex
            try:
                host.set_config("family_share_instance_id", iid)
            except Exception as e:
                log.error(f"family_share: could not persist instance id: {e}")
        return iid

    def _my_name():
        return host.config.get("family_share_name") or f"cim-{_my_id()[:6]}"

    def _my_priv():
        k = host.config.get("family_share_private_key") or ""
        if not k:
            k = crypto.generate_private_key()
            try:
                host.set_config("family_share_private_key", k)
            except Exception as e:
                log.error(f"family_share: could not persist private key: {e}")
        return k

    def _my_pub():
        return crypto.public_key(_my_priv())

    def _cfg():
        return host.config

    def _peer(pid, db=None):
        r = (db or host.db()).execute("SELECT * FROM fs_peers WHERE id=?", (pid,)).fetchone()
        return dict(r) if r else None

    def _write(fn):
        return core.db_retry(fn)

    MAILBOX_DIR = os.path.abspath(os.path.join(os.path.dirname(core.upload_spool_dir), ".family_mailbox"))

    def _link_target(peer):
        """! @brief A copy of `peer` whose URL reaches it over the remote_access link
        (dialled now when needed), or None when that module is off or the peer has
        no pinned key. Raises when the peer can't be reached."""
        ra = host.get_service("remote_access")
        if ra is None or "peer_url" not in ra or not peer.get("pub_key") or not ra["running"]():
            return None
        url = ra["peer_url"](peer["name"], peer["pub_key"])
        return dict(peer, url=url) if url else None

    def _route(peer):
        """! @brief -> ('direct', None) | ('link', peer reached over the link) |
        ('mailbox', None) | ('via', hub_row). "auto" without a URL takes a direct
        link when both instances run Remote access, else they poll my mailbox."""
        r = (peer.get("route") or "").strip()
        if r == "via":
            hub = _peer(int(peer.get("via_peer") or 0))
            if not hub or not hub.get("enabled") or not hub.get("url"):
                raise pc.PeerError("route is 'via' but the hub peer is missing, disabled or has no URL")
            return "via", hub
        if r == "link":
            try:
                target = _link_target(peer)
            except Exception as e:
                raise pc.PeerError(f"no direct link to {peer['name']} right now: {e}")
            if target is None:
                raise pc.PeerError("route is 'link' but Remote access is off here (Settings -> Remote access)")
            return "link", target
        if r == "mailbox":
            return "mailbox", None
        if not peer.get("url"):
            try:
                target = _link_target(peer)
            except Exception:
                target = None               # not reachable now: the mailbox still works
            return ("link", target) if target is not None else ("mailbox", None)
        return "direct", None

    # -- dirty tracking / planning ------------------------------------------
    _lock = threading.Lock()
    _dirty = {"paths": set(), "full": False, "since": 0.0}
    _last_plan = {"t": 0.0, "running": False, "result": None}

    def mark_dirty(paths=None, full=False):
        with _lock:
            if full or paths is None:
                _dirty["full"] = True
            else:
                _dirty["paths"].update(paths)
                if len(_dirty["paths"]) > PLAN_CHUNK * 10:
                    _dirty["full"] = True
                    _dirty["paths"].clear()
            if not _dirty["since"]:
                _dirty["since"] = time.time()
        host.thread_manager.wake()

    def _take_dirty():
        with _lock:
            if _dirty["full"]:
                _dirty["full"] = False; _dirty["paths"].clear(); _dirty["since"] = 0.0
                return None, True
            if _dirty["paths"]:
                paths = set(list(_dirty["paths"])[:PLAN_CHUNK])
                _dirty["paths"] -= paths
                if not _dirty["paths"]:
                    _dirty["since"] = 0.0
                return paths, True
            return None, False

    # Rules and packets read tags through the tagging service, not the feature: a sharing
    # verdict must not depend on who asks. With albums off album rules match nothing.
    def run_plan(paths=None):
        db, tg, als = host.db(), host.get_service("tagging"), host.get_service("albums")
        res = _write(lambda: sc.plan(db, _cfg(), None if paths is None else sorted(paths), tg, als))
        _last_plan["t"] = time.time(); _last_plan["result"] = res
        if res.get("new") or res.get("changed") or res.get("revoke"):
            log.info(f"family_share plan: {res}")
        return res

    # -- events -------------------------------------------------------------
    def _on_stored(rel_path=None, filename=None, **_):
        if rel_path:
            mark_dirty([rel_path])
    def _on_indexed(rel_path=None, abs_path=None, **_):
        if rel_path:
            mark_dirty([rel_path])
    def _on_deleted(rel_path=None, **_):
        if not rel_path:
            return
        def _do():
            db = host.db()
            if _cfg().get("revoke_on_delete", True):
                db.execute("UPDATE fs_outbox SET status='revoke', attempts=0, error='', updated=? "
                           "WHERE rel_path=? AND status IN ('sent','error') AND sha<>''",
                           (time.time(), rel_path))
                db.execute("DELETE FROM fs_outbox WHERE rel_path=? AND status<>'revoke'", (rel_path,))
            else:
                db.execute("DELETE FROM fs_outbox WHERE rel_path=?", (rel_path,))
            # A received file the user deleted stays declined (see inbound push).
            db.execute("UPDATE fs_received SET rel_path='', queue_id=0 WHERE rel_path=?", (rel_path,))
            db.commit()
        try:
            _write(_do)
        except Exception as e:
            log.error(f"family_share file.deleted {rel_path}: {e}")
        host.thread_manager.wake()
    def _on_renamed(old_rel=None, new_rel=None, **_):
        if not old_rel or not new_rel:
            return
        def _do():
            db = host.db()
            db.execute("DELETE FROM fs_outbox WHERE rel_path=?", (new_rel,))
            db.execute("UPDATE fs_outbox SET rel_path=? WHERE rel_path=?", (new_rel, old_rel))
            db.execute("UPDATE fs_received SET rel_path=? WHERE rel_path=?", (new_rel, old_rel))
            db.commit()
        try:
            _write(_do)
        except Exception as e:
            log.error(f"family_share file.renamed {old_rel}: {e}")
        mark_dirty([new_rel])
    host.on("upload.stored", _on_stored)
    host.on("file.indexed", _on_indexed)
    host.on("file.metadata_changed", _on_indexed)        # a tag / caption edit: re-plan the file
    host.on("file.deleted", _on_deleted)
    host.on("file.renamed", _on_renamed)
    host.on("library.reconcile", lambda **_: mark_dirty(full=True))

    # Rule / peer / option edits change the whole answer.
    for k in ("reshare_received", "match_unconfirmed_tags", "share_all_albums",
              "share_regions", "revoke_on_unshare"):
        host.on_setting_change(k, lambda new, old=None: mark_dirty(full=True))

    # -- file-row enricher: who has this ------------------------------------
    def _enrich(db, rel_paths):
        if not rel_paths:
            return {}
        out = {}
        for chunk_start in range(0, len(rel_paths), 400):
            chunk = rel_paths[chunk_start:chunk_start + 400]
            qm = ",".join("?" * len(chunk))
            for r in db.execute(
                    f"SELECT o.rel_path, o.status, p.name FROM fs_outbox o "
                    f"JOIN fs_peers p ON p.id=o.peer_id WHERE o.rel_path IN ({qm}) "
                    f"AND o.status IN ('sent','pending','error')", chunk):
                out.setdefault(r["rel_path"], {}).setdefault("shared_to", []).append(
                    r["name"] + ("" if r["status"] == "sent" else f" ({r['status']})"))
            for r in db.execute(
                    f"SELECT f.rel_path, p.name FROM fs_received f JOIN fs_peers p ON p.id=f.peer_id "
                    f"WHERE f.rel_path IN ({qm})", chunk):
                out.setdefault(r["rel_path"], {})["received_from"] = r["name"]
        return out
    host.register_file_enricher(_enrich)

    # -- outbound worker ----------------------------------------------------
    def _claim():
        if _last_plan["running"]:
            return None
        paths, dirty = _take_dirty()
        interval = float(_cfg().get("family_share_interval_min") or 10) * 60
        if dirty or time.time() - _last_plan["t"] > interval:
            _last_plan["running"] = True
            return {"kind": "plan", "paths": paths, "key": "family_share:plan"}
        try:
            _reconcile_deferred()
        except Exception as e:
            log.error(f"family_share reconcile deferred: {e}")
        job = _claim_poll()
        if job:
            return job
        if not _cfg().get("family_share_outbound", True):
            return None
        try:
            now = time.time()
            rows = host.db().execute(
                "SELECT o.rel_path, o.peer_id, o.status, o.sig, o.sha, o.attempts, o.updated "
                "FROM fs_outbox o JOIN fs_peers p ON p.id=o.peer_id "
                "WHERE o.status IN ('pending','revoke') AND p.enabled=1 AND COALESCE(p.kind,'peer')<>'device' "
                "ORDER BY o.updated LIMIT 100").fetchall()
        except Exception:
            return None
        for r in rows:
            if r["attempts"] and (now - (r["updated"] or 0)) < _backoff(r["attempts"]):
                continue
            key = f"family_share:peer:{r['peer_id']}"
            if host.thread_manager.try_acquire_key(key):
                return {"kind": r["status"], "rel_path": r["rel_path"], "peer_id": r["peer_id"],
                        "sha": r["sha"], "attempts": r["attempts"], "key": key}
        return None

    _polled = {}          # peer id -> last poll time
    _pruned = {"t": 0.0}

    def _claim_poll():
        """! @brief Every poll interval, ask each peer that has a URL whether its
        mailbox holds anything for us (items relayed through it, or sent by it
        while we have no reachable URL). Also prunes our own mailbox daily."""
        now = time.time()
        if now - _pruned["t"] > 3600:
            _pruned["t"] = now
            try:
                _mailbox_prune()
            except Exception as e:
                log.error(f"family_share mailbox prune: {e}")
        if not _cfg().get("family_share_inbound", True):
            return None
        every = float(_cfg().get("family_share_poll_sec") or 60)
        try:
            peers = host.db().execute(
                "SELECT id FROM fs_peers WHERE enabled=1 AND url<>'' AND key_out<>'' AND pub_key<>'' "
                "AND COALESCE(kind,'peer')<>'device'").fetchall()
        except Exception:
            return None
        for r in peers:
            pid = r["id"]
            if now - _polled.get(pid, 0) < every:
                continue
            key = f"family_share:poll:{pid}"
            if host.thread_manager.try_acquire_key(key):
                _polled[pid] = now
                return {"kind": "poll", "peer_id": pid, "key": key}
        return None

    def _set_row(rel_path, pid, **cols):
        cols["updated"] = time.time()
        sets = ", ".join(f"{k}=?" for k in cols)
        vals = list(cols.values()) + [rel_path, pid]
        def _do():
            db = host.db()
            db.execute(f"UPDATE fs_outbox SET {sets} WHERE rel_path=? AND peer_id=?", vals)
            db.commit()
        _write(_do)

    def _del_row(rel_path, pid):
        def _do():
            db = host.db()
            db.execute("DELETE FROM fs_outbox WHERE rel_path=? AND peer_id=?", (rel_path, pid))
            db.commit()
        _write(_do)

    def _peer_status(pid, ok, err=""):
        def _do():
            db = host.db()
            if ok:
                db.execute("UPDATE fs_peers SET last_ok=?, last_error='' WHERE id=?", (time.time(), pid))
            else:
                db.execute("UPDATE fs_peers SET last_error=? WHERE id=?", (str(err)[:300], pid))
            db.commit()
        try:
            _write(_do)
        except Exception:
            pass

    def _fail(job, err):
        attempts = int(job.get("attempts") or 0) + 1
        status = "error" if attempts >= MAX_ATTEMPTS and job["kind"] != "revoke" else job["kind"]
        _set_row(job["rel_path"], job["peer_id"], attempts=attempts, error=str(err)[:300], status=status)
        _peer_status(job["peer_id"], False, err)
        log.warning(f"family_share {job['kind']} {job['rel_path']} -> peer {job['peer_id']} failed: {err}")

    def _metadata_for(facts, fp, albums):
        """! @brief What a peer receives about a file: `sidecar`, the whole XMP sidecar but
        what the share settings keep back (the album store, the boxes while
        share_regions is off, this library's module data and the file's identity), which
        the receiving server takes exactly; the albums the rules name; and, for the phone
        app and servers from before sidecars travelled, the old fields (tags,
        description, regions) read through their modules."""
        drop = list(KEEP_LOCAL)
        share_regions = _cfg().get("share_regions", True)
        if not share_regions:
            drop.append("Xmp.mwg-rs.*")
        md = host.get_service("metadata")
        meta = {"tags": list(facts.tags), "albums": albums,
                "sidecar": md.export_sidecar(fp, drop), "description": md.description.get(facts.rel_path)}
        if share_regions:
            try:
                meta["regions"] = core.read_metadata(fp).get("regions") or []
            except Exception as e:
                log.warning(f"family_share: regions unreadable for {facts.rel_path}: {e}")
        return meta

    def _handle_push(job):
        rel, pid = job["rel_path"], job["peer_id"]
        db = host.db()
        peer = _peer(pid, db)
        if not peer or not peer.get("enabled"):
            return
        fp = host.safe_path(host.media_dir, rel)
        tags = host.get_service("tagging")
        facts = sc.facts_for(db, rel, tags, host.get_service("albums"))
        if not fp or not os.path.exists(fp) or facts is None:
            _del_row(rel, pid); return
        want = sc.desired(db, _cfg(), [rel], tags, host.get_service("albums")).get((rel, pid))
        if want is None:                  # the answer changed since it was queued
            if job.get("sha") and _cfg().get("revoke_on_unshare", True):
                _set_row(rel, pid, status="revoke", attempts=0, error="")
            else:
                _del_row(rel, pid)
            return
        sig, sha, albums, _why = want
        meta = _metadata_for(facts, fp, albums)
        folder = os.path.dirname(rel).replace("\\", "/")
        name = os.path.basename(rel)
        kw = dict(origin_sha=sha, origin_id=_my_id(), folder=folder, orig_name=name, metadata=meta)
        try:
            route, hub = _route(peer)
            os.makedirs(core.upload_spool_dir, exist_ok=True)
            if route in ("direct", "link"):
                to = hub if route == "link" else peer       # link: the same peer, at its link URL
                body = None
                if job.get("sha") == sha:     # peer has these bytes: metadata only
                    body = pc.push(to, _my_name(), _my_id(), _my_priv(), **kw)
                    if body.get("need_file"):
                        body = None
                if body is None:
                    body = pc.push(to, _my_name(), _my_id(), _my_priv(), file_path=fp,
                                   tmp_dir=core.upload_spool_dir, **kw)
            else:
                # Asynchronous: the recipient can't ask for the file later, so the
                # bytes go along unless it already got exactly these bytes.
                with_file = None if job.get("sha") == sha else fp
                body = _send_async(peer, route, hub, "push", {k: v for k, v in kw.items()}, with_file)
        except pc.PeerError as e:
            _fail(job, e); return
        except Exception as e:
            _fail(job, f"{type(e).__name__}: {e}"); return
        if not body.get("ok"):
            _fail(job, body.get("error") or "peer refused"); return
        _set_row(rel, pid, status="sent", sig=sig, sha=sha, attempts=0, error="")
        _peer_status(pid, True)
        result = [k for k in ("stored", "updated", "duplicate", "declined", "queued") if body.get(k)]
        core.audit("family_share_push", f"file={rel!r} peer={peer['name']!r} result={result}")

    def _handle_revoke(job):
        rel, pid = job["rel_path"], job["peer_id"]
        peer = _peer(pid)
        if not peer:
            _del_row(rel, pid); return
        try:
            route, hub = _route(peer)
            if route in ("direct", "link"):
                body = pc.revoke(hub if route == "link" else peer, _my_name(), _my_id(), _my_priv(),
                                 job.get("sha") or "")
            else:
                body = _send_async(peer, route, hub, "revoke", {"origin_sha": job.get("sha") or ""}, None)
        except pc.PeerError as e:
            _fail(job, e); return
        except Exception as e:
            _fail(job, f"{type(e).__name__}: {e}"); return
        if not body.get("ok"):
            _fail(job, body.get("error") or "peer refused"); return
        _del_row(rel, pid)
        _peer_status(pid, True)
        core.audit("family_share_revoke", f"file={rel!r} peer={peer['name']!r} removed={body.get('removed')}")

    def _send_async(peer, route, hub, kind, inner, file_path):
        """! @brief Seal to `peer` and leave it where it will poll: our own mailbox
        (route=mailbox) or the hub's (route=via)."""
        header, meta, enc = pc.seal_item(peer, _my_id(), _my_priv(), inner, file_path,
                                         core.upload_spool_dir)
        try:
            if route == "mailbox":
                _mailbox_deposit(peer, _my_pub(), kind, header, meta, enc)
                enc = None                      # moved into the mailbox
            else:
                pc.relay(hub, peer, kind, _my_name(), _my_id(), _my_priv(), header, meta, enc)
                _peer_status(hub["id"], True)
        finally:
            if enc:
                try: os.remove(enc)
                except OSError: pass
        return {"ok": True, "queued": True}

    def _handle(job):
        try:
            if job["kind"] == "plan":
                run_plan(job["paths"])
            elif job["kind"] == "poll":
                _handle_poll(job)
            elif job["kind"] == "revoke":
                _handle_revoke(job)
            else:
                _handle_push(job)
        except Exception as e:
            log.error(f"family_share job {job.get('kind')} crashed: {e}", exc_info=True)
        finally:
            if job["kind"] == "plan":
                _last_plan["running"] = False
            else:
                host.thread_manager.release_key(job["key"])
            host.thread_manager.wake()

    host.on_startup(lambda: host.add_worker_source("family_share", _claim, _handle,
                                                   key_of=lambda j: j["key"]))
    host.on_startup(lambda: mark_dirty(full=True))

    # -- inbound: deferred ingests finishing later --------------------------
    def _reconcile_deferred():
        db = host.db()
        rows = db.execute("SELECT origin_sha, peer_id, queue_id, albums, replaces, sidecar FROM fs_received "
                          "WHERE queue_id>0 AND rel_path=''").fetchall()
        for r in rows:
            q = db.execute("SELECT status, rel_path FROM upload_queue WHERE id=?", (r["queue_id"],)).fetchone()
            if q is None or q["status"] == "error":
                def _drop(r=r):
                    d = host.db()
                    d.execute("DELETE FROM fs_received WHERE origin_sha=? AND peer_id=?",
                              (r["origin_sha"], r["peer_id"]))
                    d.commit()
                _write(_drop)
            elif q["status"] == "done" and q["rel_path"]:
                _finish_received(r["origin_sha"], r["peer_id"], q["rel_path"], sc._loads(r["albums"], []),
                                 replaces=sc._loads(r["replaces"], []), sidecar=r["sidecar"] or "",
                                 rtag=_received_tag(_peer(r["peer_id"], db) or {}))

    def _apply_sidecar(rel_path, sidecar, rtag=""):
        """! @brief The sender's sidecar becomes this copy's, exactly, but for what stays
        this library's own (KEEP_LOCAL: its albums, module data, the file's identity);
        the received-from tag is added back after."""
        if not sidecar:
            return
        res = host.get_service("metadata").import_sidecar(rel_path, sidecar, keep=KEEP_LOCAL)
        if not res.get("success"):
            log.warning(f"family_share: sidecar of {rel_path}: {res.get('error')}")
            return
        tg = host.get_service("tagging")
        if rtag and tg is not None:
            tg.add(rel_path, [{"tag": rtag, "confirmed": True}])

    def _finish_received(origin_sha, pid, rel_path, albums, duplicate=False, replaces=(),
                         sidecar="", rtag=""):
        def _do():
            d = host.db()
            d.execute("UPDATE fs_received SET rel_path=?, queue_id=0, duplicate=?, replaces='[]', "
                      "sidecar='' WHERE origin_sha=? AND peer_id=?",
                      (rel_path, 1 if duplicate else 0, origin_sha, pid))
            d.commit()
        _write(_do)
        if not duplicate:
            _apply_sidecar(rel_path, sidecar, rtag)
        for old_sha in replaces or ():
            try:
                _retire_copy(pid, str(old_sha), rel_path)
            except Exception as e:
                log.error(f"family_share: retiring {old_sha} for {rel_path}: {e}")
        als = host.get_service("albums")
        if als is not None and albums:
            try:
                if als.add_names(rel_path, albums):
                    core.index_file(rel_path, force=True)
            except Exception as e:
                log.error(f"family_share: albums on {rel_path}: {e}")

    # -- inbound HTTP (peer-key authenticated, no browser session) ----------
    def _auth_peer():
        """! @brief -> peer dict or None. Constant-time key compare; unknown name and
        wrong key look identical to the caller."""
        name = request.headers.get(pc.HEADER_PEER, "").strip()
        key = request.headers.get(pc.HEADER_KEY, "").strip()
        if not name or not key or not _cfg().get("family_share_inbound", True):
            return None
        r = host.db().execute("SELECT * FROM fs_peers WHERE name=? AND enabled=1", (name,)).fetchone()
        sent = key.encode("utf-8", "replace")
        if not r or not r["key_in"]:
            hmac.compare_digest(sent, b"x" * 43)   # burn the same time
            return None
        if not hmac.compare_digest(sent, str(r["key_in"]).encode("utf-8", "replace")):
            return None
        if not int(r["confirmed"] if "confirmed" in r.keys() else 1):
            return None                      # its check words are not confirmed yet
        peer = dict(r)
        g.peer = {"id": peer["id"], "name": peer["name"], "kind": _kind(peer), "scope": _scope_of(peer)}
        if _kind(peer) == "device" and core.authmgr.enabled():
            user, refusal = _account_for(peer)
            if refusal is not None:
                g.fs_refusal = refusal
                return None
            # Run as the owner: access policies, upload folder, quotas and
            # is_admin all read g.user; ownership reads the scope off g.api_key.
            g.user = user
            g.api_key = {"id": None, "name": f"device:{peer['name']}", "scope": _scope_of(peer),
                         "peer_id": peer["id"]}
        # A successful inbound call is the only "test" a phone can pass, so
        # stamp last-seen here (throttled to once a minute per peer).
        if (r["last_ok"] or 0) < time.time() - 60:
            def _seen():
                d = host.db()
                d.execute("UPDATE fs_peers SET last_ok=?, last_error='' WHERE id=?", (time.time(), r["id"]))
                d.commit()
            try:
                _write(_seen)
            except Exception:
                pass
        level = _use(peer)
        g.priority = host.thread_manager.BACKGROUND if level is None else level
        if level is not None and level <= client_use.MUSIC and not _uploads():
            host.thread_manager.hold(level)
        return peer

    def _uploads():
        return request.path[len(INBOUND_PREFIX):].split("/")[0] in ("push", "upload")

    def _use(peer):
        """! @brief A phone's request as the app describes it (client_use.HEADER): 0 for a screen
        in use, 1 a video, 2 music, an upload by its run's size; None when nobody waits, as for
        other instances' calls. An app that says nothing is judged by the route."""
        step = request.path[len(INBOUND_PREFIX):]
        if _uploads():
            return client_use.upload_priority(request.headers)
        said = request.headers.get(client_use.HEADER)
        if said:
            return {"active": client_use.SCREEN, "video": client_use.VIDEO, "music": client_use.MUSIC}.get(said) \
                if _kind(peer) == "device" else None
        if _kind(peer) == "device" and step.startswith(SCREEN_STEPS) and not step.startswith(QUIET_STEPS):
            return client_use.SCREEN
        return None

    def _kind(peer):
        """! @brief "device" (a phone running the app) or "peer" (another instance)."""
        return "device" if (peer.get("kind") or "peer") == "device" else "peer"

    def _scope_of(peer):
        """! @brief A phone's scope ("personal" | "all"); instances have none ("")."""
        if _kind(peer) != "device":
            return ""
        s = str(peer.get("scope") or "")
        return s if s in SCOPES else "personal"

    def _refusal(code, error):
        """! @brief A 403 body the app shows as is (error_code tells it to stop retrying)."""
        return {"ok": False, "error": error, "error_code": code}, 403

    def _account_for(peer):
        """! @brief The account a phone acts as, built by the auth manager like any
        session's g.user. A phone with scope "personal" is never an admin, so the
        ownership policy confines it to the owner's tree as it does an API key.
        @return (user dict, None), or (None, (body, status)) when it is refused."""
        uid = int(peer.get("user_id") or 0)
        if not uid and _write(lambda: _assign_unowned(host.db())):
            uid = int((_peer(peer["id"]) or {}).get("user_id") or 0)
            peer["user_id"] = uid
        if not uid:
            return None, _refusal("no_owner", f"this device has no owner account on {_my_name()}; an admin must "
                                              "assign one (Settings -> Peer share)")
        row = host.db().execute("SELECT * FROM auth_users WHERE id=?", (uid,)).fetchone()
        if row is None:
            _delete_peer(peer["id"])
            core.audit("family_share_peer_delete", f"id={peer['id']} name={peer['name']!r} why=owner account deleted")
            return None, _refusal("account_deleted", f"the account this device was paired as no longer exists on "
                                                     f"{_my_name()}; pair it again from your account")
        if row["disabled"]:
            return None, _refusal("account_disabled", f"the account '{row['username']}' this device is paired as is "
                                                      f"disabled on {_my_name()}; ask an admin to re-enable it")
        user = core.authmgr._row_to_user(row)
        user["is_admin"] = bool(user.get("is_admin")) and _scope_of(peer) == "all"
        return user, None

    def _may(key, level="read"):
        """! @brief Does the account the request runs as hold `level` on feature `key`?
        True for an admin, sign-in off, instances (they run as nobody) and workers."""
        if not has_request_context():
            return True
        u = g.get("user")
        if u is None or u.get("is_admin"):
            return True
        return core.features.has_level(u.get("features") or {}, key, level)

    def _forbidden(what):
        u = g.get("user") or {}
        return jsonify({"ok": False, "error_code": "forbidden",
                        "error": f"the account '{u.get('username', '')}' this phone is paired as may not {what} "
                                 f"on {_my_name()}"}), 403

    def _phones_only(peer):
        """! @brief Browsing the library is for the owner's phones; family instances
        only ever get what the rules push to them. -> a 403 response or None."""
        if _kind(peer) == "device":
            return None
        return jsonify({"ok": False, "error": "only paired phones can browse this library",
                        "error_code": "forbidden"}), 403

    def _denied():
        refusal = g.get("fs_refusal")
        if refusal is not None:
            body, code = refusal
            log.warning(f"family_share: refused phone {request.headers.get(pc.HEADER_PEER, '')!r}: {body['error']}")
            return jsonify(body), code
        name = request.headers.get(pc.HEADER_PEER, "").strip()
        known = host.db().execute("SELECT 1 FROM fs_peers WHERE name=? AND enabled=1", (name,)).fetchone() if name else None
        log.warning(f"family_share: rejected inbound request presenting peer name {name!r} "
                    f"({'name known, key wrong' if known else 'no enabled peer with that name'})")
        return jsonify({"ok": False, "error": "unknown peer or bad key",
                        "hint": "the X-Family-Peer name must equal this instance's peer row name; "
                                "the key must be the one in this instance's pairing code"}), 401

    def inbound_ping():
        peer = _auth_peer()
        if not peer:
            return _denied()
        body = {"ok": True, "name": _my_name(), "id": _my_id(), "version": MANIFEST["version"],
                "pub_key": _my_pub(), "fingerprint": crypto.fingerprint(_my_pub()),
                "peer_fingerprint": crypto.fingerprint(peer["pub_key"]) if peer.get("pub_key") else ""}
        u = g.get("user")
        if _kind(peer) == "device" and u and u.get("id"):
            # who the phone acts as, so the app can show it (old apps ignore it)
            body["account"] = {"username": u["username"], "display_name": u.get("display_name") or u["username"],
                               "scope": _scope_of(peer), "is_admin": bool(u.get("is_admin"))}
        return jsonify(body)
    host.add_route(INBOUND_PREFIX + "ping", inbound_ping, methods=["GET"])

    def _packet_tags(raw):
        """! @brief A push packet's tags as [{"tag", "confirmed"}]: senders send those dicts;
        a plain string (an older sender) is a confirmed tag, or with the legacy "?" a
        suggestion, which the tagging module reads so."""
        out = []
        for t in raw if isinstance(raw, list) else []:
            if isinstance(t, dict) and str(t.get("tag") or "").strip():
                out.append({"tag": str(t["tag"]), "confirmed": t.get("confirmed") is not False})
            elif isinstance(t, str) and t.strip():
                out.append(t)
        return out

    def _received_tag(peer):
        pat = _cfg().get("family_share_tag_received") or ""
        return pat.replace("{peer}", peer["name"]).strip() if pat else ""

    def _open_envelope(peer, env_raw, meta_b64, max_age=crypto.MAX_SKEW):
        """! @brief -> (Opener, inner dict, header dict) or raises CryptoError. Refuses
        anything that isn't sealed to us by the pinned key of this peer."""
        if not peer.get("pub_key"):
            raise crypto.CryptoError("no public key pinned for this peer here; paste their pairing code")
        try:
            env = env_raw if isinstance(env_raw, dict) else json.loads(env_raw or "")
        except ValueError:
            raise crypto.CryptoError("bad envelope")
        env = env if isinstance(env, dict) else {}
        opener = crypto.Opener(_my_priv(), peer["pub_key"], env)
        inner = opener.open_meta(meta_b64)
        crypto.check_freshness(inner, _my_id(), max_age=max_age)
        return opener, inner, env

    def _rejected(peer, e):
        core.audit("family_share_rejected", f"peer={peer['name']!r} why={e}")
        return jsonify({"ok": False, "error": f"encryption required: {e}"}), 400

    def _mailbox_max_age():
        return float(_cfg().get("family_share_mailbox_days") or 30) * 86400 + crypto.MAX_SKEW

    def _seen_before(env):
        """! @brief Replay guard for mailbox items (they are valid for days, so the
        15-minute freshness window can't protect them). True = already seen."""
        salt = str(env.get("salt") or "")
        if not salt:
            return True
        def _do():
            d = host.db()
            cur = d.execute("INSERT OR IGNORE INTO fs_seen(salt, seen) VALUES (?,?)", (salt, time.time()))
            d.commit()
            return cur.rowcount == 0
        return _write(_do)

    # -- receiving (shared by direct HTTP, mailbox pickup, relayed items) --
    def _merge_into(old_rel, new_rel):
        """! @brief Carry what the user did to the old copy (tags, caption, albums)
        onto its replacement before the old copy goes."""
        ofp = host.safe_path(host.media_dir, old_rel)
        nfp = host.safe_path(host.media_dir, new_rel)
        if not ofp or not nfp or not os.path.exists(ofp) or not os.path.exists(nfp):
            return
        old = core.read_metadata(ofp); new = core.read_metadata(nfp)
        merged = {"regions": new.get("regions") or old.get("regions") or []}
        ds = host.get_service("metadata").description     # the new copy's caption, else the old one's
        merged["description"] = ds.read(new_rel) or ds.read(old_rel)
        if new.get("flag") or old.get("flag"):
            merged["flag"] = new.get("flag") or old.get("flag")
        core.update_file(nfp, set=merged, meta=new)
        als = host.get_service("albums")
        if als is not None:                   # the old copy's albums join the new one's
            als.add_names(new_rel, als.names(old_rel))
        tg = host.get_service("tagging")
        if tg is not None:                    # the old copy's tags join the new one's
            res = tg.add(new_rel, tg.get(old_rel))
            if not res.get("success"):
                log.warning(f"family_share: tags of {old_rel!r} -> {new_rel!r}: {res.get('error')}")
        core.index_file(new_rel, force=True)

    def _retire_copy(pid, old_sha, new_rel):
        """! @brief A device re-sent a photo it had uploaded in a damaged form (Android
        redaction): merge the old copy's metadata into the new one, then remove
        the old copy. Only the device's own earlier uploads can be retired."""
        peer = _peer(pid)
        if not peer or (peer.get("kind") or "peer") != "device":
            return
        row = host.db().execute("SELECT rel_path, duplicate FROM fs_received WHERE origin_sha=? AND peer_id=?",
                                (old_sha, pid)).fetchone()
        if row is None:
            return
        old_rel = row["rel_path"]
        if old_rel and old_rel != new_rel and not row["duplicate"]:
            if _may("data.delete", "write") and host.check_path(old_rel, write=True):
                _merge_into(old_rel, new_rel)
                core.delete_file(old_rel)
                core.audit("family_share_replaced", f"device={peer['name']!r} old={old_rel!r} new={new_rel!r}")
            else:   # the owner may not delete: both copies stay
                log.info(f"family_share: {peer['name']!r} re-sent {old_rel!r} as {new_rel!r}; the old copy stays "
                         "(its owner may not delete files)")
        def _do():
            d = host.db()
            d.execute("DELETE FROM fs_received WHERE origin_sha=? AND peer_id=?", (old_sha, pid))
            d.commit()
        _write(_do)

    def _device_dest(peer, sub):
        """! @brief Where a phone's upload lands: the phone's configured folder when the
        account it runs as may write there, else phone/<name>/ through the access
        policies' upload folder (the owner's personal tree when ownership is on)."""
        root = sc.norm_folder(peer.get("folder"))
        if root:
            dest = "/".join(p for p in (root, sub) if p)
            if host.check_path(dest, write=True):
                return dest
        return host.upload_folder("/".join(p for p in ("phone", peer["name"], sub) if p), {"scope": "personal"})

    def _receive_push(peer, opener, inner, file_stream):
        """! @brief Apply one opened push. -> (json body, http code). file_stream is a
        readable of the sealed file, or None for a metadata-only push."""
        origin_sha = str(inner.get("origin_sha") or "").strip()[:128]
        origin_id = str(inner.get("origin_id") or "").strip()[:64]
        folder = sc.norm_folder(inner.get("folder", ""))
        orig_name = os.path.basename(str(inner.get("orig_name") or "")) or "shared.bin"
        meta = inner.get("metadata") if isinstance(inner.get("metadata"), dict) else {}
        content_sha = str(inner.get("content_sha") or "").strip().lower()
        replaces = [str(x)[:128] for x in (inner.get("replaces") or []) if str(x).strip()][:20]
        if not origin_sha:
            return {"ok": False, "error": "origin_sha required"}, 400
        if origin_id and origin_id == _my_id():
            return {"ok": True, "skipped": "own"}, 200
        albums = [str(a) for a in (meta.get("albums") or []) if str(a).strip()]
        tags = _packet_tags(meta.get("tags"))
        is_device = (peer.get("kind") or "peer") == "device"
        rtag = "" if is_device else _received_tag(peer)
        if rtag:
            tags.append({"tag": rtag, "confirmed": True})
        ingest_meta = {"tags": tags, "description": str(meta.get("description") or ""),
                       "regions": meta.get("regions") or []}
        sidecar = str(meta.get("sidecar") or "")

        db = host.db()
        row = db.execute("SELECT * FROM fs_received WHERE origin_sha=? AND peer_id=?",
                         (origin_sha, peer["id"])).fetchone()
        if row is not None:
            if row["queue_id"]:
                return {"ok": True, "queued": True}, 200
            if not row["rel_path"]:
                return {"ok": True, "declined": True}, 200    # user deleted it here; stays gone
            fp = host.safe_path(host.media_dir, row["rel_path"])
            if fp and os.path.exists(fp):
                # Metadata update in place: never touch albums we didn't get.
                try:
                    core.update_file(fp, set={"description": ingest_meta["description"],
                                              "regions": ingest_meta["regions"]})
                    als = host.get_service("albums")
                    if als is not None and albums:
                        als.add_names(row["rel_path"], albums)
                    tg = host.get_service("tagging")
                    if tg is not None:
                        res = tg.set(row["rel_path"], tags)
                        if not res.get("success"):
                            raise RuntimeError(res.get("error") or "tags not written")
                    core.index_file(row["rel_path"], force=True)
                    _apply_sidecar(row["rel_path"], sidecar, rtag)
                except Exception as e:
                    log.error(f"family_share: metadata update on {row['rel_path']}: {e}")
                    return {"ok": False, "error": "metadata update failed"}, 500
                for old_sha in replaces:
                    _retire_copy(peer["id"], old_sha, row["rel_path"])
                return {"ok": True, "updated": True, "filename": row["rel_path"]}, 200
            # row says we have it but the file is gone from disk: fall through and re-ingest

        if file_stream is None:
            return {"ok": True, "need_file": True}, 200

        if is_device:
            dest = _device_dest(peer, folder)
        else:
            dest = "/".join(p for p in (_cfg().get("family_share_incoming_folder") or "family",
                                        peer["name"], folder) if p)
        if not host.safe_path(host.media_dir, dest):
            return {"ok": False, "error": "bad folder"}, 400
        os.makedirs(core.upload_spool_dir, exist_ok=True)
        fd, spool = tempfile.mkstemp(dir=core.upload_spool_dir, prefix="up-", suffix="-" + orig_name)
        os.close(fd)
        try:
            opener.open_file(file_stream, spool)
        except crypto.CryptoError as e:
            try: os.remove(spool)
            except OSError: pass
            core.audit("family_share_rejected", f"peer={peer['name']!r} why={e}")
            return {"ok": False, "error": f"encryption required: {e}"}, 400
        if content_sha:
            got = pc.file_sha256(spool)
            if got != content_sha:
                try: os.remove(spool)
                except OSError: pass
                log.warning(f"family_share: {orig_name} from {peer['name']!r} hashes to {got[:12]}..., "
                            f"sender said {content_sha[:12]}... - rejected")
                return {"ok": False, "error": "content hash mismatch: the file changed while it was being "
                                              "read or sent; it will be retried"}, 422
        # the same veto a browser upload gets (storage quotas of the folder's owner)
        for reason in host.emit("upload.check", folder=dest, filename=orig_name, size=os.path.getsize(spool)):
            if reason:
                try: os.remove(spool)
                except OSError: pass
                return {"ok": False, "error": str(reason), "error_code": "refused"}, 413
        meta_json = json.dumps(ingest_meta)
        try:
            outcome, payload, code = ("retry", {}, 503) if core.upload_would_wait() \
                else core.ingest_inline(spool, orig_name, dest, meta_json)
        except Exception as e:
            log.error(f"family_share: inline ingest crashed for {orig_name}: {e}", exc_info=True)
            outcome, payload, code = "retry", {}, 503

        now = time.time()
        def _insert(rel="", qid=0, dup=False):
            def _do():
                d = host.db()
                d.execute("INSERT OR REPLACE INTO fs_received(origin_sha, peer_id, origin_id, rel_path, "
                          "queue_id, albums, received, duplicate, replaces, sidecar) "
                          "VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (origin_sha, peer["id"], origin_id, rel, qid, json.dumps(albums), now,
                           1 if dup else 0, json.dumps(replaces), sidecar if qid else ""))
                d.commit()
            _write(_do)

        if outcome == "done":
            rel = payload.get("filename") or payload.get("existing_file") or ""
            dup = bool(payload.get("duplicate"))
            _insert(rel, 0, dup)
            if rel:
                _finish_received(origin_sha, peer["id"], rel, albums, dup, replaces=replaces,
                                 sidecar=sidecar, rtag=rtag)
            core.audit("family_share_receive", f"peer={peer['name']!r} file={rel!r} duplicate={dup}")
            return {"ok": True, "stored": not dup, "duplicate": dup, "filename": rel}, 200
        if outcome == "failed":
            return {"ok": False, "error": payload.get("error") or "ingest failed",
                    "error_code": payload.get("error_code")}, 422
        resp = core.enqueue_spooled_upload(spool, orig_name, dest, meta_json, "")
        body = (resp[0] if isinstance(resp, tuple) else resp).get_json(silent=True) or {}
        qid = int(body.get("queue_id") or body.get("id") or 0)
        if not body.get("success"):
            return {"ok": False, "error": body.get("error") or "could not queue"}, 503
        if not qid:
            q = host.db().execute("SELECT id FROM upload_queue WHERE spool_path=?", (spool,)).fetchone()
            qid = int(q["id"]) if q else 0
        _insert("", qid, False)
        return {"ok": True, "queued": True}, 200

    def _receive_revoke(peer, inner):
        origin_sha = str(inner.get("origin_sha") or "").strip()
        row = host.db().execute("SELECT * FROM fs_received WHERE origin_sha=? AND peer_id=?",
                                (origin_sha, peer["id"])).fetchone()
        removed = False
        if row is not None:
            if _cfg().get("honor_revoke", True) and row["rel_path"] and not row["duplicate"]:
                try:
                    removed = bool(core.delete_file(row["rel_path"]))
                except Exception as e:
                    log.error(f"family_share: revoke delete {row['rel_path']}: {e}")
                    return {"ok": False, "error": "delete failed"}, 500
            def _do():
                d = host.db()
                d.execute("DELETE FROM fs_received WHERE origin_sha=? AND peer_id=?",
                          (origin_sha, peer["id"]))
                d.commit()
            _write(_do)
            core.audit("family_share_revoked", f"peer={peer['name']!r} file={row['rel_path']!r} removed={removed}")
        return {"ok": True, "removed": removed}, 200

    # -- direct HTTP --------------------------------------------------------
    def inbound_push():
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _kind(peer) == "device" and not _may("data.upload", "write"):
            return _forbidden("upload")
        if not request.form.get("env") or not request.form.get("meta"):
            return _rejected(peer, "plaintext pushes are not accepted")
        try:
            opener, inner, _env = _open_envelope(peer, request.form.get("env"), request.form.get("meta"))
        except crypto.CryptoError as e:
            return _rejected(peer, e)
        upload = request.form.get("upload", "").strip()
        if upload:
            # the sealed file arrived in pieces (inbound/upload): open the assembled part
            part = _upload_part(peer, upload)
            if not part or not os.path.exists(part):
                return jsonify({"ok": False, "error": "unknown upload", "error_code": "no_upload"}), 404
            try:
                with _upload_lock(part), open(part, "rb") as f:
                    body, code = _receive_push(peer, opener, inner, f)
            finally:
                try: os.remove(part)
                except OSError: pass
            return jsonify(body), code
        stream = request.files["file"].stream if "file" in request.files else None
        body, code = _receive_push(peer, opener, inner, stream)
        return jsonify(body), code
    host.add_route(INBOUND_PREFIX + "push", inbound_push, methods=["POST"])

    # -- chunked push: a big sealed file (a camera raw, a video) in pieces small enough
    # for any proxy in front of the server. POST inbound/upload opens one, PUT
    # inbound/upload/<id>?offset=N appends exactly there (409 + the server's count on a
    # wrong offset), GET says how much arrived, and POST inbound/push with form field
    # upload=<id> in place of the file part ingests it. The part lives in the upload
    # spool as <peer>-<id>.part: the core janitor drops it once idle for
    # upload_session_hours. The bytes stay sealed until the push opens them.
    _upload_locks = {}
    _upload_locks_guard = threading.Lock()

    def _upload_part(peer, uid):
        """! @brief The .part path of one of this peer's uploads, or None for a bad id."""
        uid = str(uid or "")
        if len(uid) != 32 or any(c not in "0123456789abcdef" for c in uid):
            return None
        return os.path.join(core.upload_spool_dir, f"fs{int(peer['id'])}-{uid}.part")

    def _upload_lock(part):
        with _upload_locks_guard:
            lk = _upload_locks.get(part)
            if lk is None:
                lk = _upload_locks[part] = threading.Lock()
            return lk

    def _upload_gate():
        """! @brief -> (peer, None) or (None, refusal response) for the upload routes."""
        peer = _auth_peer()
        if not peer:
            return None, _denied()
        if _kind(peer) == "device" and not _may("data.upload", "write"):
            return None, _forbidden("upload")
        return peer, None

    def inbound_upload_open():
        peer, err = _upload_gate()
        if err:
            return err
        os.makedirs(core.upload_spool_dir, exist_ok=True)
        uid = uuid.uuid4().hex
        open(_upload_part(peer, uid), "wb").close()
        return jsonify({"ok": True, "id": uid, "chunk": core.upload_chunk_bytes, "received": 0})
    host.add_route(INBOUND_PREFIX + "upload", inbound_upload_open, methods=["POST"])

    def inbound_upload_status(uid):
        peer, err = _upload_gate()
        if err:
            return err
        part = _upload_part(peer, uid)
        if not part or not os.path.exists(part):
            return jsonify({"ok": False, "error": "unknown upload", "error_code": "no_upload"}), 404
        return jsonify({"ok": True, "id": uid, "received": os.path.getsize(part),
                        "chunk": core.upload_chunk_bytes})
    host.add_route(INBOUND_PREFIX + "upload/<uid>", inbound_upload_status, methods=["GET"])

    def inbound_upload_put(uid):
        peer, err = _upload_gate()
        if err:
            return err
        part = _upload_part(peer, uid)
        if not part or not os.path.exists(part):
            return jsonify({"ok": False, "error": "unknown upload", "error_code": "no_upload"}), 404
        try:
            offset = int(request.args.get("offset", ""))
        except ValueError:
            offset = -1
        with _upload_lock(part):
            received = os.path.getsize(part)
            if offset != received:
                return jsonify({"ok": False, "error_code": "offset_mismatch",
                                "error": f"expected offset {received}", "received": received}), 409
            try:
                with open(part, "r+b") as f:
                    f.seek(offset)
                    f.truncate()
                    while True:
                        piece = request.stream.read(1 << 20)
                        if not piece:
                            break
                        f.write(piece)
            except OSError as e:
                log.error(f"family_share: upload {uid} from {peer['name']!r}: write failed: {e}")
                return jsonify({"ok": False, "error": "could not store the piece",
                                "received": os.path.getsize(part)}), 507 if e.errno == 28 else 500
            return jsonify({"ok": True, "received": os.path.getsize(part)})
    host.add_route(INBOUND_PREFIX + "upload/<uid>", inbound_upload_put, methods=["PUT"])

    def inbound_revoke():
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _kind(peer) == "device" and not _may("data.delete", "write"):
            return _forbidden("delete")
        data = request.get_json(silent=True) or {}
        if not data.get("env") or not data.get("meta"):
            return _rejected(peer, "plaintext revokes are not accepted")
        try:
            _opener, inner, _env = _open_envelope(peer, data.get("env"), data.get("meta"))
        except crypto.CryptoError as e:
            return _rejected(peer, e)
        body, code = _receive_revoke(peer, inner)
        return jsonify(body), code
    host.add_route(INBOUND_PREFIX + "revoke", inbound_revoke, methods=["POST"])

    ## @brief -- mailbox: items waiting for a peer that polls (hub / gateway side) --
    def _mailbox_used(pid):
        r = host.db().execute("SELECT COALESCE(SUM(size),0) s FROM fs_mailbox WHERE to_peer=?", (pid,)).fetchone()
        return int(r["s"] or 0)

    def _mailbox_deposit(recipient, from_pub, kind, header, meta, enc_path):
        """! @brief Store a sealed item for `recipient`. Takes ownership of enc_path."""
        size = os.path.getsize(enc_path) if enc_path else 0
        quota = int(_cfg().get("family_share_mailbox_gb") or 20) << 30
        if _mailbox_used(recipient["id"]) + size > quota:
            if enc_path:
                os.remove(enc_path)
            raise pc.PeerError(f"mailbox for {recipient['name']!r} is full "
                               f"({quota >> 30} GB); it hasn't polled in a while")
        blob = ""
        if enc_path:
            os.makedirs(MAILBOX_DIR, exist_ok=True)
            blob = os.path.join(MAILBOX_DIR, f"{recipient['id']}-{uuid.uuid4().hex}.bin")
            os.replace(enc_path, blob)
        def _do():
            d = host.db()
            d.execute("INSERT INTO fs_mailbox(to_peer, from_pub, kind, env, meta, blob, size, created) "
                      "VALUES (?,?,?,?,?,?,?,?)",
                      (recipient["id"], from_pub, kind, json.dumps(header), meta, blob, size, time.time()))
            d.commit()
        _write(_do)

    def _mailbox_delete(rows):
        for r in rows:
            if r["blob"]:
                try: os.remove(r["blob"])
                except OSError: pass
        def _do():
            d = host.db()
            d.executemany("DELETE FROM fs_mailbox WHERE id=?", [(r["id"],) for r in rows])
            d.commit()
        if rows:
            _write(_do)

    def _mailbox_prune():
        cutoff = time.time() - float(_cfg().get("family_share_mailbox_days") or 30) * 86400
        db = host.db()
        old = db.execute("SELECT id, blob FROM fs_mailbox WHERE created<?", (cutoff,)).fetchall()
        if old:
            log.warning(f"family_share: {len(old)} mailbox item(s) expired unfetched")
        _mailbox_delete(old)
        def _do():
            d = host.db()
            d.execute("DELETE FROM fs_seen WHERE seen<?", (cutoff - 10 * 86400,))
            d.commit()
        _write(_do)

    def inbound_relay():
        """! @brief A peer hands us an item sealed to ANOTHER of our peers. We check the
        outer ticket (sealed to us: proves who sent it and names the recipient
        by public key), then store the inner item untouched."""
        peer = _auth_peer()
        if not peer:
            return _denied()
        if not _cfg().get("family_share_relay"):
            return jsonify({"ok": False, "error": "this instance does not relay (Family share → Options)"}), 403
        if (peer.get("kind") or "peer") == "device":
            return jsonify({"ok": False, "error": "devices can't relay"}), 403
        try:
            _o, ticket, _env = _open_envelope(peer, request.form.get("env"), request.form.get("meta"))
        except crypto.CryptoError as e:
            return _rejected(peer, e)
        to_pub = str(ticket.get("relay_to") or "")
        kind = "revoke" if ticket.get("kind") == "revoke" else "push"
        item_env, item_meta = request.form.get("item_env"), request.form.get("item_meta")
        if not to_pub or not item_env or not item_meta:
            return jsonify({"ok": False, "error": "relay needs relay_to, item_env and item_meta"}), 400
        rec = host.db().execute("SELECT * FROM fs_peers WHERE pub_key=? AND enabled=1 "
                                "AND COALESCE(kind,'peer')<>'device'", (to_pub,)).fetchone()
        if rec is None or rec["id"] == peer["id"]:
            return jsonify({"ok": False, "error": "recipient is not a peer of this hub"}), 404
        try:
            header = json.loads(item_env)
        except ValueError:
            return jsonify({"ok": False, "error": "bad item envelope"}), 400
        enc = None
        if "file" in request.files:
            os.makedirs(MAILBOX_DIR, exist_ok=True)
            fd, enc = tempfile.mkstemp(dir=MAILBOX_DIR, prefix="in-", suffix=".bin")
            os.close(fd)
            request.files["file"].save(enc)
        try:
            _mailbox_deposit(dict(rec), peer["pub_key"], kind, header, item_meta, enc)
        except pc.PeerError as e:
            return jsonify({"ok": False, "error": str(e)}), 507
        core.audit("family_share_relayed", f"from={peer['name']!r} to={rec['name']!r} kind={kind}")
        return jsonify({"ok": True, "queued": True})
    host.add_route(INBOUND_PREFIX + "relay", inbound_relay, methods=["POST"])

    def inbound_mailbox():
        peer = _auth_peer()
        if not peer:
            return _denied()
        rows = host.db().execute(
            "SELECT id, from_pub, kind, env, meta, blob, size, created FROM fs_mailbox "
            "WHERE to_peer=? ORDER BY id LIMIT 50", (peer["id"],)).fetchall()
        items = [{"id": r["id"], "from_pub": r["from_pub"], "kind": r["kind"],
                  "env": json.loads(r["env"]), "meta": r["meta"], "has_file": bool(r["blob"]),
                  "size": r["size"], "created": r["created"]} for r in rows]
        return _sealed_response(peer, json.dumps({"ok": True, "items": items}).encode(), "application/json")
    host.add_route(INBOUND_PREFIX + "mailbox", inbound_mailbox, methods=["GET"])

    def inbound_mailbox_blob():
        peer = _auth_peer()
        if not peer:
            return _denied()
        r = host.db().execute("SELECT blob FROM fs_mailbox WHERE id=? AND to_peer=?",
                              (int(request.args.get("id") or 0), peer["id"])).fetchone()
        if r is None or not r["blob"] or not os.path.exists(r["blob"]):
            return jsonify({"ok": False, "error": "no such item"}), 404
        return send_file(r["blob"], mimetype="application/octet-stream", conditional=False)
    host.add_route(INBOUND_PREFIX + "mailbox/blob", inbound_mailbox_blob, methods=["GET"])

    def inbound_mailbox_ack():
        peer = _auth_peer()
        if not peer:
            return _denied()
        try:
            inner = _sealed_request(peer)
        except crypto.CryptoError as e:
            return _rejected(peer, e)
        ids = [int(i) for i in (inner.get("ack") or []) if str(i).isdigit()][:500]
        if ids:
            qm = ",".join("?" * len(ids))
            rows = host.db().execute(f"SELECT id, blob FROM fs_mailbox WHERE to_peer=? AND id IN ({qm})",
                                     [peer["id"]] + ids).fetchall()
            _mailbox_delete(rows)
        return jsonify({"ok": True, "acked": len(ids)})
    host.add_route(INBOUND_PREFIX + "mailbox/ack", inbound_mailbox_ack, methods=["POST"])

    # -- poller: fetch what a hub holds for us ------------------------------
    def _handle_poll(job):
        hub = _peer(job["peer_id"])
        if not hub or not hub.get("enabled"):
            return
        try:
            items = pc.mailbox_list(hub, _my_name(), _my_priv())
        except pc.PeerError as e:
            if "404" in str(e):
                return                      # peer runs an older version without mailboxes
            _peer_status(hub["id"], False, e)
            return
        except Exception as e:
            _peer_status(hub["id"], False, f"{type(e).__name__}: {e}")
            return
        _peer_status(hub["id"], True)
        done = []
        for it in items:
            try:
                if _process_mailbox_item(hub, it):
                    done.append(it["id"])
            except Exception as e:
                log.error(f"family_share: mailbox item {it.get('id')} from {hub['name']!r}: {e}", exc_info=True)
        if done:
            try:
                pc.mailbox_ack(hub, _my_name(), _my_id(), _my_priv(), done)
            except Exception as e:
                log.warning(f"family_share: ack to {hub['name']!r} failed ({e}); items will be re-listed")
        if len(items) >= 50:
            _polled[hub["id"]] = 0              # more waiting: poll again right away

    def _process_mailbox_item(hub, it):
        """! @brief -> True when the item is finished with (applied, or permanently
        unusable) and may be acked; False to leave it for a retry."""
        sender = host.db().execute("SELECT * FROM fs_peers WHERE pub_key=? AND enabled=1",
                                   (str(it.get("from_pub") or ""),)).fetchone()
        if sender is None:
            log.warning(f"family_share: mailbox item from an unknown key via {hub['name']!r} dropped "
                        "(pair with the sender first)")
            return True
        sender = dict(sender)
        try:
            opener, inner, env = _open_envelope(sender, it.get("env") or {}, it.get("meta") or "",
                                                max_age=_mailbox_max_age())
        except crypto.CryptoError as e:
            core.audit("family_share_rejected", f"peer={sender['name']!r} via={hub['name']!r} why={e}")
            return True
        if _seen_before(env):
            return True
        if it.get("kind") == "revoke":
            _body, code = _receive_revoke(sender, inner)
            return code < 500
        tmp = None
        try:
            stream = None
            if it.get("has_file"):
                os.makedirs(core.upload_spool_dir, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=core.upload_spool_dir, prefix="mb-", suffix=".bin")
                os.close(fd)
                pc.mailbox_fetch(hub, _my_name(), it["id"], tmp)
                stream = open(tmp, "rb")
            try:
                body, code = _receive_push(sender, opener, inner, stream)
            finally:
                if stream:
                    stream.close()
        finally:
            if tmp:
                try: os.remove(tmp)
                except OSError: pass
        if code >= 500 or (code == 422 and "hash mismatch" in str(body.get("error"))):
            ## @brief transient: forget we saw it so the retry isn't treated as a replay
            def _undo():
                d = host.db(); d.execute("DELETE FROM fs_seen WHERE salt=?", (str(env.get("salt")),)); d.commit()
            _write(_undo)
            return False
        return True

    # -- sealed reads: a paired phone browses the library -------------------
    ## @brief The phone authenticates like any peer; every response body is sealed to
    # its pinned key with this instance as the sender (X-Family-Env carries
    # the envelope header), so thumbnails and listings are as private on the
    # wire as uploads are.
    def _sealer_for(peer):
        if not peer.get("pub_key"):
            return None
        return crypto.Sealer(_my_priv(), peer["pub_key"])

    def _sealed_response(peer, data, mime="application/octet-stream"):
        sealer = _sealer_for(peer)
        if sealer is None:
            return jsonify({"ok": False, "error": "no public key pinned for this peer"}), 400
        resp = host.app.response_class(sealer.seal_bytes(data), mimetype="application/octet-stream")
        resp.headers["X-Family-Env"] = json.dumps(sealer.header)
        resp.headers["X-Family-Mime"] = mime
        resp.headers["Cache-Control"] = "no-store, no-transform"   # no proxy may recompress it
        return resp

    def _sealed_request(peer):
        """! @brief A sealed JSON request body (env + meta) -> inner dict, or raises."""
        data = request.get_json(silent=True) or {}
        if not data.get("env") or not data.get("meta"):
            raise crypto.CryptoError("plaintext requests are not accepted")
        _opener, inner, _env = _open_envelope(peer, data.get("env"), data.get("meta"))
        return inner

    def inbound_timeline():
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _phones_only(peer):
            return _phones_only(peer)
        if not _may("tab.gallery"):
            return _forbidden("browse the library")
        try:
            offset = max(0, int(request.args.get("offset") or 0))
            limit = max(1, min(2000, int(request.args.get("limit") or 500)))
            since = float(request.args.get("since") or 0)
        except ValueError:
            return jsonify({"ok": False, "error": "bad paging"}), 400
        db = host.db()
        # what the owner may see (personal tree, partners, shared albums; scope)
        clauses, params = host.files_clause("rel_path")
        # the phone's gallery: pictures and videos outside the libraries (music, books,
        # movies, tv have their own tabs); songs and books elsewhere are not photos
        filters = list(host.gallery_filters) + clauses
        no_media = host.media.without_kinds_clause("rel_path", ("audio", "book"))
        if no_media:
            filters.append(no_media)
        where = "WHERE sha256 IS NOT NULL AND sha256<>''" + (" AND " + " AND ".join(filters) if filters else "")
        if since:
            where += " AND mtime>?"; params.append(since)
        total = db.execute(f"SELECT COUNT(*) c FROM files {where}", params).fetchone()["c"]
        rows = db.execute(f"SELECT rel_path, width, height, mtime FROM files {where} "
                          f"ORDER BY mtime DESC, rel_path LIMIT ? OFFSET ?", params + [limit, offset]).fetchall()
        out = []
        for r in rows:
            out.append({"p": r["rel_path"], "w": r["width"] or 0, "h": r["height"] or 0,
                        "t": r["mtime"] or 0, "v": bool(host.media.is_video(r["rel_path"]))})
        body = json.dumps({"ok": True, "total": total, "offset": offset, "files": out,
                           "server_time": time.time()}).encode()
        return _sealed_response(peer, body, "application/json")
    host.add_route(INBOUND_PREFIX + "timeline", inbound_timeline, methods=["GET"])

    def inbound_thumb():
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _phones_only(peer):
            return _phones_only(peer)
        if not _may("tab.gallery"):
            return _forbidden("browse the library")
        rel = request.args.get("p") or ""
        fp = host.safe_path(host.media_dir, rel)
        if not fp or not os.path.exists(fp):
            return jsonify({"ok": False, "error": "no such file"}), 404
        got = core.thumb_bytes(rel, fp)
        if got is None:
            return jsonify({"ok": False, "error": "unreadable"}), 404
        return _sealed_response(peer, got[0], got[1])
    host.add_route(INBOUND_PREFIX + "thumb", inbound_thumb, methods=["GET"])

    def inbound_media():
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _phones_only(peer):
            return _phones_only(peer)
        if not _may("tab.gallery"):
            return _forbidden("browse the library")
        rel = request.args.get("p") or ""
        fp = host.safe_path(host.media_dir, rel)
        if not fp or not os.path.exists(fp):
            return jsonify({"ok": False, "error": "no such file"}), 404
        sealer = _sealer_for(peer)
        if sealer is None:
            return jsonify({"ok": False, "error": "no public key pinned for this peer"}), 400
        size = os.path.getsize(fp)
        resp = host.app.response_class(sealer.iter_frames(fp, size), mimetype="application/octet-stream")
        resp.headers["X-Family-Env"] = json.dumps(sealer.header)
        resp.headers["X-Family-Mime"] = host.media.mime_for(rel) or "application/octet-stream"
        resp.headers["Cache-Control"] = "no-store, no-transform"   # no proxy may recompress it
        return resp
    host.add_route(INBOUND_PREFIX + "media", inbound_media, methods=["GET"])

    def inbound_model():
        """! @brief A detection model for a device that boxes things itself (a Pi on a line):
        ?name= (run / file name) and/or ?class= (something it must box), &format=pt|onnx|
        ncnn|... -> the weights, sealed like inbound/media; X-Family-Model says which model
        and its classes. Needs Model share on the server and its feature for the account."""
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _phones_only(peer):
            return _phones_only(peer)
        ms = host.get_service("model_share")
        if ms is None:
            return jsonify({"ok": False, "error": "Model share is not enabled on this server"}), 404
        if not _may(ms["feature"]):
            return _forbidden("download detection models")
        name = (request.args.get("name") or "").strip() or None
        cls = (request.args.get("class") or "").strip() or None
        if not name and not cls:
            return jsonify({"ok": False, "error": "give name= or class="}), 400
        try:
            fp, dl, row = ms["fetch"](name, cls, (request.args.get("format") or "pt").strip().lower())
        except LookupError as e:
            return jsonify({"ok": False, "error": str(e)}), 404
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500
        sealer = _sealer_for(peer)
        if sealer is None:
            return jsonify({"ok": False, "error": "no public key pinned for this peer"}), 400
        size = os.path.getsize(fp)
        resp = host.app.response_class(sealer.iter_frames(fp, size), mimetype="application/octet-stream")
        resp.headers["X-Family-Env"] = json.dumps(sealer.header)
        resp.headers["X-Family-Mime"] = "application/octet-stream"
        resp.headers["X-Family-Size"] = str(size)
        resp.headers["X-Family-Model"] = json.dumps({"name": row.get("name"), "file": dl,
                                                     "classes": row.get("classes") or []})[:7000]
        resp.headers["Cache-Control"] = "no-store, no-transform"   # no proxy may recompress it
        return resp
    host.add_route(INBOUND_PREFIX + "model", inbound_model, methods=["GET"])

    def inbound_have():
        """! @brief Sealed {shas:[...]} -> sealed {have:[...]}: which of the phone's
        originals this instance already holds, so a first sync of thousands of
        photos doesn't need one round-trip each."""
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _phones_only(peer):
            return _phones_only(peer)
        if not _may("data.upload"):
            return _forbidden("upload")
        try:
            inner = _sealed_request(peer)
        except crypto.CryptoError as e:
            return _rejected(peer, e)
        shas = [str(x)[:128] for x in (inner.get("shas") or [])][:5000]
        have = set()
        db = host.db()
        for i in range(0, len(shas), 500):
            chunk = shas[i:i + 500]
            qm = ",".join("?" * len(chunk))
            for r in db.execute(f"SELECT origin_sha FROM fs_received WHERE peer_id=? AND origin_sha IN ({qm})",
                                [peer["id"]] + chunk):
                have.add(r["origin_sha"])
        return _sealed_response(peer, json.dumps({"ok": True, "have": sorted(have)}).encode(), "application/json")
    host.add_route(INBOUND_PREFIX + "have", inbound_have, methods=["POST"])

    # -- phone API v2 (PHONE_API.md): caps, ranged frames, sealed API proxy ---
    def _feature_on(key):
        """! @brief The account holds read on `key` and this machine doesn't deny it."""
        denials = getattr(host.core, "capability_denials", None)
        if denials is not None and denials().get(key) is False:
            return False
        return _may(key)

    def inbound_caps():
        """! @brief Sealed {api, chunk, modules, account}: which tabs the phone shows (a
        module is on when it is loaded here AND the account may read its feature)."""
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _phones_only(peer):
            return _phones_only(peer)
        mods = {k: bool(_module_loaded(mid) and _feature_on(feat)) for k, mid, feat in CAPS_MODULES}
        u = g.get("user") or {}
        name = u.get("username", "") if u.get("id") else ""
        body = {"ok": True, "api": PHONE_API, "chunk": crypto.CHUNK, "modules": mods,
                "account": {"username": name, "display_name": (u.get("display_name") or name) if name else ""}}
        return _sealed_response(peer, json.dumps(body).encode(), "application/json")
    host.add_route(INBOUND_PREFIX + "caps", inbound_caps, methods=["GET"])

    def inbound_frames():
        """! @brief Frames first .. first+count-1 of a library file, sealed with the same
        nonce / AAD per frame as a whole stream (crypto.Sealer.iter_frame_range), so a
        phone can seek in a track or a movie. Every module keeps its files under the
        media folder, so one resolver serves gallery, music, tv, movies and books."""
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _phones_only(peer):
            return _phones_only(peer)
        if not any(_may(f) for f in FRAMES_FEATURES):
            return _forbidden("download media")
        rel = request.args.get("p") or ""
        fp = host.safe_path(host.media_dir, rel) if rel else None
        if not fp or not os.path.isfile(fp) or not host.check_path(rel):
            return jsonify({"ok": False, "error": "no such file"}), 404
        try:
            first = int(request.args.get("first") or 0)
            count = int(request.args.get("count") or FRAMES_DEFAULT)
        except ValueError:
            return jsonify({"ok": False, "error": "first / count must be integers"}), 400
        if first < 0:
            return jsonify({"ok": False, "error": "first must be >= 0"}), 400
        count = max(1, min(FRAMES_MAX, count))
        size = os.path.getsize(fp)
        frames = crypto.frame_count(size)
        if first >= frames:
            return jsonify({"ok": False, "error": "first frame is past the end of the file",
                            "size": size, "frames": frames}), 416
        sealer = _sealer_for(peer)
        if sealer is None:
            return jsonify({"ok": False, "error": "no public key pinned for this peer"}), 400
        resp = host.app.response_class(sealer.iter_frame_range(fp, size, first, count),
                                       mimetype="application/octet-stream")
        resp.headers["X-Family-Env"] = json.dumps(sealer.header)
        resp.headers["X-Family-Mime"] = host.media.mime_for(rel) or "application/octet-stream"
        resp.headers["X-Family-Size"] = str(size)
        resp.headers["X-Family-Frames"] = str(frames)
        resp.headers["X-Family-First"] = str(first)
        resp.headers["Cache-Control"] = "no-store, no-transform"   # no proxy may recompress it
        return resp
    host.add_route(INBOUND_PREFIX + "frames", inbound_frames, methods=["GET"])

    def _proxy_json(status, obj):
        return status, json.dumps(obj).encode(), "application/json"

    def _proxy_body(resp):
        """! @brief A view's Response -> (status, bytes, mime). A redirect to a thumbnail (a
        music video's cover) is followed; any other redirect is a 404. Bodies over
        PROXY_MAX_BYTES are refused (whole files go through frames)."""
        status = resp.status_code
        if 300 <= status < 400:
            path = (resp.headers.get("Location") or "").split("?", 1)[0]
            if path.startswith("/api/thumb/"):
                rel = unquote(path[len("/api/thumb/"):])
                fp = host.safe_path(host.media_dir, rel)
                got = core.thumb_bytes(rel, fp) if fp and os.path.exists(fp) else None
                if got is not None:
                    return 200, got[0], got[1]
            return _proxy_json(404, {"success": False, "error": "not found"})
        too_big = _proxy_json(413, {"success": False, "error": "too large for the API proxy; "
                                    "fetch the file through inbound/frames"})
        if resp.content_length is not None and resp.content_length > PROXY_MAX_BYTES:
            return too_big
        out, n = [], 0
        for part in resp.response:
            part = part.encode("utf-8") if isinstance(part, str) else bytes(part)
            n += len(part)
            if n > PROXY_MAX_BYTES:
                return too_big
            out.append(part)
        mime = "application/json" if resp.is_json else (resp.mimetype or "application/octet-stream")
        return status, b"".join(out), mime

    def _proxy_dispatch(sub, method, body):
        """! @brief Run the real view for /api/<sub> in a request context of its own (path,
        query string, JSON body) that shares this request's app context, so g.user
        (the phone's account) and g.api_key (its scope) are what the view and its
        require_feature gate see. -> (status, bytes, mime)."""
        qs = request.query_string.decode("latin-1")
        kw = {"method": method, "query_string": qs, "base_url": request.host_url}
        if method == "POST":
            kw["json"] = body
        with host.app.test_request_context("/api/" + quote(sub.strip("/"), safe="/"), **kw):
            rule = request.url_rule
            if request.routing_exception is not None or rule is None or rule.endpoint not in host.app.view_functions:
                return _proxy_json(404, {"success": False, "error": "not found"})
            args = dict(request.view_args or {})
            # The per-file gate some modules run in before_request (books) doesn't run
            # here, so apply it to every path the call names.
            rels = [v for v in args.values() if isinstance(v, str)]
            rels += [request.args.get("rel_path") or "", str((body or {}).get("rel_path") or "")]
            if any(r and not host.check_path(r) for r in rels):
                return _proxy_json(404, {"success": False, "error": "not found"})
            try:
                resp = host.app.make_response(host.app.view_functions[rule.endpoint](**args))
            except HTTPException as e:              # abort(), a bad JSON body, ...
                return _proxy_json(e.code or 500, {"success": False, "error": e.description or e.name})
            try:
                return _proxy_body(resp)
            finally:
                resp.close()

    def inbound_api(sub):
        """! @brief The sealed proxy to the web API: /api/<sub> on the allowlist
        (PROXY_GET / PROXY_POST), run as the phone's account; the view's answer is
        sealed with its status and mime. A POST's JSON body is the sealed inner `body`."""
        peer = _auth_peer()
        if not peer:
            return _denied()
        if _phones_only(peer):
            return _phones_only(peer)
        if not proxy_allowed(sub, request.method):
            return jsonify({"ok": False, "error": "not available to phones"}), 404
        if not peer.get("pub_key"):
            return jsonify({"ok": False, "error": "no public key pinned for this peer"}), 400
        body = None
        if request.method == "POST":
            try:
                inner = _sealed_request(peer)
            except crypto.CryptoError as e:
                return _rejected(peer, e)
            body = inner.get("body") if isinstance(inner.get("body"), dict) else {}
        try:
            status, data, mime = _proxy_dispatch(sub, request.method, body)
        except Exception as e:
            log.error(f"family_share: phone API {request.method} {sub}: {type(e).__name__}: {e}", exc_info=True)
            status, data, mime = _proxy_json(500, {"success": False, "error": "internal error"})
        resp = _sealed_response(peer, data, mime)
        resp.status_code = status
        return resp
    host.add_route(INBOUND_PREFIX + "api/<path:sub>", inbound_api, methods=["GET", "POST"])

    # -- admin API (browser session, admin feature) -------------------------
    def _owner_rows(ids):
        """! @brief {user_id: auth_users row} for these ids (missing ids are absent)."""
        ids = sorted({int(i) for i in ids if i})
        if not ids:
            return {}
        try:
            return {r["id"]: r for r in host.db().execute(
                f"SELECT id, username, display_name, disabled, is_admin FROM auth_users "
                f"WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()}
        except Exception:
            return {}

    def _owner_fields(d, owners):
        """! @brief Add the owning account's name and state to a phone's public row."""
        if _kind(d) != "device":
            d["scope"] = ""
            return d
        d["scope"] = _scope_of(d)
        o = owners.get(int(d.get("user_id") or 0))
        d["owner"] = o["username"] if o else ""
        d["owner_display"] = (o["display_name"] or o["username"]) if o else ""
        d["owner_disabled"] = bool(o["disabled"]) if o else False
        d["owner_missing"] = bool(d.get("user_id")) and o is None
        d["owner_auto"] = bool(d.get("owner_auto"))
        return d

    def _peer_public(p, owners=None):
        d = dict(p)
        d["has_key_out"] = bool(d.get("key_out"))
        r = host.db().execute("SELECT COUNT(*) n, COALESCE(SUM(size),0) s FROM fs_mailbox WHERE to_peer=?",
                              (d["id"],)).fetchone()
        d["mailbox_items"], d["mailbox_bytes"] = r["n"], r["s"]
        d["fingerprint"] = crypto.fingerprint(d["pub_key"]) if d.get("pub_key") else ""
        d.pop("key_out", None)
        return _owner_fields(d, owners if owners is not None else _owner_rows([d.get("user_id")]))

    def _accounts():
        """! @brief Accounts a phone can belong to, for the admin's owner select."""
        try:
            return [dict(r) for r in host.db().execute(
                "SELECT id, username, display_name, disabled, is_admin FROM auth_users ORDER BY username").fetchall()]
        except Exception:
            return []

    def api_state():
        db = host.db()
        _purge_orphans(host.db())
        raw = sc.load_peers(db, enabled_only=False)
        owners = _owner_rows(p.get("user_id") for p in raw)
        peers = [_peer_public(p, owners) for p in raw]
        rules = sc.load_rules(db, enabled_only=False)
        counts = {r["status"]: r["c"] for r in db.execute(
            "SELECT status, COUNT(*) c FROM fs_outbox GROUP BY status").fetchall()}
        received = db.execute("SELECT COUNT(*) c FROM fs_received WHERE rel_path<>''").fetchone()["c"]
        folders = sorted({os.path.dirname(r["rel_path"]) for r in
                          db.execute("SELECT DISTINCT rel_path FROM files").fetchall()} - {""})
        als = host.get_service("albums")
        albums = als.all_names() if als is not None else []
        opts = {k: _cfg().get(k) for k in (
            "family_share_name", "family_share_my_url", "family_share_incoming_folder", "family_share_outbound",
            "family_share_inbound", "revoke_on_unshare", "revoke_on_delete", "honor_revoke",
            "reshare_received", "match_unconfirmed_tags", "share_all_albums", "share_regions",
            "family_share_tag_received", "family_share_interval_min", "family_share_relay",
            "family_share_mailbox_gb", "family_share_mailbox_days", "family_share_poll_sec")}
        pub = _my_pub()
        return jsonify({"ok": True, "instance": {"id": _my_id(), "name": _my_name(), "pub_key": pub,
                                                 "fingerprint": crypto.fingerprint(pub)},
                        "peers": peers, "rules": rules, "outbox": counts, "received": received,
                        "folders": folders[:2000], "albums": albums, "options": opts,
                        "users": _accounts(), "auth": bool(core.authmgr.enabled()),
                        "last_plan": _last_plan["result"], "last_plan_at": _last_plan["t"],
                        "dirty": bool(_dirty["full"] or _dirty["paths"])})
    host.add_route("/api/family_share/state", api_state, feature=FEATURE)

    def _me_id():
        """! @brief The signed-in account's id (0 with sign-in off)."""
        u = g.get("user") or {}
        return int(u.get("id") or 0)

    def _save_peer(d):
        """! @brief Create or update a peer row from a request body (admin and My devices).
        A phone gets an owner: d["user_id"] when given (the caller vetted it), else the
        row's current one, else the requester. -> (body, status)."""
        pid = int(d.get("id") or 0)
        cur = _peer(pid) if pid else None
        if pid and cur is None:
            return {"ok": False, "error": tr("msg.no_peer")}, 404
        if d.get("pairing_code"):
            try:
                pc_ = crypto.parse_pairing_code(d["pairing_code"])
            except ValueError as e:
                return {"ok": False, "error": str(e)}, 400
            if pc_["pub_key"] == _my_pub():
                return {"ok": False, "error": tr("msg.own_code")}, 400
            d = {**d, "name": d.get("name") or pc_["name"], "url": d.get("url") or pc_["url"],
                 "key_out": pc_["key_out"], "pub_key": pc_["pub_key"], "instance_id": pc_["instance_id"],
                 "my_name": pc_["my_name"]}
            # a client app's code (the upload tool, the desktop app) is a device wherever it was
            # pasted: as a family peer its key would reach only the inbound API over the link
            if pc_.get("app"):
                d["kind"] = "device"
            # the desktop app's code says so: it needs the whole app over the link
            if pc_.get("app") == "desktop" and "link_access" not in d:
                d["link_access"] = "full"
            # a client that shows check words: its key is held until they are confirmed
            # here, so a key swapped in transit never gets in unnoticed
            hold = bool(pc_.get("sas"))
        else:
            hold = False
        name = str(d.get("name") or "").strip()[:64]
        url = str(d.get("url") or "").strip()[:512]
        pub_key = str(d.get("pub_key") or "").strip()
        instance_id = str(d.get("instance_id") or "").strip()[:64]
        kind = "device" if str(d.get("kind") or "peer") == "device" else "peer"
        folder = sc.norm_folder(d.get("folder"))[:256]
        my_name = str(d.get("my_name") or "").strip()[:64]
        route = str(d.get("route") or "").strip()
        via_peer = int(d.get("via_peer") or 0)
        if kind == "device":
            url, route, via_peer = "", "", 0          # phones call in
        if route not in ("", "direct", "mailbox", "via", "link"):
            return {"ok": False, "error": tr("msg.bad_route")}, 400
        if d.get("pairing_code") and not url and not route and kind == "peer":
            # They have no reachable URL. If I do, they poll me; if I don't
            # either, we both reach each other through a hub we share.
            hub = host.db().execute(
                "SELECT id FROM fs_peers WHERE enabled=1 AND url<>'' AND COALESCE(kind,'peer')<>'device' "
                "AND COALESCE(route,'') IN ('','direct') ORDER BY id LIMIT 1").fetchone()
            ra = host.get_service("remote_access")
            if host.config.get("family_share_my_url") or not hub:
                route = "mailbox"
            elif ra is not None and ra["running"]():
                route = "link"              # neither of us has a URL: talk directly
            else:
                route, via_peer = "via", hub["id"]
        if route == "via":
            hub = _peer(via_peer)
            if not hub or hub["id"] == pid or not hub.get("url"):
                return {"ok": False, "error": tr("msg.via_needs_hub")}, 400
        if pub_key:
            try:
                crypto.fingerprint(pub_key); crypto._pub(pub_key)
            except crypto.CryptoError as e:
                return {"ok": False, "error": str(e)}, 400
        if not name:
            return {"ok": False, "error": tr("msg.name_required")}, 400
        if "/" in name or "\\" in name or name.startswith("."):
            return {"ok": False, "error": tr("msg.bad_name")}, 400
        if url and not url.startswith(("http://", "https://")):
            return {"ok": False, "error": tr("msg.bad_url")}, 400
        taken = host.db().execute("SELECT id FROM fs_peers WHERE name=? AND id<>?", (name, pid)).fetchone()
        if taken:
            return {"ok": False, "error": tr("msg.name_taken", name=name)}, 400
        # owner + scope (phones only)
        if kind == "device":
            owner_given = d.get("user_id") not in (None, "")
            user_id = int(d.get("user_id") or 0) if owner_given else \
                int((cur or {}).get("user_id") or 0) or _me_id()
            scope = str(d.get("scope") or "") or (_scope_of(cur) if cur and _kind(cur) == "device" else "personal")
            if scope not in SCOPES:
                return {"ok": False, "error": tr("msg.bad_scope")}, 400
            if owner_given and user_id != _me_id() and not host.is_admin():
                return {"ok": False, "error": tr("msg.admin_only_pair")}, 403
            if user_id and not _owner_rows([user_id]):
                return {"ok": False, "error": tr("msg.no_account")}, 400
            owner_auto = 0 if (owner_given or not cur) else int(cur.get("owner_auto") or 0)
            link_access = str(d["link_access"] if "link_access" in d else (cur or {}).get("link_access") or "")
            if link_access not in LINK_ACCESS:
                return {"ok": False, "error": tr("msg.bad_link_access")}, 400
        else:
            user_id, scope, owner_auto, link_access = 0, "", 0, ""
        key_out = d.get("key_out")
        enabled = 1 if d.get("enabled", True) else 0
        # A device whose key waits for its check words is OFF, not just held: it is saved
        # disabled, can't be switched on until the words are confirmed, and confirming
        # switches it on (api_device_confirm). The row then shows what the server does.
        waiting = bool(cur) and _kind(cur) == "device" and cur.get("confirmed") is not None \
            and not int(cur["confirmed"])
        if kind == "device" and (hold or waiting):
            enabled = 0
        def _do():
            db = host.db()
            if pid:
                db.execute("UPDATE fs_peers SET name=?, url=?, enabled=?, kind=?, folder=?, user_id=?, scope=?, "
                           "owner_auto=?, link_access=? WHERE id=?",
                           (name, url, enabled, kind, folder, user_id, scope, owner_auto, link_access, pid))
                if key_out is not None and str(key_out) != "":
                    db.execute("UPDATE fs_peers SET key_out=? WHERE id=?", (str(key_out).strip(), pid))
                if pub_key:
                    db.execute("UPDATE fs_peers SET pub_key=? WHERE id=?", (pub_key, pid))
                    if hold and kind == "device":
                        db.execute("UPDATE fs_peers SET confirmed=0 WHERE id=?", (pid,))
                if instance_id:
                    db.execute("UPDATE fs_peers SET instance_id=? WHERE id=?", (instance_id, pid))
                if my_name:
                    db.execute("UPDATE fs_peers SET my_name=? WHERE id=?", (my_name, pid))
                if route or "route" in d or kind == "device":
                    db.execute("UPDATE fs_peers SET route=?, via_peer=? WHERE id=?",
                               (route, via_peer if route == "via" else 0, pid))
                if d.get("rotate_key_in"):
                    db.execute("UPDATE fs_peers SET key_in=? WHERE id=?", (secrets.token_urlsafe(32), pid))
                pid_new = pid
            else:
                cur_ = db.execute("INSERT INTO fs_peers(name, url, key_out, key_in, enabled, created, pub_key, "
                                  "instance_id, kind, folder, my_name, route, via_peer, user_id, scope, owner_auto, "
                                  "link_access, confirmed) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (name, url, str(key_out or "").strip(), secrets.token_urlsafe(32),
                                   enabled, time.time(), pub_key, instance_id, kind, folder, my_name,
                                   route, via_peer if route == "via" else 0, user_id, scope, owner_auto,
                                   link_access, 0 if hold and kind == "device" else 1))
                pid_new = cur_.lastrowid
            db.commit()
            return pid_new
        try:
            new_id = _write(_do)
        except Exception as e:
            return {"ok": False, "error": tr("msg.save_failed", error=e)}, 400
        mark_dirty(full=True)
        _keys_changed()
        core.audit("family_share_peer_save", f"peer={name!r} id={new_id} kind={kind}"
                                             + (f" owner={user_id} scope={scope}" if kind == "device" else ""))
        return {"ok": True, "id": new_id, "peer": _peer_public(_peer(new_id))}, 200

    def api_peer_save():
        body, code = _save_peer(request.get_json(silent=True) or {})
        return jsonify(body), code
    host.add_route("/api/family_share/peers/save", api_peer_save, methods=["POST"],
                   feature=FEATURE, level="write")

    def _lan_url():
        """! @brief This server as the browser reached it, or (from localhost) its LAN
        address on the same port: what a device on the same network dials."""
        if not has_request_context():
            return ""
        scheme = request.scheme or "http"
        hostport = request.host or ""
        h, _, port = hostport.rpartition(":") if hostport.count(":") == 1 else (hostport, "", "")
        h = h or hostport
        if h in ("localhost", "127.0.0.1", "::1", "[::1]", ""):
            try:
                s_ = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s_.connect(("10.255.255.255", 1))          # no packet is sent: picks the LAN route
                h = s_.getsockname()[0]
                s_.close()
            except OSError:
                return ""
        return f"{scheme}://{h}" + (f":{port}" if port else "")

    def _reach(mode):
        """! @brief The "ra" block of a device code and a note for the UI.
        remote: public URL (if set) + this server's gateways / DHT;  lan: this address,
        no remote link on the device."""
        if mode == "lan":
            return {"mode": "lan"}, ""
        ra = host.get_service("remote_access")
        info = ra["client_info"]() if ra is not None and "client_info" in ra else None
        if not info or not info.get("ready", info.get("running")):
            return None, ("Remote access is not running on this server (Settings -> Modules -> Remote access), "
                          "so the code only carries the URL.")
        if not info.get("dht") and not info.get("gateways"):
            return None, ("Remote access has no gateway and the DHT is off, so a device can't find this server "
                          "from outside; the code only carries the URL.")
        return {"mode": "remote", "gw": info["gateways"], "stun": info["stun"], "dht": bool(info["dht"])}, ""

    def _pairing_code(p, my_url="", mode=None):
        """! @brief My pairing code for peer row p: my name, my URL, my public key and the
        secret they must send me. For a device, `mode` picks how it reaches me:
        "remote" (default) = the public URL when set, plus remote access (gateways /
        DHT) when the URL doesn't answer; "lan" = this server's local address only."""
        my_url = str(my_url or host.config.get("family_share_my_url") or "").strip()
        reach, note = None, ""
        if _kind(p) == "device":
            mode = mode if mode in ("remote", "lan") else "remote"
            reach, note = _reach(mode)
            if mode == "lan":
                my_url = _lan_url() or my_url
            elif not my_url and reach is None:
                my_url = _lan_url()                     # nothing better: at least the LAN address
        code = crypto.make_pairing_code(_my_name(), my_url, _my_pub(), p["key_in"], _my_id(),
                                        peer_name=p["name"], reach=reach)
        out = {"ok": True, "key_in": p["key_in"], "name": _my_name(), "pairing_code": code,
               "peer_name": p["name"], "fingerprint": crypto.fingerprint(_my_pub()), "url": my_url}
        if _kind(p) == "device":
            out["mode"] = (reach or {}).get("mode") or "url"
            out["note"] = note
        return out

    def api_peer_key():
        """! @brief The pairing code for this peer: my name, my URL, my public key and
        the secret they must send me. Paste it on their instance."""
        d = request.get_json(silent=True) or {}
        p = _peer(int(d.get("id") or 0))
        if not p:
            return jsonify({"ok": False, "error": "no such peer"}), 404
        return jsonify(_pairing_code(p, d.get("my_url"), d.get("mode")))
    host.add_route("/api/family_share/peers/key", api_peer_key, methods=["POST"],
                   feature=FEATURE, level="write")

    def _keys_changed():
        """! @brief Tell remote_access (optional) that the paired keys changed, so the link takes
        them now: the first device starts it, and its pairing code can say how to reach us."""
        ra = host.get_service("remote_access")
        if ra is not None and "devices_changed" in ra:
            try:
                ra["devices_changed"]()
            except Exception as e:
                log.warning(f"family_share: remote access did not take the new keys: {e}")

    def _delete_peer(pid):
        """! @brief Remove a peer with its outbox and mailbox (received files stay)."""
        def _do():
            db = host.db()
            db.execute("DELETE FROM fs_peers WHERE id=?", (pid,))
            db.execute("DELETE FROM fs_outbox WHERE peer_id=?", (pid,))
            db.commit()
        _mailbox_delete(host.db().execute("SELECT id, blob FROM fs_mailbox WHERE to_peer=?", (pid,)).fetchall())
        _write(_do)
        _keys_changed()

    def api_peer_delete():
        pid = int((request.get_json(silent=True) or {}).get("id") or 0)
        _delete_peer(pid)
        core.audit("family_share_peer_delete", f"id={pid}")
        return jsonify({"ok": True})
    host.add_route("/api/family_share/peers/delete", api_peer_delete, methods=["POST"],
                   feature=FEATURE, level="write")

    # -- My devices: any signed-in user pairs their own phones ---------------
    def _device_public(p):
        d = _peer_public(p)
        return {k: d.get(k) for k in ("id", "name", "folder", "scope", "enabled", "last_ok", "last_error",
                                      "fingerprint", "created", "owner", "owner_display")} | \
            {"link_access": d.get("link_access") or ""} | _check_words(p) | \
            {"paired": bool(p.get("pub_key")), "has_key_out": bool(p.get("key_out"))}

    def _check_words(p):
        """! @brief {"confirmed"} for a device row, plus the four check words (and pictures)
        while its key waits for them: the same words its app shows (pairing.code_words)."""
        ok = bool(int(p.get("confirmed", 1) if p.get("confirmed") is not None else 1))
        if ok or not p.get("pub_key"):
            return {"confirmed": ok}
        ws = pairing.code_words(crypto.b64d(_my_pub()), crypto.b64d(p["pub_key"]))
        return {"confirmed": False, "words": ws, "pictures": pairing.pictures(ws)}

    def _protected():
        """! @brief Could nobody on the network have changed this request? The transport module
        (optional) knows the trusted proxies and VPN ranges; without it: HTTPS, or straight from
        this machine with no proxy in between."""
        t = host.get_service("transport")
        if t is not None and "protected" in t:
            return bool(t["protected"]())
        if request.is_secure:
            return True
        addr = str(request.remote_addr or "")
        return addr in ("127.0.0.1", "::1") and not request.headers.get("X-Forwarded-For")

    def _own_device(pid):
        """! @brief The requester's own phone row, or None (another user's, or not a phone)."""
        p = _peer(pid)
        if p is None or _kind(p) != "device" or int(p.get("user_id") or 0) != _me_id():
            return None
        return p

    def _no_keys():
        """! @brief A phone or an API key can't pair phones (credentials don't mint credentials)."""
        if g.get("api_key"):
            return jsonify({"ok": False, "error": tr("msg.sign_in_devices")}), 403
        return None

    def api_devices():
        if _no_keys():
            return _no_keys()
        _purge_orphans(host.db())
        rows = host.db().execute("SELECT * FROM fs_peers WHERE kind='device' AND COALESCE(user_id,0)=? "
                                 "ORDER BY name", (_me_id(),)).fetchall()
        u = g.get("user") or {}
        pub = _my_pub()
        return jsonify({"ok": True, "devices": [_device_public(dict(r)) for r in rows], "scopes": list(SCOPES),
                        "me": {"id": _me_id(), "username": u.get("username") or "",
                               "display_name": u.get("display_name") or u.get("username") or ""},
                        "server": {"name": _my_name(), "fingerprint": crypto.fingerprint(pub),
                                   "my_url": host.config.get("family_share_my_url") or ""},
                        "inbound": bool(_cfg().get("family_share_inbound", True))})
    host.add_route("/api/family_share/devices", api_devices, feature=DEVICES_FEATURE)

    def api_device_save():
        if _no_keys():
            return _no_keys()
        d = request.get_json(silent=True) or {}
        pid = int(d.get("id") or 0)
        if pid and _own_device(pid) is None:
            return jsonify({"ok": False, "error": tr("msg.no_device")}), 404
        body = {k: d.get(k) for k in ("id", "name", "folder", "scope", "enabled", "pairing_code",
                                      "rotate_key_in", "key_out", "link_access") if k in d}
        body.update(kind="device", user_id=_me_id() or None)
        out, code = _save_peer(body)
        if out.get("peer"):
            out["peer"] = _device_public(_peer(out["id"]))
        return jsonify(out), code
    host.add_route("/api/family_share/devices/save", api_device_save, methods=["POST"],
                   feature=DEVICES_FEATURE, level="write")

    def api_device_key():
        if _no_keys():
            return _no_keys()
        d = request.get_json(silent=True) or {}
        p = _own_device(int(d.get("id") or 0))
        if p is None:
            return jsonify({"ok": False, "error": tr("msg.no_device")}), 404
        out = _pairing_code(p, mode=d.get("mode"))
        if isinstance(out, dict) and out.get("pairing_code"):
            out["qr_png"], out["qr_modules"] = _qr_data_url(APP_PAIR_LINK + out["pairing_code"])
            out["qr_box"] = QR_BOX
        return jsonify(out)
    host.add_route("/api/family_share/devices/key", api_device_key, methods=["POST"],
                   feature=DEVICES_FEATURE, level="write")
    # front ends pair a device for the encrypted link through these (the desktop app's
    # Server > Pair this app); they know the service, not this module
    host.offer_client_service("device_pairing", feature="settings." + DEVICES_TAB,
                              save_url="/api/family_share/devices/save",
                              key_url="/api/family_share/devices/key")

    # -- quick pairing (pairing.py): a small QR, then the same words on both screens ----
    pair_sessions = pairing.Sessions()

    def _pair_urls():
        """! @brief Where a phone can reach this server: the home address, then the public one."""
        urls = []
        lan = _lan_url()
        if lan:
            urls.append(lan)
        mine = str(host.config.get("family_share_my_url") or "").strip()
        if mine:
            urls.append(mine)
        return urls

    def api_device_pair_start():
        if _no_keys():
            return _no_keys()
        p = _own_device(int((request.get_json(silent=True) or {}).get("id") or 0))
        if p is None:
            return jsonify({"ok": False, "error": tr("msg.no_device")}), 404
        urls = _pair_urls()
        if not urls:
            return jsonify({"ok": False, "error": tr("msg.pair_no_address")}), 400
        sid = pair_sessions.start(p["id"], _me_id())
        text = pairing.link(sid, urls)
        png, mods = _qr_data_url(text)
        return jsonify({"ok": True, "session": sid, "link": text, "urls": urls, "qr_png": png,
                        "qr_modules": mods, "qr_box": QR_BOX, "expires_in": pairing.SESSION_TTL})
    host.add_route("/api/family_share/devices/pair_start", api_device_pair_start, methods=["POST"],
                   feature=DEVICES_FEATURE, level="write")

    def _my_pair_session(sid):
        s = pair_sessions.get(sid)
        return s if s is not None and int(s["user_id"] or 0) == _me_id() else None

    def _pair_words(sid, device_pub):
        ws = pairing.words(sid, crypto.b64d(_my_pub()), crypto.b64d(device_pub))
        return {"words": ws, "pictures": pairing.pictures(ws)}

    def api_device_pair_status():
        sid = request.args.get("s") or ""
        s = _my_pair_session(sid)
        if s is None:
            return jsonify({"ok": True, "state": "expired"})
        out = {"ok": True, "state": s["state"], "phone_ok": bool(s["phone_ok"])}
        if s["device"]:
            out.update(_pair_words(sid, s["device"]["pub"]), phone_name=s["device"]["name"],
                       fingerprint=crypto.fingerprint(s["device"]["pub"]))
        return jsonify(out)
    host.add_route("/api/family_share/devices/pair_status", api_device_pair_status, feature=DEVICES_FEATURE)

    def api_device_pair_confirm():
        """! @brief The words match (ok) or not: on a match the phone's key is pinned on its row."""
        if _no_keys():
            return _no_keys()
        d = request.get_json(silent=True) or {}
        sid = str(d.get("s") or "")
        s = _my_pair_session(sid)
        if s is None:
            return jsonify({"ok": False, "error": tr("msg.pair_expired")}), 410
        if not d.get("ok"):
            pair_sessions.set_state(sid, "rejected", only_from=("waiting", "claimed"))
            return jsonify({"ok": True, "state": "rejected"})
        if s["state"] != "claimed" or not s["device"]:
            return jsonify({"ok": False, "error": tr("msg.pair_not_claimed")}), 409
        dev, pid = s["device"], s["peer_id"]
        if _own_device(pid) is None:
            return jsonify({"ok": False, "error": tr("msg.no_device")}), 404

        def _pin():
            db = host.db()
            db.execute("UPDATE fs_peers SET pub_key=?, key_out=?, instance_id=?, last_error='' WHERE id=?",
                       (dev["pub"], dev["key"], dev["id"], pid))
            db.commit()
        _write(_pin)
        _keys_changed()
        pair_sessions.set_state(sid, "confirmed")
        core.audit("family_share_device_paired", f"id={pid} fingerprint={crypto.fingerprint(dev['pub'])}")
        return jsonify({"ok": True, "state": "confirmed", "fingerprint": crypto.fingerprint(dev["pub"])})
    host.add_route("/api/family_share/devices/pair_confirm", api_device_pair_confirm, methods=["POST"],
                   feature=DEVICES_FEATURE, level="write")

    # the phone's side: public (it has no key yet); a session id is 128 random bits
    def inbound_pair_claim():
        d = request.get_json(silent=True) or {}
        pub = str(d.get("pub") or "").strip()
        try:
            crypto._pub(pub)
        except Exception:
            return jsonify({"ok": False, "error": "bad public key"}), 400
        if pub == _my_pub():
            return jsonify({"ok": False, "error": "that is this server's own key"}), 400
        dev = {"pub": pub, "name": str(d.get("name") or "").strip()[:64],
               "id": str(d.get("id") or "").strip()[:64], "key": str(d.get("key") or "").strip()[:128]}
        if not dev["key"]:
            return jsonify({"ok": False, "error": "no key"}), 400
        s, err = pair_sessions.claim(d.get("s"), dev)
        if err == "expired":
            return jsonify({"ok": False, "error": tr("msg.pair_expired"), "error_code": "expired"}), 410
        if err:
            return jsonify({"ok": False, "error": tr("msg.pair_taken"), "error_code": "taken"}), 409
        return jsonify({"ok": True, "name": _my_name(), "id": _my_id(), "pub": _my_pub(),
                        "fingerprint": crypto.fingerprint(_my_pub())})
    host.add_route(INBOUND_PREFIX + "pair_claim", inbound_pair_claim, methods=["POST"])

    def inbound_pair_result():
        """! @brief The phone says whether the words match ("ok"), and asks how it stands.
        Once both sides said yes: its pairing code, sealed to its own key."""
        d = request.get_json(silent=True) or {}
        sid, pub = str(d.get("s") or ""), str(d.get("pub") or "")
        s = pair_sessions.phone_says(sid, pub, bool(d["ok"])) if "ok" in d else None
        if s is None:
            s = pair_sessions.get(sid)
            if s is not None and (not s["device"] or s["device"]["pub"] != pub):
                s = None
        if s is None:
            return jsonify({"ok": False, "error": tr("msg.pair_expired"), "error_code": "expired"}), 410
        if s["state"] != "confirmed" or not s["phone_ok"]:
            return jsonify({"ok": True, "state": s["state"]})
        p = _peer(s["peer_id"])
        if p is None:
            return jsonify({"ok": False, "error": tr("msg.no_device"), "error_code": "expired"}), 410
        code = _pairing_code(p)["pairing_code"]
        sealer = crypto.Sealer(_my_priv(), pub)
        resp = host.app.response_class(sealer.seal_bytes(json.dumps({"state": "paired", "code": code}).encode()),
                                       mimetype="application/octet-stream")
        resp.headers["X-Family-Env"] = json.dumps(sealer.header)
        resp.headers["Cache-Control"] = "no-store, no-transform"
        pair_sessions.end(sid)
        return resp
    host.add_route(INBOUND_PREFIX + "pair_result", inbound_pair_result, methods=["POST"])

    def api_device_delete():
        if _no_keys():
            return _no_keys()
        p = _own_device(int((request.get_json(silent=True) or {}).get("id") or 0))
        if p is None:
            return jsonify({"ok": False, "error": tr("msg.no_device")}), 404
        _delete_peer(p["id"])
        core.audit("family_share_peer_delete", f"id={p['id']} name={p['name']!r} by=owner")
        return jsonify({"ok": True})
    host.add_route("/api/family_share/devices/delete", api_device_delete, methods=["POST"],
                   feature=DEVICES_FEATURE, level="write")

    def api_device_confirm():
        """! @brief The check words match: let the device's key in. Only over a request nobody
        on the network could have changed - the same someone who could swap a key in transit
        could also rewrite this page and press Confirm for you."""
        if _no_keys():
            return _no_keys()
        p = _own_device(int((request.get_json(silent=True) or {}).get("id") or 0))
        if p is None:
            return jsonify({"ok": False, "error": tr("msg.no_device")}), 404
        if not _protected():
            # HTTPS through a reverse proxy that is not trusted arrives as plain HTTP from the
            # proxy: name it, rather than say "use HTTPS" to someone who is
            t = host.get_service("transport")
            proxy = t["untrusted_proxy"]() if t is not None and "untrusted_proxy" in t else None
            if proxy:
                return jsonify({"ok": False, "error": tr("msg.confirm_untrusted_proxy", proxy=proxy),
                                "untrusted_proxy": proxy, "can_trust": bool(host.is_admin())}), 403
            return jsonify({"ok": False, "error": tr("msg.confirm_unprotected")}), 403

        def _do():
            db = host.db()
            db.execute("UPDATE fs_peers SET confirmed=1, enabled=1 WHERE id=?", (p["id"],))
            db.commit()
        _write(_do)
        _keys_changed()
        core.audit("family_share_device_confirmed",
                   f"id={p['id']} name={p['name']!r} fingerprint={crypto.fingerprint(p['pub_key'])}")
        return jsonify({"ok": True, "peer": _device_public(_peer(p["id"]))})
    host.add_route("/api/family_share/devices/confirm", api_device_confirm, methods=["POST"],
                   feature=DEVICES_FEATURE, level="write")

    def api_peer_test():
        pid = int((request.get_json(silent=True) or {}).get("id") or 0)
        p = _peer(pid)
        if not p:
            return jsonify({"ok": False, "error": tr("msg.no_peer")}), 404
        r = p.get("route") or ""
        if (p.get("kind") or "peer") != "device" and (r == "link" or (r == "" and not p.get("url"))):
            try:
                lt = _link_target(p)
                lerr = "" if lt is not None else "Remote access is off here (Settings -> Remote access)"
            except Exception as e:
                lt, lerr = None, str(e)
            if lt is not None:
                p = lt                      # ping it over the link, below
            elif r == "link":
                _peer_status(pid, False, lerr)
                return jsonify({"ok": False, "error": tr("msg.no_link", name=p['name'], error=lerr)})
        if (p.get("route") or "") == "via" and p.get("pub_key"):
            hub = _peer(int(p.get("via_peer") or 0))
            if not hub:
                return jsonify({"ok": False, "error": tr("msg.hub_gone")})
            try:
                pc.ping(hub, _my_name())
            except Exception as e:
                return jsonify({"ok": False, "error": tr("msg.hub_unreachable", name=hub['name'], error=e)})
            return jsonify({"ok": True, "device": True,
                            "message": tr("msg.via_hub_up", name=p['name'], hub=hub['name'])})
        if (p.get("kind") or "peer") == "device" or not p.get("url"):
            # Nothing to ping: it calls us (a phone, or a peer that polls our mailbox).
            if p.get("last_ok"):
                ago = int(time.time() - p["last_ok"])
                return jsonify({"ok": True, "device": True, "last_seen": p["last_ok"],
                                "message": tr("msg.last_reached", name=p['name'], min=ago // 60)
                                           + (tr("msg.key_pinned") if p.get("pub_key") else tr("msg.no_key_pinned"))})
            return jsonify({"ok": False, "device": True,
                            "error": tr("msg.not_reached", name=p['name'])
                                     + (tr("msg.not_reached_device")
                                        if (p.get("kind") or "peer") == "device" else
                                        tr("msg.not_reached_peer"))})
        try:
            body = pc.ping(p, _my_name())
        except Exception as e:
            _peer_status(pid, False, e)
            return jsonify({"ok": False, "error": str(e)})
        remote_pub = str(body.get("pub_key") or "")
        if p.get("pub_key") and remote_pub and remote_pub != p["pub_key"]:
            err = (f"KEY MISMATCH: the instance at that URL has fingerprint "
                   f"{crypto.fingerprint(remote_pub)}, the pinned key is {crypto.fingerprint(p['pub_key'])}. "
                   "Nothing will be sent until you re-pair.")
            _peer_status(pid, False, err)
            return jsonify({"ok": False, "error": err})
        if body.get("id"):
            def _do():
                db = host.db(); db.execute("UPDATE fs_peers SET instance_id=? WHERE id=?", (body["id"], pid)); db.commit()
            _write(_do)
        _peer_status(pid, True)
        return jsonify({"ok": True, "peer": body, "pinned": bool(p.get("pub_key"))})
    host.add_route("/api/family_share/peers/test", api_peer_test, methods=["POST"],
                   feature=FEATURE, level="write")

    def api_rule_save():
        d = request.get_json(silent=True) or {}
        try:
            r = sc.norm_rule(d, host.get_service("tagging"))
        except (ValueError, TypeError) as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        known = {p["id"] for p in sc.load_peers(host.db(), enabled_only=False)}
        bad = [p for p in r["peers"] if p not in known]
        if bad:
            return jsonify({"ok": False, "error": tr("msg.unknown_peers", ids=bad)}), 400
        def _do():
            db = host.db()
            if r["id"]:
                db.execute("UPDATE fs_rules SET name=?, mode=?, kind=?, value=?, recursive=?, peers=?, "
                           "enabled=? WHERE id=?",
                           (r["name"], r["mode"], r["kind"], r["value"], r["recursive"],
                            json.dumps(r["peers"]), r["enabled"], r["id"]))
                db.commit(); return r["id"]
            cur = db.execute("INSERT INTO fs_rules(name, mode, kind, value, recursive, peers, enabled, created) "
                             "VALUES (?,?,?,?,?,?,?,?)",
                             (r["name"], r["mode"], r["kind"], r["value"], r["recursive"],
                              json.dumps(r["peers"]), r["enabled"], time.time()))
            db.commit(); return cur.lastrowid
        rid = _write(_do)
        mark_dirty(full=True)
        core.audit("family_share_rule_save", f"id={rid} {r['mode']} {r['kind']}={r['value']!r} peers={r['peers']}")
        return jsonify({"ok": True, "id": rid})
    host.add_route("/api/family_share/rules/save", api_rule_save, methods=["POST"],
                   feature=FEATURE, level="write")

    def api_rule_delete():
        rid = int((request.get_json(silent=True) or {}).get("id") or 0)
        def _do():
            db = host.db(); db.execute("DELETE FROM fs_rules WHERE id=?", (rid,)); db.commit()
        _write(_do)
        mark_dirty(full=True)
        core.audit("family_share_rule_delete", f"id={rid}")
        return jsonify({"ok": True})
    host.add_route("/api/family_share/rules/delete", api_rule_delete, methods=["POST"],
                   feature=FEATURE, level="write")

    def api_preview():
        pid = int(request.args.get("peer_id") or 0)
        limit = max(1, min(5000, int(request.args.get("limit") or 500)))
        tg, als = host.get_service("tagging"), host.get_service("albums")
        rows = sc.preview(host.db(), _cfg(), pid, limit, tags=tg, albums=als)
        total = sum(1 for k in sc.desired(host.db(), _cfg(), tags=tg, albums=als) if k[1] == pid) \
            if len(rows) >= limit else len(rows)
        return jsonify({"ok": True, "peer_id": pid, "files": rows, "total": total})
    host.add_route("/api/family_share/preview", api_preview, feature=FEATURE)

    def api_file():
        rel = request.args.get("rel_path") or ""
        db = host.db()
        tags = host.get_service("tagging")
        facts = sc.facts_for(db, rel, tags, host.get_service("albums"))
        if facts is None:
            return jsonify({"ok": True, "peers": [], "received_from": None})
        peers = sc.load_peers(db, enabled_only=False)
        verdict = sc.explain(facts, sc.load_rules(db, tags=tags), peers,
                             reshare_received=bool(_cfg().get("reshare_received")),
                             match_unconfirmed=bool(_cfg().get("match_unconfirmed_tags")))
        status = {r["peer_id"]: r["status"] for r in db.execute(
            "SELECT peer_id, status FROM fs_outbox WHERE rel_path=?", (rel,)).fetchall()}
        for v in verdict:
            v["status"] = status.get(v["peer_id"], "")
        rec = db.execute("SELECT p.name FROM fs_received f JOIN fs_peers p ON p.id=f.peer_id "
                         "WHERE f.rel_path=?", (rel,)).fetchone()
        return jsonify({"ok": True, "peers": verdict, "received_from": rec["name"] if rec else None})
    host.add_route("/api/family_share/file", api_file, feature=FEATURE)

    def api_sync():
        mark_dirty(full=True)
        return jsonify({"ok": True})
    host.add_route("/api/family_share/sync", api_sync, methods=["POST"], feature=FEATURE, level="write")

    def api_outbox():
        status = request.args.get("status") or ""
        limit = max(1, min(2000, int(request.args.get("limit") or 200)))
        q = ("SELECT o.rel_path, o.peer_id, p.name peer, o.status, o.attempts, o.error, o.updated "
             "FROM fs_outbox o JOIN fs_peers p ON p.id=o.peer_id ")
        params = []
        if status:
            q += "WHERE o.status=? "; params.append(status)
        q += "ORDER BY o.updated DESC LIMIT ?"; params.append(limit)
        rows = [dict(r) for r in host.db().execute(q, params).fetchall()]
        return jsonify({"ok": True, "rows": rows})
    host.add_route("/api/family_share/outbox", api_outbox, feature=FEATURE)

    def api_outbox_retry():
        def _do():
            db = host.db()
            db.execute("UPDATE fs_outbox SET status='pending', attempts=0, error='', updated=? "
                       "WHERE status='error'", (time.time(),))
            db.execute("UPDATE fs_outbox SET attempts=0, error='', updated=? WHERE status IN ('pending','revoke')",
                       (time.time(),))
            db.commit()
        _write(_do)
        host.thread_manager.wake()
        return jsonify({"ok": True})
    host.add_route("/api/family_share/outbox/retry", api_outbox_retry, methods=["POST"],
                   feature=FEATURE, level="write")

    def api_received():
        limit = max(1, min(2000, int(request.args.get("limit") or 200)))
        rows = [dict(r) for r in host.db().execute(
            "SELECT f.origin_sha, f.rel_path, f.received, f.queue_id, f.duplicate, p.name peer "
            "FROM fs_received f JOIN fs_peers p ON p.id=f.peer_id ORDER BY f.received DESC LIMIT ?",
            (limit,)).fetchall()]
        return jsonify({"ok": True, "rows": rows})
    host.add_route("/api/family_share/received", api_received, feature=FEATURE)

    def _paired_peers():
        """! @brief Enabled family instances with a pinned key: [{name, pub_key}] (remote_access
        answers their links and dials them)."""
        rows = host.db().execute("SELECT name, pub_key FROM fs_peers WHERE COALESCE(kind,'peer')<>'device' "
                                 "AND enabled=1 AND COALESCE(pub_key, '') != ''").fetchall()
        return [{"name": r["name"], "pub_key": r["pub_key"]} for r in rows]

    def _paired_devices():
        """! @brief Enabled devices with a pinned key: [{name, pub_key, link_access}] (remote_access
        links to these; link_access 'full' opens the whole app to that key, behind the login)."""
        rows = host.db().execute("SELECT name, pub_key, COALESCE(link_access,'') la FROM fs_peers "
                                 "WHERE kind='device' AND enabled=1 AND COALESCE(pub_key, '') != '' "
                                 "AND COALESCE(confirmed, 1) = 1").fetchall()
        return [{"name": r["name"], "pub_key": r["pub_key"], "link_access": r["la"]} for r in rows]

    host.provide_service("family_share", {"mark_dirty": mark_dirty, "plan": run_plan,
                                          "claim": _claim, "handle": _handle,
                                          "desired": lambda paths=None: sc.desired(
                                              host.db(), _cfg(), paths, host.get_service("tagging"),
                                              host.get_service("albums")),
                                          "private_key": _my_priv, "devices": _paired_devices,
                                          "peers": _paired_peers})
    log.info("family_share registered")