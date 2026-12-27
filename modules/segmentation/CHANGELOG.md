# segmentation changelog

## 1.0.1

- The result note is translated.
- Loads after the boxes module without requiring it. With it on, masks are added through the boxes service (a re-run folds into the regions it made) and new class names go through its class list.
- With the boxes module off the Segment button, bulk Segment, the AI action, the editor's picker and the background sweep store masks in the metadata `masks` field (a run replaces the masks of the classes it found), and a `masks` overlay provider draws them; the boxes module adopts them into regions once it is on.

## 1.1.0

- Segment is an action (group Segment, starred by default) instead of the AI picker's entries and its own buttons; a selection runs the module's bulk segment.

## 1.1.1

- A file whose masks could not be written counts as failed.
