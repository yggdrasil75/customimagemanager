# revisions changelog

## 1.1.0

- Service call `new_version(rel, src, comment)`: store a file another module made as the next version (checks write on the file and the same extension). The actions module's image tools use it.

## 1.2.0

- View: look at any stored version without downloading it.
- The first stored version is offered as the file's original (`file.originals`).
