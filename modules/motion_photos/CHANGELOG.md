# motion_photos changelog

## 1.0.1

- Load order: loads after slideshow and tagging when enabled (none of them is required).
- A still's companion joins its trash in `file.before_trash` (raised before `file.trash`), so it goes along whatever order the trash module loads in.

## 1.1.0

- Live is a declared button shown only for a file with motion (`when="motion"`); the page plays the clip over the picture as before, other front ends get it from `/api/motion_photos/play`. The script no longer registers the button.

## 1.1.1

- A motion photo whose video is over 4 MB converts to JXL: the encoder is told the video was saved.