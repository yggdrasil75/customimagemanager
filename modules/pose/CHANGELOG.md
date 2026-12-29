# pose changelog

## 1.0.1

- Uses the shared `common.iou_center` for box overlap.
- Load order: loads after boxes when enabled (none of them is required).
- The skeleton is drawn by the core image overlay (the `pose` provider, gated on `ai.pose`): limbs as segments, keypoints as dots faded by their visibility, in theme tones; the desktop app draws it too. The viewers' Skeleton layer toggle replaces the module's own checkbox, and pose.js no longer draws on the canvas.
- Pose, Remove skeleton and the bulk Pose button need write on `ai.pose` (Remove named the unregistered `ai.pose_remove`).

## 1.1.0

- Pose, Pose selected and Remove pose are declared buttons (Remove only while the file has a skeleton: `when="pose"`); the reply shows the pose layer again on every front end. pose.js is no longer loaded.

## 1.2.0

- Pose is an action (group Pose, starred by default): it runs from the Edit tab's Actions, the bulk bar and the desktop app through the actions module. The Pose / Pose selected buttons are gone; Remove skeleton moved to the Edit tools (only while the file has a skeleton).

## 1.2.1

- Remove skeleton reports a write that failed.

## 1.2.2

- Without a pose model, or when it fails, Pose says so and leaves the file alone; it was stored and marked as done. A selection stops at once without a model.
- Deleting a file removes its mark, so a new file of the same name is not skipped.
