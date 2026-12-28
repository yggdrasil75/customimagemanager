# trainer changelog

## 1.0.1

- Uses the shared `common.iou_center` for box overlap.
- Load order: loads after boxes, embedding, mayaku, people and vlm when enabled (none of them is required).
- Validation boxes are drawn by the core image overlay (the `trainer` provider, gated on `ai.trainer`) from the requester's last validation run kept on the server, in theme tones (ok matched, warn off, danger missed or wrong class, accent2 false positive, accent3 your duplicate); the Show checkbox toggles that layer, and trainer.js no longer draws on the canvas.
- Duplicate boxes (your double-tagged ones in validation and training, the model's in validation) follow the boxes module's "contain" rule through its service; the trainer's own duplicate rule is gone. With the boxes module off no duplicates are told apart and Snap is hidden.
- The validation summary chips take the overlay tones of their verdicts (`VERDICT_TONES`, sent with the validate reply) through the theme's `--cim-overlay-<tone>` CSS variables instead of fixed colors, so a theme recolors them without editing the module.
- Set building, auto-label, the set's rename / delete / clear, Start training, Validate, Snap / Accept and the preset buttons need write on their feature; a reader no longer marks opened images checked.
- Removed the unused `templates/training.html` and `static/training.js`.

## 1.0.2

- The AI Tooling Trainer link is a declared button (`tab="trainer"`); trainer.js no longer registers it.

## 1.0.3

- The Trainer button left the editor's AI tooling (the Trainer tab stays under More); the `ai_tooling_links` area is gone.
- The Validation layer is offered as a toggle under the picture only while your last validation run covers the open file (`register_overlay(..., toggle="drawn")`).

## 1.0.4

- Renaming, confirming or deleting a set's boxes reports the pictures whose boxes could not be written.
- The controls tab no longer passes `mode_tab`, which follows from its `kinds` or its left tab.

## 1.0.5

- Training is the background job `training` (priority 5), auto-label the live job `autolabel` (3).
- Starting a training unloads the models nobody is using, so it gets the GPU memory.
- A file's training sets are found through an index.
