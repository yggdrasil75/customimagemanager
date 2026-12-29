# comics changelog

## 1.0.1

- Uses the shared `common.iou_center` for box overlap.
- Load order: loads after boxes, pipeline, tagging and vlm when enabled (none of them is required).
- `/api/comic` and `/api/comics/open` need read on `tab.gallery` and refuse a folder or archive the access policies hide; `/api/comics/schema` needs read on `comics.edit`.
- Make comic, Save, Set cover, Unpackage, Smart tag and Box all need write on their feature; the metadata fields are read-only without write on `comics.edit`.

## 1.1.0

- Make comic is a declared button (needs an open folder) that every front end draws; the page runs `makeComic()` through it and comic.js no longer registers one.
- The Comic controls tab declares `kinds=("comic",)`; the reader's media mode no longer names its tab.

## 1.1.1

- Saving an archive's details in the comic editor updates the whole shelf entry (series, number, publisher, credits, date...), not just the title. The next book edit wrote the old series back over the new one.

## 1.1.2

- Unsaved edits in the Comic tab stay when the tab is redrawn or another tab is opened, and leaving the comic asks whether to save them.
- Save sends only the edited fields, so it no longer writes old values over the Book tab's. Each tab shows what the other saved.
- A folder comic says it shows images (`kinds`), so the tabs for images stay, instead of naming the metadata module's.
- The controls tab no longer passes `mode_tab`, which follows from its `kinds` or its left tab.

## 1.1.3

- Marking a folder's pages as a comic finds them by index instead of reading the whole file table, matches the folder's exact name, and writes only pages that change.

## 1.1.4

- The reader stays open on its page after an action changed that page.
- Smart Tag on a comic reports a failure when no page worked, and keeps the comic's description and characters then.
- The `comic_pages` service has `archive(rel)`: how many pages an archive has and a reader for them.
