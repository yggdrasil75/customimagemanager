# people changelog

## 1.0.1

- Uses the shared `common.iou_center` for box overlap.
- American spelling (favorite).
- Load order: loads after boxes, bodies, pose, simple_theme, tagging and vlm when enabled (none of them is required).
- The scan adds its face and person regions through the boxes service and folds background detections there; with the boxes module off it writes no regions (logged) and still fills its face / body cache, and background masks go to the segmentation module's masks field.
- With the boxes module off, naming, assigning and creating people work from the people DB and records; assigning a face by a box the file lacks no longer adds a face region then.
- The People tab's scan bar is gated on `tab.faces` at write (it named the unregistered `tab.faces.edit`, which hid nothing).

## 1.1.0

- Desktop helpers (`desktop/people_pick.py`, provided as the `people` desktop service): people chips, avatars and the hover highlight other modules' desktop code uses.

## 1.1.1

- The open person shows in the top of the editor: their tags and notes, editable there.
