# Desktop app

The web page's layout in a native window (DearPyGui), onto a customimagemanager
server. It is a front end only: the library, metadata, models and modules all
stay in the server, and the window talks to the same HTTP API the page uses.

```
./run_desktop.sh                          # Windows: run_desktop.bat
./run_desktop.sh --url http://nas:8000    # a server on another machine
./run_desktop.sh --keep-server            # leave the local server running after closing
./run_desktop.sh --api-key cim_...        # sign in with a key (Settings > API keys)
```

`run_desktop.sh` installs `requirements-desktop.txt` (dearpygui) the first time.
The portable release has it installed already (packaging/README.md).

## The automatic server

On start the app looks for a server at the URL (default: the last one used, else
`http://127.0.0.1:8000`):

- one answers: the app attaches to it and leaves it alone when it closes;
- none answers and the URL is this machine: the app starts one the way `run.sh`
  does (module dep check, stale native build check, `manager.py --host 127.0.0.1
  --port N`), with the install's venv or the portable release's own Python. It
  waits as long as that server runs, showing the last line of its log: a big
  library on a slow disk can take minutes to re-index before the server answers.
  Only the server exiting ends the wait. It stops the server when the window
  closes (Server > Keep the local server running on exit, or `--keep-server`).
  The output goes to `logs/desktop_server.log` (Server > Server log);
- the URL is another machine: the app only connects.

A fresh install has no accounts: the sign-in window says so, and the name and
password entered become the first admin, as on the web login page.

### Saved servers

Every server signed in to is listed in the sign-in window and under Server > Saved servers.
With "Stay signed in on this computer" on (the default), picking one resumes its session: no
password, no second factor, until the session ends on the server (`session_days`, 14 by
default) or File > Sign out ends it. The last server's is resumed at start too, and closing
the window leaves the session open. The list is `servers.json` beside `config.json`
(`saved.py`), readable by this user only: it holds the session token a browser would keep as
a cookie, never a password or an API key (a server used with a key asks for it again). A
token goes only to the server it came from, over the encrypted link only to the same server
key. Each paired server has its own pairing: the first in `link.json`, the others in
`link-<hash>.json`.

## The window

The same three columns as the web page, resized by dragging the bars between them:

- **Left** (`gallery.py`, templates/partials/left_pane.html): the header, the
  left tabs (Gallery, the modules' tabs in their load order, then Review with its
  count; "tools" tabs under More) and the gallery.
  - Folder breadcrumb with the folder tree and "Include subfolders". A folder
    with no files of its own shows its subfolders' files.
  - Folder view (View > Folder view, or the folder popup; off by default): the open
    folder's subfolders as tiles before its own files, ".." first. One click selects a
    folder (its controls take the right pane), two open it. Dragging a file, the selection
    or a folder onto a folder tile or a breadcrumb moves it there (a file opens when the
    button is let go, not on the press). A search looks through the open folder and below.
    Folders come from the library's files, so an empty one is not listed.
  - Search, with the quick filters. Every search of the page works here, and what its search
    box offers besides typing is in the toolbar: "Search by image" (a picture from this
    computer), "Rank / filter" (a semantic search as sem: or about:) and "Filter and sort"
    (a form that writes the search).
  - The bulk bar for the selection (delete, the modules' bulk buttons),
    upload, and select all.
  - A masonry grid that keeps each picture's shape. It loads page after page as
    you scroll (no 200-per-page stop) and keeps only what is near the screen in
    memory. Click opens, Ctrl+click toggles, Shift+click extends.
- **Centre** (`viewer.py`, _viewer_macro.html): the open file fitted to the pane
  with its region boxes. Click a box to edit it, toggle the boxes, use the
  modules' viewer buttons. Video plays in the system player.
- **Right** (`controls.py`, controls_pane.html), in three parts:
  - the top, for every kind of file and on every tab: the file's actions, the flag
    banner, the modules' strips of the file (`editor_fields`: tags, albums, quality),
    the description (saved a moment after the last edit) and the fields after it. Anything
    else that changes the file waits for that save (`controls.flush()`), and a file's fields
    take no typing until its metadata is in (`controls.ready()`);
  - the controls tabs. The Edit tab: the edit tools (`edit_tools`), the regions
    (rename, confirm, delete, region tags and description), then the Actions - the
    user's favorite actions as one-click buttons and the picker (group, action, Run, a
    star to keep it), from the actions module (`actions_ui.py`), and the modules' own
    controls of that place (`ai_tools`);
  - a status footer. Sync is in Settings > Storage.
  - Location (the meta_editor module's panel) is a tab here: it follows the open file, and
    the bulk bar's Location... shows it for the selection.
  - While a folder is selected, its controls in place of all that: Open, Move, Rename,
    Select its files (for the bulk bar), Move the selected files here, and the modules'
    buttons that need a folder.
  The other tabs show as the page shows them: a mode tab (one a left tab claims, or for files the viewer can't show) only while
  the left tab that claims it is active or the open file is of one of its `kinds`, and
  then without the tabs made for other kinds; a panel with `kinds` (EXIF, IPTC, XMP: image and
  video) only for a file of those (`schema.controls_tab_shown`).

## The look

`theme.py` reads `GET /api/theme`: the palette's ramps colour the window and the declared
buttons (`cim-btn-<variant>`: primary, secondary, tertiary, ok, warn, danger, neutral),
the light scheme inverts the page colours as `gen_palette_light.py` does (button fills stay
dark, as on the page), and the layout's desktop spec (`theming.register(..., desktop=)`,
modules/theming/module.py `DESKTOP_KEYS`) says what the layout's CSS and script do on the
page: `columns: "gallery"` (Simple, Intermediate) fills the window with the gallery and
opens a file over it with Back and Meta; `left_tabs`, `hide`, `meta` and `scale` do the rest.

Texts come from the server's locales (`GET /api/i18n`, read with the declared UI after
signing in; `schema.t(key, english)`), with the page's keys, so the window follows the
user's language. Labels built before the strings arrive register with `app.label(item,
key, english)` and are re-applied after each read. The sign-in window is still English.

Keys, as on the page: Left / Right / Home / End move through the gallery (past
the last loaded file the next page loads), Delete deletes the selection or the
open file, Escape clears the selection, F5 reloads.

## How modules show up here

The window knows no module. Everything a module shows is declared in Python and
arrives as data from /api/modules and /api/module_ui; this app only knows how to
draw each kind of declaration:

| declared with | appears in |
|---|---|
| `host.add_settings_field` / `add_settings_tab` | Settings, on the tab's page (pane `"module"`: a page per module) |
| `host.add_user_setting` | Settings > User settings |
| `host.add_settings_section` | Settings, on its pane's page (status view, actions, polling) |
| `host.add_panel` (modules/ui_kit.py) | its place: a left tab, a controls tab (for the open file), a Settings page or a page's end, or a dialog; a panel placed in a web page host (the trainer's sub-tabs) takes its fallback. Text, status views (rows, tables and items with buttons, progress, charts, logs), forms with conditions and server-built fields, actions with asked values and prompts (panels.py) |
| `host.add_panel(place="area:<area>")` | a strip in that button area (the viewer's toggles, a listing scope's `<arg>_tools`, the editor's actions): the view's buttons and short lines, re-read when the open file or a listing scope changes (`build_strips`) |
| a view's `image`, an item's `image` | a picture in the panel (a QR code, a thumbnail): a data: URL or a route of the module, loaded in the background as a texture |
| a strip button's `key` | a one-letter shortcut while the strip shows (`panels.strip_key` from `App.on_key`) |
| `add_panel(place="view:<id>")`, `place="drawer"` | a strip above the grid while that gallery view shows; a tall window at the right edge that follows the open file and listing scope |
| `add_panel(place="scope:<arg>")` | a banner over the grid while that listing scope is set (a row action's `scope=` sets it): its strips, the buttons and strips of the area `<arg>_tools` and a button that leaves it; buttons with `needs=<arg>` get the scope's value |
| view `tabs` / `sections`, panel `columns`, form `result`, filter fields | a tab bar in a fixed-height box; collapsing headers; a table of columns; the result under the form's buttons; a field whose value re-reads the views |
| `host.add_gallery_view` | an entry of the view switcher beside Select all: the grid lists the view's route (paging, Select all with `all=1`); module buttons declared `views=` show in those views only |
| an entry's `caption` / `actions` | lines drawn on the tile; its buttons in a menu on a right click |
| an entry's `thumb_url`, an entry kind `opens="select"` | the tile's thumbnail from the module's route; a click only selects it (a packed archive file) |
| a button's `opens` / `desktop` naming a `place="controls"` panel | brings that tab of the right pane forward, with the button's selection until it changes (`controls.show_panel`); a dialog where the layout has no right pane |
| `host.add_button` | its area: `header_tools`, `editor_actions`, `description_tools`, `ai_tools`, `viewer_toggles`, `gallery_bulk`, a listing scope's `<arg>_tools`; `opens` opens a dialog panel; `on_done="show_files"` fills the gallery |
| `host.add_tile_badge` / `host.add_entry_kind` | a badge on the gallery tile / how an entry of a module's kind is sized and opened |
| `host.offer_client_service` | what the window can do with the server: `device_pairing` (Server > Pair this app) |
| `register_controls_pane` (tab) | a controls tab: the panel the module names with `desktop=`, its desktop code, else an offer to open the web app; its `kinds`, or the left tab that claims it, decide when it shows |
| `register_left_pane` (tab) | a left tab: the panel named with `desktop=`, the module's desktop code, else an offer to open the web app on it (`?tab=<id>`) |

A pane that needs real drawing code (a map, a reader, a player) can ship it as the
module's own desktop code, the window's counterpart of its `static/*.js`:
`modules/<id>/desktop/*.py`, each with `register(ext)` calling `ext.left_tab(tab_id,
build)`, `ext.controls_tab(tab_id, build)` or `ext.centre(kind, build)`; `build(app,
parent)` draws into `parent` and may return an object with `refresh()`. It loads for the
modules the server has enabled, and where it comes from is a security decision
(`extensions.policy`):

| How the window reached the server | Module desktop code that runs |
|---|---|
| the end-to-end encrypted link (`route.py`) | the server's own (`/api/desktop_code`, each file checked against its sha256) |
| a server on this machine, without the link | this install's own `modules/<id>/desktop/*.py` |
| any other server (plain HTTP, or HTTPS to another machine) | none |

Server > Run this server's desktop code switches it off per server ("linked, but
untrusted"); it is on by default. With no module code the window still draws every
declared panel and button, and a pane that needs code offers to open the web app. The
status bar says "no module code" while none runs.

A layout's own desktop code registers with `ext.layout(layout_id, Layout)`: `Layout(app)`
has `apply()` and `release()` (and may have `toggle_meta()`, `tick()`), and reshapes the
window through its slots - `left_side` (beside the left tabs' content: Intermediate's
tab column), `gallery_top` (above the grid: Simple's albums strip), `viewer_nav` and
`viewer_side` (beside the picture: the shared viewer's people and Meta) - and the events
on `app.events` (file_opened, meta, listed, left_tab, tabs, viewer_closed,
people_changed, tick). Desktop code of different modules shares objects with
`ext.provide(name, obj)` / `ext.service(name)` (the People helpers, Simple's viewer).

A module that draws a pane of its own on the web page (a template and script: the music
player, the map) names the panel this app draws instead (`desktop=`); the ones that
predate that rule still say "no desktop version yet" and offer the web app
(tests/test_module_ui_kit.py lists them).

## Layout of the code

| file | what | GUI? |
|---|---|---|
| `client.py` | session (cookie + CSRF, or API key), JSON / bytes helpers, bulk job follow-up | no |
| `saved.py` | the saved servers and their sessions (`servers.json`) | no |
| `server.py` | find, start, stop the local server | no |
| `schema.py` | API payloads -> widget and status specs, panel form state and view blocks, left tabs, controls tab rules | no |
| `theme.py` | `/api/theme` -> the window's colours, button variants and the layout's desktop spec | no |
| `extensions.py` | loads modules' own desktop code (`modules/<id>/desktop/*.py`) | no |
| `panels.py` | declared panels drawn: blocks, views, forms, actions, dialogs | yes |
| `layout.py` | masonry, visible tiles, hit tests, arrow-key order, region boxes | no |
| `overlay.py` | the core image overlay's draw items (any module's) -> draw operations in the theme's tones (`schema.OVERLAY_TONES`) | no |
| `imaging.py` | image bytes -> texture buffers | no |
| `app.py` | the window: columns, keys, sign-in, Settings, Modules | yes |
| `gallery.py` / `viewer.py` / `controls.py` | the left, centre and right columns | yes |
| `actions_ui.py` | the actions module's favorites and picker (the Edit tab, the bulk bar's More) | yes |

Tests: `tests/test_desktop.py`, including the window's own code run against the
test app with no screen (the normal suite; it skips when dearpygui is missing).