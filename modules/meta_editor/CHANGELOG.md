# meta_editor changelog

## 1.1.0

- Rotate, crop, location and date buttons are declared; rotate runs on the server for every front end, the others open the page's editors or the desktop app's declared dialogs.
- meta_editor.js no longer registers those buttons (Original stays); `metaRotate` and `flushAutosave` were removed.

## 1.0.1

- Load order: loads after map when enabled (none of them is required).
- Rotate, Crop, Location and Date buttons need write on `annot.meta`: a read-only user no longer sees buttons that answer 403.
