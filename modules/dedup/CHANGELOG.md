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
