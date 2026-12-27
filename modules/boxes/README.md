# boxes

What a file's regions (boxes) are and how they are kept, the way `tagging` keeps tags.
The metadata package is still the only thing that serializes them: mwg-rs in the XMP
sidecar (`modules/metadata/sidecar.py`, the `regions` part, `mwg_fields`). This module
decides what is written and hands it over through core
`update_file(rel, set={"regions": ...})`, plugs its region policy into the sidecar
writer's hooks and draws the boxes through the core image overlay.

All box logic is here (`regions.py`): overlap, merging duplicates, ordering, oriented-box
settling and the legacy region conversion policy. Neither `common` nor the metadata
package holds any.

Optional (`"core": False`, default on). With it off the app still reads and writes
regions without losing any; see "With the module off".

## A region

A dict in centre form, normalized to the displayed picture: `class_name`, `cx`, `cy`,
`w`, `h`, `confirmed`, `uuid`, `region_description`, `region_tags`, and when a producer
gave them `region_name`, `region_type`, `mask_svg`, `obb` (4 corners), `polygon`,
`conf`, `pose`, `debug`, `needs_review`, `is_animal`, `barcode_*`. An oriented box may
be handed in as `angle` (radians, a detector's xywhr): this module's `settle_obb`
regions normalizer turns it into `obb` corners and axis-aligned bounds (in the metadata
package's `image_dims`). With the module off, or the size unknown, the region keeps its
`angle` (stored as `cim:Angle`) and the next write with the module on settles it.

## Order and indices

The canonical order, the one every region index refers to (`/api/metadata`,
`/api/review_boxes`, the pose module's `region_index`, this service), is the stored
order: the sources in merge precedence (mwg-rs, then ACDSee, legacy IPTC ImageRegion,
DataOnScreen), each in its own document order. A write keeps the list in the order it
was given, so a read after a write (and after a legacy conversion) has the same
indices. The editor appends new boxes at the end and keeps its own indices between
saves; reordering on read would move them, so no other order is ever applied to the
stored list.

Other orders are for presentation only (`order(regions, by)`, `regions.ORDERS`):
`position` (top to bottom, then left to right), `class` (class name, then position),
`confirmed` (confirmed first), `area` (largest first, so a small box stays on top).
Every overlay item carries its canonical index as `hit` and `region`.

## Duplicates

`merge(*sources)`: earlier sources win. A region of a later source that overlaps one of
an earlier source fills that region's empty fields (class when it is "object",
description, tags, uuid, type, mask, polygon, obb, barcode) and ORs its confirmed state,
and is dropped. Overlap means an IoU >= 0.5, or centres within 0.04 and sizes within
0.08 while the boxes really overlap (the intersection covers at least half the smaller
box): two small faces side by side never merge. Duplicates inside one source are kept
(two people standing close).

`merge_regions(*sources, rule=)` knows two rules (`regions.MERGE_RULES`):

| rule | who | same region when | the kept region |
|---|---|---|---|
| `overlap` (default) | reads (the legacy sources), `bx.add` | the overlap above, any class; the first earlier region it overlaps (one may take several) | gets the empty fields above (and a real class for "object"); confirmed is OR-ed |
| `same_kind` | a detection run's boxes (the pipeline) | the same class or region type and IoU >= 0.5 (no centre rule); the best earlier region, each taken once per source, so two close detections stay two | keeps its box, class and confirmed state; every empty field is filled, new region tags (by name) are added |

The algorithm (`regions_overlap`, `merge_region`, `merge_regions`) is `regions.py`'s;
this module registers `merge_regions` as the metadata package's regions merger, so every
read folds the legacy sources this way. Merging found boxes into a file's regions has one
way, this service (`bx.add`, `bx.merge`): the core hands out no merger.

## Service `boxes` (trusted; `host.get_service("boxes")`, None while off)

```python
bx.get(rel) -> [region]                          # canonical order
bx.set(rel, regions) -> {"success", "regions", "changed", "error"?}
bx.add(rel, regions, merge=True, rule="overlap") -> same + "added"   # appended; duplicates fill existing ones
bx.remove(rel, which) -> same + "removed"        # an index, a list of indices or fn(region) -> True
bx.confirm(rel, indices=None) -> same + "confirmed"     # None: every region
bx.review(rel, [{index, action, name?}]) -> {"success", "accepted", "denied", "remaining_unconfirmed"}
bx.merge(*sources, rule="overlap") -> [region]       # rule: regions.MERGE_RULES
bx.overlap(a, b, iou_thresh=0.5, center_thresh=0.04) -> bool
bx.same_object(a, b) -> bool                     # "contain" rule: same class, IoU >= .5 or >= 85% inside
bx.duplicates(regions, rule="contain") -> (kept, duplicates)   # first of each object kept
bx.order(regions, by="stored") -> [region]
bx.overlay(rel, by="area", regions=None, active=, pinned=, decisions=, pinned_text=)
    -> [draw item]                               # regions: draw a live list instead
bx.provider(rel, context) -> [draw item]         # the registered overlay provider
bx.represented(item, written) -> bool            # the legacy converter
bx.settle(filepath, regions)                     # the settle_obb normalizer
bx.settle_in(regions, width, height)             # settle oriented boxes in a known size (the core's background pass)
bx.fold_background(insts, person_regions, out)   # background detections into the people scan's lists
bx.dims(filepath) -> (w, h)                      # the metadata package's image_dims, (0, 0) unknown
bx.adopt_masks(rel) -> {"adopted", "released"}  # the `masks` field into regions (below)
bx.adopt_all_masks() -> files                    # every file the search index lists with one
bx.classes() / add_classes(names) / save_classes() / load_classes() / labels()
```

`rel` is a library path (an absolute media path works too). Every write goes through
`host.update_file`, so history, caches, the files row and `file.metadata_changed`
follow; a write that changes nothing writes nothing. A write that fails answers `success`
false with `error`, counts of 0 and the regions the file still holds; so does an index the
file has no region for (its regions changed since they were read), and nothing is written.

## How other modules use this

Reading and replacing regions works while this module is off, through the core; adding
found boxes (merging them into what the file has) is this service's:

| need | the one form |
|---|---|
| a file's regions | `host.core.read_metadata(fp).get("regions") or []`; with other fields: `meta = host.core.read_metadata(fp)`, then `meta["regions"]` |
| add found boxes | `bx.add(fp, new)` (overlaps fill the existing regions) |
| a detection run's boxes in a write of several fields | `regions = bx.merge(meta["regions"], new, rule="same_kind")`, then `update_file(fp, set={"regions": regions, ...})` (the pipeline) |
| replace them | `host.update_file(fp, set={"regions": regions})` |
| new class names | `bx.add_classes(names)` (core `add_classes` / `save_classes` redirect here) |

`bx = host.get_service("boxes")` where it is used, None while off. No module requires
this one: while it is off, one that produces regions writes none and keeps the rest of
its result (logged): segmentation stores its masks in the metadata `masks` field (below),
OCR appends the text to the description and adds the `text` tag suggestion, the people
scan fills its face / body cache (ids, clusters, names and person records work from it),
the pipeline writes the description, analysis, pose and tags (a subject's mask goes to
the masks field). A user's request goes through `host.feature_api("annot.boxes")`.

## Masks kept outside the regions

While this module is off the segmentation module keeps its masks in the metadata
package's declared field `masks` (`Xmp.cim.Masks`, a JSON list of `{class_name, cx, cy,
w, h, mask_svg, polygon?, conf?, obb?}`; written and read through the metadata service,
`md.write(rel, {"masks": [...]})` / `md.read(rel, ["masks"])`), draws them with its own
`masks` overlay provider, and a run replaces the masks of the classes it found.

Once this module is on it adopts them (`adopt_masks`): after startup and after a sync's
pull, every file the metadata search index lists with `cim:Masks`. A mask already in the
regions is skipped, one over a maskless region of its class (the legacy converter's
`represented`) fills that region's mask, any other becomes an unconfirmed region. The
field is removed only when every mask is in the regions as read back after the write
(`masked_in`: its class or name, box IoU >= 0.9, the same mask paths and outline), the
rule legacy regions follow; otherwise it stays and the next adoption tries again.

## Feature actions

The permission is the core's `annot.boxes` (write = edit boxes); this module attaches
the service's per-file operations to it (`host.add_feature_actions`): `get` (read),
`set`, `add`, `remove`, `confirm` (write), same signatures as the service, each checking
the requester's access to the file. `host.feature_api("annot.boxes").add(rel, regions)`
runs as the requester (FeatureDenied / PermissionError when they may not); workers use the
service.

## Overlay

The boxes are drawn by the core image overlay (`modules/overlay_kit.py`): this module
registers the provider `boxes` (`host.register_overlay("boxes", svc.provider,
feature="annot.boxes")`), and the web viewers (main canvas, review viewer, popout) and
the desktop app draw what it returns, with the core renderers. The module ships no
script and no colors: every item names a semantic tone, so a theme recolors the boxes
by setting the core's `--cim-overlay-<tone>` CSS variables (desktop:
`desktop/schema.py` `OVERLAY_TONES`) without touching this module.

The provider reads the viewer's context (`regions` as edited, `active`, `pinned`,
`decisions`, `order`; without `regions` the file's saved ones, default order `stored`)
and returns `regions.draw_items(...)`. Per region, in draw order:

- its mask (a `mask_svg` path: centerline, else overscan, else underscan): a `path` item,
  `fill` .22 (.35 while active), `fill_rule` "evenodd", `group` "mask" (the viewers'
  Masks toggle), under the box;
- its box: a `rect`, or a `polygon` through its 4 oriented corners (`obb`), carrying the
  number badge `label` ("3", "3?" unconfirmed, "3D" debug), its class as `hover` (" (?)"
  when unconfirmed: the caption a viewer shows while it highlights the box) and a
  `caption` while active or pinned ("\u25B6 " + `ui.this_one`);
- its outline (`polygon`) as a second polygon when it has no mask (the mask draws it).

| state | tone | dash | line |
|---|---|---|---|
| confirmed | `accent` | solid | normal |
| unconfirmed | `warn` | dashed | normal |
| debug (trainer validation output) | `muted` | dotted | normal |
| active (`active` in the context; the viewers send none and highlight the hovered / selected box themselves, overlay_kit HIGHLIGHT) | (as above) | | thick |
| pinned (`{cx, cy, w, h}` opened from the People tab, matched within 0.01 / 0.02) | `selected` (debug keeps `muted`) | | heavy |
| review (`decisions`): accept / deny / keep / pending | `ok` / `danger` / `accent` / `warn` | solid (debug dotted) | normal |

In review mode the badge reads "3 cat", sits above the box (`label_at` "above") with
`ink_dark` text, and `active` / `pinned` are ignored. Every item has `hit` = `region` =
the canonical index (what an edit or a review decision names); the editor's region list
colors each dot with its region's tone.

The Review dialog's box panel and the region name list find this module through the
client service `region_review` (`url` `/api/review_boxes`, `labels` `/api/box_labels`),
never by name.

Video tracks (`vtOverlay`, time-indexed boxes over a video) are not regions and keep
their own drawing.

## Legacy regions

Read: the sidecar's regions part folds ACDSee, IPTC Extension ImageRegion and
DataOnScreen regions after the mwg-rs ones through this module's merger (an overlapping
legacy region fills the mwg-rs one instead of showing twice), whatever prefix the packet binds
their namespaces to. Each gets a `region_type` (ACDSee's Type, the IPTC Name, `text`
for DataOnScreen). IPTC ImageRegion is read by the metadata package: rectangles, circles
(bounding box), polygons (bounding box, outline kept as `polygon`), relative or pixel
units (divided by the metadata package's `image_dims`).

Converted (metadata README, "Legacy regions"): only a regions write converts, and a
legacy property leaves the sidecar only when every item of it converts losslessly and is
accounted for: this module's converter (`represented`) finds it in the list written (a
region whose class or mwg-rs Name is the item's name and whose box covers it, IoU >= 0.9,
with an outline when it has one), or the user deleted it (a region was shown in exactly
its place and the written list has none there). Anything else (an item the parser could
not place, a circle, PersonInImage, rRole, an identifier rId, a renamed item, a region
the merger folded into a differently named one) keeps the legacy property verbatim;
reads fold it into its mwg-rs copy, so it shows once. An item deleted from a property
that is kept for another item shows again on the next read. A write of any other field
never touches the regions. Name, confirmed state (`rId` "unconfirmed"), box and polygon
outline survive a conversion; the indices do not move. The media file's embedded packet
is never rewritten, and re-indexing does not copy legacy regions from it into a sidecar
that already holds mwg-rs regions.

## YOLO label files

Kept here, not in the trainer: a label file is a projection of the regions written
with every regions write (the `yolo_labels` normalizer, inside the sidecar write), the
class list behind it is the app-wide label pool that detection, the VLM, segmentation
and the pipeline append to, and the trainer is off by default (its set copies and
external YOLO tools read the label files the library already has).

- `<stem>.txt` beside a picture or video: one line per confirmed, non-debug region with
  a class, `<class id> <cx> <cy> <w> <h>` (6 decimals); removed when none is left.
  Never beside a book or a song (their `<stem>.txt` is content). The normalizer runs on
  every sidecar write (of any field), so a label file that fell behind is written again
  by the file's next write.
- `<media>/classes.txt`: the class list (`config["classes"]`), read at startup; a new
  class is appended and saved. Ids never change once listed.
- Core `save_classes()` and `add_classes(names)` (used by the core's detection routes) redirect
  here; modules use `bx.add_classes(names)`.

## Routes

| route | gate | |
|---|---|---|
| `POST /api/review_boxes {filename, decisions: [{index, action, name?}]}` | `tab.review` write | accept / deny / rename by canonical index -> `{success, accepted, denied, remaining_unconfirmed, error?}` |
| `POST /api/confirm_all {filename}` | `annot.boxes` write | `{success, confirmed, error?}` |
| `GET /api/box_labels` | signed in | `{success, labels}`: the class list without "object" plus every `labels.pool` answer |

Detection stays in the core (it runs models): `/api/bulk_box`, `/api/video_detect`, the
`detect` AI action, YOLO model loading. What `/api/bulk_box` finds is added through this
service (core `add_regions` redirects to `bx.add`), as are the vlm module's `regions`
action target and the pipeline module's background auto-tag.

## With the module off

- Reads and writes lose nothing; the metadata package has no region policy of its own:
  a read lists mwg-rs and the legacy sources in turn, a legacy region in exactly the place
  of an earlier source's left out whatever its name (`merge_exact`, so a renamed or
  described copy shows once). A regions write keeps legacy items exactly as read at the
  tail of the list in their homes, writes every edited one (and every region before an
  appended one, so the indices hold) to mwg-rs, and drops a legacy property only when
  each of its items is written or deleted and converts losslessly (metadata README,
  "Legacy regions"). A region handed in with an `angle` keeps it (no corners) until a
  write with the module on settles it.
- The core hands out no region merger. Segmentation, OCR, the people scan and the
  pipeline write no regions while it is off and keep the rest of their results (see "How
  other modules use this"; segmentation's masks go to the `masks` field, adopted once
  this module is on), and the core's background detection pass leaves oriented boxes
  unsettled.
  `/api/bulk_box` refuses (and its redirect `add_regions` writes nothing, logged), the vlm
  `regions` action target writes none (logged; the editor's picker gets none and a note,
  a bulk run's reply a note) and background auto-tag claims no file; core `add_classes` /
  `save_classes` are no-ops.
- No YOLO label files: they are not written, updated or removed while the module is
  off, so they may fall behind the regions. Once the module is back on, a file's label
  file is written again by its next sidecar write (any field). The class list is not
  read from or saved to classes.txt (core `save_classes` is a no-op).
- No `annot.boxes` feature actions (the permission itself stays, it is the core's).
- No overlay provider: no boxes are drawn over pictures (segmentation draws the masks of
  its `masks` field with its own provider); with no provider at all the core overlay is
  not offered and the viewers ask nothing.
- `/api/review_boxes`, `/api/confirm_all` and `/api/box_labels` answer 404; without the
  `region_review` client service the web page hides the Review dialog's box panel and
  calls neither route (the region name list offers the open file's labels only); the
  web editor's box editing still saves through `/api/metadata`.
