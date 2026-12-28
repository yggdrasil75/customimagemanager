# meta_editor changelog

## 1.0.1

- Load order: loads after map when enabled (none of them is required).
- Rotate, Crop, Location and Date buttons need write on `annot.meta`: a read-only user no longer sees buttons that answer 403.

## 1.1.0

- Rotate, crop, location and date buttons are declared; rotate runs on the server for every front end, the others open the page's editors or the desktop app's declared dialogs.
- meta_editor.js no longer registers those buttons (Original stays); `metaRotate` and `flushAutosave` were removed.

## 1.1.1

- Rotate, Crop and Location are in the editor's Edit tab (button area `edit_tools`) instead of under the picture; Original stays under the picture (it only changes what is shown).

## 1.1.2

- The desktop app's Location is a tab of its right pane that follows the open file, not a dialog; from the bulk bar it covers the selection.

## 1.2.0

- Rotate works on MP4 and MOV videos, losslessly (the display matrix; the streams are not touched). Other containers say why not.
- Location works on videos: it is kept in the sidecar, over the position the camera recorded.
- Crop is offered on pictures only; Rotate and Location on pictures and videos.
- The Location picker uses the map module's tiles (its cache and its offline map), so OpenStreetMap no longer blocks it; picking for a selection follows the tile server in Settings too.

## 1.2.1

- The desktop panel no longer says it is desktop-only; being named with `desktop=` says so.

## 1.2.2

- Bulk edits are the job `meta_editor` (live, priority 3).
