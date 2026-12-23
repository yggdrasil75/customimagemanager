import ldap3

MANIFEST = {
    "id":          "ldap",
    "name":        "LDAP / Active Directory sign-in",
    "version":     "1.0.1",
    "description": "Sign in with LDAP / AD accounts (auth mode ldap or both); directory groups map onto local groups.",
    "core":        False,
    "requires":    ["auth"],
    "pip":         ["ldap3"],
    "pip_optional": ["cryptography"],
    "assets":      [],
    "default_enabled": False,
}

SOURCE = "ldap"
TAB = "ldap"
## @brief The group account field holding the directory group DN.
GROUP_FIELD = "ldap_dn"


def _text(v):
    """! @brief A trimmed string."""
    return str(v or "").strip()


## @brief (key, old auth.ldap key, default, validator, label, kind, help) for every setting.
SETTINGS = [
    ("ldap_server", "server", "", _text, "Server", "text",
     "ldap://dc.example.com or ldaps://dc.example.com:636"),
    ("ldap_use_ssl", "use_ssl", False, bool, "Use SSL (ldaps)", "toggle", ""),
    ("ldap_start_tls", "start_tls", True, bool, "StartTLS before binding", "toggle", ""),
    ("ldap_base_dn", "base_dn", "", _text, "Base DN", "text", "Where users are searched, e.g. DC=example,DC=com"),
    ("ldap_user_dn_template", "user_dn_template", "", _text, "User DN template", "text",
     "Bind as the user directly, e.g. uid={username},ou=people,dc=example,dc=com. "
     "Empty: search with the service account below."),
    ("ldap_bind_dn", "bind_dn", "", _text, "Service account DN", "text", ""),
    ("ldap_bind_password", "bind_password", "", lambda v: str(v or ""), "Service account password", "text", ""),
    ("ldap_user_search_filter", "user_search_filter", "(&(objectClass=user)(sAMAccountName={username}))",
     lambda v: _text(v) or "(&(objectClass=user)(sAMAccountName={username}))", "User search filter", "text",
     "{username} is replaced by the escaped username."),
    ("ldap_attr_email", "attr_email", "mail", _text, "Email attribute", "text", ""),
    ("ldap_attr_display_name", "attr_display_name", "displayName", _text, "Display name attribute", "text", ""),
    ("ldap_member_attr", "member_attr", "memberOf", _text, "Group membership attribute", "text", ""),
    ("ldap_admin_group_dn", "admin_group_dn", "", _text, "Admin group DN", "text",
     "Members are admins and others are not; empty leaves the admin flag to Settings > Users."),
]


def settings(config):
    """! @brief The directory settings as a dict keyed without the ldap_ prefix."""
    return {key[len("ldap_"):]: config.get(key, default) for key, _old, default, *_ in SETTINGS}


def attr(entry, name):
    """! @brief The first value of an entry attribute, or None."""
    if not name:
        return None
    try:
        v = entry[name].value
        if isinstance(v, list):
            return v[0] if v else None
        return v
    except Exception:
        return None


def attr_list(entry, name):
    """! @brief Every value of an entry attribute as a list."""
    if not name:
        return []
    try:
        v = entry[name].value
        if v is None:
            return []
        return v if isinstance(v, list) else [v]
    except Exception:
        return []


def autobind(c):
    """! @brief The ldap3 auto_bind mode for the StartTLS setting."""
    return ldap3.AUTO_BIND_TLS_BEFORE_BIND if c.get("start_tls") else ldap3.AUTO_BIND_NO_TLS


def wanted_attrs(c):
    """! @brief The attributes a user lookup reads."""
    return [a for a in (c.get("attr_email"), c.get("attr_display_name"), c.get("member_attr")) if a]


def lookup(conn, c, username):
    """! @brief {dn, display_name, email, member_of} of the user on a bound connection, or None."""
    try:
        filt = c["user_search_filter"].format(
            username=ldap3.utils.conv.escape_filter_chars(username))
        conn.search(c["base_dn"], filt, attributes=wanted_attrs(c))
        if not conn.entries:
            return None
        e = conn.entries[0]
        return {"dn": e.entry_dn,
                "display_name": attr(e, c.get("attr_display_name")),
                "email": attr(e, c.get("attr_email")),
                "member_of": attr_list(e, c.get("member_attr"))}
    except Exception:
        return None


def server_of(c):
    """! @brief The ldap3 Server for the settings."""
    return ldap3.Server(c["server"], use_ssl=bool(c.get("use_ssl")), get_info=ldap3.NONE,
                        connect_timeout=5)       # a directory that is down must not hang every sign-in


def check(c, username, password, log):
    """! @brief Bind as the user. The core has already limited `username` to
    [\\w.@+-]; the search filter escapes it as well.
    @return {display_name, email, member_of}, or None when refused.
    """
    if not password:  # an empty password is an anonymous bind on many servers
        return None
    if not c.get("server") or not c.get("base_dn"):
        log.error("ldap: sign-in asked for but the server or base DN is not set")
        return None
    server = server_of(c)

    if c.get("user_dn_template"):
        try:
            conn = ldap3.Connection(server, user=c["user_dn_template"].format(username=username),
                                    password=password, auto_bind=autobind(c))
        except Exception as e:
            log.info(f"ldap direct bind failed for {username}: {e}")
            return None
        info = lookup(conn, c, username) or {}
        conn.unbind()
        return {"display_name": info.get("display_name"), "email": info.get("email"),
                "member_of": info.get("member_of") or []}

    if not c.get("bind_dn"):
        log.error("ldap: need either a user DN template or a service account")
        return None
    try:
        svc = ldap3.Connection(server, user=c["bind_dn"], password=c.get("bind_password"),
                               auto_bind=autobind(c))
    except Exception as e:
        log.error(f"ldap service bind failed: {e}")
        return None
    info = lookup(svc, c, username)
    svc.unbind()
    if not info:
        log.info(f"ldap: user {username} not found")
        return None
    try:
        ldap3.Connection(server, user=info["dn"], password=password, auto_bind=autobind(c)).unbind()
    except Exception as e:
        log.info(f"ldap user bind failed for {username}: {e}")
        return None
    return info


def old_group_dns(db):
    """! @brief {group id: DN} from the auth_groups.ldap_dn column of earlier versions
    (read only; empty when the column was never made)."""
    cols = {r[1] for r in db.execute("PRAGMA table_info(auth_groups)")}
    if "ldap_dn" not in cols:
        return {}
    return {r["id"]: r["ldap_dn"].strip() for r in db.execute(
        "SELECT id, ldap_dn FROM auth_groups WHERE ldap_dn IS NOT NULL AND ldap_dn<>''")}


def migrate_group_dns(db, authmgr):
    """! @brief Move DNs from the old column into the group's account field, once (a
    group that already has the field keeps it). Written through the auth core.
    @return how many groups changed.
    """
    have = {g["id"]: g for g in authmgr.list_groups()}
    moved = 0
    for gid, dn in old_group_dns(db).items():
        g = have.get(gid)
        if g is not None and not (g.get("extra") or {}).get(GROUP_FIELD):
            authmgr.update_group(gid, extra={GROUP_FIELD: dn})
            moved += 1
    return moved


def migrate_settings(host):
    """! @brief Settings an earlier version kept under auth.ldap become this module's,
    once: copied where the setting is still at its default, then auth.ldap is removed.
    @return the keys copied.
    """
    auth_cfg = host.config.get("auth")
    old = auth_cfg.get("ldap") if isinstance(auth_cfg, dict) else None
    if not isinstance(old, dict):
        return []
    copied = []
    for key, old_key, default, *_ in SETTINGS:
        now = host.config.get(key, default)
        if old_key in old and old[old_key] not in (None, "") and now == default and old[old_key] != now:
            host.set_config(key, old[old_key], save=False)
            copied.append(key)
    host.set_config("auth", {k: v for k, v in auth_cfg.items() if k != "ldap"}, save=False)
    host.save_config()
    return copied


def register(host):
    """! @brief Settings, the password backend, the group DN field and the service."""
    authmgr, log, cfg = host.core.authmgr, host.logger, host.config

    def tr(key, **params):
        """! @brief This module's text `key` ("ldap.<key>" in locales/) in the request's language."""
        return host.core.t("ldap." + key, None, **params)

    host.add_settings_tab(TAB, "LDAP", icon="", admin_only=True, group="server")
    for key, _old, default, validate, label, kind, help_ in SETTINGS:
        host.add_config_key(key, default=default, validate=validate, tab=TAB, secret=key == "ldap_bind_password")
        host.add_settings_field(key=key, label=label, kind=kind, pane=TAB, help=help_ or None)
    host.add_account_field(GROUP_FIELD, "LDAP group DN", kind="text", scopes=("group",),
                           help="Members of this LDAP / AD group join it at sign-in")

    def startup():
        """! @brief The one-time moves from earlier versions: settings, then group DNs."""
        try:
            copied = migrate_settings(host)
            if copied:
                log.info(f"ldap: moved {len(copied)} setting(s) from auth.ldap to Settings > LDAP")
        except Exception as e:
            log.error(f"ldap: settings migration failed: {e}")
        try:
            n = migrate_group_dns(host.db(), authmgr)
            if n:
                log.info(f"ldap: moved {n} group DN(s) into the group field")
        except Exception as e:
            log.error(f"ldap: group DN migration failed: {e}")

    host.on_startup(startup)

    def in_use():
        """! @brief The auth mode sends passwords here and a directory is set."""
        c = settings(cfg)
        mode = (authmgr.cfg().get("mode") or "local")
        return bool(authmgr.enabled() and mode in (SOURCE, "both") and c["server"] and c["base_dn"])

    host.provide_service("ldap", {"settings": lambda: settings(cfg), "active": in_use})

    def backend(username, password):
        """! @brief The password backend: bind, then create / refresh the account."""
        c = settings(cfg)
        info = check(c, username, password, log)
        if info is None:
            return None
        member_of = info.get("member_of") or []
        admin_dn = (c.get("admin_group_dn") or "").strip().lower()
        is_admin = any(admin_dn == str(d or "").strip().lower() for d in member_of) if admin_dn else None
        u = authmgr.upsert_external_user(username, SOURCE, info.get("display_name") or username,
                                         info.get("email"), is_admin=is_admin)
        try:
            authmgr.sync_external_groups(u["id"], SOURCE, authmgr.group_ids_matching(GROUP_FIELD, member_of))
        except Exception as e:  # a group sync problem never blocks the sign-in
            log.error(f"ldap group sync for {username} failed: {e}")
        return authmgr.get_user(username)

    host.register_password_backend(SOURCE, backend)

    # -- the settings tab: is it in use, and does the directory answer -----------
    def view():
        """! @brief The status rows at the top of Settings > LDAP."""
        mode = authmgr.cfg().get("mode") or "local"
        on = in_use()
        return {"rows": [
            {"label": tr("ui.mode"), "value": mode},
            {"label": tr("ui.status"), "value": tr("ui.in_use") if on else tr("ui.not_in_use"),
             "tone": "ok" if on else "muted"}]}

    def test(_body):
        """! @brief Bind with the saved settings (the service account when there is one)."""
        c = settings(cfg)
        if not c["server"] or not c["base_dn"]:
            return {"success": False, "error": tr("msg.not_set")}
        if not c["bind_dn"]:
            return {"message": tr("msg.no_service_account")}
        try:
            ldap3.Connection(server_of(c), user=c["bind_dn"], password=c["bind_password"],
                             auto_bind=autobind(c)).unbind()
        except Exception as e:
            return {"success": False, "error": tr("msg.bind_failed", error=str(e))}
        return {"message": tr("msg.bind_ok")}

    host.add_settings_section(TAB, "status", title="Directory", status=view, placement="top",
                              text="Password sign-in goes to LDAP when auth.mode in app_config.json is "
                                   "ldap (directory only) or both (directory, then local accounts).",
                              actions=[{"id": "test", "label": "Test connection", "run": test,
                                        "title": "Bind with the saved service account (save first)"}])