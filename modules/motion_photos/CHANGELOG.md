# motion_photos changelog

## 1.0.1

- Load order: loads after slideshow and tagging when enabled (none of them is required).
- A still's companion joins its trash in `file.before_trash` (raised before `file.trash`), so it goes along whatever order the trash module loads in.
