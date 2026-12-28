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

## 1.1.2

- A recluster believes the files: each face's name, and whether it was marked unknown or not a face, is read from its file first, and stale names in the face cache are dropped. Faces the file has no box for keep their name. The Recluster button reads every file, the background one those that changed.
- Unknown faces and faces carved off into a new group lose the person's name in the file too, and a name given while splitting a person is written into the files.
- "Change person" saves a waiting edit of the open file first (the web page and the desktop app).
- Naming, assigning or removing a face says when the file could not be written, and then changes nothing for it.
- The controls tab no longer passes `mode_tab`, which follows from its `kinds` or its left tab.

## 1.1.3

- The face scan runs at priority 5, live (3) when started with the button. Taking excluded pictures out of People is the job `people_exclude`.
- Rebuilding the person cache reads the person files before it locks the database; a library sync writes each file's face flags on its own.
- Hand drawn faces are read by the job `hand_face`.
