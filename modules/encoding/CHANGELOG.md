# encoding changelog

## 2.0.1

- The Tracks editor is read-only without write on `data.move`: fields cannot be edited and its Split, Save, Join and Add buttons are hidden.


## 2.0.2

- The video Tracks button is declared (the page opens its dialog, the desktop app a declared dialog); video_tracks.js no longer registers it.

## 2.1.0

- The Tracks button is in the editor's Edit tab (button area `edit_tools`) instead of under the picture.
- Tracks shows for videos only: a file enricher adds `is_video` to video rows and the button is declared with `when="is_video"` (on a photo it used to answer "not a video").

## 2.1.1

- JPEGs without their end marker (zero filled at the end, or a Samsung trailer right after the picture) and PNGs with junk after or between their chunks convert to JXL again, losslessly, when no picture data is missing.
- A motion photo with more than 4 MB of video converts once the motion photos module has saved the video.
- CMYK JPEGs convert, through their own color profile.