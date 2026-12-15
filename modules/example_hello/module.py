"""! @file
@brief Example module: "hello".
======================================================================
A complete, self-contained reference plugin. Copy this folder, rename it,
edit the MANIFEST id, and you have a new module. It demonstrates every
integration point the Host offers in v1:

  * a manifest the loader reads,
  * an HTTP route added via host.add_route,
  * a background worker source via host.add_worker_source (commented
    example - uncomment to see it in /api/workers),
  * a front-end asset injected into the page via host.add_asset,
  * a settings tab declared via host.add_settings_tab,
  * a startup hook via host.on_startup.

This module is NON-CORE, so it appears in Settings > Modules with a real
on/off toggle. Disable it, restart, and its route / tab / asset all vanish
- which is the actual proof that the system loads and unloads modules,
rather than just relabelling imports.
"""

from flask import jsonify

# -- the contract the loader reads -------------------------------------------
MANIFEST = {
    "id":          "example_hello",
    "name":        "Hello (example)",
    "version":     "1.0.1",
    "description": "Reference plugin. Adds /api/hello, a Modules-demo settings "
                   "tab, and a front-end asset. Safe to disable or delete.",
    "core":        False,          # can be toggled off in Settings > Modules
    "requires":    [],             # e.g. ["metadata"] to load after metadata
    "pip":         [],             # e.g. ["requests"] - advisory dep check
}


def register(host):
    """! @brief Called once at startup if this module is enabled.

    `host` is the application's stable API surface (see modules/host.py).
    Everything this function touches is additive: it never modifies core
    behaviour, only extends it.
    """

    ## @brief 1) An HTTP route. Endpoint is auto-namespaced (module_example_hello_*)
    #    so it can't collide with a core view of the same name.
    def hello():
        # Read core config through the host - no importing manager internals.
        page_size = host.config.get("page_size")
        return jsonify({
            "ok": True,
            "module": MANIFEST["id"],
            "version": MANIFEST["version"],
            "message": "Hello from a pluggable module.",
            "page_size_seen_from_module": page_size,
            # what the declared settings block (3) shows: see add_settings_section in host.py
            "view": {"rows": [{"label": "Module", "value": MANIFEST["id"] + " " + MANIFEST["version"]},
                              {"label": "Page size", "value": page_size}]},
        })

    # 2) A settings tab. The core renders the button and an empty pane. It registers
    #    the permission settings.example_hello, which the route and the block below
    #    gate on: every route a UI element calls checks the permission that shows it.
    host.add_settings_tab("example_hello", "Hello", admin_only=False)
    host.add_route("/api/hello", hello, methods=["GET", "POST"], feature="settings.example_hello")

    # 3) Declared UI: a block in that pane with a status view and a button, all
    #    described here and rendered by the core (static/module_ui.js), so the
    #    module ships no JavaScript. A module that needs its own page code still
    #    can: put it in static/ and host.add_asset("mine.js").
    host.add_settings_section("example_hello", "demo", status_url="/api/hello",
                              text="This block is declared in modules/example_hello/module.py.",
                              actions=[{"id": "ping", "label": "Ping /api/hello", "url": "/api/hello", "variant": "primary",
                                        "level": "read"}])

    ## @brief 4) A startup hook - runs after the server is set up, not at import time.
    def _greet():
        host.logger.info("example_hello module is live")
    host.on_startup(_greet)

    # 5) (Optional) a background worker source. Uncomment to register a no-op
    #    source that shows up in /api/workers. Left off by default so the
    #    example stays quiet.
    #
    # def _claim():           return None      # nothing to do
    # def _handle(job):       pass
    # host.add_worker_source("example_hello", _claim, _handle)

    host.logger.info("example_hello.register() complete")