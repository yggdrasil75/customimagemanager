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

## 2.2.0

- Kept originals can be seen and downloaded: an Original button among the file's actions opens a window listing what the file was before the app changed it (the camera raw, before a re-encode, before an upscale, its first version), the true one first.
- Which copy is a file's original is noted in the file's own data, so it survives renames and a rebuilt database; copies kept earlier are found by name.
- Re-encoding a file again no longer overwrites the original kept the first time.
- Service: `originals(rel)`, `view_original(path, name)`, `keep_original(rel, abs, store)`, `link_original(rel, link)`; event `file.originals` for modules that keep earlier contents.

## 2.2.1

- PDF uploads are never converted with Calibre: "convert all" broke their pages apart. They are kept as they are.
- Without Calibre, "convert all" keeps the books the reader opens itself (EPUB, DOCX, FB2, RTF, TXT, HTML) instead of refusing them.

## 2.2.2

- Settings > Media keeps every change until it is saved: a quality slider the server had not answered yet, a value it refused, and changes made after a Save that another tab stopped were dropped without a word.
- The Tracks button is declared for videos with `kinds`; the extra `is_video` field on every file's row is gone.

## 2.2.3

- Media jobs run at priority 5 and pause between two files for more urgent work.
- Browser copies of videos are the job `video_copies` and split video streams the job `video_streams`, with a priority in Settings -> Stats & jobs. A copy someone waits for goes first; ffmpeg is stopped while its job is paused and goes on where it was.

## 2.2.4

- Browser video copies are placed on the storage tiers.