# dedup changelog

## 1.0.1

- A merge always carries the descriptions over through the metadata service.
- Error messages are translated.
- Load order: loads after music, rating and tagging when enabled (none of them is required).
- Delete in the Dupes window needs write on `data.delete`, Rescan write on `dedup`.

## 1.0.2

- Opening and closing a file from the Dupes window enables and greys out the editor through the core's `setEditorEnabled`, so the editor's top and its Edit tab follow together.

## 1.0.3

- A near-duplicate's card offers its kept original, when there is one.

## 1.0.4

- Files merged away go to the trash bin (while that module is on) instead of being removed for good.
- Merging a file into one of the same name (`a.png` into `a.jxl`) no longer deletes the kept file and the sidecar they share.

## 1.0.5

- A scan is the job `dedup_scan` (live, priority 3); it pauses while it indexes files when something more urgent runs.
- The sequence model loads through the model registry.
