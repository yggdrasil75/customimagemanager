# movies changelog

## 1.0.1

- The Movie editor is read-only without write on `tab.movies` (fields, art, identify and search).

## 1.0.2

- The controls tab no longer passes `mode_tab`, which follows from its `kinds` or its left tab. The desktop panel no longer says it is desktop-only.

## 1.0.3

- Rescan is the job `movies_index` (live, priority 3) and pauses between two files for more urgent work.

## 1.0.4

- Search: a slow answer no longer replaces the results of a newer search.