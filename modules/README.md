# Writing a module

This app is a thin core plus a plugin system. A module is a folder you drop
into `modules/`; on the next restart the app discovers it, and if it's enabled
it wires itself into the running app. You never edit `manager.py`, and a
module never imports it - the dependency arrow points from the core into the
module system only.

The complete working reference is [`example_hello/`](example_hello/). Copy that
folder, rename it, change the `id`, and start editing.

## Anatomy

```
modules/
  my_module/
    module.py         # required: MANIFEST + register(host)   (or __init__.py)
    static/           # optional: JS/CSS served at /modules/<id>/static/<file>
    locales/en.json   # your strings; other languages beside it (de.json, ...)
    templates/        # optional: Jinja partials (panes, modals) on the search path
```

## The manifest

```python
MANIFEST = {
    "id":          "my_module",    # unique, stable; match the folder name
    "name":        "My Module",    # shown in Settings -> Modules
    "version":     "1.0.0",
    "description": "one line",
    "core":        False,          # False => user can toggle it off
    "requires":    [],             # ids of modules that must load before this
    "after":       [],             # ids to load before this when enabled (optional ones)
    "pip":         ["torch"],      # deps that must import or the module is OFF
    "pip_optional": ["qrcode"],    # deps one feature needs; the module loads without them
    "assets":      ["my_module.js"],
}
```

`requires` controls load order and gating: a missing or disabled dependency
means your module is skipped, with the reason shown in the Modules tab.

## Availability:

Either everything in `pip` works, or the module is off with a reason; only a
feature declared through `pip_optional` may be missing while the module runs:

- every entry in `pip` must import (`pip_name:import_name` when they differ,
  e.g. `"opencv-contrib-python:cv2"`, plus a version specifier when the
  module needs one: `"transformers>=5.19:transformers"`), or the loader
  disables the module;
- every package outside the core install (requirements-ultralight.txt) that
  your files import is declared: unconditional imports in `pip`, guarded ones
  (`optional_import`, `try`, inside a function) in `pip` or `pip_optional`
  (tests/test_module_deps.py checks this);
- an entry may list interchangeable packages separated by `|`, first = preferred: `"ai-edge-litert:ai_edge_litert|tflite-runtime:tflite_runtime|tensorflow"` is satisfied by any one of them, and enabling the module installs the first;
- a module may probe something more specific at import time and declare
  `AVAILABLE = False` / `UNAVAILABLE_REASON = "..."` (SAM3 checks that the
  installed ultralytics ships `SAM3SemanticPredictor`);
- an import error in `module.py` itself also disables it.

Heavy deps are probed at **module top level**, never inside a function:

```python
from optional_deps import optional_import
torch, _HAVE_TORCH = optional_import("torch")
AVAILABLE = _HAVE_TORCH
UNAVAILABLE_REASON = "torch not installed"
if _HAVE_TORCH:
    from . import net          # only importable when torch is present
```

## Comments: doxygen style

Symbols are documented doxygen-style so tools can work symbol by symbol:

- Python: `"""! @brief One line.` docstrings on functions and classes, a
  `"""! @file` + `@brief` docstring at the top of a module; a comment block
  above an undocumented def starts with `## @brief`.
- JavaScript / Kotlin: `/** @brief One line. */` (or a multi-line `/** @brief
  ... */` block) directly above the function or class.
- Use `@param name`, `@return`, `@note` where they help. Comments inside a
  function body stay ordinary `#` / `//` comments.
- Use `@property name` for standalone variables.
- Plain text in comments: no emoji, typographic dashes or arrows. In the UI a
  standard icon that means what it shows (close, play, delete, folder,
  settings, warning, star...) is fine; a decorative one is not.

## Import hygiene

- No imports inside functions. No duplicate imports. No unused imports.
- No `import manager`, `media_types`, `auth`, `features`, `faces`, ... from a plugin. Everything a module needs from the app is handed over on `host` (below). If something is missing there, add it to `_core_api` in `manager.py` - don't reach in.
- Files inside your package import each other relatively (`from . import x`).
- Shared library code the core exposes as plain libraries (`common` - pure string/box/date helpers such as `clamp_box`, `norm_date_literal`;  `model_registry`, `optional_deps`, `object_grouping`) may be imported directly; none of them import the app.
- Two modules that need the same helper each ship a copy and publish it with a `priority` (see services) so the newest copy wins - nothing shared lives in the core. The four SAM modules do this with `sam_common.py`.
- Alternatively, a parent module can be used. Gallery-dl, yt-dlp, and webcomic require the fetch module.

## register(host)

Called once at startup if the module is enabled and available. `host` is your
entire interface to the app - see [`host.py`](host.py).

```python
from flask import jsonify

def register(host):
    core = host.core
    def my_view():
        return jsonify({"hello": host.config.get("brand_name")})
    host.add_route("/api/my_module/ping", core.auth.require_feature("my.feature")(my_view))
    host.add_asset("my_module.js")
    host.on_startup(lambda: host.logger.info("live"))
```

### What the host gives you

Handles: `host.app`, `host.db()` (read it freely; write through `host.update_file`),
`host.config` (the live settings dict: read it freely; write through `host.set_config`),
`host.logger`, `host.thread_manager`, `host.media_dir`, `host.safe_path(root, rel)`,
`host.save_config()`, `host.broker`, `host.current_user()`,
`host.is_admin(username=None)` (the requester, or a named account; True outside a
request and while auth is off - the one admin check, never roll your own).

`host.core` - a namespace of core helpers the app hands over before any
module registers: `read_image`,
`to_bgr`, `resolve_media`, `rel`, `read_metadata`, `read_raw_xmp(abs)` (the raw XMP dict,
sidecar first), `update_file` (below),
`parse_mwg_regions`, `history_record`, `index_file`, `enumerate_library`,
`thumb_drop`, `delete_file_row`, `purge_file_everywhere`, `audit`, `tiering`,
`detect_boxes`, `folder_scope_clause`, `save_classes`,
`upload_spool_dir`, `upload_workers_wake`, `api_upload`, `auth`, `features`,
`object_grouping`, `files_where` (the gallery's WHERE for a `q` / folder /
album: `(where_sql, params, text, structured)`, so a view lists what the grid would),
`provider_entries(text, folder, filters)` (the gallery entries of every search provider the
requester may see: books, songs, which have no `files` row),
`stored_raw(rel)` (the kept camera raw a picture was developed from),
`library_section(rel)` / `section_folders(id)` / `section_clause(id, column=)` (see
"Library sections"),
`file_data(rel, key=None)` / `set_file_data(rel, key, value)` (per-file module
data in the file's XMP, see "Where data lives"), `start_sync(mode)` /
`sync_status()` (the library sync job), `module_loaded(id)` (is a plugin registered on
this server), `capability_denials()` (`{feature: False}` for what this machine can't
run), `seal(value)` / `unseal(text)` (a secret in your own table, see "Secrets"),
`image_adjust(abs_path)` -> `{orientation,
crop, crop_raw, angle}` (a still's EXIF Orientation and its Camera Raw crs: crop;
`read_image` already returns the oriented frame - a JXL's sidecar
tiff:Orientation included - and `crop` is a {left, top, right, bottom} 0..1 box
of that frame; thumbnails, `/api/file/<rel>?crop=1` and export apply it).
Pure helpers live in `common` (import it; `orient_*` / `crop_array` do the
orientation and crop maths); an LLM call is
the `llm` service, person detection the `people` service's `run_person`.

Media storage and thumbnails: `move_file(rel, new_rel, content=None)` moves a file with
its sidecars and rows; with `content` (a re-encoded file) the media file is replaced and
the extension may change. `copy_file(rel, new_rel, content=None)` copies one with its
sidecars as they are (all its metadata, whatever modules keep there; the copy gets its own
DocumentID), indexes it and raises `file.copied(old_rel, new_rel)` for rows of your own
(the owner, the quota); with `content` (an upscale) that file is the copy's media file,
and `metadata.copy_embedded(src, dst, w, h)` fills its embedded blocks first.
`rebuild_sidecar(rel)` replaces an unreadable sidecar: `sidecar.rebuild(rel_path)` asks
every module that mirrors sidecar data for fn() writing its part back (tags, the
description, the albums module its albums). `search_catalog()` lists every search token
the gallery understands now (the core's and each module's). `thumb_bytes(rel, abs)` / `thumb_drop(rel)` / `thumb_reset()`
(forget every thumbnail). Thumbnail size, quality and format, and every codec option, are
Settings -> Media, owned by the core `encoding` module (`modules/encoding/schema.py` holds
the fields as data; `GET /api/encoding/schema` serves them to the module's own
`static/media_settings.js`). What an upload is stored as and every encoder run (cjxl,
Pillow, ffmpeg, calibre, raw develop) live in `modules/encoding/convert.py`, published as
the `encoding` service; `media_types` keeps only the primitives (kinds, sniffing, decoders).
A module that replaces a file's bytes keeps the old ones with it: `link = enc.keep_original(rel,
abs, ".cim/<store>")` before (a store listed in `modules/encoding/originals.py`),
`enc.link_original(new_rel, link)` after; `enc.originals(rel)` lists what is kept, and a row action
`open="originals", context={"filename": rel}` shows it.

A library file is deleted with `delete_file(rel)`, never `os.remove`: its sidecars go with
it, the trash bin gets it while that module is on, and every module drops its rows. A
same-named file that is an item of its own stays, with the sidecar the two share.

A route that shows a stored file in the browser returns
`common.guard_inline(send_file(...))`: an HTML, SVG or XML file is then sandboxed, so an
upload can't run scripts on this site. Attachments (`as_attachment=True`) don't need it.

`host.media` - the media-type registry (`kind(path)`, `is_video`, ...) plus
`host.register_media_type(kind, exts=, mime_map=, ...)` so a module can teach
the core a new file kind (books do this; QOI / CAD / 3D would too) without
touching `media_types.py`. Sound files are the core's (`audio`: listed, played in the
viewer) until a module registers that kind (music does).

| helper | effect |
|---|---|
| `host.add_route(rule, view, feature=, level=, admin=False, poll=False, **opts)` | register a Flask route (endpoint auto-namespaced); `admin=True` answers 403 to non-admins; `poll=True` for an endpoint the page polls (a progress, an unread count): its calls don't count as user activity, so an open tab doesn't hold off idle-only work |
| `host.add_asset(filename, kind=None)` | inject a JS/CSS file from your `static/` |
| `host.add_config_key(key, default=, save=, validate=, on_change=, tab=, secret=)` | own a persisted setting; `secret=True` for a password, key or token (see "Secrets") |
| `host.on_setting_change(key, fn)` | side effect when a setting changes |
| `host.add_settings_field(key=, label=, kind=, pane=, section=, options=, columns=, help=)` | a settings-UI widget bound to a key |
| `host.add_settings_tab(id, label, icon, admin_only, group=)` | your own Settings tab (fields with `pane=<id>` render in it; gets the permission `settings.<id>`) |
| `host.add_button(area, id, label, url=, needs=, feature=, level="write", options=, kinds=, on_done=, opens=, web_call=, desktop=)` | a button every front end draws (the web page and the desktop app) that POSTs to one of your routes, or (`opens=`) opens one of your dialog panels (see "Declared UI"); `level="read"` for one that only looks (a search, a download); a requester without `feature` at `level` is not sent it, and the route it calls must gate on the same feature at least at that level; `kinds=("image",)`: shown only while the open file is of those media kinds (an option of `options=` may carry `"kinds"` too) |
| `host.add_panel(id, title, place=, blocks=, feature=)` / `host.extend_panel(id, blocks)` | a panel every front end draws from the declaration: text, a status view, forms with actions, in a left tab, controls tab, Settings tab / pane, dialog or a host such as the trainer's sub-tabs (`modules/ui_kit.py`, see "Declared UI"); add blocks to another module's panel; `feature` defaults to `settings.<tab>` in a Settings tab when the module owns no feature; an action a requester lacks the feature at its `level` for is left out of what they are sent |
| `host.add_entry_kind(kind, label=, aspect=, opens=)` | how front ends draw and open gallery entries of a kind your search provider lists (a 2:3 book cover; a comic that opens as a folder) |
| `host.register_overlay(name, provider, feature=, layer=0, label=)` | draw over pictures in every front end (the web viewers, the desktop app): `provider(rel, context)` returns draw items (shapes in 0..1 picture coordinates, semantic tones the theme colors, hit ids, layers: `modules/overlay_kit.py`), `context` is the viewer's live state (regions as edited, the active one, ...); served combined at `GET /api/overlay/<file>` / `POST /api/overlay {filename, context}` |
| `host.offer_client_service(name, feature=, **urls)` | something a front end may do that your module provides (`device_pairing`); front ends know the name, never the module; a requester without read on `feature` is not offered it |
| `host.add_settings_section(pane, id, status_url=, actions=, text=, mount=)` | a status + action block in a settings pane, drawn by the core from your routes |
| `host.add_tile_badge(field, text, tone=, feature=)` | a badge on gallery tiles from a file enricher's field |
| `host.add_user_setting(key, label=, kind=, default=, validate=, options=, feature=)` / `host.user_setting(key)` | a per-user setting in Settings -> User settings / its value for the current user |
| `host.add_account_field(key, label, options=, scopes=)` | a field an admin sets per account / group in Settings -> Users (`g.user["account"][key]`) |
| `host.register_feature(key, label, section=, default=, role_defaults=, available=, reason=, actions=)` | a feature: an auth permission (see "Features and services"), its machine availability and the actions other modules may call; gate routes with `add_route(feature=)`. A module's UI declared after it (`add_button`, `add_panel`, `add_gallery_view`, `add_tile_badge`, `register_overlay`, `register_search_provider` / `register_search_type`, `register_controls_pane`, `register_left_pane` without a tab, `add_user_setting`, `offer_client_service`) with no `feature=` is gated on it when it is the only feature the module registered (its `settings.*` tabs aside); with several, name one. `tests/test_ui_security.py` fails for UI or a route left ungated outside its documented allowlist |
| `host.can(key, level="read")` | the one permission check: may the requester use a feature at `level` (False when it can't run here; True for admins and outside a request) - never read `g.user["features"]` yourself |
| `host.feature_api(key)` / `host.call_feature(key, action, ...)` / `host.feature_actions_for(key=None)` | run another module's feature action as the requester (`FeatureDenied` when they may not); list the actions they may run |
| `host.add_table(ddl, kind=, check=)` | own DB tables (created after all modules load; `check(db)` runs once); `kind` is `"cache"`, `"mirrored"` or `"state"` (see "Where data lives") |
| `host.table_kinds()` | `{table: {"kind", "module_id"}}` for the core tables and every `add_table` table |
| `host.register_file_enricher(fn)` | attach per-file fields to gallery/list/detail rows |
| `host.register_search_provider(fn, feature=)` / `register_search_type(prefix, handler, help=, feature=)` | add results / token handlers to gallery search (a requester without read on a token's `feature` has it go to the handler registered for the prefix before, else match nothing, and does not see its help) (`fn(text, folder, filters)` -> entries, on every listing including an empty search; a user without read on `feature` gets none, and every entry whose path (`rel_path` / `filename` / `folder`, and `cover`) the access policies hide is dropped by the core; the core interleaves them with the files in the listing's order: by `rel_path` / `filename` / `folder`, or for a `sort:` key by `entry["sort"][key]`, a missing value sorting like a file without one) (`help` shows in Settings -> Info); a token may quote a value with spaces (`location:"north carolina"`), the handler gets it quotes and all |
| `host.register_pipeline_stage(name, fn, label=)` | an AI-pipeline node type |
| `host.register_action(uid, label, group=, file_fn= \| run= / bulk= \| web_call=, feature=, requires=, favorite=)` | an action run on the open file or a selection, offered by the actions module (see "Actions") |
| `host.register_action_kind(kind, label, group=, file_fn=, options=, option_label=, value=, requires=, defaults=)` | a kind of preset users make in Settings -> Actions (a prompt, posterize with N levels) |
| `host.register_action_target(name, fn)` | a target of the vision LLM's prompt kind (`fn(fp, bgr, meta, action)`) |
| `host.register_gallery_filter(clause)` | hide container members (comic pages) from the flat gallery |
| `host.register_library_section(id, label=, kinds=, per_user=True)` | own a top-level library folder with a fixed meaning (music, movies, tv); see "Library sections" |
| `host.extend_media_type(kind, exts=, mime_map=)` | add extensions to a kind another module owns (comics -> book) |
| `host.add_worker_source(name, claim, handle, priority=6, ...)` | a background worker source (see "Background jobs") |
| `host.thread_manager.start(name, fn, *args, priority=3)` | run a batch job on a thread of its own (see "Background jobs") |
| `host.register_controls_pane(tab_id, template, feature=, label=, kinds=, loader=, desktop=)` / `register_left_pane(template, tab_id=, label=, feature=, controls_tab=, desktop=)` / `register_centre_pane(desktop=)` / `register_app_modal(desktop=)` | server-rendered UI partials from your `templates/` (web page only); with a label / tab_id the tab that shows the pane is declared too (a left tab's `feature` defaults to `tab.<tab_id>`). `desktop=` names the panel (`add_panel(..., web=False)`) the desktop app draws instead - see "Declared UI" for when a template is still right |
| `host.provide_service(name, obj, priority=0)` / `get_service(name)` | publish / consume module-to-module APIs |
| `host.register_login_check(fn)` | a step between a correct password and the session: `fn(user_row, login_data)` -> None, or `(json, status)` to answer the login instead (2FA) |
| `host.register_password_backend(name, fn)` | another place passwords are checked (`ldap`): `fn(username, password)` -> user row or None; the auth `mode` setting picks it by name, `both` runs every backend then the local accounts. Create the account with `core.authmgr.upsert_external_user(...)` |
| `host.register_login_provider(fn)` | sign-in buttons on the login page (`oidc`): `fn()` -> `[{id, label, url}]`; the url is the module's own public route, which ends with `core.authmgr.start_session(resp, user_row)` |
| `host.add_account_field(key, label, kind="text", scopes=("group",))` | a free-text group field; sign-in modules map directory groups onto local groups through it with `core.authmgr.group_ids_matching(key, names)` + `sync_external_groups(user_id, source, ids)` |
| `host.on(event, fn)` / `host.emit(event, **kw)` | subscribe to / raise core events |
| `host.on_startup(fn)` | run once after the server is up |
| `host.update_file(target, set=, add=, remove=, exif=, xmp=, db=, table=, key=, where=, dont_write=)` | THE write path for file metadata and per-file DB rows (below) |
| `host.register_metadata_writer(kind, fn)` | own how `update_file(set=...)` reaches files of a media kind you registered |
| `host.register_text_match(fn)` | match the gallery's free text in a field of your own (tagging: tag names): `fn(text)` -> `(sql over files, params)` or `("", [])`, OR'ed with the file name (the description is the metadata module's own match); a failing matcher is logged and skipped |
| `host.register_review_queue(key, where)` | a queue in the Review tab (tagging: `tag`, files with suggestions): the files matching `where` (SQL over `files`, or `(sql, params)`); a core key (`delete`, `box`) is replaced; its page comes from `/api/review_list?queue=<key>`, whose items carry your file enrichers' fields; its group is drawn by `registerReviewGroup({key, title, hint, open, badge(item)})` in your JS |
| `host.set_config(key, value, save=True)` | change a setting from code, through its validator / change hook |
| `host.persist_model_selection(save=True)` | store the broker's picks after you called `broker.select` |
| `host.set_status(text)` | the header status line for a long job |

### Settings

A module owns its settings: declare the key (default, validation, change hook) and, if the user should see it, a widget. In your own tab with `pane=<tab id>`, in the Models tab with `pane="models"` (only for things that genuinely belong next to a model pick), or - for module-specific knobs that aren't global settings - with `pane="module"`, which puts a Settings button on the module's row in the Modules tab that unfolds them. Model *selection* is never a settings field - see capabilities. Less than 3 settings should always be a module setting. More than 3 should be considered for a dedicated tab if it doesnt fit an existing tab better.

```python
host.add_config_key("dup_cnn_width", default=1.0,
                    validate=lambda v: max(0.25, min(2.0, float(v))))
host.add_settings_field(key="dup_cnn_width", label="Dup-CNN width", kind="number", pane="module")
```

To change a setting from code (a migration, a value a job discovered) use
`host.set_config(key, value)`: it runs the same validator and change hook a
Settings save does, then persists (`save=False` to batch several). Never assign
`host.config[key]` and call `save_config()` yourself. Progress text goes
through `host.set_status(text)`.

Field kinds are `text`, `number`, `toggle`, `select` (`options=[{value, label}]` or a callable returning that), `combo` (free text with suggestions), `textarea` and `rows` - an editable list of small records, one input per entry in `columns=[{key, label, placeholder}]` (the search quick-filters use it). `section=` places a field inside its pane: General has `"defaults"` (what users get until they choose for themselves) near the top and `"system"`, a compact one-line strip of small server knobs at the bottom; any pane can offer more with a `#module_settings_fields_<pane>_<section>` mount. Without a section the field goes in the pane's main list.

#### Secrets

A password, token or API key is declared with `secret=True`:

```python
from common import clean_api_key      # trims, "" when empty, refuses what can't be a key
host.add_config_key("my_site_key", default="", validate=clean_api_key, secret=True)
host.add_settings_field(key="my_site_key", label="API key", pane="module")
```

- `host.config[key]` holds the plain value, as for any setting;
- app_config.json holds it sealed with the install's own key (`common.seal`, the key is
  `secret.key` beside app_config.json); a dict or list is sealed whole. Sealing needs
  `cryptography`: list it in your `pip_optional` (without it the value is stored as it is);
- its settings field is a password box in every front end, whatever `kind` it was given.
  The value is never sent: the field arrives empty with `is_set`. Never return one from a
  route of your own either (`tests/test_secrets.py` asks every GET route).

A secret in a table of your own is sealed with `host.core.seal(value)` (any JSON value) and
read with `host.core.unseal(text)`: text that is not sealed comes back as it is, and
`host.core.SealError` says that it can't be read (secret.key was lost). Don't write one to a
file; if a tool needs a file, make it in a temporary folder that goes with the job.

#### Who may see and save settings

Every Settings tab has a permission, `settings.<tab id>`: read shows the tab, write lets its settings be saved, block hides it. The core tabs are `settings.general`, `.media`, `.storage`, `.models`, `.info`, `.users` and `.modules`; `host.add_settings_tab` registers `settings.<your tab>` for you (`admin_only=True` blocks it for every non-admin role until an admin grants it). Admins set them per user or group like any other feature.

`/api/update_settings` checks every key it receives against the tab that owns it and refuses the whole save, listing the keys, if any is not writable - so a user saves exactly the tabs they may write. Ownership is worked out for you: a key with a settings field belongs to the field's pane (`pane="module"` -> Modules), a key without one belongs to `add_config_key(tab=)`, else to your module's settings tab, else to Modules. A key nobody owns is admin-only, so a module that saves extra keys from its own pane should own them with `add_config_key`. Routes behind a tab gate on its feature: `host.add_route(..., feature="settings.<tab>", level="write")`.

In the browser a read-only tab is handled generically: tab buttons and panes carry `data-feature="settings.<tab>"` and the pane `data-write-gate="settings.<tab>"`, which turns every input in it read-only (selects, checkboxes and files disabled) and hides its buttons, also for content rendered later. Your own pane gets both attributes; use `data-write-gate="<key>"` on any other container that should follow a permission, and `data-gate-keep` on a button that only navigates. A pane that buffers edits registers its save with `registerSettingsPersist(fn, tab)`; with a tab it only runs when that tab is writable.

Settings tabs sit in collapsible groups in the rail - You, Server, Admin, Modules; pass `group=` to `add_settings_tab` to choose (default `"modules"`).

#### Per-user settings and account fields

`host.add_user_setting(key, label=, kind=, default=, validate=, options=, columns=, feature=, help=)` adds a setting each user saves for themselves in Settings -> User settings, with no `settings.*` permission involved. `default` may be a callable `default(user)` (an admin's default, a role's); `validate(value)` raises `ValueError` to reject; `feature` names a permission the user needs at write to change it (they see it read-only otherwise, and the server refuses it). `host.user_setting(key)` returns the current user's value, theirs if set, else the default. Saving fires `cim:user-settings` on `window` with `{keys}`.

`host.add_account_field(key, label, options=, scopes=("user", "group"), kind="select")` adds a select to the user and group rows in Settings -> Users, for things an admin decides per account (the layout a new account starts on); `kind="text"` makes it a free-text box (the directory group a sign-in module maps onto a local group). A user's value wins over their groups' (an account may be in several; a later group's value wins over an earlier one's); read it as `g.user["account"].get(key)`. `g.user["group_ids"]` lists the account's groups.

### Core events

The core emits, modules react; the core never names a module.

| event | args | use |
|---|---|---|
| `library.reconcile` | - | after the image index scan (and after every sync) |
| `library.sync` | `direction, rel_paths` | a sync (Sync button, `/api/sync`): `"push"` = write what only your tables hold into the files (rel_paths None); `"pull"` = rebuild your mirrored tables from the files, for `rel_paths` (the re-indexed files) or every file when None (a full sync) |
| `file.index` | `rel_path, abs_path, force` -> truthy if handled | index a file of a kind you own; core skips its image path |
| `upload.check` | `folder, filename, size` -> a reason string to refuse | veto an upload before it is written (quotas); the client gets 413. A chunked upload (`POST /api/upload/session`) asks once, with the full size, before any byte arrives. |
| `index.check` | `rel_path, size` -> a reason string to refuse | a scan found a picture or video on disk that has no row yet (copied in outside the app): refused, it stays where it is, out of the library, and is asked about again at the next scan (quotas). Not raised for uploads, nor while a lost DB is rebuilt. |
| `upload.duplicate_check` | `sha, filename` -> existing rel_path or None | veto an upload as a duplicate |
| `upload.before_convert` | `spool_path, filename, rel_path` | the spooled original before it is converted (and `rel_path` it will be stored as); keep what conversion drops (motion photos extract their video); return True once you saved the data behind a JPEG's end marker, so the encoder may cut it |
| `upload.unconvertible` | `spool_path, filename, error` -> truthy to keep it | the encoder refused a picture: keep it in the library as uploaded instead of failing the upload (integrity does when part of it still shows) |
| `upload.stored_damaged` | `rel_path, error` | a picture kept that way is stored and indexed; `error` is the encoder's message |
| `upload.stored` | `rel_path, filename` | index a file you own after upload; `host.upload_context()` says who sent it (`{"user": name, ...}`), in the request and in the queue worker alike |
| `file.renamed` | `old_rel, new_rel` | repoint your tables |
| `folder.renamed` | `old_folder, new_folder` | a whole folder moved (each file already had its `file.renamed`): repoint rows keyed by the folder itself (folder comics) |
| `user.deleted` / `user.disabled` | `user_id, username` | an account was deleted / disabled (drop or suspend what it owns) |
| `file.trash` | `rel_path, abs_path, members` -> truthy if moved away | claim a delete: move the file and its sidecars (`members`) out of the library instead of the core removing them (the trash module); DB rows are purged after it either way |
| `file.restored` | `rel_path` | the trash module put a deleted file back (the core has indexed it): index it if you keep an index of its kind |
| `file.deleted` | `rel_path` | drop your rows |
| `file.revised` | `rel_path` | the revisions module replaced a file's content with a new or restored version (already re-indexed) |
| `file.originals` | `rel_path` -> `[{"path", "name", "source", "ts", "label"?}]` | earlier contents of the file your module keeps (revisions: its first version); raised by the encoding module, which lists them oldest first under the file's Original button and exports the first as the original |
| `regions.cached` | `rel_path` -> region dicts | supply cached regions for an image with no sidecar |
| `labels.pool` | - -> class names | extend the trainer's label pool |
| `llm.image` | `image` (BGR) -> transformed image | preprocess every image bound for the vision LLM |
| `regions.masks` | `instances, width, height` | fill `mask_svg` from each instance's `polygon` (segmentation) |
| `info.sections` | - -> `{id, title, description?, rows:[{label, value} or {token, help}], feature?}` or a list | add a section to Settings -> Info (left out for a requester without read on `feature`) |
| `file.indexed` | `rel_path, abs_path` | after the core indexed an image (metadata module refreshes `metadata_index`) |

`emit()` returns every non-None handler result; the books module answers
`upload.duplicate_check`, dedup answers `file.deleted`.

### Library sections

A library section is a top-level folder with a fixed meaning: public at
`<media>/<id>` and, per user, at `<media>/users/<name>/<id>` (the ownership
module's personal folders). The module that owns a kind of library declares it
once, in `register(host)`:

```python
host.register_library_section("music", label="Music", kinds={"audio", "video", "image", "book"},
                              sidecars={".cue", ".log", ".m3u", ".m3u8", ".nfo"})
#   id: the folder name (lower-case letters, digits, underscore)
#   kinds: the media kinds (input_kind names: audio, image, video, book) the module
#          indexes as its items; informational, nothing is refused
#   sidecars: non-media extensions that belong beside the items
#   per_user=False: no users/<name>/<id> folders
```

Nothing uploaded into a section is refused: the point is that a library kept by
another app (Plex) imports as it is. A sidecar, or a file of a type the app does
not handle, is stored as sent next to its item (never converted, never rejected;
`upload.stored` tells the module), and a filename keeps its spaces and brackets
inside a section because the layout is the name. Media of another kind is stored
and indexed by the core as usual (a video in `music/` is a music video, a plain
library file, not a track). With the module off, the folder is an ordinary folder.

What the core does with it:

- one gallery filter hides every registered section's rows from the plain
  gallery grid and the folder list (the section's own tab shows them); the files
  are still indexed, served and searched as usual, so a section module never
  registers a gallery filter of its own;
- `GET /api/sections` -> `{"sections": [{"id", "label", "kinds", "sidecars",
  "per_user", "folders"}]}` lists them for the page and `upload.py --dest <section>`;
- `host.core.library_section(rel)` -> `(section_id, username, inner_rel)`: the
  section a path is in, its owner for a `users/<name>/<id>` path (None for the
  public one) and the path relative to the section folder
  (`"Artist/Album/01.flac"`); `(None, None, None)` outside every section;
- `host.core.section_folders(id)` -> `["music", "users/ann/music", ...]`, the
  section's folders that exist on disk (what an indexer walks);
- `host.core.section_clause(id, column="rel_path")` -> `(sql, params)`, the rows
  of a table inside the section (public and per-user), exact on path segments.

The music module is the reference: audio counts as a track only inside a music
section (a `.flac` elsewhere is claimed by `file.index` but not indexed, a
video never is), `index_all` walks `section_folders("music")`, and the folders
of the Plex layout (`Artist/Album/01 - Track.flac`) carry the album art (any
image in the album folder, `cover.jpg` / `folder.jpg` first), the artist picture
(an image in the artist folder) and descriptions (a book-kind file in either),
exposed on `/api/music/albums` (`folder`, `art_rel`, `description_rel`,
`description`) and `/api/music/artists` (`folder`, `picture_rel`,
`description_rel`, `description`). Movies and TV are laid out the same way
(`Title (Year)/Title (Year).mkv`, `Show (Year)/Season 01/Show - s01e01 - Title.mkv`).

### Features and services

Both let one module use what another provides; they differ in who is asking.

A **feature** is something a user may or may not do. `host.register_feature` is all
it takes to make one usable:

- a permission with block / read / write levels per user, group and role, listed in
  Settings -> Users under `section` with its owning module;
- `available=` (a bool, or a cheap `fn() -> bool | reason`) says whether this machine
  can run it at all; when it can't, every route, button and pane gated on it answers
  503 / hides for everyone, admins included (no edit of `capabilities.py` needed);
- `actions={name: fn | {"fn", "level", "description", "params"}}` are the operations
  other modules may run *for the requester*: `host.feature_api("rating").set(rel, 4)`
  checks the requester's level first and raises `FeatureDenied` otherwise; outside a
  request (a worker) it runs. `host.feature_actions_for()` lists what the requester
  may run, with `params` as a JSON schema, for callers that build calls from data
  (the chat tools, the API docs);
- `host.can(key, level)` is the check for everything else.

Gate on keys someone registers: `tests/test_feature_registry.py` fails for every route,
button, pane or search provider gated on a key no loaded module registered (it would
refuse every non-admin; `host.unregistered_features()` lists them). To use another module's feature, gate on yours and call theirs through
`feature_api` (None while that module is off).

A **service** is trusted plumbing between modules, with no user in it:
`provide_service(name, obj, priority=0)` (highest priority wins, ties go to the later
registration; consumers `get_service(name)` and handle `None`). The caller is
responsible for permissions. Rule of thumb: if the operation acts on a user's behalf
(changes their files, reveals what they may not see), make it a feature action; if
it is a library (encoders, readers, a shared helper copy), a service. A module may
offer both: a service for other modules' internals, a feature action for anything a
user triggers.

Current services include `comicinfo` (ComicInfo.xml read / write from the comics
module, used by books for comic archives), `metadata` (custom fields, below, the
date helpers, descriptions, native homes and whole-sidecar export / import) and the
format readers `exif`, `xmp`,
`metadata_readers`, `exiv2`, `metadata_schema`; `metadata_write`, `exif.write`,
`xmp.write`, `music.write_meta`, `books.update_meta` are thin wrappers over
`update_file`. The media metadata modules publish the format layer of their kind:
`music_metadata` (audio files: mutagen tag read / write, cover art, lyrics, the
"audio" container and the audio writer), `video_metadata` (.nfo read and write:
`parse_nfo` / `build_nfo` for movie, tvshow and episodedetails; `download_image`; subtitle
sidecars), `book_metadata` (EPUB / PDF / FB2 / DOCX / HTML / ComicInfo read and
write, covers, the "book" writer) and `comic_metadata` (ComicInfo.xml inside comic
archives, also published as the `comicinfo` service; a folder comic's comic.json: load
/ write, page order, cover); `music`, `movies` / `tv`, `books` and `comics` require them.
`tagging` (below) is the only module that knows what a tag is.

`metasrc` is the registry of external metadata lookups (one `metasrc_<site>` module per
site): `reg.register(source)` adds a source for a kind (photo, music, book, movie, tv;
the source and field shapes are in `metasrc/module.py`), `reg.best(kind, query, accept=)`
is a pipeline's lookup, and a module that owns a kind's files says how they are read and
written with `reg.register_kind(kind, current=fn(rel), query=fn(rel, q, base),
write=fn(rel, fields) -> (ok, error))` (movies and tv do; music and books use the
built-in writers).

### Keywords and tags

Keywords are the `tagging` module's. It reads and writes them as plain XMP properties through
`metadata.read` / `metadata.write`:

- whoever writes `Xmp.dc.subject` (tagging, an editor), its MWG copies follow: IPTC
  Keywords, XPKeywords and the embedded packet (while `metadata_mwg_sync` is on), and
  the ACDSee / PRISM / person lists in the sidecar;
- a format with a home of its own for a property registers it once:
  `metadata.register_native("Xmp.dc.subject", applies=fn(rel), read=fn(rel),
  write=fn(rel, value))`. `music_metadata` does (a song's keyword slot), `book_metadata`
  (a book's subjects / keywords), `comic_metadata` (an old comic.json "tags" list,
  retired on the first write). The metadata module adopts that value into the sidecar
  when the file is indexed, answers it from there while the sidecar has none, and
  writes it back whenever the property changes.

Tags (`<namespace>:<seg>[|<seg>...]`, a suggestion is an Applied=False node, never a
"?" prefix) belong to the `tagging` module (`modules/tagging/README.md`), the only
reader and writer of tags: the core has no `tags` file field, no tag search and no
tag UI. Ask it, and handle None (tagging off: skip the tags, write nothing else in
their place):

```python
api = host.feature_api("tagging")     # a user's request: runs as the requester
tg = host.get_service("tagging")      # a worker / import / pipeline: trusted
if tg is not None:
    tg.add(rel, ["Ann", "Bob"], ns="artist")         # a source that knows the kind passes ns=
    tg.add(rel, ai_tags, confirmed=False)            # suggestions
    sql, params = tg.files_with("general:cat")       # for your own SQL
```

The tagging module serves the tag box, bulk tag / untag, `tag:` / `tagpath:` /
`is:tagged` search, the Review queue `tag`, the `tags` field on listing rows (a file
enricher), the AI action target `tags` and Settings -> Tags. A module that is useless
without tags lists `tagging` in its manifest `after`.

### Ratings

A star rating (1..5) belongs to the `rating` module (`modules/rating/README.md`) the same
way: it lives in the file (EXIF Rating / RatingPercent, read with the folded XMP
acdsee / dex ratings) and the module mirrors it, with the IQA estimate, in its `ratings`
table. The core has no rating column, field, search token or UI. Ask it, and handle None
(rating off: everything is unrated):

```python
api = host.feature_api("rating")      # a user's request: runs as the requester
rs = host.get_service("rating")       # a worker / import / pipeline: trusted
if rs is not None:
    rs.get(rel)        # {"stars": 1..5 | None, "iqa": estimate | None, "user": bool, "effective": ...}
    rs.set(rel, 4)     # writes the file, then the mirror; None clears
    rs.user_stars(rels)                              # {rel: stars} of the rated ones
```

### Custom metadata fields: the `metadata` service

A module keeps its own data in any metadata container without a change to the core
or the metadata module. The metadata module only makes sure a write cannot corrupt
the file and that a read returns exactly what was asked for, as JSON; what the
values mean (a rating scale, a character card) is the declaring
module's business.

```python
meta = host.get_service("metadata")
# container keys: "<container>:<key>"
meta.read(rel, ["xmp:dc:title", "exif:Artist", "iptc:Keywords", "png:parameters", "png:*"])
#   -> {"xmp:dc:title": "...", "exif:Artist": None, ..., "png:parameters": "...", "png:<every keyword>": ...}
meta.write(rel, {"png:parameters": "steps: 20", "xmp:dc:title": None})   # None deletes

# make your own keys writable (the editors list them too)
meta.declare_xmp_namespace("chara", "https://example.org/ns/chara/1.0/", fields=[{"name": "Card"}],
                           open=True)          # open: any property / struct path under chara:
meta.declare_exif_tag("Image", 0xC7A0, "MyTag", "string")
meta.declare_iptc_dataset("Headline")

# one logical value, several homes (MWG-style): read takes the first home holding it
# (or merge=fn({ref: value})), write fills every home this file can hold
meta.declare_field("character_card", ["png:chara", "xmp:chara:Card"], codec="base64json",
                   feature="chara.cards", index=lambda v: {"name": v["data"]["name"]})
meta.write(rel, {"character_card": card})       # a JXL gets the XMP home, a PNG both
meta.read(rel, ["character_card"])               # -> {"character_card": {...}}

# a container of your own (music_metadata registers "audio": ID3 / Vorbis / MP4 tags)
meta.register_container("audio", read=fn(abs, keys|None), write=fn(abs, patch),
                        applies=fn(abs), feature="tab.music")
```

| container | keys | writes |
|---|---|---|
| `xmp` | `prefix:Prop`, struct paths `prefix:Prop/ns:Sub[1]`; read from the sidecar, else the embedded packet | schema and declared properties; into the sidecar (created first, so a later core rewrite carries them) |
| `exif` | schema tag names (`Artist`), or exiv2 keys (`Exif.Image.0xc7a0`) to read any tag | writable schema and declared tags, validated |
| `iptc` | dataset names (`Keywords` = `Iptc.Application2.Keywords`) | declared datasets only, into the media file |
| `png` | text chunk keywords (`chara`, `parameters`, `workflow`) | any valid keyword; tEXt, iTXt when not Latin-1 |
| `audio` (music_metadata) | ID3 frame keys (`TIT2`, `TXXX:mood`), Vorbis names, MP4 atoms (`----:com.apple.iTunes:mood`) | text frames / comments / atoms |

Codecs for declared fields: `text`, `int`, `float`, `bool`, `json`, `base64json`
(`meta.codecs`), or your own `decode=` / `encode=` (per home: `{"key": ..., "codec": ...}`).
Writes go through `update_file(patch={container: {key: value}})`, so history, caches,
`file.metadata_changed` and the search index follow: short PNG text chunks index as
`meta:<keyword>:<value>`, a declared field with `index` as `meta:<field>[.<sub>]:<value>`.
A container writer must leave the file intact when it fails: the built-in ones write a
copy beside the file, read it back, and only then replace the original (a damaged PNG
is refused rather than written over). HTTP: `GET /api/metadata/fields` (containers and
declared fields), `POST /api/metadata/fields/read {filename, fields}` and
`/write {filename, values}`, each key checked against its container's feature
(`meta.xmp`, `meta.exif`, `meta.iptc`, `meta.png`, ...) or the field's own.

### Writing metadata and per-file rows: `update_file`

Every change to a file's metadata, and every row a module keeps per file, goes
through one function, `host.update_file` (`host.core.update_file`). It writes
the file (XMP sidecar, EXIF, an XMP patch, or the writer a module registered
for its media kind), mirrors the DB columns, logs EXIF edits for undo / redo,
drops the caches and raises `file.metadata_changed` (the metadata search index
follows it). Never call the format writers or `UPDATE files` yourself: a fix in
the core then reaches your module without a change.

```python
host.update_file(rel, set={"regions": regions}, meta=meta)       # meta= : the packet you just read, skips a re-read
host.update_file(rel, add={"regions": new})
host.update_file(rel, set={"description": "A pier at dusk"})    # routed to the metadata module
host.update_file(rel, remove={"regions": lambda r: r.get("debug"), "pose": True})
host.update_file(rel, set={"flag": {"delete": True, "reason": "blurry"}})
host.update_file(rel, exif={"Rating": 8}, xmp={"dc.source": url})
host.update_file(rel, patch={"png": {"chara": b64}, "xmp": {"chara:Card": b64}})  # any container
host.update_file(rel, db={"face_done": 1}, dont_write=True)      # a files column that is not in the file
host.update_file(where=("comic_folder=?", (f,)), db={"comic_folder": ""}, dont_write=True)
```

File fields: `regions`, `analysis`, `flag`, `pose`,
`page_count`, `anim_delays` (and, `set=` only, a sidecar part a module registered: see
modules/metadata/README.md). `set` replaces, `add` merges, `remove`
drops (names, indices or a predicate; `True` clears a scalar). Anything else is
a DB column (`db=`). Tags are not a file field: see "Keywords and tags"; the
description is the metadata module's, `set=` only (see modules/metadata/README.md, "Descriptions").

**`dont_write=True` is the "don't write to the file" flag**: the change stays in
the DB. Use it for anything that must not live in the file: embeddings, caches,
progress markers, clustering. Your own tables are DB-only by definition, so the
flag is required there and the call fails without it, which keeps the intent
visible at every call site:

```python
host.update_file(rel, table="my_feature", set={"val": 0.7}, dont_write=True)        # upsert by rel_path
host.update_file(rel, table="image_embeddings", key={"model": m},
                 set={"dim": 512, "vec": blob}, defaults={"created": now}, dont_write=True)
host.update_file(rel, table="my_feature", remove=True, dont_write=True)             # delete
host.update_file(table="my_feature", where=("val < ?", (0.1,)), remove=True, dont_write=True)
```

A module that owns a media kind's metadata (`music_metadata` for "audio",
`book_metadata` for "book") registers its writer once,
`host.register_metadata_writer("audio", fn, fields=(...), claims=None)` with
`fn(rel, abs_path, fields, dont_write)`. `fields` names the fields it owns
(`set=` keys among them go to `fn`; everything else takes the core path) and
`claims(rel) -> bool` picks up files the extension alone doesn't place (a
`.txt` shelved as a book). The kind `"*"` takes every file no other writer takes
(the metadata module's description writer). `fn` may return `{"success": False,
"error"}` to fail the update, or `{"unchanged": [field, ...]}` for fields that already
held the value (left out of `changed` and the change event). Every other module edits those files with the same
`update_file(rel, set={...})` call it uses for a photo, and the writer puts the
fields into the file's own metadata home: the audio format's own tags (ID3 /
Vorbis / MP4); for books the EPUB OPF,
PDF Info + XMP, ComicInfo.xml, FB2 title-info, DOCX core properties or HTML
`<head>`, and the XMP sidecar for formats with no slot of their own.

### Where data lives

The library DB is meant to be disposable: anything single-valued per file
(keywords and so tags, dates, description, regions, ratings, albums, ...) lives in the file or
its XMP sidecar, and the DB indexes it. Every table says which of three kinds
it is with `add_table(ddl, kind=...)`:

- `"cache"` - rebuildable from the files or recomputable (embeddings, stats, usage counters, progress markers);
- `"mirrored"` - an index of data whose source of truth is the file / sidecar (rebuilt by a sync's pull);
- `"state"` - exists only in the DB (accounts, sessions, shares, logs); kept safe by the backup module's DB copies.

A table holding both mirrored and DB-only rows is `"state"` (the stricter kind
wins). Omitting `kind` logs a warning and counts as `"state"`.
`host.table_kinds()` lists them all; `thumbs.db` is a separate cache file.

Legacy metadata is adopted into the sidecar whenever a file enters the library (core
indexing: an upload, an import, a sync pull; the music and books modules call the
`metadata_adopt` service from their own indexing): the embedded XMP packet, every IPTC
dataset exiv2 maps to XMP (the MWG digest deciding against the packet), the MWG EXIF
text fields (Artist, Copyright, ImageDescription), the Windows XP fields and a format's
native homes (register_native). The media file is never written. The first time only
what the sidecar lacks is filled; later only what changed in the file since (another
program's edit), so an edit or a clear made in the app stays. Reading the
file's legacy blocks is then only for a file without a sidecar, and `metadata.read`
does it for you. The metadata reindex (`POST /api/metadata/reindex`) adopts for files indexed before this.

To hand a file's metadata to another library, take the sidecar whole:
`metadata.export_sidecar(rel, drop=["Xmp.cim.*", ...])` and on the other side
`metadata.import_sidecar(rel, xml, keep=[...])` (the properties in `keep` stay as this
library has them). Family share does, so what it sends needs no field of its own.

Per-file data a module wants to survive a DB rebuild goes into the file itself,
in the app's XMP namespace (`cim`, `https://github.com/yggdrasil75/customimagemanager/ns/1.0/`):
`Xmp.cim.Data` holds one JSON object keyed by module id.

```python
host.core.set_file_data(rel, "my_module", {"score": 3})   # merges the key; None removes it
host.core.file_data(rel, "my_module")                      # -> {"score": 3} (None when absent)
host.core.file_data(rel)                                   # -> the whole object ({} when absent)
```

`set_file_data` writes through `update_file(rel, xmp={"Xmp.cim.Data": ...})`
(a file without a sidecar gets one first), so history, caches and events
behave as for any XMP write; `read_metadata` returns the decoded object as
`file_data`. A mirrored table rebuilds itself from it on the `library.sync`
event (`direction="pull"`).

Albums are the albums module's (modules/albums/README.md).


**What the library indexes.** `media_types.is_library_file` /
`LIBRARY_EXTS_now()` accept every readable kind on disk
(`library_image_exts()`: all stills and animations the app decodes, HEIF with
pillow-heif, camera raws with rawpy; videos; module kinds), independent of the
storage mode, which only decides what an upload becomes (`stored_image_exts()`).

**Dirty DB.** The core keeps `cim_meta(key, value)` and a launch marker,
`<media>/.cim/last_launch`. A DB whose `last_launch` is missing or older than
the marker (a restored copy, or deleted and recreated) gets a full sync at
startup; `cim_meta.dirty_reason` says why. To restore, the backup module
writes a verified copy to `<library.db>.restore`; at the next start the core
checks it (`PRAGMA integrity_check`), moves the live DB aside as
`library.db.pre-restore-<stamp>` and puts the copy in place (a copy that fails
the check becomes `.restore.bad`).

### Your own table + searchable field

```python
def register(host):
    host.add_table("CREATE TABLE IF NOT EXISTS my_feature (rel_path TEXT PRIMARY KEY, val REAL)",
                   kind="cache", check=lambda db: prune_missing(db))
    def enrich(db, rel_paths):                       # batch, not per-row
        q = "SELECT rel_path, val FROM my_feature WHERE rel_path IN (%s)" % ",".join("?" * len(rel_paths))
        return {r["rel_path"]: {"my_val": r["val"]} for r in db.execute(q, rel_paths)}
    host.register_file_enricher(enrich)
```

Keep the source of truth in the file (XMP/EXIF via `update_file`); treat
the table as a rebuildable cache written with `update_file(..., table=, dont_write=True)`.
See `rating/`, `dedup/`, `books/`.

### Pipeline stage

```python
host.register_pipeline_stage("pose", lambda img_bgr: estimate(img_bgr), label="Pose (skeleton)")
```

The editor offers the node only while the module is enabled. See `pose/`.

### Task pipelines

A batch job made of steps the user can rewire, switch off and configure (the
person pipeline: load -> detect faces -> ... -> finish) registers its steps and
a default order on the `task_pipeline` service (see `task_pipeline/engine.py`
for the step and option shapes):

```python
svc = host.get_service("task_pipeline")
svc["register_step"]({"id": "mine.detect", "label": "Detect", "run": fn(items, opts, env),
                      "options": [{"key": "conf", "kind": "number", "default": 0.3}],
                      "status": lambda: {"ok": have_model(), "reason": "no model installed"}})
svc["register_pipeline"]("mine", label="My pipeline", steps=["mine.load", "mine.detect"])
svc["run"]("mine", items)                  # the user's graph, else the default
svc["step_enabled"]("mine", "mine.detect"); svc["step_option"]("mine", "mine.detect", "conf")
```

The pipeline runs as a graph (schema `task/1`, the graph/1 wire format) on the
same evaluator as the per-photo pipeline (`dataflow.py`, with its gate / switch /
const nodes), and is edited on the same node editor (Settings > Pipeline, the
picker's "Task pipelines" group): every wire carries the batch, each step node
has its options as params plus `enabled`, and a step that cannot run here says
why on its node. The graphs are the `task_pipelines` setting, saved through
`/api/update_settings`.

## Background jobs

Every thread comes from the thread manager, never from `threading.Thread`, `Timer` or
`ThreadPoolExecutor` (`tests/test_one_way_in.py` checks it). Every job has a name, shown in
Settings -> Stats & jobs, and a priority an admin can change there:

| priority | what | while it runs |
|---|---|---|
| 0 | foreground: somebody at work in the browser or an app | every job pauses, none starts |
| 1-4 | live: 1 a playing video, 2 music and uploads, 3 (default) bulk edits and scans the user started, 4 bulk uploads | everything with a higher number pauses |
| 5-9 | background: models, integrity; storage tiering goes from 10 to 1 by how full the disk is | started in this order, pauses nothing |
| 10 | only when nothing else runs at all | pauses as soon as anything else runs |

```python
tm = host.thread_manager

def reindex(force):
    for rel in tm.paced(rels()):          # may pause before each item
        index(rel, force)
tm.start("my_index", reindex, True)       # the user asked for it: live
tm.start("my_backfill", reindex, False, priority=7)

host.add_worker_source("my_queue", claim, handle, priority=6)    # a durable queue
```

- A job pauses only at `tm.paced(...)` / `tm.checkpoint()`, so a long loop needs one. Call
  it where no lock is held that another job may want. If the whole job runs under a lock, use
  `tm.lock()` instead of `threading.Lock()`: the holder then gets the priority of whoever
  waits. A job with a database transaction open is not paused.
- `tm.rest(seconds)` instead of `time.sleep` while the job waits for something outside (a
  retry, a rate limit): a resting job holds nobody back.
- Use a stable name (not one per run); `key=` says what this run is about.
- `with tm.task(name, priority=):` makes a block of a loop thread a job.
- `tm.every(name, seconds, fn, priority=, due=)` runs a job on a schedule (`priority` may be a
  function: its urgency is asked for again at every look), `tm.later(name,
  seconds, fn, *args)` once after a delay (asking again starts the wait over: a burst ends
  in one run). `tm.cancel_later(name)` forgets either.
- `q = tm.queue(name, handle, priority=, batch=)`, then `q.put(item)`: a list in memory one
  job works off. For one that survives a restart use `add_worker_source`.
- `tm.helper(name, fn)`: a second thread of the running job (one that feeds or reads a
  child process). `with tm.pool(n) as ex:` fans out inside a job at its fair CPU share;
  `io=True` when the threads only wait for a site or a server.
- `tm.checkpoint(process=popen)` stops a child process while the job is paused.
- `tm.service(name, fn)`: a server or a loop that lives as long as the app. It has no
  priority, so work it finds goes to `start()` or a queue. `tm.executor(n, name)`: a pool
  its owner keeps.
- A model call from a request counts as priority 0 by itself.
- `host.core.run_bulk(label, items, work)` (a selection's job) has no request in `work`, but
  `host.current_user()` and `host.can()` still answer for the user who started it.
- Requests of a client in use pause the jobs by themselves (`modules/threading/client_use.py`): input within the
  last minute, reported by the web page (cookie `cim_active`), the desktop and the phone app
  (header `X-CIM-Use`). A repeated GET counts as polling, `poll=True` says so at once. A
  player's requests (`Range`, a video or audio file name) count as 1 or 2 on any route;
  `tm.hold(priority)` does it for one that can't be told that way. `g.priority` is the
  request's own priority, for the database and the models.
- SQLite connections are limited (`db_max_connections`). A job gives its thread's connection
  back at its end.

### Writing to the database

SQLite has one write lock per file: no row, page or table locks, whatever the indexes. The
writes of this process therefore take turns (`db_gate.py`), from a connection's first
INSERT / UPDATE / DELETE to its commit. Reads never wait in that line (with the database on a
network share, where WAL is off, one can wait for a commit). What a module does:

- Collect first, write last, commit at once. No file, model or network call between a
  write and its `commit()`: everyone else's write waits for it.
- In a long loop commit per item (or per small batch), not once at the end.
- Give every column an UPDATE / DELETE looks rows up by an index, `rel_path` included when
  it isn't the first column of the primary key. A scan holds the lock for its whole length.
- Look before a cleanup that usually finds nothing: a SELECT costs no turn.
- One connection per thread (`host.db()`). A write on a second one while the first is open
  fails at once.

A write that holds the lock for over a second is logged and shown in Stats & jobs.

## Models: capabilities, providers, the Models tab

The app has a **model broker**. A *capability* is a named job with a fixed I/O
contract (`detect`, `detect.persons`, `detect.faces`, `detect.barcodes`, `segment`,
`segment.semantic`, `pose`, `depth`, `classify`, `tag`, `describe`, `embed`, `embed.faces`,
`face.shape`, `embed.bodies`, `body.shape`, `body.mesh`, `ocr`, `iqa`; `box` and `segment.box` are internal). Contracts live in
[`model_contracts.py`](model_contracts.py). Modules register **providers**;
the user picks one per capability in **Settings -> Models**; consumers ask
the broker and never name a model.

```python
host.provide_model(
    "segment", "mymodel",
    label="My segmenter", family="MyCo",           # family groups the picker
    sizes=["s", "m", "l"],                          # size select (greyed if < 2)
    types=[{"value": "a", "label": "Variant A"}],   # type select (greyed if < 2)
    settings=[{"key": "mymodel_weights", "label": "Custom weights",
               "kind": "select", "options": list_weights}],   # widgets, keys you declared
    classes=lambda: trained_class_names(),          # for the background whitelist
    prompted=False,                                 # True: needs a text prompt (VLM)
    supports_conf=True,                             # picker offers min-confidence
    note="One line on when to pick this.", speed="balanced",   # shown in the picker
    loader=lambda: load(host.model_variant("segment")),        # -> callable model
    transform=to_canonical, available=have_weights, reason="pip install x",
    cost_mb=300, gpu=True)
```

- **loader** runs inside `request()` and should resolve the pick for the run it
  serves: `host.model_variant(cap)` -> `{size, type, background, classes, conf}`.
- **transform** converts your native output (YOLO boxes, COCO `Instances`,
  ultralytics masks...) to the canonical shape.
- **Foreground vs background.** Every selection has a foreground pick (the
  pipeline and manual buttons) and, for `background`-capable capabilities
  (`detect`, `segment`), an optional separate background pick - the small
  unprompted model that runs on every image with a class whitelist and its own
  min-confidence. `request(cap, role="bg")` serves it; a `prompted` provider
  can never be the background pick. Class-agnostic maskers (SAM) run
  "segment everything" in the background.
- `request(cap, provider=id)` bypasses the selection when a consumer needs a
  specific kind (SAM 2 borrows a prompted detector for seed boxes).
- *(planned, not in the broker yet)* A contract with `"needs": "<module>"` (`tag`
  would need `tagging`) would make every provider of it unavailable, reason
  "needs the <module> module", while that module is off.
- `host.broker.on_select(fn)` runs after any selection change.
- **Weights** live under `models/<backend>/<chore>/` via
  `model_registry.model_dir(backend, cap)` / `list_weights(...)`; nothing
  downloads into the cwd. Back loaders with `model_registry` (`register` +
  `acquire`) so models share the VRAM and RAM budgets: room is made before a load by
  unloading idle models, the least recently used first. Models the loader acquires are
  kept while a call to the handle runs. A model is also unloaded after
  `model_idle_minutes` without use, so ask for it again (`request_model`) instead of
  keeping it for hours, and wrap a batch that needs the same models for every file in
  `with model_registry.track(keep=True):` (`core.run_bulk` does).
- **No model outside the broker.** A module's own model (a scorer, an aligner) is
  registered with `model_registry` too and used under `with model_registry.lease(key):`, or
  declared as an internal capability with `host.declare_capability(id, hidden=True)`.
  `with host.broker.using(cap, provider=, role=) as run:` holds a provider for a block (one
  user at a time), so it can't be unloaded in between.

Consumers:

```python
from modules.model_broker import NoProviderError
try:
    run = host.request_model("segment")
    masks = run(image_bgr, "a cat", conf=0.3)   # prompt is ignored by fixed-class models
except NoProviderError as e:
    ...  # e.reason in {unknown_capability, no_providers, selected_unavailable, none_available}
```

The predefined capabilities keep providers of the same job interchangeable,
but any id works: `provide_model("depth.anything", ...)` declares it on the
fly; `host.declare_capability(id, summary=, input=, output=, label=,
background=)` documents its I/O contract - the first module to declare an id
owns it.

## Declared UI:

The web page and the desktop app are two front ends of one server, and neither knows a
module: everything a module shows is declared in Python and drawn by each front end's
core (`static/module_ui.js` and `static/module_panels.js` on the page, `desktop/` in the
app). **Say a thing once**: what follows from another declaration is worked out by the host
(`host.ui_derived`), never a parameter of its own. A tab takes the pane because a left tab
claims it or its `kinds` are no pictures; a panel is desktop-only because something names it
with `desktop=`. Before adding a parameter, look for the one that already says it.

The handful of building blocks:

- **buttons** in the control areas (`add_button`), **tile badges** (`add_tile_badge`),
  **entry kinds** (`add_entry_kind`);
- **settings fields and sections** (`add_settings_field`, `add_settings_section`);
- **panels** (`add_panel`, built with `modules/ui_kit.py`): text, a status VIEW your
  route answers (lines, rows, tables and items with row buttons, progress, a chart, a
  log), and FORMS (text, textarea, password, number, toggle, select, checks, hidden;
  conditions; fields worked out by your route from the values) with ACTIONS whose
  replies can ask one more value (a 2FA code), fill a form or show a view. A panel goes
  in a left tab, a controls tab (its posts carry the open file), a Settings tab or pane,
  a dialog a button opens, or a host another part of the page offers (`in:trainer|left:tools`).
- **area strips** (`place="area:<button area>"`): a compact panel in a control area
  (`viewer_toggles`, `album_tools`, `editor_actions`, ...): its view's `actions` as
  buttons and its `lines` as short text, re-read whenever the open file or album
  changes; `"hidden": true` in the view hides it (album_activity's like / comments).

Every panel request carries its CONTEXT: `album` while an album is open, `filename` for
controls tabs, area strips and dialogs opened from them, plus what the opener passed
(a row action's `open=` + `context=`). Status GETs get it as query arguments, posts in
the body. Row actions (`ui.row_action`) post (`url=`), fill a form (`fill=`), open a
dialog (`open=`), switch this panel's context (`context=` alone: a scope switch) or show
a file (`file=`); a strip's button may carry a one-letter `key=` (favorites' heart: f). A
button with `opens=` hands its dialog what it `needs` - the selection, the open file or
album - as context (shared_links' Share link); a list reaches a status GET as JSON, read
it with `ui.arg_list(request.args, "filenames")`. A view can carry `image` (`{src, alt}`:
a route of yours or a data: URL - twofactor's QR code) and each item an `image` (a
thumbnail: the trash bin); a reply's `view` opens in a window of its own (backup codes
shown once), its `reload: true` reloads the front end (signed out here).

A list of your own in the gallery: `host.add_gallery_view(id, label, list_fn)` adds a
mode to the gallery's view switcher (beside Grid) whose files `list_fn(args)` returns
(`args`: the listing's q / folder / album plus `offset` / `limit`; `{files, total}`).
The grid draws them as its own listing - tiles, selection, the bulk bar, the pager,
Select all - so there is no view to write; `add_button(..., views=["trash"])` keeps a
button to the views it belongs in. An entry may bring its own thumbnail route
(`thumb_url`) and a kind (`add_entry_kind(kind, opens="select")`: nothing to open, a
click selects it) - the archive's packed files and the trash bin's items work this way.
An entry may also carry `title` (the tile's label), `hint` (its tooltip), `caption`
(lines drawn on the tile) and `actions` (row actions as buttons on the tile - on the
desktop, a right click): the trash bin's name / date / size with Restore and Delete
forever per item. A panel placed `view:<view id>` is a strip over the grid while that
view shows, its requests carrying the listing's q / folder / album (the archive's "N
shown" and counts with Run policy / Pack now, the trash's totals with Empty trash).

More places and keys a module's own page used to need:
- `place="drawer"`: a side panel that leaves the page usable and follows the open file
  and album (album_activity's comments); the opener that opened it closes it.
- `add_panel(..., columns=2)`: blocks side by side on a wide screen (Stats' Jobs beside
  Server); `order=-1` in a Settings pane: at its top (quotas' usage line).
- `add_panel(place="controls", kinds=("image", "video"))`: a tab for those kinds of file only
  (EXIF), the same `kinds` as `register_controls_pane` and `add_button`. A media mode that shows
  other files of those kinds names them, `registerMediaMode({kinds: ["image"]})`, and their tabs stay.
- view `tabs` (a fixed-height box of tabs: Stats' sources / running / recent) and
  `sections` (collapsible groups: datasets' zoos, the changelog's releases).
- a reply `{"form": {"id", "result": view}}` shows a result in the form until the next
  one (the new API key, the 2FA QR code and backup codes).
- `ui.field(..., context=True)`: a filter; its value goes with the views' requests
  (sessions' account picker narrowing the list).
- the albums service's `register_enricher(fn(names) -> {name: text})`: a line under albums
  in the album list; `host.add_user_column(key, label, fn(users))`: a read-only column in
  Settings > Users (quotas' Storage).

**No module styling.** Panels are drawn in the app's own look in both front ends, so a
module ships no CSS for them; colours are roles (`ok` / `warn` / `danger` / `muted`
tones, button variants), never hex. A colour palette module ships no CSS either: it
registers its accent ramps with the theming service
(`register(id, label, ramps={"accent": [11 hex, 50..950], "accent2": [...], "accent3": [...]})`)
and theming generates the dark, light and island rules from them.

```python
from modules import ui_kit as ui
host.add_panel("iqa_train", "IQA", place="in:trainer|left:tools", feature="tab.iqa_train", blocks=[
    ui.text("Pretrain the scorer sizes from labelled datasets."),
    ui.status(view, poll=2),                 # fn() -> view, or a GET route of yours
    ui.form("build", [ui.field("epochs", "Epochs", "number", default=10),
                      ui.field("sizes", "Sizes", "checks", options_from="sizes")],
            actions=[ui.action("build", "Build", url="/api/iqa_train/build", variant="primary"),
                     ui.action("pack", "Pack", url="/api/iqa_train/pack", ask={"label": "Name", "field": "name"})]),
])
host.add_button("header_tools", "fetch", "Fetch", opens="fetch", needs=None)   # a dialog panel
```

`modules/ui_kit.py` lists every block, field kind, view key and reply key; `iqa_train`,
`fetch` (dialog, watched fetches, defaults, every importer's tab), `gallerydl` (Fetch
sites), `album_activity` (area strips + a scoped dialog), `twofactor` (an enrolment
flow), `shared_links` (a dialog opened for the selection / file / album), `archive` and
`favorites` and `trash` (gallery views with view-scoped bulk buttons, a keyed strip),
`stats` (bars, a polled table with row buttons), `backup`, `api_keys`,
`sessions`, `quotas` and `version` are complete examples. Texts translate under `panels.<id>.` in your locales
(`title`, `blocks.<block>.text`, `fields.<key>.label|help|placeholder`,
`actions.<id>.label|title|confirm`).

**Only UI too unique for the blocks** (the map, the music player, a reader) is drawn by
your own template / script on the web page - and then the desktop app still gets a
panel: declare it with `add_panel` and name it with `desktop=` on the
`register_*_pane` / `add_button(web_call=)` call. `tests/test_module_ui_kit.py` fails
for self-drawn web UI without one (its CUSTOM_UI_DEBT lists what predates the rule and
may only shrink), and for desktop code that names a non-core module.

```python
# A button in a control area, posting to one of the module's own routes: {"filename"}
# (needs="file"), {"filenames"} ("selection"), {"album"} ("album") or {} (None), plus
# "option" when options= is set. The reply's message / note is a toast, error a failure;
# with on_done="apply" its regions / description / flag go into the open editor (other
# fields, e.g. tags, to the cim:ai-result listeners: the tagging module's),
# a "job" (run_bulk) is followed, a send_file() reply is downloaded.
host.add_button("edit_tools", "pose_remove", "Remove skeleton", url="/api/pose_remove",
                feature="ai.pose", on_done="refile", when="pose", confirm="Remove it?")
host.add_button("gallery_bulk", "export", "Export", url="/api/export", needs="selection",
                options=[{"value": "jpg", "label": "jpg"}, {"value": "png", "label": "png"}])
#   run=fn(body) instead of url= makes the route for you (/api/ui/<module>/button/<id>/run)
# on_done="show_files": the reply's "files" (gallery entries) replace the gallery listing;
# a module that shows some kinds its own way cancels the page's cim:show-files event.
host.add_button("editor_actions", "similar", "Similar", url="/api/embedding/similar",
                on_done="show_files")
# opens= opens one of the module's dialog panels (add_panel(place="dialog")) everywhere.
# web_call= runs the module's own web script instead (a dialog it draws itself); give
# desktop=<dialog panel id> so the desktop app has one too. Prefer url= / run= / opens=.
host.add_button("header_tools", "fetch", "Fetch", opens="fetch", needs=None)
# needs="upload" (desktop app only: web=False) asks for a file of this computer and posts it as
# multipart `file`. A reply's "query" is put into the desktop app's search box and listed; a
# gallery_tools button gets the box's text as "q".
host.add_button("gallery_tools", "search_image", "Search by image", url="/api/embedding/search_image",
                needs="upload", on_done="show_files", web=False)
# Texts come from your locales under buttons.<id>.label / title / busy / confirm.

# A block in a settings pane (your tab's id, or a core pane such as "storage", optionally
# inside one of its elements with mount=): a status view read from a GET route of the
# module - its reply, or its "view" key, holds any of
#   {"lines": [...], "rows": [{"label", "value", "tone"?}], "list": [{"text", "tone"?}],
#    "table": {"head": [...], "rows": [[...] | {"cells": [...], "tone"?}]},
#    "log": [{"at": epoch, "text"}], "busy": bool, "note": str}      tone: ok | warn | danger | muted
# - re-read after every action and every `poll` seconds while busy, and action buttons
# that POST to routes of the module (their reply's message is shown).
host.add_settings_section("email", "tools", status_url="/api/email/status", text="Save first.",
                          actions=[{"id": "test", "label": "Send test email", "url": "/api/email/test"}])
#   status=fn() / "run": fn(body) make the routes for you

# A pane (templates/ of the module) with the tab that shows it. The page registers the
# tab; JS adds behaviour only where there is any: registerLeftTab({id: "music", onShow})
# merges into the declared tab (same for registerControlsTab).
host.register_left_pane("music_pane.html", tab_id="music", label="Music", feature="tab.music")
host.register_controls_pane("comic", "comic_pane.html", feature="comics.edit", label="Comic", kinds=("comic",))
# a pane holding an editor object: its .load(filename) runs when the tab shows
host.register_controls_pane("exif", "exif_editor.html", feature="meta.exif", label="EXIF", loader="exifEditor")

# A badge on every tile whose row (from your file enricher) has the field.
host.add_tile_badge("motion", "LIVE", title="Motion photo", tone="accent")

# A library importer's tab: the fetch module's service declares it as a panel (sources
# with their progress and actions, the add / edit form); /api/import/<fetcher>/... is
# what it talks to (fetch/importing.py Importer).
host.get_service("fetch").add_import_tab("immich_import", "Immich import", fetcher="immich",
    title="Import from Immich", intro="...", fields=[{"key": "url", "label": "Immich URL", "kind": "text"}])
```

A status view may also carry `"pre"` (a log block: text or lines), `"link"`
(`{"url", "label"}`) and `"live": true` (keep re-reading every `poll` seconds while
the pane is on screen); an action with `"options_from": "<view key>"` gets a select
filled from that key's `[{"value", "label"}]` and posts its value as `option`.

`modules/example_hello`, `email`, `storage_alerts`, `personal_iqa`, `ocr`,
`barcodes`, `export`, `segmentation`, `ftp`, `kobold`, the metadata editors' tabs
and the three library importers are written this way. The descriptors are inlined in the
page (`window.CIM_MODULE_UI`, also `/api/module_ui`); only enabled modules' are.

## Actions

Anything a user runs on the open file or on a selection - an AI tool (describe, detect,
segment, OCR, pose), a vision-LLM prompt, an image tool (posterize, a color filter) -
is an **action**: declare it with `host.register_action` and the actions module offers it
everywhere (the Edit tab's picker and starred buttons, the bulk bar, the comic reader, the
desktop app), runs it through one route (`/api/actions/run`) and writes a selection's
results. Don't add an `ai_tools` / `gallery_bulk` button for it.

```python
# one function per file: on the open file its result goes to the editor (regions,
# description, tags as suggestions, flag, note); on a selection the actions module writes
# each file's result in a background job
host.register_action("read", "Read text", group="ocr", feature="ai.ocr",
                     file_fn=lambda fp, bgr, meta, params: {"description": read(bgr)})
# or your own handlers (they get the body: {filename} / {filenames}; the request's JSON
# is the same, so a route function works as is), a reply as add_button's
host.register_action("pose", "Pose", group="pose", feature="ai.pose",
                     run=lambda body: api_pose(), bulk=lambda body: bulk_pose(),
                     on_done="refile", bulk_on_done="reload", favorite=True)
# or a dialog of your own (web_call / bulk_web_call, desktop=<dialog panel id>)
host.register_action("upscale", "Upscale", group="image", web_call="CIMUpscale.open()",
                     bulk_web_call="CIMUpscale.open('selection')", desktop="upscale_dialog")
# presets: users make named settings of a kind in Settings -> Actions; the arrow on a
# preset's line opens what the kind takes (its option, its value: a number, a line, or a
# "textarea" for a prompt)
host.register_action_kind("posterize", "Posterize", group="image", file_fn=posterize_fn,
                          value={"label": "Levels", "kind": "number", "default": 4, "min": 2, "max": 64},
                          defaults=[{"id": "p4", "name": "Posterize (4 levels)", "value": 4}])
host.register_action_kind("tint", "Tint", group="image", file_fn=tint_fn,
                          options=[["red", "Red"], ["blue", "Blue"]], option_label="Color")
```

- `group` is the picker's first list (`describe`, `tags`, `boxes`, `segment`, `ocr`,
  `pose`, `flag`, `body`, `quality`, `analysis`, `image`, or your own; labels:
  `actions.groups.<group>`). Labels translate as `<module>.actions.<uid>`.
- `requires=("llm",)`: offered only while those services are there. Only an action that
  needs the vision LLM names it; every other action runs without it.
- A comic archive's pages are no files: only a `file_fn` action of the groups `describe`,
  `tags`, `ocr` or `analysis` is offered on them, with the archive as `fp`. Its description
  and tags are kept with the archive, anything else is dropped.
- `favorite=True`: starred for everyone until the admin changes the list (Settings ->
  Actions); each user may star their own (the per-user setting `actions_favorites`).
- A result that the action stored itself says `"written": True`, so a selection's run
  does not store it again.
- The older `host.register_ai_actions(source, list_fn, run_fn)` still works (offered as
  actions); new code uses `register_action`.

## API documentation

The `api_docs` module publishes an OpenAPI 3.1 document of every `/api/` route at
`/api/openapi.json` and Swagger UI over it at `/docs`. Nothing is written by hand;
your routes are documented by what they already are:

- the view's doxygen docstring: `@brief` is the summary (its first sentence), the
  rest the description, `@param name` describes a path / query / body parameter of
  that name, `@return` the 200 reply;
- what the view's code reads: `request.args.get("page", type=int)` (a typed query
  parameter), `d.get("name")` / `d["name"]` / `"name" in d` on the JSON body
  (`request.json`, `request.get_json()`, a `body()` helper, the `body` a `run=fn(body)`
  route receives), `int(d.get("n"))` (typed), `request.form` / `request.files`, and
  the same in helpers of the same file the view calls (two levels);
- the `fields=` of `require_feature(..., fields=(...))`, the feature gate itself (the
  permission the operation needs), `admin=True` and public prefixes;
- the module that registered the route (its tag, named by `module.name`).

So: give routes a `"""! @brief ..."""` docstring and read the body with plain
`.get("key")` calls, and they document themselves.

## Front-end

Assets are served at `/modules/<id>/static/<file>` and injected on page load.

- **Controls-pane tab**: `host.register_controls_pane(id, "pane.html", label=...)`
  declares pane and tab; `registerControlsTab({id, onShow})` in your JS adds
  behaviour to it if there is any.
- **Long selections**: `fetch()` sends every file of a selection in one request. For a route
  that goes through its files one by one before it answers, `postChunked(url, init)` sends
  200 at a time and merges the replies.
- **Buttons**: `registerControlButton("ai_tools", {label, onclick, variant, id, feature, title})`
  (areas: `ai_tools`, `viewer_toggles`, `gallery_bulk`, ...). The object is a
  `cimButton()` spec: the core builds the button (`cim-btn cim-btn-<variant>
  cim-btn-<size>`, styled in `modules/theming/static/theming.css`) and picks the size that suits the
  area. `variant` is a role, never a colour: `primary` / `secondary` /
  `tertiary` (the palette's three accents), `ok`, `warn`, `danger`, `neutral`.
  Buttons you render yourself use `cimButton({...})` too. Raw HTML is still
  accepted for non-button controls (a select, a checkbox); wrap several
  elements in one element, an area appends a registration's first element.
- **Left tab / centre pane**: `host.register_left_pane("pane.html", tab_id=, label=,
  feature=, controls_tab=)` declares pane and tab (`controls_tab` names a
  controls pane shown only while your left tab is active - the
  Trainer does this); `registerLeftTab({id, onShow})` in your JS adds behaviour;
  a module that takes over the centre
  (a reader, a person's mesh) pairs `host.register_centre_pane` with
  `registerMediaMode({id, centreId})` and calls `setMediaMode(id)`.
  `keepsFile: true` for a mode that shows the image viewer's own file (360);
  `onLeave()` runs before another mode takes the centre (save or ask about edits there).
- **The editor's top**: it follows `window.currentFile`; a mode that opens a file of its
  own sets it and calls `refreshSelectionUI()`. For something that is no file (a TV show,
  an album, an artist, a person) call `showEditorSubject({owner, kind, title, fields, gate, pane})`
  (gallery.js), `fields` being `[{key, label, value, rows, save(text)}]`: the top shows
  that instead, with no file action over it, until a file opens, the centre changes mode
  or `clearEditorSubject(owner)`. The core knows neither the thing nor its fields: the
  labels, the data and the saving are the module's; `save` returns whether it was kept. Web only: the desktop app has no browser for these yet.
- **Gallery views**: `registerGalleryView({id, label, title, feature, mount(host, ctx),
  refresh(ctx), unmount()})` adds a button to the gallery's view switcher next
  to the search box (Grid is built in). While a view is active the grid's
  dropzone, pager and scroll are hidden and the view owns `#gallery_view_host`;
  `ctx` is `galleryQuery()` -> `{q, folder, album}`, and a search / folder /
  album change calls `refresh(ctx)` instead of reloading the grid. Tiles with
  class `gallery-item` + `data-filename` that call `handleGalleryClick(e, f)`
  share the grid's selection, bulk bar and current-file ring; set
  `galleryFiles` to what's on screen for shift-range. `?view=<id>` restores it
  on load. See `timeline/`.
- **Gallery tiles**: `registerGalleryTileHook((tile, item) => ...)` runs on every
  image tile the grid renders, with the row your file enricher filled - mark or
  badge the tile from your own fields (the stacks module draws a stack's cover
  as a layered card this way).
- **Viewer navigation**: `window.CIMNav` - `next()`, `prev()`, `first()`, `last()`
  (promises) walk `galleryFiles` and cross grid page edges; `hasPrev()` /
  `hasNext()`; `attachSwipe(el, {canSwipe, onSwipe})` gives an element touch-swipe
  navigation; `addSwipeBlocker(fn)` (fn() -> true while your box / crop tool is
  active) stops swipes on the viewer. Left / Right / Home / End use it.
- **Folder scope**: `galleryQuery().recursive` is true when "include subfolders"
  is on; forward it as `recursive=1` (`/api/list`, `/api/folders?tree=1` for the
  nested tree) - `core.files_where` reads it from the request when not passed.
- **Maps**: a module's own Leaflet map takes its tiles from the map module,
  `CIMMap.addTiles(map)` (kept on the server, the offline map without a connection),
  never from a tile server itself; `window.CIMMap` is missing while that module is off.
- **Drawing over pictures**: `host.register_overlay` (see "What the host gives you");
  the core draws the items in every viewer and the desktop app (pose's skeletons,
  the trainer's validation boxes). `registerCanvasOverlay(fn)` is legacy, web-only and
  used by meta_editor alone.
- **Per-file state**: `registerFileMetaHook((meta, filename) => ...)` runs
  every time the viewer loads a file - keep your state in your own module
  (pose keeps the open file's skeleton this way) rather than in core globals.
- **AI / module results**: the editor applies a result's regions, description and
  flag itself; for every other field (tagging's `tags`) it fires `cim:ai-result`
  on `window` with `{result, applied}`: apply your fields from `result` (saving
  them yourself, as the tag box does) and set `e.detail.applied = true` when the
  editor should autosave.
- **Review groups**: `registerReviewGroup({key, title, hint, open, accent, border,
  badge(item)})` draws the queue you declared with `host.register_review_queue`.
- **Settings tab**: fields render automatically; for custom UI listen for the
  `module-settings-tab` event with `ev.detail === "<id>"`. Buffer edits and
  register `persist()` returning `{ok, error}` with
  `registerSettingsPersist(persist, tab)`: the modal's Save button runs every
  registered step, so your pane saves/discards with the rest (family_share does
  this). Write with `postSettings({key: value})`, the one client path to
  `/api/update_settings` (its `ok` is false when the server refused a value; `refused` is
  `{key: reason}` and the others are stored: keep the refused ones buffered); a pane with no buffer of its own hands single values
  to `queueSetting(key, value)` and the core writes them on Save.
- **Ext areas** for injected controls: `ai_tools` (the Edit tab's Actions section: the
  actions module draws the starred actions and its picker there; put an action in the
  picker with `host.register_action`, not a button here),
  `viewer_toggles` (under the picture: display controls only - overlay toggles,
  Live, 360, Original), `edit_tools` (the Edit tab: actions that change an image or a
  video - rotate, crop, location, archive, split, video tracks),
  `editor_fields` (the editor's top, shown for every kind of file and on every
  controls tab, above the description: tagging's tag box, the albums line, the
  quality stars), `bulk_primary` (the bulk bar itself: tagging's bulk tag) and
  `bulk_more_top` (the top of its "more" popup: tagging's bulk untag), `gallery_bulk`, `gallery_tools` (the gallery toolbar's "more" menu: every
  registration is a menu row, so the toolbar never grows), `search_tools`
  (small icon buttons inside the search box; the sort picker, the filter
  builder - which writes tokens into the box and parses them back - and
  image search live there),
  `description_tools`, `comic_tools`, `controls_tabs`,
  `editor_actions` (the file's actions beside the editor's title, for every kind of
  file: embedding's Similar, Export, Share, the favorite heart) and
  `header_tools` (the page header: dedup's Dupes, fetch's Fetch). The core page
  draws no module's button itself, so a module that is off leaves no dead control.
  A plain button belongs in Python (`host.add_button`), not here: the desktop app
  and any other front end draw those, while `registerControlButton` is web-only.
- **A module's own hooks**: a module whose pane other modules may extend
  publishes its own registration function and needs no core change. The books
  module does: `registerBookTool(slot, {id, label, url, title, variant, feature,
  busy})`, slots `tags` and `description` in the book editor (the `book_tools`
  area beside the title is a core area). The button POSTs `{rel_path}` of the
  open book to `url`; the reply's `tags` / `description` go into the book
  editor (autosaved), `message` is shown. Read the book on the server with the
  `books` service's `content(rel)`. Script order between modules is not fixed,
  so a user of the hook registers when `window.registerBookTool` exists, else
  on the `cim:book-tools` window event (see `vlm/static/book_tools.js`); with
  books off, the hook never appears and nothing is added.

## Themes

Theming is a built-in core module (`modules/theming`, always on, registered by `manager.py` before any plugin like metadata and threading); every theme is a module. There are two kinds, and exactly one of each is active at a time:

- **layout** - what the interface shows and how it is laid out: which panes exist, how a picture opens, how big things are.
- **palette** - what colour it is, nothing else.

The core sets `body[data-layout="<id>"]` and `body[data-palette="<id>"]`, re-applies feature visibility and fires `cim:theme` on `window` (detail `{layout, palette}`) whenever either changes. Users pick their own in Settings -> User settings (the `layout` and `palette` user settings, which need the `theme.choose` permission at write). Otherwise a palette comes from the admin's "Default palette" in General, and a layout from the account, then the group (an account field in Settings -> Users), then the layout registered for the account's role, then the one registered with `default=True`.

### Registering a theme

Depend on `theming`, register with its service, and ship your assets as usual:

```python
MANIFEST = {"id": "kiosk_theme", "name": "Layout: Kiosk", "requires": ["theming"],
            "assets": ["kiosk.css", "kiosk.js"], ...}

def register(host):
    theming = host.get_service("theming")
    if theming is None:
        return
    theming.register("layout", "kiosk", "Kiosk", description="One picture at a time, no chrome.", roles=["viewer"])
    host.add_asset("kiosk.css", kind="css")
    host.add_asset("kiosk.js")
```

`register(kind, id, label, description="", default=False, roles=())`: `kind` is `"layout"` or `"palette"`, `id` is the body-attribute value (lowercase letters, digits, `_`, `-`), `default=True` makes it the last-resort fallback, and `roles` makes it the default for accounts with those roles (`"admin"` means admins). The service also has `themes(kind)`, `has(kind, id)`, `for_role(kind, role)`, `fallback(kind)` and `options(kind)`.

### A palette

Set the role variables under your attribute and nothing else. The markup uses exactly six colour families besides gray, one per role:

| role | Tailwind family | variables | set by |
|---|---|---|---|
| accent | `blue` | `--cim-accent-50` .. `950` | palettes |
| accent2 | `indigo` | `--cim-accent2-50` .. `950` | palettes |
| accent3 | `sky` | `--cim-accent3-50` .. `950` | palettes |
| danger | `red` | `--cim-danger-*` | optional (stock red) |
| ok | `green` | `--cim-ok-*` | optional (stock green) |
| warn | `amber` | `--cim-warn-*` | optional (stock amber) |

`static/tailwind.config.js` (loaded by the in-browser JIT and passed to the Tailwind CLI build) maps every utility of those families - and gray, white and black for the colour scheme - onto the variables, with the stock colour as each fallback: Tailwind itself emits `background-color: var(--cim-accent-700, #1d4ed8)` for `bg-blue-700`, for every variant and opacity step. A palette recolours the whole app by setting variables only, and a shade it leaves out stays stock rather than turning transparent. Module markup therefore never uses another hue (no `purple`, `teal`, `emerald`, `rose`...): pick the role. `theming.css` holds only the `cim-btn` rules.

```css
body[data-palette="forest"] {
  --cim-accent-50: ...; ... --cim-accent-950: ...;      /* main accent (stock: blue) */
  --cim-accent2-50: ...; ... --cim-accent2-950: ...;    /* secondary (stock: indigo) */
  --cim-accent3-50: ...; ... --cim-accent3-950: ...;    /* tertiary (stock: sky) */
}
```

Module CSS that needs a colour uses the variables with a fallback (`var(--cim-accent-600, #2563eb)`, `var(--cim-danger-700, #b91c1c)`) rather than a bare hex, so every palette reaches it.

The same goes for the colour scheme: grays, white and black are `--cim-gray-50..950`, `--cim-white`, `--cim-black` (`var(--cim-gray-800, #1f2937)`), in module CSS and in inline styles a module's JS builds, so a light scheme inverts them. Three exceptions keep fixed colours on purpose:

- shadows (`box-shadow`, `text-shadow`) stay `rgba(0, 0, 0, .x)`;
- anything drawn on top of a photo (a caption gradient on a tile, a canvas overlay, annotation and chart colours) stays literal;
- white text on a solid role fill stays `#fff`.

A full-screen modal backdrop is `var(--cim-scrim, rgba(0, 0, 0, .6))`.

### A layout

Scope everything to `body[data-layout="<id>"]`. CSS does the arranging; JS reacts to `cim:theme` (and runs once at load if `CIMTheme.loaded` is already true) and undoes itself when another layout becomes active:

```javascript
function sync() {
  if (window.CIMTheme.layout === "kiosk") enterKiosk(); else leaveKiosk();
}
window.addEventListener("cim:theme", sync);
if (window.CIMTheme && window.CIMTheme.loaded) sync();
```

In the stock layouts the header sits beside the editor, clear of the signed-in user badge that floats in the top-right corner. A layout whose header spans the full width leaves room for it with `padding-right: calc(var(--cim-user-badge-w, 0px) + 24px)`; the core keeps that variable at the badge's width.

`window.CIMTheme` gives `layout`, `palette`, `themes`, `canChoose`, `loaded`, `set(kind, id)` and `ready` (a promise). A layout may reuse another's machinery by listing it in `requires` - the full-screen viewer in `simple_theme` (`window.CIMSimpleViewer.activate(owner, {metaMode, albumsStrip, panes})` / `release(owner)`) is built for that.

### Themes and permissions

A theme is presentation. It may hide controls a user is allowed to use; it must never show one they are not, and it never changes what a request may do - `features.js` hides gated elements with `.cim-feature-hidden { display:none !important }` and every route is gated server-side regardless of theme, so the rules for a theme are:

- hide with `display: none` (`!important` is fine), but never force an element visible with `!important`, so the gate's rule still wins;
- anything you render yourself that shows gated data carries the matching `data-feature="<key>"`, and you call `CIMFeatures.apply(yourRoot)` after rendering it;
- moving an existing element (the Intermediate layout moves `#controls_pane` into the viewer) is fine - its gates travel with it; cloning HTML strips the live gating and is not;
- never call an endpoint on the user's behalf that the visible UI would not have offered.

The core re-runs `CIMFeatures.apply(document)` after every theme switch, picking a theme requires `theme.choose`, and an id no module registered is refused.

## Translations

The app's strings live in `locales/<lang>.json`; a module's live in
`modules/<id>/locales/<lang>.json` and are read under `<id>.`, so `"module.name"`
in `faces/locales/en.json` is `faces.module.name`. Keys nest or use dots; English
fills in any key a language leaves out. `{name}` is replaced by a parameter.

```json
{ "module": { "name": "My Module", "description": "One line." },
  "fields": { "my_key": { "label": "Label", "help": "One short sentence." } },
  "user_fields": { "my_pref": { "label": "Label" } },
  "tabs": { "my_tab": "My tab" },
  "greeting": "Hello {name}" }
```

- `module.name` / `module.description` replace the MANIFEST's in Settings > Modules.
- `account_fields.<key>` (`label`, `help`, `options.<value>`) replaces what
  `add_account_field` passed.
- `fields.<key>` and `user_fields.<key>` (`label`, `help`, `columns.<col>`,
  `options.<value>`) replace what `add_settings_field` / `add_user_setting` passed;
  `tabs.<id>` replaces an `add_settings_tab` label. The literals in code stay as the
  fallback, so keep them in step with `en.json`.
- JS: `_t("my_module.greeting", {name})`; a count: `_tn("my_module.files", n)` reads
  `files.one` / `files.other` with `{n}`. Templates: `{{ t("my_module.greeting", name=n) }}`.
  Python: `host.core.t("my_module.greeting", name=n)` (the request's language).
- A new language is one file per catalog: copy `en.json` to `<lang>.json`, set
  `"_language"` in `locales/<lang>.json` to its display name, translate. It shows up in
  Settings > User settings > Language.

Write UI text short: say what the setting does, not how it works inside.

## Enable / disable

Non-core modules show a toggle in **Settings -> Modules**; enabling/disabling
takes effect on the next restart. Core modules (auth, capabilities, metadata,
threading, cimlogger) can't be disabled; `metadata` also exposes a
`register(host)` that the core calls before the plugins.

## Not there yet

- No sandboxing - a module runs with the app's full privileges.
- No hot reload.