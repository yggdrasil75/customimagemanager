# reorganize changelog

## 1.0.1

- The `album` / `albums` name tokens read the albums service (empty while it is off).
- Load order: loads after albums, books, people, rating and tagging when enabled (none of them is required).
- Run, Cancel, Undo and the bulk Reorganize button need write on `reorganize`; Preview stays for readers.

## 1.1.0

- Settings -> Reorganize is a declared panel: the templates (per library and per kind, Save / reset to default), the template language and example moves, the scope, Preview, Run, Cancel and Undo.
- Reorganize selected is a declared button (the page keeps its sample confirm; the desktop app gets a declared dialog). reorganize.js keeps only the bulk-bar flow.

## 1.1.1

- The desktop panel no longer says it is desktop-only; being named with `desktop=` says so.

## 1.1.2

- A run is a live job (priority 4) and pauses between two files for more urgent work.
