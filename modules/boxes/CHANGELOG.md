# boxes changelog

## 1.0.0

- New module: region boxes moved out of the core. The metadata package still serializes regions (mwg-rs); this module decides what is written.
- Owns the box logic: overlap detection, merging duplicates, the canonical order and the `position`, `class`, `confirmed` and `area` orders, and settling oriented boxes with the displayed size.
- Registers the sidecar writer's regions merger, the legacy region converter (a legacy region is dropped only when it is represented in the written list) and the `settle_obb` and `yolo_labels` normalizers.
- The `boxes` service (get / set / add / remove / confirm / review / order, the class list) and feature actions on `annot.boxes` that check the file's access.
- The `boxes` overlay provider for the core viewers, drawn with semantic theme tones only, so themes recolor boxes without editing this module; each box carries its class as `hover`, so the viewers highlight the hovered box without asking the server again.
- YOLO label files and classes.txt, the routes `/api/review_boxes`, `/api/confirm_all` and `/api/box_labels`, and the `region_review` client service for the Review dialog.
- The one way to add found boxes to a file: `add` / `merge` (the core no longer hands out `merge_regions`); `add_classes` is what core detection uses for new class names.
- Oriented-box settling of the core's background detection pass (`settle_in`) and the folding of background detections into the people scan (`fold_background`) moved here, with the oriented-box geometry helpers (`obb_corners`, `points_bounds`, `obb_angle`).
- A legacy region the user deleted counts as converted, so its property can go instead of bringing the region back.
- Access errors of the feature actions are translated.
- `/api/box_labels` and the region review client service are gated on `annot.boxes`.
- Merge rules (`regions.MERGE_RULES`, `merge(..., rule=)`, `add(..., rule=)`): `overlap` as before, and `same_kind`, the pipeline's detection merge moved here (same class or type, IoU only, best match taken once, fill every empty field, add region tags).
- Adopts the metadata `masks` field (segmentation's masks stored while this module was off) into regions after startup and after a sync's pull (`adopt_masks`, `adopt_all_masks`); the field is removed only when every mask is in the regions as written.
- No module requires this one any more: with it off, segmentation, OCR, people and the pipeline keep everything but the regions.
- The "contain" duplicate rule (`same_object`, `split_duplicates`; service `same_object` / `duplicates`): same-class boxes by IoU or containment, moved here from the trainer.
- `/api/bulk_box` (core), the vlm `regions` target and pipeline auto-tag add their boxes through this service; core `add_regions` redirects to `add`.

## 1.0.1

- Review and Confirm all report a write that failed; they always answered success. The service counts nothing as added, removed or confirmed then.
- A change that names a box the file no longer has is refused as a whole instead of being skipped silently.

## 1.0.2

- Adopting stored masks is the job `boxes_adopt_masks` (background, priority 7).
