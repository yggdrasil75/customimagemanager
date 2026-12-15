# comics changelog

## 1.0.1

- Uses the shared `common.iou_center` for box overlap.
- Load order: loads after boxes, pipeline, tagging and vlm when enabled (none of them is required).
- `/api/comic` and `/api/comics/open` need read on `tab.gallery` and refuse a folder or archive the access policies hide; `/api/comics/schema` needs read on `comics.edit`.
- Make comic, Save, Set cover, Unpackage, Smart tag and Box all need write on their feature; the metadata fields are read-only without write on `comics.edit`.
