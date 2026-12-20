# simple_theme changelog

## 1.1.1

- The albums strip and the viewer's album section use the gallery's album scope and `/api/albums/of`; both hide while the albums module is off.
- Load order: loads after albums and tagging when enabled (none of them is required).

## 1.2.0

- Desktop viewer code (`desktop/simple_viewer.py`): people chips with hover highlight, a read-only Meta pane, the albums strip and navigation, plus the layout's `desktop=` spec.

## 1.2.1

- Closing the music player goes back to the picture that was open.
