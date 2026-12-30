"""! @file
@brief The Host: everything a module's register(host) gets from the core.

Modules build against this object, never against manager.py. The host records
what a module contributes (routes, assets, settings, tables, workers, hooks)
and manager.py wires those in after loading. Nothing here imports manager.py.
"""
import functools
import os
import re
import time

import inspect
from flask import Response, g, has_request_context, jsonify, request

from . import overlay_kit, ui_kit

## @brief The kinds a table can be (see add_table): rebuildable, an index of the
# files, or data that exists only in the DB.
TABLE_KINDS = ("cache", "mirrored", "state")
# Background sweeps: batches at once per capability on a CPU (ungated) model, and the
# RSS/budget ratio at which no sweep claims new work. Env overrides for big hosts.
SWEEP_CPU_JOBS = max(1, int(os.environ.get("CIM_SWEEP_CPU_JOBS") or 2))
SWEEP_MEM_PRESSURE = float(os.environ.get("CIM_SWEEP_MEM_PRESSURE") or 0.85)
_SQL_COMMENT = re.compile(r"--[^\n]*")
_CREATE_TABLE = re.compile(
    r"CREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE)

def table_names(ddl):
    """! @brief The table names a DDL script creates (SQL comments ignored)."""
    return _CREATE_TABLE.findall(_SQL_COMMENT.sub("", ddl or ""))

class Host:
    """! @brief The API handed to each module's register(host).

    Raw handles: app, db, config, logger, thread_manager, media_dir, safe_path,
    save_config, broker, core (core helpers) and media (the media-type registry).
    Prefer the helpers below over the raw handles.
    """

    def __init__(self, *, app, db, config, logger, thread_manager,
                 media_dir, safe_path, save_config, broker=None,
                 config_registry=None, core=None, media=None):
        self.app = app
        self.db = db
        self.config = config
        self.logger = logger
        self.thread_manager = thread_manager
        self.media_dir = media_dir
        self.safe_path = safe_path
        self.save_config = save_config
        # model capability broker (see provide_model / request_model)
        self.broker = broker

        self.config_registry = config_registry
        self.core = core
        # account lifecycle from the auth core arrives as module events
        # (user.deleted / user.disabled: user_id, username)
        authmgr = getattr(core, "authmgr", None)
        if authmgr is not None and hasattr(authmgr, "user_hooks"):
            authmgr.user_hooks.append(lambda event, **kw: self.emit(event, **kw))
        self.media = media

        # -- contributions, read back by manager.py after loading --
        # {"module_id", "filename", "kind": "js" | "css"}
        self.assets = []
        # {"id", "label", "icon", "admin_only", "assets"}
        self.settings_tabs = []
        # zero-argument callables run after the server is up
        self.startup_hooks = []
        self.event_hooks = {}  # event -> [fn(**kw)]
        # name -> {"fn", "label", "editor"}
        self.pipeline_stages = {}
        # {"ddl", "check", "module_id", "kind"}; created after all modules register
        self.db_tables = []
        # tables created outside add_table (the core schema): name -> {"kind", "module_id"}
        self.declared_tables = {}
        self.background_sweeps = {}  # cap_id -> {pending, run, module_id}
        self._sweep_rr, self._sweep_idle, self._sweep_skip, self._sweep_done = 0, {}, set(), {}
        self._sweep_cursor = {}  # cap -> the last rel_path claimed (pending fns taking `after`)
        self._sweep_inflight = 0
        self._sweep_cpu = {}  # cap -> running batches on an ungated (CPU) model
        # fn(db, rel_paths) -> {rel_path: {field: value}}, merged into listing rows
        self.file_enrichers = []
        # the listing scope a module owns (register_listing_scope): {arg, clause, order, module_id}
        self.listing_scope = None
        # settings-UI field descriptors (see add_settings_field)
        self.settings_fields = []
        # setting key -> owning tab, for keys saved without a settings field
        self.config_tabs = {}
        # per-user setting key -> descriptor (see add_user_setting)
        self.user_settings = {}
        # {tab_id: template}: controls-pane partials rendered server-side
        self.controls_panes = []
        # modal partials rendered into app.html
        self.app_modals = []
        self.centre_panes = []
        self.search_help = {}  # search prefix -> {help, module_id}
        self.action_targets = {}  # AI-action target -> fn(fp, bgr, meta, action)
        self.ai_action_groups = []  # see register_ai_actions (older API, read by the actions module)
        self.actions = {}  # "<module>.<id>" -> action (see register_action)
        self.action_kinds = {}  # kind -> preset kind (see register_action_kind)
        self.gallery_filters = []  # SQL clauses that hide rows from the flat gallery
        # the one gallery filter hiding every registered library section's rows
        # (register_library_section rebuilds it; sections never register their own)
        self._section_filter = None
        # fn() -> the section ids the request's user shows in the gallery (set by the core)
        self.gallery_sections_shown = None
        # see register_access_policy
        self.access_policies = []
        # left-column pane partials
        self.left_panes = []
        # fn(text, folder, structured) -> [entry]
        self.search_providers = []
        self.search_provider_features = {}   # id(fn) -> feature key the results need
        # token prefix -> fn(token, value) -> (sql, params)
        self.search_types = {}
        self.search_entry_tests = {}
        self.search_type_features = {}   # token prefix -> feature key it needs (or None)
        # sort name -> ORDER BY expression (or a callable returning one)
        self.sort_keys = {}
        # {"fn": fn(text) -> (sql over files, params), "module_id"}: the gallery's free
        # text also matches these (see register_text_match)
        self.text_matches = []
        # queue key -> {"where", "params", "module_id"}: Review tab queues (see
        # register_review_queue)
        self.review_queues = {}
        # {name: {"obj", "module_id", "priority"}}
        self.services = {}
        # feature key -> {action: {"fn", "level", "description", "params", "module_id"}}
        self.feature_actions = {}
        # (feature key, module_id, where) for every gate a module declared (see
        # unregistered_features)
        self.feature_refs = []
        # declarative UI (see "Declared UI" below): the core's module_ui.js renders
        # these; a module needs no JS of its own for them
        self.ui = {"buttons": [], "sections": [], "left_tabs": [], "controls_tabs": [],
                   "tile_badges": [], "panels": [], "entry_kinds": [], "gallery_views": [],
                   "client_services": [], "custom_ui": []}
        # the kit modules build panels with (host.kit.form(...)), see modules/ui_kit.py
        self.kit = ui_kit
        # name -> {"fn", "feature", "layer", "label", "module_id"} (see register_overlay)
        self.overlays = {}
        # every route added through add_route: {"rule", "endpoint", "module_id"}
        # (the API documentation groups endpoints by the module that owns them)
        self.routes = []
        # the module being registered, so contributions are attributed to it
        self._current_module = None
        if app is not None:
            self.add_route("/api/overlay/<path:filename>", self._api_overlay, endpoint="core_overlay",
                           feature="tab.gallery")
            self.add_route("/api/overlay", self._api_overlay_live, methods=["POST"],
                           endpoint="core_overlay_live", feature="tab.gallery")

    def add_route(self, rule, view_func, *, feature=None, level="read",
                  action=None, fields=(), admin=False, poll=False, **options):
        """! @brief Register a Flask route, gated by a feature permission.
        @param feature  permission key; None = any signed-in user.
        @param level    "read" to view, "write" to change.
        @param admin    also require an admin (is_admin()); others get 403.
        @param poll     the page polls it (a progress or unread count): a call is not user
                        activity, so an open tab doesn't hold off the idle-only work.
        @param opts     passed to add_url_rule; action / fields feed the audit log.
        The endpoint name is namespaced by module, so two modules may both have `list`.
        """
        if admin:
            inner = view_func

            @functools.wraps(inner)
            def view_func(*a, **kw):
                if not self.is_admin():
                    return jsonify({"success": False, "error": self.core.t("errors.admin_only", None)}), 403
                return inner(*a, **kw)
            view_func._cim_admin = True       # read by the API documentation
        if feature:
            view_func = self.require_feature(feature, action=action,
                                             fields=fields, level=level)(view_func)
        if poll and getattr(self.core, "poll_paths", None) is not None:
            self.core.poll_paths.add(rule)
        endpoint = options.pop("endpoint", None)
        if endpoint is None:
            mod = self._current_module or "mod"
            endpoint = f"module_{mod}_{view_func.__name__}"
        self.app.add_url_rule(rule, endpoint, view_func, **options)
        self.routes.append({"rule": rule, "endpoint": endpoint, "module_id": self._current_module})

    def route(self, rule, **options):
        """! @brief Decorator form of add_route:

            @host.route("/api/thing", methods=["POST"], feature="tab.thing", level="write")
            def api_thing(): ...
        """
        def deco(fn):
            self.add_route(rule, fn, **options)
            return fn
        return deco

    def add_asset(self, filename, kind=None, module_id=None):
        """! @brief Load a JS or CSS file in the main page.
        @param filename  path inside the module's static/ folder (served at
                         /modules/<id>/static/<filename>), or an absolute /static/... URL.
        @param kind      "js" or "css"; taken from the extension when omitted.
        """
        module_id = module_id or self._current_module
        if kind is None:
            kind = "css" if filename.lower().endswith(".css") else "js"
        self.assets.append({"module_id": module_id,
                            "filename": filename, "kind": kind})

    def module_static_url(self, filename, module_id=None):
        module_id = module_id or self._current_module
        return f"/modules/{module_id}/static/{filename}"

    def add_settings_tab(self, tab_id, label, icon="", admin_only=False, group="modules", columns=1):
        """! @brief Add a Settings tab; the module's own JS fills its pane.
        @param group       rail group: "you", "server", "admin" or "modules".
        @param columns     settings fields side by side on wide screens (1 or 2).
        @param admin_only  block the tab for every non-admin role by default.
        The tab gets the permission settings.<tab_id>: read shows it, write saves it.
        Several modules may share one tab by passing the same id: the first
        registration names it, and each module renders its own section in the pane.
        """
        if any(t["id"] == tab_id for t in self.settings_tabs):
            return
        feature = self.core.features.register_settings_tab(tab_id, label, admin_only=admin_only,
                                                           module_id=self._current_module)
        self.settings_tabs.append({
            "id": tab_id, "label": label, "icon": icon,
            "admin_only": bool(admin_only), "group": group or "modules",
            "columns": 2 if columns == 2 else 1,
            "feature": feature,
            "module_id": self._current_module,
        })

    def add_config_key(self, key, *, default=None, save=True,
                       validate=None, on_change=None, tab=None, secret=False):
        """! @brief Declare a setting this module owns (default, persistence, validation).
        @param save       persist it.
        @param validate   fn(value) -> cleaned value; raise or return None to reject.
        @param on_change  fn(new, old) after a saved change.
        @param tab        the tab whose permission guards writes; only needed for a
                          key without a settings field in a module with several tabs.
        @param secret     a password, API key or token: sealed on disk, and its settings field
                          is drawn as a password box that never gets the saved value back.
        """
        self.config_registry.declare(
            key, default=default, save=save, validate=validate,
            on_change=on_change, owner=self._current_module, secret=secret)
        if tab:
            self.config_tabs[key] = tab

    def set_config(self, key, value, save=True):
        """! @brief Change a setting from code through its validator and change hook.
        @param save  persist now (False to batch several, then save_config()).
        @return the stored value.
        @throws ValueError when the validator rejects the value.
        """
        handled, err = self.config_registry.apply(key, value, self.config)
        if handled and err and not err.startswith("applied"):
            raise ValueError(f"{key}: {err}")
        if not handled:
            self.config[key] = value
        if save:
            self.save_config()
        return self.config.get(key)

    def persist_model_selection(self, save=True):
        """! @brief Persist the broker's current model picks (after broker.select)."""
        return self.set_config("model_selection", self.broker.current_selection(), save=save)

    def set_status(self, text):
        """! @brief Set the header status line (job progress; never persisted)."""
        self.config["status_text"] = str(text)

    def on_setting_change(self, key, fn):
        """! @brief Add a change handler to an already declared setting."""
        d = self.config_registry._settings.get(key)
        if d is not None:
            d["on_change"] = fn

    def add_settings_field(self, *, key, label, kind="text", pane="general",
                           tab=None, options=None, help=None, admin_only=False,
                           section=None, columns=None, value=None):
        """! @brief Add a settings field bound to a config key.
        @param kind     text | password (of a secret key: chosen for you) | number | toggle | select | rows | textarea | json (a structured
                        value edited as JSON text: the pipeline tree) | date | time | datetime
                        ("YYYY-MM-DD", "HH:MM:SS", "YYYY-MM-DDTHH:MM:SS"; each front end
                        draws its picker).
        @param pane     pane id ("general" or a module pane).
        @param tab      settings tab; defaults to the module's own tab, else General.
        @param options  select choices [{value, label}] or a callable returning them.
        @param section  a named spot inside the pane (General: "defaults", "system").
        @param columns  for "rows": [{key, label, placeholder?, optional?, options?, width?,
                        multiline?, number?, type?, detail?, by?, variants?}], or a callable
                        returning them (labels in the requester's language):
                        - options [[value, label]]: a dropdown; number {min, max, step}: a
                          number box; multiline: a text box (a prompt).
                        - width: its share of the line (default 1), or a CSS size ("32px").
                        - type "star": a star toggle (true / false).
                        - multiline (not detail): full width under the row's line.
                        - detail: in the row's panel, opened with the arrow on its line.
                        - by + variants {<value>: {label?, options?, number?, multiline?,
                          placeholder?, default?}}: the column takes the shape of the
                          variant named by the row's `by` column (a tool's own option and
                          value); no variant: the column is not there for that row.
                        A row with "locked": true shows its cells as text (`<key>_text` if
                        given) and can't be removed; only its star columns change.
        @param value    fn() -> the field's value, for a field that is not one config key
                        as stored (a list put together from several; the key's validator
                        takes the edited value apart again).
        Saving needs write on the tab's permission.
        """
        self.settings_fields.append({
            "key": key, "label": label, "kind": kind, "pane": pane,
            "tab": tab, "options": options, "help": help,
            "admin_only": bool(admin_only), "section": section, "columns": columns,
            "value": value, "module_id": self._current_module})

    def add_user_setting(self, key, *, label, kind="text", default=None, validate=None,
                         options=None, columns=None, feature=None, help=None, order=100,
                         listed=True):
        """! @brief Declare a per-user setting (Settings > User settings).
        @param kind      as add_settings_field.
        @param default   value, or fn(user) evaluated per request.
        @param validate  fn(value) -> cleaned value; raise ValueError to reject.
        @param feature   permission needed at write to change it (read shows it); default: the
                         module's own feature (see _own_feature).
        @param listed    False keeps it out of Settings > User settings: a preference the
                         module edits in its own UI (the slideshow's controls, Media's view)
                         that is still saved per user through /api/user/settings.
        Read it with user_setting(key).
        """
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"user setting {key}")
        self.user_settings[key] = {
            "key": key, "label": label, "kind": kind, "default": default,
            "validate": validate, "options": options, "columns": columns,
            "feature": feature, "help": help, "order": order, "listed": bool(listed),
            "module_id": self._current_module}

    def user_setting(self, key, username=None):
        """! @brief A user's value for a per-user setting, else its default."""
        return self.core.user_setting(key, username)

    def add_account_field(self, key, label, *, options=None, scopes=("user", "group"), help=None,
                          kind="select"):
        """! @brief Add a field an admin sets per account and/or group in Settings > Users.
        A user's value beats the group's; read it from g.user["account"][key].
        @param options  [{value, label}] or a callable returning them ("" = unset).
        @param kind     "select" (from options) or "text" (free text, such as the
                        directory group a sign-in module maps onto a local group).
        Texts: account_fields.<key>.label / .help / .options.<value> in the module's
        locales, `label` / `help` being the fallback.
        """
        return self.core.auth.register_account_field(key, label, options=options,
                                                      scopes=scopes, help=help, kind=kind,
                                                      module_id=self._current_module)

    def add_user_column(self, key, label, fn):
        """! @brief A read-only column in Settings > Users (before the row's buttons):
        quotas' storage used. Texts: user_columns.<key> in the module's locales.
        @param fn  fn(users) -> {username: text, or {text, tone, title}}.
        """
        return self.core.auth.register_user_column(key, label, fn, module_id=self._current_module)

    def update_file(self, target=None, **kw):
        """! @brief Write file metadata or a per-file DB row (core update_file).

            host.update_file(rel, remove={"regions": lambda r: r.get("debug")})
            host.update_file(rel, exif={"Rating": 4})
            host.update_file(rel, db={"face_done": 1}, dont_write=True)
            host.update_file(rel, table="image_embeddings", key={"model": m},
                             set={"vec": blob}, dont_write=True)

        dont_write=True keeps the change in the DB only; module tables require it.
        """
        return self.core.update_file(target, **kw)

    def register_metadata_writer(self, kind, fn, fields=(), claims=None):
        """! @brief Route update_file(set=...) for a media kind to this module's writer.
        @param fn      fn(rel, abs_path, fields, dont_write) -> falsy if the file is
                       unknown, else True or a dict of extra result keys.
        @param fields  field names the writer owns; the rest take the core path.
        @param claims  fn(rel) -> bool for files the extension doesn't place in `kind`.
        """
        self.core.register_metadata_writer(kind, fn, fields, claims)

    def provide_service(self, name, obj, priority=0):
        """! @brief Publish a service other modules can look up with get_service.
        @param priority  highest wins (ties: latest). A helper several modules ship a
                         copy of is published with its version, so the newest serves all.
        """
        cur = self.services.get(name)
        if cur is None or priority >= cur.get("priority", 0):
            self.services[name] = {"obj": obj, "module_id": self._current_module,
                                   "priority": priority}
        return name

    def get_service(self, name, default=None):
        """! @brief A service another module published.
        @return the service, or `default` when no enabled module provides it.
        """
        s = self.services.get(name)
        return s["obj"] if s else default

    def has_service(self, name):
        return name in self.services

    def register_feature(self, key, label, *, section="modules",
                         section_label="Modules", default="write",
                         role_defaults=None, available=None, reason=None, actions=None):
        """! @brief Register a feature this module owns: a permission every user, group and
        role has a level on (block / read / write), and optionally the operations other
        modules may run through it. Registering is all a feature needs to be usable:
        Settings -> Users lists it under `section`, routes / buttons / panes gate on it,
        `host.can` checks it, and its actions are reachable through `host.feature_api`.
        @param default        the level an "inherit" user gets.
        @param role_defaults  {role: level}, e.g. {"viewer": "block"}.
        @param available      bool or fn() -> bool / reason string: whether it can run on
                              this machine (a missing package, no model). When it can't,
                              every route gated on it answers 503 and the UI hides it, for
                              admins too. Replaces editing capabilities.py for a module.
                              A callable runs on every gated request: keep it cheap.
        @param reason         the text shown when `available` says no.
        @param actions        {name: fn | {"fn", "level"="write", "description", "params"}}:
                              operations other modules (chat tools, pipelines, buttons of
                              another module) call through feature_api(key) / call_feature,
                              which check the requester's level first.
        """
        self.core.features.register_feature(
            key, label, section=section, section_label=section_label,
            default=default, role_defaults=role_defaults, module_id=self._current_module,
            available=available, reason=reason)
        if actions:
            self.add_feature_actions(key, actions)
        return key

    def add_feature_actions(self, key, actions):
        """! @brief Attach operations to a registered feature (see register_feature).
        @param actions  {name: fn | {"fn", "level", "description", "params"}}; `level` is
                        what the requester needs on the feature ("read" or "write",
                        default "write"); `params` a JSON schema of the keyword arguments
                        (for callers that build calls from data: chat tools, the API docs).
        """
        if not self.core.features.is_registered(key):
            raise ValueError(f"add_feature_actions: {key!r} is not a registered feature")
        table = self.feature_actions.setdefault(key, {})
        for name, spec in (actions or {}).items():
            if callable(spec):
                spec = {"fn": spec}
            if not callable(spec.get("fn")):
                raise ValueError(f"feature action {key}.{name}: fn must be callable")
            level = spec.get("level", "write")
            if level not in ("read", "write"):
                raise ValueError(f"feature action {key}.{name}: level must be read or write")
            table[name] = {"fn": spec["fn"], "level": level,
                           "description": spec.get("description", ""),
                           "params": spec.get("params"), "module_id": self._current_module}

    def can(self, feature_key, level="read"):
        """! @brief The permission check every module uses: may the requester use
        `feature_key` at `level`? False when the feature can't run on this machine (for
        admins too, as the route gate answers 503); otherwise True for an admin, outside
        a request (a worker acts for the server) and while auth is off. A bulk job
        (run_bulk) is checked as the user who started it.
        """
        if self.core.capability_denials().get(feature_key) is False:
            return False
        u = self.core.requester()
        if not u:
            return not has_request_context()
        if u.get("is_admin"):
            return True
        return self.core.features.has_level(u.get("features") or {}, feature_key, level)

    def call_feature(self, feature_key, action, *args, **kwargs):
        """! @brief Run a feature's action as the requester.
        @throws FeatureDenied when the requester lacks the action's level (or the feature
                can't run here); LookupError when no enabled module provides it.
        """
        spec = self.feature_actions.get(feature_key, {}).get(action)
        if spec is None:
            raise LookupError(f"no action {action!r} on feature {feature_key!r}")
        if not self.can(feature_key, spec["level"]):
            raise FeatureDenied(feature_key, spec["level"],
                                self.core.features.unavailable_reason(feature_key))
        return spec["fn"](*args, **kwargs)

    def feature_api(self, feature_key):
        """! @brief The actions of a feature as an object: feature_api("rating").set(rel, 4)
        runs call_feature("rating", "set", rel, 4). None when no enabled module gives the
        feature any action (handle it like get_service returning None).
        """
        if not self.feature_actions.get(feature_key):
            return None
        return _FeatureAPI(self, feature_key)

    def feature_actions_for(self, feature_key=None, *, allowed_only=True):
        """! @brief Every declared action (of one feature, or all) as data:
        [{"feature", "action", "level", "description", "params", "module_id"}], only those
        the requester may run unless allowed_only=False. Callers that offer actions to a
        user or a model (chat tools, the API docs) list them from here."""
        out = []
        for key, acts in self.feature_actions.items():
            if feature_key is not None and key != feature_key:
                continue
            for name, spec in acts.items():
                if allowed_only and not self.can(key, spec["level"]):
                    continue
                out.append({"feature": key, "action": name, "level": spec["level"],
                            "description": spec["description"], "params": spec["params"],
                            "module_id": spec["module_id"]})
        return out

    def require_feature(self, feature_key, action=None, fields=(), level="read"):
        """! @brief Decorator: require `level` on a feature for the current user."""
        self._ref_feature(feature_key, "route")
        return self.core.auth.require_feature(feature_key, action=action, fields=fields,
                                    level=level)

    def _ref_feature(self, feature_key, where):
        """! @brief Note that this module gates something on `feature_key`, so a key nobody
        registers (a typo, a feature of a module that is off) fails the test suite."""
        if feature_key:
            self.feature_refs.append((feature_key, self._current_module, where))

    def _own_feature(self, feature):
        """! @brief The gate of a UI declaration: `feature`, else the one feature the registering
        module has registered so far (its settings tabs aside), else None. A module that owns
        one feature gets its UI gated on it without naming it; register it before the UI."""
        if feature:
            return feature
        owned = [k for k, mod in self.core.features.FEATURE_OWNERS.items()
                 if mod == self._current_module and mod and not k.startswith("settings.")]
        return owned[0] if len(owned) == 1 else None

    def unregistered_features(self):
        """! @brief [(key, module_id, where)] for every gate on a feature nobody registered:
        such a gate refuses every non-admin, which is never what the module meant."""
        seen, out = set(), []
        for key, mod, where in self.feature_refs:
            if (key, mod) in seen or self.core.features.is_registered(key):
                continue
            seen.add((key, mod))
            out.append((key, mod, where))
        return out

    def register_centre_pane(self, template, *, desktop=None):
        """! @brief Add a centre-pane partial (pair with registerMediaMode in JS).
        @param desktop  the panel (add_panel, web=False) the desktop app draws instead."""
        self.centre_panes.append({"template": template,
                                  "module_id": self._current_module})
        self._custom_ui("centre pane", template, desktop)

    def register_app_modal(self, template, *, desktop=None):
        """! @brief Add a modal partial from this module's templates/, rendered into app.html.
        @param desktop  the panel the desktop app draws instead (see register_left_pane)."""
        self.app_modals.append({"template": template,
                                "module_id": self._current_module})
        self._custom_ui("dialog", template, desktop)

    ## @property VIEWER_KINDS  The kinds of file the image viewer shows.
    VIEWER_KINDS = frozenset(("image", "video"))

    def ui_derived(self, kind, e):
        """! @brief What follows from the other declarations, so no module says it twice.
        controls_tabs: `mode_tab`, the tab takes the pane (a left tab claims it, or it is for
        files the image viewer can't show). panels: `web`, false for one a pane, button or
        action names as its desktop= (the page draws its own).
        @return the fields to put over entry `e` of self.ui[kind]."""
        if kind == "controls_tabs":
            claimed = any(t["controls_tab"] == e["id"] for t in self.ui["left_tabs"])
            return {"mode_tab": claimed or bool(e["kinds"]) and not self.VIEWER_KINDS & set(e["kinds"])}
        if kind == "panels":
            return {"web": e["web"] and not any(c["desktop"] == e["id"] for c in self.ui["custom_ui"])}
        return {}

    def _custom_ui(self, kind, name, desktop):
        """! @brief Note UI a module draws itself on the web page, and the panel the desktop
        app draws for it (None: none yet - tests/test_module_ui_kit.py lists those)."""
        self.ui["custom_ui"].append({"kind": kind, "id": str(name), "desktop": desktop,
                                     "module_id": self._current_module})

    def register_search_provider(self, fn, *, feature=None):
        """! @brief Add non-image search results to the gallery.
        @param fn       fn(text, folder, structured) -> [entry], each with its own "kind"
                        and its path in "rel_path" / "filename" / "folder".
        @param feature  the permission the results need at read (e.g. "tab.books"): a
                        user without it gets none of them (default: the module's own
                        feature, see _own_feature). Every entry's path is also checked
                        against the access policies, whatever fn returns.
        """
        feature = self._own_feature(feature)
        self.search_providers.append(fn)
        self._ref_feature(feature, "search provider")
        if feature:
            self.search_provider_features[id(fn)] = feature

    def register_search_type(self, prefix, handler, *, help=None, feature=None, entry=None):
        """! @brief Handle a custom search token.
        @param prefix   token prefix with colon, e.g. "exif:".
        @param handler  fn(token, value) -> (sql_clause, params); ("", []) to ignore.
        @param help     one line for Settings > Info.
        @param feature  the permission searching by it needs at read (default: the module's
                        own feature). For a requester without it the token goes to the
                        handler registered for the prefix before this one, else matches
                        nothing; its help is left out of the catalog.
        @param entry    fn(value, entry) -> bool: whether a search provider's entry (a book, a
                        song) passes the token. Without it the providers are given the token
                        and leave out what they can't judge by it.
        """
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"search type {prefix}")
        if feature:
            inner, prev = handler, self.search_types.get(prefix)

            def handler(tok, value):
                if self.can(feature):
                    return inner(tok, value)
                return prev(tok, value) if prev else ("0", [])
        self.search_types[prefix] = handler
        self.search_entry_tests.pop(prefix, None)
        if entry:
            self.search_entry_tests[prefix] = entry
        self.search_type_features[prefix] = feature
        self.search_help[prefix] = {"help": help or "", "module_id": self._current_module}

    def register_text_match(self, fn):
        """! @brief Match the gallery's free text in a field of this module's own.
        @param fn  fn(text) -> (sql over files, params), or ("", []) for nothing; OR'ed with
                   the file name and description in the free-text clause.
        """
        self.text_matches.append({"fn": fn, "module_id": self._current_module})

    def text_match_clauses(self, text):
        """! @brief Every registered text match for `text`.
        @return ([sql, ...], params) to OR into the free-text clause; a failing matcher
                is logged and skipped."""
        sqls, params = [], []
        for m in self.text_matches:
            try:
                sql, p = m["fn"](text) or ("", [])
            except Exception as e:
                self.logger.error(f"module '{m['module_id']}' text match failed: {e}")
                continue
            if sql:
                sqls.append(f"({sql})")
                params += list(p or [])
        return sqls, params

    def register_review_queue(self, key, where):
        """! @brief A queue in the Review tab: the files matching `where`.
        @param key    the queue's key (`/api/review_list?queue=<key>`; the web page's group
                      is drawn by registerReviewGroup({key, ...}) in the module's JS). A key
                      the core uses itself is replaced by this one.
        @param where  SQL over files (a condition), or (sql, params).
        """
        sql, params = (where, []) if isinstance(where, str) else (where[0], list(where[1] or []))
        self.review_queues[str(key).lower()] = {"where": sql, "params": params,
                                                "module_id": self._current_module}

    def register_sort_key(self, name, expr, *, help=None):
        """! @brief Add a key for the `sort:` search token.
        @param name  the key, lowercase (`sort:name`, `sort:-name` for descending).
        @param expr  SQL ORDER BY expression over files, without parameters, or a
                     callable returning one (None skips it).
        """
        self.sort_keys[name.lower()] = expr
        names = ", ".join(sorted(self.sort_keys))
        self.search_help["sort:"] = {
            "help": f"sort:<key> or sort:-<key> (descending); keys: {names}"
                    + (f" - {help}" if help else ""),
            "module_id": self._current_module}

    def register_left_pane(self, template, *, tab_id=None, label=None, feature=None,
                           pane_id=None, controls_tab=None, group=None, desktop=None):
        """! @brief Add a left-column pane partial and, with `tab_id`, the tab that shows it
        (the page registers it; a module's JS adds behaviour with registerLeftTab({id, onShow})).
        @param feature      permission gating the tab (default tab.<tab_id>, as the page's
                            registerLeftTab does; without a tab, the module's own feature).
        @param pane_id      the pane element's id (default <tab_id>_pane).
        @param controls_tab a controls tab shown only while this tab is active.
        @param group        "tools" puts the tab under the bar's More menu always (training
                            and admin panes); None takes a bar slot while one fits.
        @param desktop      the id of the panel (add_panel) the desktop app
                            draws for this module-drawn pane. Prefer a panel for both front
                            ends (add_panel) over a template; a module that must draw its own
                            web UI still gives the desktop app one."""
        feature = feature or (f"tab.{tab_id}" if tab_id else self._own_feature(None))
        self.left_panes.append({"template": template, "feature": feature, "module_id": self._current_module})
        self._custom_ui("left pane", tab_id or template, desktop)
        self._ref_feature(feature, f"left tab {tab_id}")
        if tab_id:
            self.ui["left_tabs"].append({"id": tab_id, "label": label or tab_id, "feature": feature,
                                         "pane_id": pane_id, "controls_tab": controls_tab,
                                         "group": group, "desktop": desktop,
                                         "module_id": self._current_module})

    def register_controls_pane(self, tab_id, template, *, feature=None, label=None,
                               loader=None, desktop=None, kinds=()):
        """! @brief Add a controls-pane partial, rendered server-side as #controls_pane_<tab_id>,
        and, with `label`, the tab that shows it (the page registers it; a module's JS adds
        behaviour with registerControlsTab({id, onShow})).
        @param template  template in this module's templates/ folder.
        @param feature   data-feature gate on the pane and tab (default: the module's own
                         feature, see _own_feature).
        @param loader    name of a page global whose .load(filename) fills the pane when
                         the tab shows (a module script's editor object).
        @param desktop   the panel the desktop app draws for it (see register_left_pane).
        @param kinds     the kinds of file the tab is for ("audio", "book", "image", ...); none:
                         any. This is the one declaration of it, for every front end: a tab for
                         files the image viewer can't show takes the pane when one opens, as a
                         tab a left tab claims (controls_tab=) does (ui_derived).
        """
        feature = self._own_feature(feature)
        self._custom_ui("controls pane", tab_id, desktop)
        self._ref_feature(feature, f"controls tab {tab_id}")
        self.controls_panes.append({
            "tab_id": tab_id, "template": template, "feature": feature,
            "module_id": self._current_module})
        if label:
            self.ui["controls_tabs"].append({"id": tab_id, "label": label, "feature": feature,
                                             "loader": loader,
                                             "kinds": [str(k) for k in kinds or ()],
                                             "desktop": desktop, "module_id": self._current_module})

    # -- Declared UI ------------------------------------------------------------
    # Widgets a module describes in Python and the core renders (static/module_ui.js):
    # a button in a control area that calls a Python function, a block in a settings
    # pane with a status view and action buttons, a left / controls tab for a
    # server-rendered pane, a badge on gallery tiles. The module ships no JS for
    # these. Each is attributed to the registering module and shown only while it
    # is enabled; the routes they need are created here.

    def _ui_route(self, kind, uid, name, fn, *, feature, level, methods=("POST",)):
        mod = self._current_module or "core"
        rule = f"/api/ui/{mod}/{kind}/{uid}/{name}"

        def view():
            body = dict(request.args) if request.method == "GET" else (request.get_json(silent=True) or {})
            try:
                out = fn(body)
            except Exception as e:  # a failing handler answers, it doesn't 500
                self.logger.error(f"ui {mod} {kind}/{uid}/{name}: {e}")
                return jsonify({"success": False, "error": str(e)})
            if isinstance(out, Response) or (isinstance(out, tuple) and out and isinstance(out[0], Response)):
                return out  # a file to download (send_file), passed through
            if out is None:
                out = {}
            elif isinstance(out, str):
                out = {"message": out}
            out.setdefault("success", True)
            return jsonify(out)
        view.__name__ = f"ui_{kind}_{uid}_{name}".replace("/", "_")
        self.add_route(rule, view, feature=feature, level=level, methods=list(methods))
        return rule

    def add_button(self, area, uid, label, *, url=None, run=None, needs="file", feature=None,
                   level="write", variant="secondary", title=None, confirm=None, on_done=None,
                   busy=None, options=None, web_call=None, opens=None, desktop=None, views=None, tab=None,
                   when=None, kinds=None, ask=None, web=True, body=None):
        """! @brief A button in a control area (`header_tools`, `editor_actions`, `ai_tools`,
        `viewer_toggles`, `gallery_bulk`, `gallery_tools`, `search_tools` (beside the search box), a listing scope's `<arg>_tools`, ...)
        that POSTs to
        `url` (one of the module's routes, usually) or to a route made here for `run`.
        Every front end draws it from this declaration: the web page and the desktop app.
        The body carries `filename` (needs "file"), `filenames` ("selection", with `filename`
        too when the open file is one of them), `folder` (the
        folder the gallery shows: "folder"), the
        listing scope's value under its argument (needs = that argument, see
        register_listing_scope), a file picked on this computer as multipart `file`
        ("upload": the desktop app only, so with web=False) or nothing (None), plus `option` when
        `options` is set. The reply:
        `message` (or `note`) is shown as a toast, `error` as a failure; `query` is put into
        the desktop app's search box and listed (a `gallery_tools` or `search_tools` button gets the box's text
        there as `q`); with on_done
        "apply", `regions`, `description` and `flag` go into the open editor (other
        fields, e.g. `tags`, to the modules listening to `cim:ai-result`); a
        `job` (from run_bulk) is followed to its end; a send_file() response is
        downloaded.
        @param run      fn(body) -> dict | str | None | Response, when no route exists yet.
        @param options  [{"value", "label"}], or fn() -> that list, worked out for each request
                        (the vision LLM's actions): a select next to the button; its value is
                        `option`. An option may carry "kinds": [media kinds] too: it is offered
                        only while the open file is of one of them (Export: mp4 for a video).
        @param when     a field of the open file's metadata (/api/metadata, enrichers
                        included: "pose", "motion", "stack", "pano"): the button shows only
                        while it is set (Remove skeleton, Live, Stack).
        @param kinds    the media kinds ("image", "video", "audio", "book": `media_kind` in
                        /api/metadata) of the open file it works on (Crop: images only);
                        every kind when None.
        @param ask      {"label", "field", "placeholder"?}: ask for one value first; it goes
                        in the body under `field` (the desktop's Tag... on the selection).
        @param web      False: only front ends other than the page draw it (the page has a
                        control of its own for it: the bulk bar's tag box).
        @param body     fixed fields added to the POST body ({"action": id}: one route that
                        serves many buttons, the actions module's).
        @param on_done  "apply" (editor fields), "refile" (reload the open file),
                        "reload" (the gallery), "show_files" (the reply's `files`, gallery
                        entries, replace the gallery listing) or None.
        @param web_call instead of a POST: a call the web page runs to open this module's
                        own web UI (a dialog in its static JS), e.g. "dupesOpen()". Give
                        `desktop` too, or the desktop app can only offer the web app.
                        Prefer url / run / opens: those work everywhere.
        @param confirm  a question asked before running.
        @param busy     the label while running (default: label + "...").
        @param opens    instead of a POST: open the dialog panel with this id (add_panel,
                        place="dialog") in every front end, with what `needs` names
                        (filename / filenames / the scope argument) as the dialog's context.
        @param desktop  with web_call: the dialog panel the desktop app opens instead, or a
                        place="controls" one it brings forward in its right pane. A
                        web_call with url / run instead: the page runs its call, the other
                        front ends post (Live: the page plays the clip over the picture, the
                        desktop app gets the clip to play).
        @param tab      instead of a POST: show that left tab (a register_left_pane tab id or a
                        left panel's id) in every front end (the AI Tooling's Trainer link).
        @param views    gallery views the button shows in ("grid" is the plain gallery;
                        add_gallery_view ids); every view when None. The trash bin's
                        Restore shows in the trash view only.
        @param feature  the permission it needs at `level` (default: the module's own feature,
                        see _own_feature); front ends are not sent it for a requester without.
        @param level    "write" (default) for a button that changes something, "read" for one
                        that only looks (a search, a download); also the level of the route
                        `run=` makes.
        """
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"button {uid}")
        if web_call is not None:
            self._custom_ui("button", uid, desktop)
        if run is not None or (url is None and web_call is None and opens is None and tab is None):
            url = self._ui_route("button", uid, "run", run, feature=feature, level=level)
        if ask is not None and not (isinstance(ask, dict) and ask.get("field") and ask.get("label")):
            raise ValueError(f"button {uid}: ask is {{label, field}}")
        if body is not None and not isinstance(body, dict):
            raise ValueError(f"button {uid}: body is a dict")
        self.ui["buttons"].append({
            "area": area, "id": uid, "label": label, "url": url, "needs": needs,
            "feature": feature, "level": level, "variant": variant, "title": title, "confirm": confirm,
            "on_done": on_done, "busy": busy, "options": options if callable(options) else list(options or []),
            "when": when, "kinds": [str(k) for k in kinds] if kinds else None,
            "ask": dict(ask) if ask else None, "web": bool(web), "web_call": web_call,
            "opens": opens or (desktop if web_call else None), "tab": tab,
            "views": list(views) if views else None, "body": dict(body) if body else None,
            "module_id": self._current_module})

    def add_gallery_view(self, uid, label, list_fn, *, feature=None, title=None, level="read"):
        """! @brief A mode of the gallery's view switcher (beside Grid) whose files come
        from the module: the archive, favorites, the trash bin. The gallery draws them as
        it draws its own listing - tiles, selection, the bulk bar, paging - so a module
        needs no view of its own.
        @param list_fn  fn(args) -> {files, total} (or a Flask reply): args are the
                        listing's own (q, folder, album, recursive) plus `offset` and
                        `limit` for the page asked; files are gallery entries (thumb_url,
                        kind and badge fields as for show_files). "Select all" asks every
                        file: offset 0 and a limit past the end.
        @param title    the switcher entry's tooltip.
        @param feature  the permission it needs at `level` (default: the module's own feature).
        """
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"gallery view {uid}")
        mod = self._current_module or "core"
        url = f"/api/ui/{mod}/view/{uid}/list"

        def view():
            """! @brief The gallery view's listing route (page or all filenames)."""
            args = dict(request.args)
            size = int(self.config.get("page_size") or 200)
            every = args.pop("all", None) not in (None, "", "0")
            try:
                page = max(0, int(args.pop("page", 0) or 0))
            except ValueError:
                page = 0
            args.update(offset=0, limit=10 ** 7) if every else args.update(offset=page * size, limit=size)
            try:
                out = list_fn(args)
            except Exception as e:
                self.logger.error(f"gallery view {mod}/{uid}: {e}")
                return jsonify({"success": False, "error": str(e)})
            if isinstance(out, tuple) or isinstance(out, Response):
                resp = out[0] if isinstance(out, tuple) else out
                if (out[1] if isinstance(out, tuple) and len(out) > 1 else resp.status_code) >= 400:
                    return out
                out = resp.get_json() or {}
            files = out.get("files") or []
            if every:
                return jsonify({"success": True, "filenames": [f["filename"] for f in files]})
            return jsonify({"success": True, "files": files, "total": int(out.get("total") or len(files)),
                            "page": page, "page_size": size})
        view.__name__ = f"ui_view_{mod}_{uid}"
        self.add_route(url, view, feature=feature, level=level, methods=["GET"])
        self.ui["gallery_views"].append({"id": uid, "label": label, "title": title, "url": url,
                                         "feature": feature, "module_id": self._current_module})

    def add_settings_section(self, pane, uid, *, title=None, text=None, status_url=None,
                             status=None, actions=(), poll=None, feature=None, order=100,
                             mount=None, placement="end"):
        """! @brief A block in a settings pane: `text`, a status view and action buttons.
        @param pane        a module tab's id, or a core pane ("storage", "general", ...).
        @param mount       id of an element inside the pane to render into (unhidden);
                           default: appended to the pane.
        @param placement   "end" (after the pane's settings fields) or "top" (buttons and
                           status above the fields, the view's "pre" log below them).
        @param status_url  a GET route of the module whose reply holds the view, either
                           at top level or under "view" (so the route keeps its other
                           fields): any of
                           {"lines": [str], "rows": [{"label", "value", "tone"?}],
                            "list": [{"text", "tone"?}], "table": {"head": [...], "rows": [[...]]},
                            "log": [{"at": epoch, "text"}], "busy": bool, "note": str}
                           (tone: "ok" | "warn" | "danger" | "muted"). Re-read after an
                           action, and every `poll` seconds while `busy`.
        @param status      fn() -> that view, when no route exists yet.
        @param actions     [{"id", "label", "url" (POST) | "run": fn(body), "variant"?,
                            "title"?, "confirm"?, "level"?, "options_from"?}]; the reply's
                            `message` (or `note`) is shown, `error` is a failure;
                            `reconnect`: true (the server is restarting, `boot_id` its
                            old process's) makes every front end wait for it and reload.
                            options_from names a view key holding [{"value", "label"}]: a
                            select next to the button, its value posted as `option`.
                            "newline": true starts a new row of buttons at that action,
                            "lead" is muted text in front of it ("No koboldcpp?").
                           The view may also carry "pre" (a log: text or lines),
                           "pre_height" (CSS height of that log, e.g. "14rem"), "link"
                           ({"url", "label"}, shown at the end of the buttons), "state"
                           (text beside the first row of buttons) and "live": true
                           (re-read every `poll` seconds while the pane is on screen).
        @param feature     gate; defaults to the pane's settings.<pane> permission.
        """
        feature = feature or f"settings.{pane}"
        if status is not None:
            status_url = self._ui_route("section", uid, "status", lambda body: status(),
                                        feature=feature, level="read", methods=("GET",))
        acts = []
        for a in actions:
            url = a.get("url") or self._ui_route("section", uid, "action_" + a["id"], a["run"],
                                                 feature=feature, level=a.get("level", "write"))
            acts.append({k: a.get(k) for k in ("id", "label", "variant", "title", "confirm", "options_from",
                                               "newline", "lead")} | {"url": url, "level": a.get("level", "write")})
        self.ui["sections"].append({
            "pane": pane, "id": uid, "title": title, "text": text, "poll": poll, "order": order,
            "placement": "top" if placement == "top" else "end",
            "feature": feature, "status_url": status_url, "actions": acts, "mount": mount,
            "module_id": self._current_module})

    # -- panels: declared UI made of blocks (modules/ui_kit.py) ----------------
    def add_panel(self, pid, title, *, place, blocks, feature=None, level="read", icon="",
                  order=100, admin_only=False, group="modules", web=True, columns=1, block=False,
                  kinds=()):
        """! @brief A panel every front end draws from this declaration: blocks (text, a status
        view, forms with actions) in a place (left tab, controls tab, Settings tab or pane,
        dialog, or a host such as the web trainer's sub-tabs). See modules/ui_kit.py.
        @param feature  the permission to see it (read) and that its actions need at their level
                        (default: the module's own feature, else settings.<tab> for a panel in
                        a Settings tab).
        @param web      False: only the desktop app draws it. Not needed for a panel something
                        names with desktop=: that says it.
        @param order    sorts panels at one place; below 0 in a Settings pane: at its top
                        (quotas' usage line above the user settings).
        @param columns  2 or 3: the blocks side by side on a wide screen, split evenly in
                        their order (Stats: Jobs beside Server).
        @param block    (place "area:...") drawn whole under its title, a block of the column,
                        rather than one inline row (Smart Tag's analysis); a panel with a form
                        always is.
        @param kinds    (place "controls") the kinds of file the tab is for ("image", "video",
                        "audio", "book", ...), as in register_controls_pane (default: any).
        Callables in the blocks (status(fn), action(run=fn), form(fields_url=fn)) get
        routes under /api/ui/<module>/panel/<id>/..., gated on `feature`.
        """
        where = ui_kit.parse_place(place)
        if columns not in (1, 2, 3):
            raise ValueError(f"panel {pid!r}: columns is 1, 2 or 3")
        if kinds and where["kind"] != "controls":
            raise ValueError(f"panel {pid!r}: kinds= is for a controls tab")
        if any(p["id"] == pid for p in self.ui["panels"]):
            raise ValueError(f"panel {pid!r} is already declared")
        feature = self._own_feature(feature)
        if not feature and where["kind"] == "settings":
            feature = f"settings.{where['arg'] or pid}"
        self._ref_feature(feature, f"panel {pid}")
        out = []
        for i, b in enumerate(blocks or ()):
            out.append(self._panel_block(pid, b, i, feature))
        if where["kind"] == "settings" and not where["arg"]:
            self.add_settings_tab(pid, title, icon=icon, admin_only=admin_only, group=group)
        self.ui["panels"].append({"id": pid, "title": title, "place": place, "where": where,
                                  "blocks": out, "feature": feature, "level": level, "icon": icon,
                                  "order": order, "web": bool(web), "columns": columns, "block": bool(block),
                                  "kinds": [str(k) for k in kinds or ()],
                                  "module_id": self._current_module})
        return pid

    def extend_panel(self, pid, blocks):
        """! @brief Add blocks to another module's panel (gallery-dl's site login in the Fetch
        dialog). They show only while the adding module is on; the panel must be declared
        already (put its module in your MANIFEST "requires")."""
        panel = next((p for p in self.ui["panels"] if p["id"] == pid), None)
        if panel is None:
            raise ValueError(f"extend_panel: no panel {pid!r}")
        n = len(panel["blocks"])
        for i, b in enumerate(blocks or ()):
            blk = self._panel_block(pid, b, n + i, panel["feature"])
            blk["module_id"] = self._current_module
            panel["blocks"].append(blk)

    def _panel_block(self, pid, b, i, feature):
        """! @brief A block as stored: callables become routes of the registering module."""
        b = dict(b)
        kind = b.get("type")
        bid = b.get("id") or f"b{i}"
        b["id"] = bid
        if kind == "status":
            if callable(b["url"]):
                fn = b["url"]
                b["url"] = self._panel_route(pid, f"{bid}/view", lambda body, fn=fn: fn(),
                                             feature=feature, level="read", methods=("GET",))
        elif kind == "form":
            if callable(b.get("fields_url")):
                fn = b["fields_url"]
                b["fields_url"] = self._panel_route(
                    pid, f"{bid}/fields", lambda body, fn=fn: fn(body.get("values") or {}, body.get("changed")),
                    feature=feature, level="read")
            acts = []
            for a in b.get("actions") or ():
                acts.append(self._panel_action(pid, bid, a, feature))
            b["actions"] = acts
        elif kind != "text":
            raise ValueError(f"panel {pid}: unknown block type {kind!r}")
        return b

    def _panel_action(self, pid, bid, a, feature):
        """! @brief Wrap a panel action as a POST route and return its spec."""
        a = dict(a)
        if a.get("run") is not None:
            a["url"] = self._panel_route(pid, f"{bid}/{a['id']}", a["run"], feature=feature,
                                         level=a.get("level", "write"))
        a.pop("run", None)
        return a

    def _panel_route(self, pid, name, fn, *, feature, level, methods=("POST",)):
        """! @brief A route for a panel callable (shares _ui_route's reply handling)."""
        return self._ui_route("panel", pid, name, fn, feature=feature, level=level, methods=methods)

    def add_entry_kind(self, kind, *, label=None, aspect=None, opens="folder", badge=None):
        """! @brief How front ends treat gallery entries of a kind a module lists (search
        provider entries with "kind": "comic"): the tile's shape and what a click does.
        @param aspect  (w, h) of the tile when the entry has no size of its own (books 2:3).
        @param opens   "folder" (open the entry's folder), "viewer" (the file viewer),
                       "web" (the web app; a module reader), "system" (the OS's app) or
                       "select" (nothing to open - a packed archive entry: a click selects it).
        An entry may carry `thumb_url` (a GET route of the module, "/api/...") for its
        tile when /api/thumb has nothing for it.
        @param badge   text drawn on the tile (default: label).
        """
        if opens not in ("folder", "viewer", "web", "system", "select"):
            raise ValueError(f"entry kind {kind}: opens must be folder | viewer | web | system | select")
        self.ui["entry_kinds"].append({"kind": kind, "label": label or kind,
                                       "aspect": list(aspect) if aspect else None, "opens": opens,
                                       "badge": badge if badge is not None else (label or kind),
                                       "module_id": self._current_module})

    def offer_client_service(self, name, feature=None, **spec):
        """! @brief Something a front end may do with this server that a module provides
        (the desktop app pairs for the encrypted link through "device_pairing":
        save_url=, key_url=). Front ends know the service names, never the module.
        @param feature  the permission the service's routes need at read (default: the
                        module's own feature); a requester without it is not offered it."""
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"client service {name}")
        self.ui["client_services"].append({"name": name, **spec, "feature": feature,
                                           "module_id": self._current_module})

    def register_overlay(self, name, provider, *, feature=None, layer=0, label=None, toggle="always"):
        """! @brief Draw over pictures: provider(rel, context) -> [draw item]
        (modules/overlay_kit.py has the item format, the context keys and builders).
        Every front end draws the combined list of all providers; the first provider
        offers front ends the "overlay" client service (the core's /api/overlay).
        @param feature  a requester without read on it gets none of this provider's items
                        (default: the module's own feature).
        @param layer    z-order of its items (lower first) unless an item names its own.
        @param label    what a front end calls the provider's layer when it offers a toggle
                        (translated from the module's locales: overlays.<name>).
        @param toggle   "always": the layer is listed (and so offered a toggle) whenever the
                        requester may read it; "drawn": only while it draws something over
                        the file (the trainer's Validation, which only a validation run
                        covering the file fills)."""
        if toggle not in ("always", "drawn"):
            raise ValueError(f"overlay {name}: toggle must be 'always' or 'drawn'")
        if not callable(provider):
            raise ValueError(f"overlay {name}: provider must be callable")
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"overlay {name}")
        self.overlays[name] = {"fn": provider, "feature": feature, "layer": int(layer),
                               "label": label or name, "module_id": self._current_module,
                               "toggle": toggle}
        if not any(s["name"] == "overlay" for s in self.ui["client_services"]):
            self.ui["client_services"].append({"name": "overlay", "url": "/api/overlay", "items": "items",
                                               "feature": "tab.gallery", "module_id": None})

    def overlay(self, rel, context=None):
        """! @brief The draw list of every overlay provider the requester may read, in
        z-order (layer, then registration, then the provider's own order).
        @return {"items": [item], "providers": [{"name", "label", "layer"}]}: the providers
                whose layer a front end offers a toggle for (a "drawn" one only when it drew)."""
        items, providers = [], []
        for name, p in self.overlays.items():
            if p["feature"] and not self.can(p["feature"]):
                continue
            try:
                got = p["fn"](rel, dict(context or {})) or []
            except Exception as e:  # one failing provider must not blank the others
                self.logger.error(f"overlay {name}: {e}")
                continue
            drawn = [it for it in (overlay_kit.normalize(r, name, p["layer"]) for r in got) if it]
            if drawn or p.get("toggle", "always") == "always":
                label = self.core.t(f"{p['module_id']}.overlays.{name}", p["label"]) if p["module_id"] else p["label"]
                providers.append({"name": name, "label": label, "layer": p["layer"]})
            items.extend(drawn)
        items.sort(key=lambda it: it["layer"])
        return {"items": items, "providers": providers}

    def _overlay_rel(self, filename):
        """! @brief The library path of a request's file, or None when it is missing or hidden."""
        fp = self.safe_path(self.media_dir, filename or "") if filename else None
        if not fp or not os.path.exists(fp):
            return None
        return filename if self.check_path(filename) else None

    def _api_overlay(self, filename):
        """! @brief What every overlay provider draws over a file, from its saved state.
        @return {success, items: [draw item], providers: [{name, label, layer}]}."""
        rel = self._overlay_rel(filename)
        if rel is None:
            return jsonify({"success": False, "error": self.core.t("errors.file_not_found", None)}), 404
        return jsonify({"success": True, **self.overlay(rel)})

    def _api_overlay_live(self):
        """! @brief What every overlay provider draws for the state a viewer holds (unsaved
        edits too); the viewer posts it again when it changes.
        @param filename  the file's rel path (optional).
        @param context   {regions?, active?, pinned?, decisions?, ...}.
        @return {success, items: [draw item], providers: [{name, label, layer}]}."""
        d = request.get_json(silent=True) or {}
        context = d.get("context") or {}
        if not isinstance(context, dict):
            return jsonify({"success": False, "error": self.core.t("errors.expected_an_object", None)}), 400
        return jsonify({"success": True, **self.overlay(self._overlay_rel(d.get("filename")), context)})

    def add_tile_badge(self, field, text, *, title=None, tone="accent", feature=None, when=None):
        """! @brief A badge on every gallery tile whose row has `field` (a file enricher's
        field) truthy, or equal to `when`. `text` may hold {value}.
        @param feature  the permission it needs at read (default: the module's own feature)."""
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"tile badge {field}")
        self.ui["tile_badges"].append({"field": field, "text": text, "title": title,
                                       "tone": tone, "feature": feature, "when": when,
                                       "module_id": self._current_module})

    def add_worker_source(self, name, claim, handle, key_of=None, cost_of=None, priority=6):
        """! @brief Register a thread-manager work source (see thread_manager.register_source).
        @param priority  1-4 pauses everything below it, 5-9 background, 10 only when idle."""
        self.thread_manager.register_source(
            name, claim, handle, key_of=key_of, cost_of=cost_of, priority=priority)

    def add_background_sweep(self, cap_id, pending, run, batch=1, progress=None):
        """! @brief Give a capability's "run in background" switch its work.
        @param pending  fn(db, n) -> up to n rel_paths still lacking this output.
        @param run      fn(rel, abs, handle) computes and stores it; with batch > 1,
                        fn(rels, abs_paths, handle).
        @param progress optional fn(db) -> {"done": int, "total": int} over the library,
                        shown as this capability's bar in Settings > Models.
        A pending fn that takes a `skip` keyword gets the rel_paths that failed this
        session, so it can return the work after them. One that takes an `after`
        keyword gets the last rel_path claimed and returns only work past it
        (`AND rel_path > ? ORDER BY rel_path`); the host wraps to the start once the
        end is reached. Without it every claim re-reads the library from the top past
        everything already done: ~0.5 s per claim at 300k files. A run fn that raises an error
        with a `.failed` list (part of a batch failed) has only those skipped.
        Detect / segment capabilities use the ingest path instead.
        """
        try:
            params = inspect.signature(pending).parameters
        except (TypeError, ValueError):
            params = {}
        takes_skip = "skip" in params
        self._sweep_cursor.pop(cap_id, None)
        self.background_sweeps[cap_id] = {"pending": pending, "run": run,
                                          "batch": max(1, int(batch or 1)),
                                          "takes_skip": takes_skip,
                                          "takes_after": "after" in params,
                                          "progress": progress,
                                          "module_id": self._current_module}

    def sweep_progress(self, max_age=15.0):
        """! @brief Every background sweep's progress: [{cap, enabled, done, total,
        failed, session_done, idle}]. done/total come from the sweep's progress fn
        (cached max_age s: it counts the library, or 60x as long as the count took, so
        a library where it takes a second is counted once a minute, not on every
        poll); without one they are None."""
        now = time.time()
        cache = self.__dict__.setdefault("_sweep_prog_cache", {})
        enabled = set(self.broker.background_capabilities())
        out = []
        for cap, sw in list(self.background_sweeps.items()):
            row = {"cap": cap, "enabled": cap in enabled, "done": None, "total": None,
                   "failed": self.sweep_failed(cap), "session_done": self._sweep_done.get(cap, 0),
                   "idle": self._sweep_idle.get(cap, 0) > now}
            fn = sw.get("progress")
            if fn:
                hit = cache.get(cap)
                if hit and now - hit[0] < max(max_age, hit[2] * 60):
                    row.update(hit[1])
                else:
                    t0 = time.perf_counter()
                    try:
                        got = dict(fn(self.db()) or {})
                    except Exception as e:
                        self.logger.warning(f"background {cap} progress: {e}")
                        got = {}
                    cache[cap] = (now, got, time.perf_counter() - t0)
                    row.update(got)
            out.append(row)
        return out

    def sweep_failed(self, cap_id):
        """! @brief How many files the background sweep of `cap_id` gave up on this
        session (errors are not retried until a restart)."""
        return sum(1 for c, _ in list(self._sweep_skip) if c == cap_id)

    def _sweep_claim(self):
        caps = [c for c in self.broker.background_capabilities() if c in self.background_sweeps]
        if not caps:
            return None
        # A sweep never runs dry: cap it at half the pool so other work still gets slots.
        try:
            cap = max(1, int(self.thread_manager.max_slots()) // 2)
        except Exception:
            cap = 1
        if self._sweep_inflight >= cap:
            return None
        # No new batch while RSS is near the budget: the sources carry no cost_of, so
        # nothing else holds a sweep back from claiming until the process is OOM-killed.
        try:
            if self.thread_manager.under_memory_pressure(SWEEP_MEM_PRESSURE):
                return None
        except Exception:
            pass
        now = time.time()
        for _ in range(len(caps)):
            self._sweep_rr = (self._sweep_rr + 1) % len(caps)
            cap = caps[self._sweep_rr]
            if self._sweep_idle.get(cap, 0) > now:
                continue
            prov = self.broker.provider_for(cap, "bg")
            slot = self.thread_manager.try_acquire_model(prov.key) if prov is not None else ""
            if slot is None:
                continue
            # "" = ungated: a CPU model (or no GPU at all). Only GPU jobs are counted by
            # the thread manager, so a CPU sweep ran max_slots//2 batches at once - 32
            # on a 64-thread host, each holding its decoded batch and a forward pass's
            # activations, each torch op already using every core. Cap it per capability.
            if slot == "" and self._sweep_cpu.get(cap, 0) >= SWEEP_CPU_JOBS:
                continue
            want = self.background_sweeps[cap]["batch"]
            n = max(16, want)
            sw = self.background_sweeps[cap]
            while True:
                try:
                    pend = sw["pending"]
                    kw = {}
                    if sw.get("takes_skip"):
                        # skip files that failed this session in the query itself: a run of
                        # >1000 failures at the head of the order would otherwise hide all
                        # the work behind them and idle the sweep for good
                        kw["skip"] = {r for c, r in list(self._sweep_skip) if c == cap}
                    if sw.get("takes_after"):
                        after = self._sweep_cursor.get(cap, "")
                        rows = list(pend(self.db(), n, after=after, **kw))
                        if len(rows) < n and after:
                            # the end of the library: wrap once for what was passed over
                            # (failed earlier, added since, or still in flight)
                            seen = set(rows)
                            rows += [r for r in pend(self.db(), n, after="", **kw) if r not in seen]
                    else:
                        rows = list(pend(self.db(), n, **kw))
                except Exception as e:
                    self.logger.error(f"background {cap} pending: {e}"); rows = []
                rels, keys = [], []
                for rel in rows:
                    if (cap, rel) in self._sweep_skip:
                        continue
                    key = f"sweep:{cap}:{rel}"
                    if self.thread_manager.try_acquire_key(key):
                        rels.append(rel); keys.append(key)
                        if len(rels) >= want:
                            break
                if sw.get("takes_after"):
                    # read on from here next time (a wrap leaves it at the start again)
                    self._sweep_cursor[cap] = rels[-1] if rels else (rows[-1] if rows else "")
                if rels:
                    self._sweep_inflight += 1
                    cpu = slot == ""
                    if cpu:
                        self._sweep_cpu[cap] = self._sweep_cpu.get(cap, 0) + 1
                    return {"cap": cap, "rel_path": rels[0], "rel_paths": rels,
                            "key": keys[0], "keys": keys, "slot": slot, "cpu": cpu}
                if len(rows) < n or n >= 512:
                    break
                n *= 4
            if slot:
                # a GPU job token: release_key() ignores it, so it leaked one GPU job
                # per empty claim until the sweep could never be admitted again
                self.thread_manager.release_model(slot)
            self._sweep_idle[cap] = now + 60
        return None

    def _sweep_handle(self, job):
        cap = job["cap"]
        rels = job.get("rel_paths") or [job["rel_path"]]
        sweep = self.background_sweeps[cap]
        try:
            fps = [self.safe_path(self.media_dir, r) for r in rels]
            ok = [(r, f) for r, f in zip(rels, fps) if f and os.path.exists(f)]
            for r, f in zip(rels, fps):
                if not (f and os.path.exists(f)):
                    self._sweep_skip.add((cap, r))
            if not ok:
                return
            handle = self.broker.request(cap, "bg")
            if sweep["batch"] > 1:
                sweep["run"]([r for r, _ in ok], [f for _, f in ok], handle)
            else:
                sweep["run"](ok[0][0], ok[0][1], handle)
            n = self._sweep_done[cap] = self._sweep_done.get(cap, 0) + len(ok)
            if n // 25 != (n - len(ok)) // 25:
                self.set_status(f"[bg {cap}] {n} done...")
        except Exception as e:
            # skip failures instead of retrying them every tick; an error carrying
            # .failed (part of a batch) skips just those and counts the rest done
            failed = getattr(e, "failed", None)
            bad = list(failed) if failed is not None else rels
            for r in bad:
                self._sweep_skip.add((cap, r))
            if failed is not None:
                self._sweep_done[cap] = self._sweep_done.get(cap, 0) + max(0, len(rels) - len(bad))
            self.logger.error(f"background {cap} {bad[0] if bad else rels[0]}"
                              f"{' +%d' % (len(bad) - 1) if len(bad) > 1 else ''}: {e}")
        finally:
            self._sweep_inflight = max(0, self._sweep_inflight - 1)
            if job.get("cpu"):
                self._sweep_cpu[cap] = max(0, self._sweep_cpu.get(cap, 0) - 1)
            for k in job.get("keys") or [job["key"]]:
                self.thread_manager.release_key(k)
            if job.get("slot"):
                self.thread_manager.release_model(job["slot"])
            self.thread_manager.wake()

    def _start_sweeps(self):
        if self.background_sweeps:
            self.thread_manager.register_source("background_sweep", self._sweep_claim,
                                                self._sweep_handle, key_of=lambda j: j["key"] + (
                                                    " +%d more" % (len(j["keys"]) - 1) if len(j.get("keys") or ()) > 1 else ""))

    def declare_capability(self, cap_id, *, summary, input, output, label=None,
                           background=False, group=None, media="image", kind="model", hidden=False):
        """! @brief Declare a new capability contract (first declarer owns it).
        Only for capabilities the core doesn't declare already.
        @param group  a Models-tab subsection to list it in ("people"), else the main list.
        @param media  what it runs on: "image", "audio", "video" or "text" (the wording
                      of its "run in the background on every ..." switch).
        @param kind   "model", or "pipeline" for one that runs the other capabilities of
                      its group in order (drawn as the group's head in the Models tab).
        @param hidden kept out of the Models tab: nothing for a user to pick.
        """
        return self.broker.declare(cap_id, summary=summary, input=input,
                                   output=output, owner=self._current_module,
                                   label=label, background=background, group=group,
                                   media=media, kind=kind, hidden=hidden)

    def provide_model(self, cap_id, provider_id, *, label, loader,
                      transform=None, available=None, reason="",
                      cost_mb=0, gpu=False, handles=None, family=None,
                      sizes=None, types=None, settings=None, classes=None,
                      prompted=False, note="", speed="", supports_conf=None,
                      resource=None, concurrency=1):
        """! @brief Register this module's model as a provider of a capability.
        @param loader     fn() -> a callable model handle (cache it in model_registry).
        @param transform  fn(raw, *args) -> the capability's canonical output.
        @param available  fn() -> bool; unavailable providers show greyed out.
        @param handles    fn(model_path) -> bool, for path-parameterised capabilities.
        @param family     picker group label.
        @param sizes      size ids, e.g. ["n", "s", "m"].
        @param types      [{value, label}] variants.
        @param settings   extra provider widgets [{key, label, kind, options?, help?}];
                          each key must be declared with add_config_key.
        @param classes    fn() -> class names, for the background class whitelist.
        @param prompted   the handle takes (img, prompt); never a background pick.
        @param note       one line shown in the picker.
        @param speed      "fast" | "balanced" | "accurate".
        @param supports_conf  the handle accepts conf=0..1.
        @param resource   shared backend name; providers on it share `concurrency` jobs.
        """
        return self.broker.provide(
            cap_id, provider_id, label=label, loader=loader, transform=transform,
            available=available, reason=reason, cost_mb=cost_mb, gpu=gpu,
            handles=handles, family=family, sizes=sizes, types=types,
            settings=settings, classes=classes, prompted=prompted, note=note,
            speed=speed, supports_conf=supports_conf,
            resource=resource, concurrency=concurrency,
            module_id=self._current_module)

    def model_variant(self, cap_id, role=None, provider=None):
        """! @brief The user's picks for a capability: {"size", "type", "background", "classes"}.
        Called by providers inside their loader.
        """
        return self.broker.variant(cap_id, role, provider)

    def request_model(self, cap_id, role="fg", provider=None):
        """! @brief A ready handle for the selected provider of a capability.
        @throws broker.NoProviderError when nothing can serve it.
        """
        return self.broker.request(cap_id, role, provider)

    def register_authenticator(self, fn):
        """! @brief Add a way to authenticate a request besides the session cookie.
        @param fn  fn() -> None (not mine), False (mine, refused) or (user, info);
                   info is stored on g.api_key.
        """
        self.core.authmgr.authenticators.append(fn)
        
    def register_login_check(self, fn):
        """! @brief Add a step between a correct password and the session (a second factor).
        @param fn  fn(user_row, login_data) -> None to allow, or (json_dict, status) to
                   answer the login request instead; a 4xx counts as a failed attempt.
        """
        self.core.authmgr.login_checks.append(fn)

    def register_password_backend(self, name, fn):
        """! @brief Add a place usernames and passwords are checked (a directory).
        The auth "mode" setting picks it by `name` ("both" runs every backend, then
        the local accounts).
        @param fn  fn(username, password) -> the user row (create or refresh it with
                   core.authmgr.upsert_external_user), or None to refuse. Disabled
                   accounts are refused by the core whatever fn returns.
        """
        name = str(name or "").strip().lower()
        if not name or name in ("local", "both") or not name.replace("_", "").isalnum():
            raise ValueError("password backend name: letters, digits and _, not local / both")
        self.core.authmgr.password_backends[name] = fn

    def register_login_provider(self, fn):
        """! @brief Add sign-in buttons to the login page (OIDC / OAuth2 and the like).
        @param fn  fn() -> [{id, label, url}]: the button opens `url`, a route of the
                   module under a public prefix, which runs the flow and ends with
                   core.authmgr.start_session(resp, user_row). Return [] while the
                   provider is not configured.
        """
        self.core.authmgr.login_providers.append(fn)

    def register_access_policy(self, policy):
        """! @brief Add a per-request access policy (all methods optional):

            files_clause(column) -> (clauses, params)   limit file rows
            check_path(rel_path, write) -> bool
            upload_folder(folder, form) -> folder

        A policy may carry methods other modules ask for (the albums module asks every
        policy's albums_clause / album_level / album_info / album_event, see its README).
        The most restrictive answer of all policies wins; outside a request nothing
        is restricted.
        """
        self.access_policies.append(policy)

    def files_clause(self, column="rel_path"):
        clauses, params = [], []
        for pol in self.access_policies:
            fn = getattr(pol, "files_clause", None)
            if fn:
                c, p = fn(column)
                clauses += c; params += p
        return clauses, params

    def check_path(self, rel_path, write=False):
        return all(fn(rel_path, write) for fn in
                   (getattr(pol, "check_path", None) for pol in self.access_policies) if fn)

    def upload_folder(self, folder, form):
        for pol in self.access_policies:
            fn = getattr(pol, "upload_folder", None)
            if fn:
                folder = fn(folder, form)
        return folder

    def upload_context(self):
        """! @brief Who the upload being stored now came from: {"user": username, ...}
        (plus what modules set in g.upload_ctx_extra while the upload was received).
        Valid inside upload handlers (upload.check / upload.stored), in the request and
        in the queue worker alike; {} elsewhere.
        """
        fn = getattr(self.core, "upload_context", None)
        return fn() if fn else {}

    def register_gallery_filter(self, clause):
        """! @brief Hide matching rows from the flat gallery (a SQL condition on files)."""
        self.gallery_filters.append(clause)

    def register_listing_scope(self, arg, clause, *, order=None):
        """! @brief Own the gallery listing's scope argument (the albums module: `album`):
        /api/list, /api/list_all and core.files_where(q, folder, scope) narrow the files to
        clause(value), and a listing without its own sort: token is ordered by order(value).
        While a scope is given, search providers' entries are left out. One module owns it;
        a later registration replaces the earlier one.
        @param arg     the request argument the front ends send (`album=`).
        @param clause  fn(value) -> (sql over files, params).
        @param order   fn(value) -> (ORDER BY sql over files, params); ('', []) = by path.
        """
        self.listing_scope = {"arg": str(arg), "clause": clause, "order": order,
                              "module_id": self._current_module}

    def scope_arg(self):
        """! @brief The request argument of the listing scope, or None while no module owns one."""
        return self.listing_scope["arg"] if self.listing_scope else None

    def scope_clause(self, value):
        """! @brief (sql, params) narrowing a listing to scope `value`. A value nobody owns
        (its module off) matches nothing rather than everything."""
        if not self.listing_scope:
            return "0", []
        return self.listing_scope["clause"](value)

    def scope_order(self, value):
        """! @brief (ORDER BY sql, params) of scope `value`; ('', []) = the default order."""
        fn = self.listing_scope and self.listing_scope.get("order")
        return fn(value) if fn else ("", [])

    def register_library_section(self, section_id, *, label, kinds, per_user=True, sidecars=(),
                                 gallery="files", gallery_default=False):
        """! @brief Declare a library section this module owns: a top-level folder with a
        fixed meaning, `<media>/<section_id>` and, with per_user, every account's
        `<media>/users/<name>/<section_id>`. Its files stay out of the plain gallery
        (one core filter covers every section) and GET /api/sections lists it. Nothing
        is refused: another app's library imports as it is. Inside a section the core
        stores a file of an unknown type (and the declared `sidecars`) as sent, next to
        the item it belongs to, and keeps uploaded names as they are (the layout is the
        name). With the module off, the folder is an ordinary folder.
        @param section_id  the folder name: lower-case letters, digits, underscore.
        @param label       shown in the UI ("Music").
        @param kinds       media kinds the module indexes as its items, e.g. {"audio", "video"}.
        @param sidecars    non-media extensions beside the items (".nfo", ".srt", ".cue").
        @param per_user    also under each user's personal folder.
        @param gallery     "files": a user who shows the section in the gallery sees its
                           files; "module": they see the module's search-provider tiles
                           (tracks, books) and the files stay out either way.
        @param gallery_default  shown in the gallery unless the admin's default or the
                           user's own "Libraries in the gallery" setting says otherwise.
        @return the section record {"id", "label", "kinds", "per_user", "sidecars"}.
        Read it back with host.core.library_section(rel) -> (id, username, inner_rel),
        host.core.section_folders(id) and host.core.section_clause(id, column).
        """
        rec = self.media.register_library_section(section_id, label=label, kinds=kinds,
                                                  per_user=per_user, sidecars=sidecars,
                                                  gallery=gallery, gallery_default=gallery_default)
        rec["module_id"] = self._current_module   # its label's catalog key: <module>.library_sections.<id>
        rec = dict(rec)
        self._refresh_section_filter()
        return rec

    def register_storage(self, path, group, files=None):
        """! @brief Say what a folder this module keeps under the media folder is for. Settings ->
        Storage works out the rest: names, colors and what is in it.
        @param path   the folder, relative to the media folder (".bookcache").
        @param group  "copies" (made for browsers), "originals" (kept from before a change) or
                      "system".
        @param files  for files the storage tiers may move: fn() -> [{"rel", "duration": seconds
                      or None, "slowest": keep on the last tier}]. Delete them with
                      host.core.tiering.safe_remove: a tiered one is a link."""
        import tiering
        tiering.register_storage(path, group, self._current_module, files)

    def _refresh_section_filter(self):
        """! @brief Rebuild the one gallery filter from the registered sections."""
        if self._section_filter in self.gallery_filters:
            self.gallery_filters.remove(self._section_filter)
        self._section_filter = self.media.section_hide_clause("rel_path") or None
        if self._section_filter:
            self.gallery_filters.append(self._section_filter)

    def gallery_clauses(self):
        """! @brief gallery_filters as they apply to the request's user: the sections they
        show in the gallery with gallery="files" are let through (core: gallery_sections_shown)."""
        shown = set()
        if callable(self.gallery_sections_shown):
            try:
                shown = {s for s in (self.gallery_sections_shown() or ())
                         if (self.media.library_sections().get(s) or {}).get("gallery") == "files"}
            except Exception as e:
                self.logger.warning(f"gallery sections: {e}")
        if not shown:
            return list(self.gallery_filters)
        out = [f for f in self.gallery_filters if f != self._section_filter]
        hide = self.media.section_hide_clause("rel_path", shown=shown)
        return out + ([hide] if hide else [])

    def library_sections(self):
        """! @brief {id: {"id", "label", "kinds", "per_user"}} of every registered section."""
        return self.media.library_sections()

    ## @brief What an action's result does in the editor once it ran on the open file.
    ACTION_ON_DONE = ("apply", "refile", "reload", None)

    def register_action(self, uid, label, *, group, file_fn=None, run=None, bulk=None,
                        feature=None, level="write", requires=(), on_done="apply",
                        bulk_on_done="reload", confirm=None, bulk_confirm=None, busy=None,
                        title=None, when=None, web_call=None, bulk_web_call=None, desktop=None,
                        favorite=False, single=True, multi=True, order=100):
        """! @brief An action: something run on the open file or on a selection, offered in
        the actions picker (the editor's Edit tab, the bulk bar, the comic reader) and as a
        one-click button when it is a favorite. The actions module lists and runs every
        action through one route (/api/actions/run); while it is off nothing is offered.
        How it runs, one of:
          file_fn(fp, bgr, meta, params) -> result: the picture decoded for it; the result
              is the editor's ({regions, description, tags, flag, note}, any of them). On
              the open file the editor applies it (saved with its autosave); on a selection
              each file's result is written (regions added, the description appended, tags
              as suggestions, the flag set) in a background job;
          run(body) -> reply / bulk(body) -> reply: the module's own handlers, given the
              body ({filename} or {filenames}); a reply as add_button's (message, error,
              regions..., job, tiles, show_layer). bulk without run: no single run, and the
              other way round; file_fn fills in the side that has no handler;
          web_call / bulk_web_call (and desktop: a dialog panel id): the action opens a
              dialog of its own (the upscaler) instead of running.
        @param uid       unique in the module; the action's id is "<module>.<uid>".
        @param group     what it is about, the picker's first list: "describe", "tags",
                         "boxes", "segment", "ocr", "pose", "flag", "quality", "image",
                         "analysis" or a module's own (labels: actions.groups.<group>).
        @param requires  services that must be present for it to be offered ("llm": the
                         vision LLM module) - only an action that needs one names it.
        @param favorite  a favorite unless the admin's list says otherwise (the buttons
                         that used to sit in the AI tooling).
        @param single / multi  False: not offered on the open file / on a selection.
        @param when      a field of the open file's metadata that must be set (as add_button).
        """
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"action {uid}")
        if on_done not in self.ACTION_ON_DONE or bulk_on_done not in self.ACTION_ON_DONE:
            raise ValueError(f"action {uid}: on_done is one of {self.ACTION_ON_DONE}")
        if not (file_fn or run or bulk or web_call or bulk_web_call):
            raise ValueError(f"action {uid}: give file_fn, run / bulk or web_call")
        for name, fn in (("file_fn", file_fn), ("run", run), ("bulk", bulk)):
            if fn is not None and not callable(fn):
                raise ValueError(f"action {uid}: {name} must be callable")
        mod = self._current_module or "core"
        aid = f"{mod}.{uid}"
        if aid in self.actions:
            raise ValueError(f"action {aid} registered twice")
        self.actions[aid] = {
            "id": aid, "uid": uid, "label": label, "group": str(group), "file_fn": file_fn,
            "run": run, "bulk": bulk, "feature": feature, "level": level,
            "requires": tuple(requires or ()), "on_done": on_done, "bulk_on_done": bulk_on_done,
            "confirm": confirm, "bulk_confirm": bulk_confirm, "busy": busy, "title": title,
            "when": when, "web_call": web_call, "bulk_web_call": bulk_web_call, "desktop": desktop,
            "favorite": bool(favorite), "single": bool(single), "multi": bool(multi),
            "order": int(order), "module_id": self._current_module}
        if web_call is not None or bulk_web_call is not None:
            self._custom_ui("action", uid, desktop)
        return aid

    def register_action_kind(self, kind, label, *, group, file_fn, options=None, value=None,
                             option_label=None, feature=None, level="write", requires=(), on_done="apply",
                             bulk_on_done="reload", defaults=()):
        """! @brief A kind of preset: users make named presets of it in Settings -> Actions
        (a prompt and where its answer goes; posterize with 4 levels; a sepia filter) and
        each preset is an action like any other.
        @param group     as register_action's, or fn(params) -> it (a prompt's target).
        @param file_fn   fn(fp, bgr, meta, params) -> result (as register_action's), params
                         {"option", "value", "name"} from the preset.
        @param options   [[value, label]] the preset's `option` picks from (a prompt's
                         target, a filter), or fn() -> that list; None: no option.
        @param option_label  what the option is ("Filter", "Where the answer goes").
        @param value     {"label", "kind": "text" | "textarea" | "number", "default", "min",
                         "max", "step"}: what the preset's `value` is (a prompt: "textarea";
                         levels: "number"); None: no value.
        @param defaults  [{"id", "name", "option", "value"}]: presets offered once (a user
                         who deletes one does not get it back).
        @param requires  as register_action ("llm" for the prompt kind).
        """
        feature = self._own_feature(feature)
        self._ref_feature(feature, f"action kind {kind}")
        if not callable(file_fn):
            raise ValueError(f"action kind {kind}: file_fn must be callable")
        if kind in self.action_kinds:
            raise ValueError(f"action kind {kind} registered twice")
        self.action_kinds[kind] = {
            "kind": kind, "label": label, "group": group if callable(group) else str(group),
            "file_fn": file_fn,
            "options": options, "option_label": option_label,
            "value": dict(value) if value else None, "feature": feature,
            "level": level, "requires": tuple(requires or ()), "on_done": on_done,
            "bulk_on_done": bulk_on_done, "defaults": [dict(d) for d in defaults or ()],
            "module_id": self._current_module}
        return kind

    def register_ai_actions(self, source, list_fn, run_fn, *, feature=None):
        """! @brief Add actions to the editor's AI picker and the bulk bar (the older API:
        the actions module offers them as actions; new code calls register_action).
        @param source   contributor id, e.g. "vlm".
        @param list_fn  fn() -> [{"id", "label", "target"}]; target is what the
                        action produces (description, regions, flag, ...; "tags" for
                        the tagging module).
        @param run_fn   fn(action_id, fp, bgr, meta) -> {regions, description, flag,
                        note} (any of them), plus the fields a module applies (`tags`:
                        the tagging module, as suggestions).
        @param feature  permission gating these actions (default ai_tooling).
        """
        self.ai_action_groups.append({"source": source, "list": list_fn, "run": run_fn,
                                      "feature": feature, "module_id": self._current_module})

    def register_action_target(self, name, fn):
        """! @brief Add an AI-action target.
        @param fn  fn(fp, bgr, meta, action) -> the regions added, or True.
        """
        self.action_targets[name] = fn

    def register_pipeline_stage(self, name, fn, *, label=None, editor=None):
        """! @brief Add a stage the AI pipeline can run.
        @param name    node type in the pipeline tree.
        @param fn      fn(image_bgr) -> the stage result.
        @param editor  hints for the pipeline editor (has_prompt, has_store, ...).
        A disabled module's stage is simply absent and its nodes do nothing.
        """
        self.pipeline_stages[name] = {
            "fn": fn, "label": label or name,
            "editor": editor or {}, "module_id": self._current_module}
        return name

    def add_table(self, ddl, *, kind=None, check=None):
        """! @brief Declare a table this module owns.
        @param ddl    CREATE TABLE IF NOT EXISTS statement(s).
        @param kind   where its data lives: "cache" (rebuildable / recomputable),
                      "mirrored" (an index of data whose source of truth is the file
                      or sidecar) or "state" (exists only in the DB; kept by the
                      backup module's DB copies). A table holding both mirrored and
                      DB-only rows is "state". Every table in `ddl` gets this kind.
                      Omitted or unknown: a warning is logged and it counts as "state".
        @param check  fn(db) run once at startup to repair a cache table that drifted
                      from its source of truth.
        """
        module_id = self._current_module or "core"
        if kind not in TABLE_KINDS:
            names = ", ".join(table_names(ddl)) or "?"
            self.logger.warning(
                f"module '{module_id}' add_table({names}) without a valid kind "
                f"({kind!r}); treated as \"state\"")
            kind = "state"
        self.db_tables.append({"ddl": ddl, "check": check, "kind": kind,
                               "module_id": module_id})

    def declare_table(self, name, kind, module_id="core"):
        """! @brief Record the kind of a table created outside add_table (the core schema).
        @param kind  "cache" | "mirrored" | "state" (anything else counts as "state").
        """
        self.declared_tables[name] = {"kind": kind if kind in TABLE_KINDS else "state",
                                      "module_id": module_id}

    def table_kinds(self):
        """! @brief Every known table and where its data lives.
        @return {table_name: {"kind", "module_id"}}: core tables and every table
                parsed from an add_table DDL.
        """
        out = {n: dict(v) for n, v in self.declared_tables.items()}
        for t in self.db_tables:
            for name in table_names(t["ddl"]):
                out[name] = {"kind": t.get("kind") or "state", "module_id": t["module_id"]}
        return out

    def register_file_enricher(self, fn):
        """! @brief Add per-file fields to gallery / list rows.
        @param fn  fn(db, rel_paths) -> {rel_path: {field: value}}; one query per call.
        """
        self.file_enrichers.append({"fn": fn, "module_id": self._current_module})

    def enrich_file_rows(self, db, rows, path_key="filename"):
        """! @brief Merge every enricher's fields into `rows` (in place).
        @param path_key  the row key holding the rel_path.
        @return rows.
        """
        if not rows or not self.file_enrichers:
            return rows
        paths = [r.get(path_key) for r in rows if r.get(path_key)]
        for e in self.file_enrichers:
            try:
                extra = e["fn"](db, paths) or {}
            except Exception as ex:
                self.logger.error(
                    f"module '{e['module_id']}' file enricher failed: {ex}")
                continue
            for r in rows:
                add = extra.get(r.get(path_key))
                if add:
                    r.update(add)
        return rows

    def on_startup(self, fn):
        """! @brief Run fn() once after the server is up (not at import time)."""
        self.startup_hooks.append(fn)

    def register_media_type(self, kind, **spec):
        """! @brief Register a new file kind (extensions, mime, flags) with the media registry."""
        return self.media.register_media_type(kind, **spec)

    def extend_media_type(self, kind, **spec):
        """! @brief Add extensions or mime types to a kind another module owns."""
        return self.media.extend_media_type(kind, **spec)

    def add_public_prefix(self, prefix):
        """! @brief Let a URL prefix through the login gate (machine-to-machine calls,
        or a page a visitor opens from a link). `/api/<module>/.../` or one short
        top-level segment such as `/s/`. Routes under it must check their own
        credential on every request.
        """
        return self.core.auth.add_public_prefix(prefix)

    def current_user(self):
        """! @brief The signed-in username, or ''."""
        from_g = getattr(self.core, "current_user", None)
        return from_g() if from_g else ""

    def is_admin(self, username=None):
        """! @brief Admin check, the one every module uses.
        @param username  None: the requester (True outside a request - a worker - and
                         while auth is off, where every request is the anonymous admin);
                         a name: that account ('' and 'anonymous' are the auth-off admin).
        """
        if username is None:
            if not has_request_context():
                return True
            u = g.get("user")
            return u is None or bool(u.get("is_admin"))
        if username in ("", "anonymous"):
            return True
        try:
            row = self.core.authmgr.get_user(username)
        except Exception as e:  # an unreadable auth table: nobody is an admin by name
            self.logger.error(f"is_admin({username!r}): {e}")
            return False
        return bool(row and row["is_admin"])

    def on(self, event, fn):
        """! @brief Subscribe fn(**kw) to a core event, e.g. library.reconcile,
        library.sync(direction, rel_paths),
        upload.duplicate_check(sha, filename), upload.stored(rel_path, filename),
        file.renamed(old_rel, new_rel), file.deleted(rel_path),
        file.metadata_changed(rel_path, abs_path, fields).
        """
        self.event_hooks.setdefault(event, []).append(fn)

    def emit(self, event, **kw):
        """! @brief Call every subscriber of `event`; a failing one is logged and skipped.
        @return the non-None results.
        """
        out = []
        for fn in self.event_hooks.get(event, []):
            try:
                r = fn(**kw)
            except Exception as e:
                self.logger.error(f"event {event} handler failed: {e}")
                continue
            if r is not None:
                out.append(r)
        return out

    def run_startup_hooks(self):
        for fn in self.startup_hooks:
            try:
                fn()
            except Exception as e:
                self.logger.error(f"module startup hook failed: {e}")
        self._start_sweeps()

    def apply_db_tables(self, db):
        """! @brief Create module tables and run their checks; failures are logged, never raised."""
        for t in self.db_tables:
            try:
                db.executescript(t["ddl"])
                db.commit()
            except Exception as e:
                self.logger.error(
                    f"module '{t['module_id']}' add_table failed: {e}")
                continue
            if t["check"]:
                try:
                    t["check"](db)
                except Exception as e:
                    self.logger.error(
                        f"module '{t['module_id']}' table check failed: {e}")


class FeatureDenied(PermissionError):
    """! @brief A feature action the requester may not run (or this machine can't)."""

    def __init__(self, feature, level, reason=None):
        """! @brief Remember what was denied and why."""
        self.feature, self.level, self.reason = feature, level, reason
        super().__init__(reason or f"{level} on {feature!r} not permitted")


class _FeatureAPI:
    """! @brief A feature's actions as methods; each call goes through Host.call_feature."""

    def __init__(self, host, key):
        """! @brief The actions of feature `key` on `host`."""
        self._host, self._key = host, key

    def __getattr__(self, action):
        """! @brief The action as a callable that goes through call_feature."""
        if action.startswith("_") or action not in self._host.feature_actions.get(self._key, {}):
            raise AttributeError(f"feature {self._key!r} has no action {action!r}")
        return functools.partial(self._host.call_feature, self._key, action)

    def __dir__(self):
        """! @brief The feature's action names."""
        return sorted(self._host.feature_actions.get(self._key, {}))