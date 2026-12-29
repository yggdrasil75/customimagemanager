# pipeline changelog

## 1.0.1

- Album names of similar files come from the albums service (none while it is off); descriptions are read through the metadata service without a fallback.
- Uses the shared `common.iou_center` and the tagging service's `leaves`.
- Load order: loads after albums, boxes, barcodes, embedding, map, personal_box, rating, tagging and vlm when enabled (none of them is required).
- No longer binds the core's removed `merge_regions`.
- The same-kind overlap merge of a run's boxes into the file's regions moved to the boxes module (its merge rule `same_kind`); `_iou_boxes`, `_merge_region` and `MATCH_IOU` are gone, and the segment node's mask pairing is one helper (`attach_subject_masks`) instead of two copies.
- With the boxes module off a run writes no regions (logged) and still writes the description, analysis, pose and tags; subject masks go to the segmentation module's masks field.
- Smart tag (AI tools, gallery bulk bar) needs write on `ai.smarttag`.
- Background auto-tag adds the trained model's boxes through the boxes service (an overlapping box fills the existing region) and its class names with `add_classes`; with the boxes module off it claims no file.

## 1.1.0

- Smart Tag and Smart Tag selected are declared buttons (with a confirm for the selection); the AI Analysis box has a desktop panel.
- Settings -> Pipeline's JSON is a declared settings field (kind `json`); pipeline_graph's editor draws over it. pipeline_editor.js is no longer loaded and the dead run functions were removed from pipeline.js.

## 1.2.0

- Smart tag is an action (group Tags, starred by default, offered only while the vision LLM is there); the Smart Tag buttons are gone.

## 1.2.1

- Auto-tag logs boxes that could not be written.

## 1.2.2

- Background auto-tag runs at priority 7.
- Its worker threads come from the thread manager.

## 1.2.3

- Smart tag fails with the reason when the vision model can't be reached or answers nothing; it said complete and wrote an empty result. The first failed connection ends the run, and the agent learns nothing from it.
- A selection where every file failed reports a failure.
