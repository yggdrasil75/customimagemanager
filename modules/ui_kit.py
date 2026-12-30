"""! @file
@brief The declared-UI kit: the handful of building blocks a module describes its UI
with, so every front end (the web page, the desktop app) draws it with no code of the
module's own.

A PANEL (host.add_panel) is a list of BLOCKS placed somewhere:

    from modules import ui_kit as ui
    host.add_panel("iqa_train", "IQA train", place="in:trainer|left:tools", blocks=[
        ui.text("Pretrain the scorer from labelled datasets."),
        ui.status("/api/iqa_train/view", poll=2),
        ui.form("build", [ui.field("epochs", "Epochs", "number", default=10)],
                actions=[ui.action("build", "Build", url="/api/iqa_train/build")]),
    ])

Blocks:
  text(text)           a paragraph
  status(url, poll=)   a VIEW the module's route answers (GET -> view dict, see below);
                       re-read after every action, and every `poll` seconds while the
                       view says busy / live
  form(id, fields, actions=, fields_url=, depends=)
                       inputs and the buttons that post them; `fields_url` adds fields
                       the server works out from the values (POST {values, changed} ->
                       {fields, values?, note?}), asked again when a `depends` key changes

Fields: field(key, label, kind) with kind text | textarea | password | number | toggle
| select | checks (several of options) | date | time | datetime | hidden; editable=False
shows the value in its place and never posts it (as a settings field's `editable`: a
camera-recorded tag); a date is
"YYYY-MM-DD", a time "HH:MM:SS", a datetime "YYYY-MM-DDTHH:MM:SS" (each front end draws
its own picker: the page the browser's, the desktop app a calendar / clock); `options` [(value, label)], or
`options_from` (a key of the view's "options" map, filled by the status route);
`suggest` offers values for a text field (a list to pick from, on both front ends);
`show` [[key, [values]]] hides it unless every condition holds ("!key": none of them).

Actions: action(id, label, url= | run=fn(body), confirm=, ask={label, field}) post the
form's values (and `filename` in a controls panel) as JSON. The reply:
  success false + error     a failure message
  message / note            a toast
  query str                 the desktop app puts it into the search box and lists it
  prompt {message?, label, field, url, body?, button?}
                            ask one more value, post {**body, field: value} to url
                            (a 2FA code); its reply is handled the same way
  form {id?, values?, fields?}  fill / change a form of the panel
  view {...}                show a view in a popup (details, a list of failures)
  reconnect                 the server restarts: wait for it
  reload                    the session changed (signed out here): reload the front end
  relist                    what the gallery lists changed (an album's order): it lists again
  refile                    what the open file holds changed (a skeleton removed): it is read again
  tiles {filename: {field: value}}  rows the gallery shows changed (a rating set): those
                            tiles are drawn again with the new fields (badges included),
                            nothing is listed again
  show_layer                an overlay provider whose layer the front ends show again (Pose)
  play, name?               a clip to play (a route of the module): the page opens it, the
                            desktop app hands it to the system's player
then the panel's status blocks are re-read, and so are the area and scope strips after
a success (a file added to an album in a dialog shows in the editor's strip); on_done
"close" closes a dialog, "clear" empties the form, "reload" reloads the gallery.

A VIEW (a status route's reply; settings sections use the same shape):
  lines [str]    rows [{label, value, tone?}]    list [{text, tone?}]
  table {head?, rows: [[cells] | {cells, tone?, actions?}]}
  items [{title, badge?, tone?, lines?: [str | {text, tone}], progress?: {done, total},
          actions?: [row action], image?: src (a thumbnail: a module route / data: URL)}]
  chart {series: [{name, points: [[x, y]]}], x_label?, y_label?}
  progress {done, total, label?}
  log [{at, text}]   pre str | [str]   note str   state str + state_tone   link {url, label}
  reorder url    (a scope strip's view) tiles of the grid drag onto one another to reorder
                 it; the front end posts {rel_paths: the loaded files in their new order}
                 with the panel's context to url and lists again (an album's manual order)
  image {src, alt?, size?}  a picture: a route of the module or a data: URL (a QR code)
  (a reply's form may carry `result`: a view of these keys shown in the form until the
  next one - the new API key, shown once)
  sections [{title, note?, open?, view}]  collapsible groups, each a view of these keys
                            whose content scrolls inside it (datasets' zoos)
  tabs [{id, label, view}]  a box of fixed height whose tabs each show a view of these
                            keys (Stats: sources / running / recent jobs); the box
                            scrolls inside, the open tab stays open across refreshes
  busy / live bool   options {name: [[value, label]]}   disabled [action ids] (not now)
  actions [row action]  buttons of the view itself   hidden bool (an area strip: not now)
  forms {form id: {values?, fields?, hidden?}}   (values fill only fields the user has not
                 edited; hidden hides the form: an admin-only form for a non-admin)
Stars: a view's `stars` (stars()) is a star rating: {value, max, field, url?, keys?,
titles?, label?, estimate?}; a click posts {field: n} to url like a row action.
Row actions: {label, url?, body?, confirm?, ask?, fill?: form id, values?, variant?}; a
`fill` action puts `values` into that form instead of posting (Edit); `scope` sets the
gallery's listing scope (see row_action); `tab` shows a left tab or a Settings pane;
`needs: "selection"` posts the gallery's selection as `filenames` too.
Tones: ok | warn | danger | muted.

Placements (`place`):
  "left" / "left:tools"     a left tab ("tools": under the More menu)
  "controls"                a controls tab; its posts carry the open file as `filename`
  "settings"                a Settings tab of its own
  "settings:<pane>"         appended to a Settings pane (a module tab id, "storage", ...)
  "dialog"                  a dialog, opened by add_button(..., opens=<panel id>) or a
                            row action open=
  "drawer"                  opened the same way, but a side panel that leaves the page
                            usable and follows the open file and album (album
                            comments); opening it again closes it
  "area:<button area>"      a compact strip in a button area (viewer_toggles, editor_actions,
                            a listing scope's "<arg>_tools", ...): its view's "actions" as buttons and its
                            lines as short text, re-read when the file or album changes;
                            "hidden": true in the view hides it
  "scope:<arg>"             the banner of a gallery listing scope (host.register_listing_scope):
                            a strip above the grid while the
                            scope is set, then the buttons and strips of the area
                            "<arg>_tools" and a button that leaves the scope; a row action
                            scope= sets it
  "view:<gallery view>"     the same strip above the grid while that gallery view
                            (host.add_gallery_view) shows: its totals and its own
                            buttons (the archive's Run policy, the trash's Empty trash);
                            re-read on entering the view and after every listing, with
                            the listing's q / folder / scope arguments / recursive

Context: every request of a panel carries what the front end has open - each listing
scope set, under its argument, and, for controls / area panels and dialogs opened from
them, `filename` - as query parameters of status reads and keys of posted bodies; a
dialog opened by a row action also gets that action's `context`.
  "in:<host>|<fallback>"    inside a host another front-end part offers (the web
                            trainer's sub-tabs: "in:trainer"), else the fallback
"""
import json
import re

FIELD_KINDS = ("text", "textarea", "password", "number", "toggle", "select", "checks", "date", "time",
               "datetime", "hidden")
PLACES = ("left", "controls", "settings", "dialog", "drawer", "area", "view", "scope")
## @brief Button areas a panel strip may sit in (place "area:<name>"), besides a listing
# scope's tool area "<arg>_tools" (its banner draws it).
AREAS = ("header_tools", "editor_actions", "editor_fields", "description_tools", "description_fields",
         "edit_tools", "ai_tools", "viewer_toggles", "gallery_bulk", "review_actions")
TONES = ("ok", "warn", "danger", "muted")


def _opts(options):
    """! @brief [(value, label)] / [{"value", "label"}] / [value] -> [[value, label]]."""
    out = []
    for o in options or ():
        if isinstance(o, dict):
            out.append([o.get("value"), o.get("label", o.get("value"))])
        elif isinstance(o, (list, tuple)):
            out.append([o[0], o[1] if len(o) > 1 else o[0]])
        else:
            out.append([o, o])
    return out


def _conds(show):
    """! @brief {"key": [values]} / [[key, [values]]] -> [[key, [values]]]."""
    if not show:
        return []
    if isinstance(show, dict):
        show = list(show.items())
    return [[k, list(v) if isinstance(v, (list, tuple, set)) else [v]] for k, v in show]


def text(text, *, tone=None, id=None):
    """! @brief A paragraph."""
    return {"type": "text", "id": id, "text": str(text), "tone": tone}


def status(url, *, id="status", poll=None):
    """! @brief A view read from `url` (a GET route of the module, or fn() -> view that
    add_panel turns into one)."""
    return {"type": "status", "id": id, "url": url, "poll": poll}


def field(key, label, kind="text", *, default=None, help=None, placeholder=None, options=None,
          options_from=None, show=None, group=None, min=None, max=None, step=None, rows=None,
          context=False, editable=True, suggest=None, beside=False):
    """! @brief One input of a form (see the file comment for the kinds).
    @param context  a filter: its value goes into the panel's context (every status GET
                    gets it as an argument) and the views are read again when it changes
                    (sessions' account picker narrowing the list to that account).
    @param suggest  values offered for a text field, which still takes anything:
                    {"url", "list", "value"} (a GET's list and the key of a row's value) or
                    {"lists": {value of `by`: [...]}, "by": another field}; "many": True when
                    the field holds several, separated by commas.
    @param beside   in a compact form: on the line of the field before it, sharing its label
                    (a date's end beside its start)."""
    if kind not in FIELD_KINDS:
        raise ValueError(f"field {key}: kind {kind!r} is not one of {FIELD_KINDS}")
    if kind in ("select", "checks") and options is None and options_from is None:
        raise ValueError(f"field {key}: a {kind} needs options or options_from")
    out = {"key": key, "label": label, "kind": kind, "default": default, "help": help,
           "placeholder": placeholder, "options": _opts(options), "options_from": options_from,
           "show": _conds(show), "group": group}
    if context:
        out["context"] = True
    if beside:
        out["beside"] = True
    if suggest:
        out["suggest"] = dict(suggest)
    if not editable:
        out["editable"] = False       # shown, never posted (the settings fields' flag)
    for k, v in (("min", min), ("max", max), ("step", step), ("rows", rows)):
        if v is not None:
            out[k] = v
    return out


def action(id, label, *, url=None, run=None, confirm=None, ask=None, variant="secondary",
           title=None, busy=None, on_done=None, level="write"):
    """! @brief A button that posts its form (or nothing, outside a form).
    @param run    fn(body) -> reply dict / str / None; add_panel makes its route.
    @param ask    {"label", "field", "default"?}: a value asked for before posting.
    @param on_done "close" | "clear" | "reload" | None (the panel's status re-reads always).
    @param level  what the panel's feature must be at to run it (with run=).
    """
    if (url is None) == (run is None):
        raise ValueError(f"action {id}: give url= or run=")
    if ask is not None and not ask.get("field"):
        raise ValueError(f"action {id}: ask needs a field")
    return {"id": id, "label": label, "url": url, "run": run, "confirm": confirm, "ask": ask,
            "variant": variant, "title": title, "busy": busy, "on_done": on_done, "level": level}


def form(id, fields=(), *, actions=(), fields_url=None, depends=(), title=None, columns=1,
         compact=False, side=None):
    """! @brief Inputs and their buttons.
    @param fields_url  a route (or fn(values, changed) -> {fields, values?, note?}) for
                       fields worked out from the values (a fetcher's options).
    @param depends     keys whose change asks fields_url again (every change when empty
                       and fields_url is set: only the first render asks).
    @param columns     2 or 3 for a form of many short grouped fields (a permission per
                       feature): its ungrouped fields sit in one wrapping row with the
                       buttons, then the groups flow in that many columns where there is
                       room, a group never split between two.
    @param compact     each label beside its field; a dialog of compact forms is as small as
                       they are.
    @param side        the group of the less used fields: folded behind a button of its name
                       until one of them is set, then drawn beside the others.
    """
    keys = [f["key"] for f in fields]
    if len(keys) != len(set(keys)):
        raise ValueError(f"form {id}: a field key repeats")
    if columns not in (1, 2, 3):
        raise ValueError(f"form {id}: columns is 1, 2 or 3")
    return {"type": "form", "id": id, "title": title, "fields": list(fields), "columns": columns,
            "actions": list(actions), "fields_url": fields_url, "depends": list(depends),
            "compact": bool(compact or side), "side": side}


def arg_list(args, key):
    """! @brief A list from a panel's context in a status GET (`request.args`): the front
    ends send lists (a dialog's `filenames`) as JSON; a bare value is a one-item list."""
    raw = args.get(key)
    if not raw:
        return []
    try:
        v = json.loads(raw)
    except ValueError:
        return [raw]
    return [str(x) for x in v] if isinstance(v, list) else [str(v)]


def stars(value, *, url=None, field="stars", max=5, keys=True, titles=None, label=None, estimate=False):
    """! @brief A star rating for a view's `stars` (each front end draws a row of stars:
    lit to the value, a half star for .5, the stars up to the pointer lit on hover).
    @param value     the rating (None: unrated)
    @param url       the route a click posts to ({field: n} with the panel's context: the
                     open file); None: read-only (a reader sees the stars, cannot set them)
    @param keys      the number keys 1..max click the stars while the strip shows
    @param titles    a hover text per star
    @param label     a short text after the stars ("4/5", "unscored")
    @param estimate  not someone's rating but a computed one (drawn dimmer)"""
    out = {"value": value, "max": int(max), "field": field}
    for k, v in (("url", url), ("titles", titles), ("label", label)):
        if v is not None:
            out[k] = v
    if keys and url:
        out["keys"] = True
    if estimate:
        out["estimate"] = True
    return out


def row_action(label, *, url=None, body=None, confirm=None, ask=None, fill=None, values=None,
               open=None, context=None, file=None, scope=None, tab=None, needs=None, variant="secondary",
               title=None, key=None):
    """! @brief A button on a view (its "actions"), a table row or an item, built by a
    status route. Exactly one of:
    @param url      post `body` (plus the panel's context) there; the reply is handled
                    like an action's
    @param fill     put `values` into that form of the panel (Edit)
    @param open     open that dialog panel; `context` goes with it ({"scope": "file"})
    @param context  (alone) merge into this panel's context and re-read it (a scope switch)
    @param file     show this file (rel path) in the viewer
    @param scope    {arg: value}: set the gallery's listing scope and show the gallery
                    (folder and search cleared); value "" leaves it (open an album)
    @param tab      show a left tab ("review"), or "settings:<pane>" a Settings pane (a
                    module's tab id, "storage", ...: the Settings window opens on it)
    @param needs    "selection" (with url): the gallery's selection goes in the body as
                    `filenames`; refused while nothing is selected
    @param key      a one-letter shortcut (an area strip's button: "f" favourites the
                    open file) while the strip shows and nobody is typing
    """
    if key is not None and not (isinstance(key, str) and len(key) == 1 and key.isalnum()):
        raise ValueError("row_action: key is one letter or digit")
    if needs not in (None, "selection") or (needs and url is None):
        raise ValueError('row_action: needs is "selection", with url=')
    if scope is not None and not (isinstance(scope, dict) and len(scope) == 1):
        raise ValueError("row_action: scope is {arg: value}")
    if tab is not None and not (isinstance(tab, str) and tab):
        raise ValueError("row_action: tab is a left tab id or settings:<pane>")
    kinds = [k for k, v in (("url", url), ("fill", fill), ("open", open), ("file", file), ("scope", scope),
                            ("tab", tab)) if v is not None]
    if context is not None and open is None:
        kinds.append("context")
    if len(kinds) != 1:
        raise ValueError("row_action: give exactly one of url= / fill= / open= / context= / file= / scope= / tab=")
    out = {"label": label, "variant": variant}
    for k, v in (("url", url), ("body", body), ("confirm", confirm), ("ask", ask), ("title", title),
                 ("fill", fill), ("values", values), ("open", open), ("context", context), ("file", file),
                 ("scope", scope), ("tab", tab), ("needs", needs), ("key", key.lower() if key else None)):
        if v is not None:
            out[k] = v
    return out


def parse_place(place):
    """! @brief A placement string -> {"kind", "arg", "host", "fallback"}.
    @throws ValueError for an unknown placement."""
    place = str(place or "")
    host = None
    if place.startswith("in:"):
        host, _, rest = place[3:].partition("|")
        if not host or not rest:
            raise ValueError(f"placement {place!r}: in:<host>|<fallback>")
        place = rest
    kind, _, arg = place.partition(":")
    if kind not in PLACES:
        raise ValueError(f"placement {place!r}: one of {PLACES}, optionally in:<host>|...")
    if kind in ("controls", "dialog", "drawer") and arg:
        raise ValueError(f"placement {place!r} takes no argument")
    if kind == "left" and arg not in ("", "tools"):
        raise ValueError(f"placement {place!r}: left or left:tools")
    if kind == "area" and arg not in AREAS and not re.fullmatch(r"[a-z][a-z0-9_]*_tools", arg):
        raise ValueError(f"placement {place!r}: area:<one of {AREAS} or <scope arg>_tools>")
    if kind in ("view", "scope") and not arg:
        raise ValueError(f"placement {place!r}: {kind}:<{'gallery view id' if kind == 'view' else 'scope argument'}>")
    return {"kind": kind, "arg": arg or None, "host": host}