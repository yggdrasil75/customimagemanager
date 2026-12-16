"""! @file
@brief Layout: Simple.

The timeline (with the albums across the top) is the whole screen. Clicking a
picture opens it full screen with the people in it, a Meta button for the
description / tags / albums, and prev / next (buttons or arrow keys). The
default layout for viewer accounts.

This module also ships the shared full-screen viewer (simple_viewer.js,
window.CIMSimpleViewer) that the Intermediate layout reuses; this layout
activates it in "simple" meta mode (theme_simple.js).
"""

MANIFEST = {
    "id":          "simple_theme",
    "name":        "Layout: Simple",
    "version":     "1.2.0",
    "description": "Timeline and albums fill the screen; pictures open full screen.",
    "core":        False,
    "requires":    ["theming", "timeline"],
    "after":       ["albums", "tagging"],
    "pip":         [],
    "assets":      ["simple_viewer.js", "simple_viewer.css", "theme_simple.js", "theme_simple.css"],
}


def register(host):
    """! @brief Register the Simple layout with the theming module (skipped while it is off)."""
    theming = host.get_service("theming")
    if theming is None:
        return
    theming.register("layout", "simple", "Simple",
                     description="Timeline and albums fill the screen; pictures open full screen "
                                 "with people, Meta and prev / next.",
                     roles=["viewer"],
                     # theme_simple.css / .js, for the desktop app
                     desktop={"columns": "gallery", "meta": "editor", "scale": 1.15,
                              "left_tabs": ["gallery", "books"],
                              "hide": ["search_box", "folder", "upload", "bulk_bar", "view_switch",
                                       "region_toggles", "review", "more"]})
    host.add_asset("simple_viewer.js")
    host.add_asset("simple_viewer.css", kind="css")
    host.add_asset("theme_simple.js")
    host.add_asset("theme_simple.css", kind="css")