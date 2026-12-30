# tv changelog

## 1.0.1

- The TV editor is read-only without write on `tab.tv` (fields, lock, identify).

## 1.0.2

- A picked show shows in the top of the editor: its title and its plot, editable there.
- `/api/tv/edit/show/save` takes `patch`: only the fields given change.
- The TV editor tab works again: its script (`tv_editor.js`) was never sent to the page.

## 1.0.3

- The controls tab no longer passes `mode_tab`, which follows from its `kinds` or its left tab. The desktop panel no longer says it is desktop-only.

## 1.0.4

- Rescan and Identify are the jobs `tv_index` and `tv_identify` (live, priority 3).
- Saves a show before it reads its episodes, and removes empty shows only when there are any, so other writers wait less.

## 1.0.5

- Opening an episode keeps the TV tab with its editor open.
- Saving says which poster, fanart or thumb could not be downloaded; an address that is no web address was ignored without a word.

## 1.0.6

- Search: a slow answer no longer replaces the results of a newer search.