# metadata (core module)

EXIF / IPTC / XMP / PNG text readers and writers, the editors and their controls
tabs, the custom field registry (`custom_fields.py`), the description contract
(`description.py`), the taken-date editor (`dates.py`), the MWG copies
(`mwg_sync.py`) and the app's sidecar packet (`sidecar.py`). The core imports this
package directly; the package never imports the core.

## Descriptions (`description.py`)

A file's description (caption) belongs to this package, the way tags belong to the
tagging module and ratings to the rating module. `metadata.description` is the
dispatcher: each file's description is read and written in its home (video_metadata,
music_metadata, book_metadata, else this package's picture home: the sidecar's
dc:description plus the MWG copies, see `mwg_sync.py`), and mirrored into
`files.description` for search and listings.

```python
d = host.get_service("metadata").description
d.read(rel) -> str                    # from the file, through its home
d.get(rel) / d.get_many(rels)         # the mirror (no file read)
d.write(rel, text) -> {"success", "changed", "description", "error"?}   # '' clears
d.append(rel, text) / d.clear(rel)
d.refresh(rel, abs_path=None, adopt=False)                            # re-read into the mirror
```

`update_file(set={"description": ...})` reaches the same dispatcher (this package registers
the `"*"` metadata writer for the field). The mirror follows the files: `file.indexed`
(after adopting the file's legacy copies), a `file.metadata_changed` that wrote one copy
(the sidecar's dc:description, EXIF ImageDescription, a kind's own writer), and
`sidecar.rebuild` writes it back into a rebuilt sidecar.

The permission is the core's `annot.description`; this package attaches the dispatcher's
operations to it as feature actions: `get` (read, from the file), `write`, `append`,
`clear` (write), each checking the requester's access to the file
(`host.feature_api("annot.description").write(rel, text)`).

## How other modules use this

The service is core and always there: `md = host.get_service("metadata")`, looked up where
it is used, with no None check.

| need | the one form |
|---|---|
| a file's description | `md.description.read(rel)` (the file); for listings the mirror: `md.description.get(rel)` / `get_many(rels)` |
| change the description | `md.description.write(rel, text)` / `append` / `clear`; a user's request: `host.feature_api("annot.description")` |
| sidecar parts (regions, analysis, flag, pose, a registered part) and folded fields | `host.core.read_metadata(fp)`; one part: `md.sidecar.read_field(fp, name)` |
| plain XMP / EXIF / IPTC properties | `md.read(rel, keys)` / `md.write(rel, {key: value})` |
| write a part | `host.update_file(fp, set={part: value})` |
| per-file module data (cim:Data) | `host.core.file_data(rel, key)` / `host.core.set_file_data(rel, key, value)` |

`host.update_file(fp, exif={...}, xmp={...})` stays for patches already in exiv2 key form
(the metadata editors, Orientation, DocumentID, GPS). Nothing outside this package
selects `files.description` or writes a sidecar.

## Derived pictures

`metadata.copy_embedded(src, dst, width, height, orientation=)` gives an upscale or an image
tool's result the metadata its source carries inside itself, block by block: one the target
format has no place for never keeps the others out. A color profile exiv2 refuses (`icc.py`)
is trimmed to its declared size or, when it is no profile at all, left behind alone.
`open_image` reads a JPEG or WebP with such a profile without it.

## The sidecar packet (`sidecar.py`)

A file's `<stem>.xmp` is written as a whole by exactly one function,
`sidecar.write`. Core `update_file(set={...})` is its only caller (it passes only the
fields it changes); modules change these fields through `update_file`, never by writing
the sidecar themselves. Single XMP properties (`update_file(xmp={...})`, the `metadata`
service's `write`) are merged into the packet by `xmp_export.write_xmp`. An exiv2 `.exv`
sidecar beside a file is read for EXIF only (never for XMP); the EXIF and XMP writers
keep a copy of a patched tag it already holds in step (updated or deleted, never added).

The pixel-size tags (EXIF ImageWidth / ImageLength, PixelXDimension / PixelYDimension
and their XMP homes `tiff:ImageWidth` / `ImageLength`, `exif:PixelXDimension` /
`PixelYDimension`, `exif_export.PIXEL_SIZE_TAGS`) describe the stored pixels and are
read-only, with one exception: `update_file(exif={"ImageWidth": w}, xmp={"Xmp.tiff.ImageWidth": w})`
writes one whose value is a side of the picture's stored size (either way round, as
an Orientation turn may describe it; `exif_export.size_correction`). The integrity
module corrects wrong size tags this way.

`metadata.xmp_packet(target)` is the XMP packet text a file resolves to (its sidecar's,
else the embedded one; '' when none), for a module that embeds it into an exported
copy (export).

A packet holds two kinds of properties:

- the fields of the registered **sidecar parts**, rebuilt from their values on
  every write;
- everything else (dc:description, dc:subject and the mwg-kw tree, xmpMM,
  `cim:Data`, a module's own namespace), carried over verbatim
  (`sidecar.foreign_xml`).

The write is atomic: a temp file beside the sidecar, fsync, `os.replace`.

The two writers never undo each other: a part rewrite carries every property a patch
wrote (foreign_xml), and a patch (also one that deletes a property or replaces a bag,
which cuts it from the packet) leaves the parts as they were
(tests/test_sidecar.py, `test_property_patch_and_part_rewrite_interleave`). Nothing
outside this package writes a sidecar or an XMP packet: modules go through
`update_file` / the `metadata` service (the tagging module's keywords, the rating
module's EXIF rating, the description, the albums and regions parts). Inside the package
the EXIF writer (`exif_export`: a JXL's EXIF, and the sidecar copy of a patched tag),
adoption (`mwg_sync.merge_packet`) and `repair_sidecar` touch the sidecar too.

### Parts

| field | stored as | written when |
|---|---|---|
| `regions` | `mwg-rs:Regions` (`mwg_fields.build_regions_xml` / `parse_regions`); also owns the legacy region homes (below) | the write names the regions and the list is not empty (else carried over verbatim) |
| `analysis` | `mm:analysis`, base64 JSON | truthy |
| `flag` | `mm:flag`, base64 JSON | `delete` or a `reason` |
| `pose` | `mm:pose`, base64 JSON | it has `people` (`{"clear": True}` drops it) |
| `anim_delays` | `mm:animDelays`, base64 JSON | `delays_ms` or `duration_ms` |
| `page_count` | `prism:PageCount` | a number |
| `albums` | `mwg-coll:Collections` (`mwg_fields.build_collections_xml` / `parse_collections`) | the write names the albums and a name is given (else carried over verbatim); registered by the albums module (`sidecar.albums_part()`), not by this package |

While the albums module is off no part owns mwg-coll, so a Collections bag in a sidecar
is carried over verbatim like any foreign property and `read_metadata` has no `albums`.

`mm` is `http://mediamanager/ns/1.0/` (registered with exiv2, so `Xmp.mm.*` keys
read back whatever prefix a packet binds). Every part is read from the packet
exiv2 already parsed (`xmp_import.resolve_xmp`); the mm and prism parts only from
a sidecar, never from an embedded packet.

On write, a field left out or `None` keeps the value the sidecar holds (a part's
`resolve` rule; `pose` also keeps on a pose without people). A part may also give
some or all of what it owns back to the carried-over XML for one write (`release`): the
regions and albums parts carry their properties over verbatim on a write that does not
name them (`carry_unless_written`), so whatever other programs put inside them survives.

```python
from modules.metadata import sidecar          # core; a module: metadata.sidecar
sidecar.register_part(sidecar.Part(
    "my_field",                                # the update_file field name
    ((MY_URI, "Prop"),),                       # (namespace URI, local name or None = all)
    read=lambda values: values.get("Xmp.my.Prop"),          # parsed XMP dict -> value
    build=lambda v: (f"<my:Prop>{v}</my:Prop>", f' xmlns:my="{MY_URI}"') if v else ("", ""),
    resolve=None,                              # fn(value, stored) -> value; default None keeps
    sidecar_only=True,                         # never read from an embedded packet
    with_path=False,                           # True: read is fn(values, filepath)
    empty=None,                                # read_metadata's value when the file has none
    release=None))                             # fn(part, filepath, value, given, packet) ->
                                               # owned (uri, local) to carry over this write
```

`register_part` replaces a part of the same name in place, so a module can take
over a built-in one without changing the packet order; `unregister_part(name)` drops
one. A registered part is a core `update_file(set={name: value})` field (set= only: the
owning module's service merges) and a `read_metadata` key; `BUILTIN_PARTS` names this
package's own.

### Legacy regions: read, then converted only when nothing is lost

The regions part reads every region home a packet has, folded into one list by the
regions merger, in this order (the canonical order every region index refers to):
`mwg-rs:Regions`, ACDSee `acdsee-rs:Regions`, IPTC Extension `iptcExt:ImageRegion`,
`iptcExt:DataOnScreen` (`xmp_import.LEGACY_REGION_PROPS`). The part owns those legacy
properties too, and decides per write what happens to them (`_release_regions`). What
counts as the same region and whether a legacy item survived a conversion is region
policy, the boxes module's (`set_regions_merger`, `set_legacy_converter`); this package
only serializes, and loses nothing without it:

- a write that does not name the regions (an analysis, a flag, the albums) carries
  mwg-rs and every legacy home over verbatim: nothing is converted;
- a regions write sends the whole list the client saw. Each legacy item is accounted for
  when it is in mwg-rs after the write (see below) or when the user deleted it: a region
  was shown in its place (`region_geometry`: box to 6 decimals, outline to 5) and none of
  the written list is. A legacy property is dropped only when every item of it is
  accounted for and converts losslessly: it parsed and carries nothing mwg-rs can't hold
  (`xmp_import.legacy_region_items`: no circle or unknown shape, no PersonInImage, rRole,
  rCtype, identifier rId, Name in several languages, second ACDSee area, DataOnScreen
  unit or rotation, ...). Otherwise it is carried over verbatim, so **an item deleted
  from a kept property shows again** on the next read;
- with a legacy converter (the boxes module) mwg-rs gets the whole list and an item is
  in mwg-rs when the converter finds it there;
- without one (boxes off) a legacy item exactly as read (`same_region`, field for field)
  at the tail of the list, and not a region mwg-rs already stores, stays in its home and
  out of mwg-rs while its property is left as it is; every other region is written to
  mwg-rs (a renamed, described, tagged or confirmed item, every region before an
  appended one, and the other items of a property one of whose items was deleted or
  written), and a legacy item counts as in mwg-rs when a written region is in its place;
- the default merger hides a legacy item in the place of an earlier source's region,
  whatever its name, so an edited copy in mwg-rs shows once, and the next read lists the
  regions in the order the client saw (mwg-rs in written order, then the legacy items
  left home): indices hold across a write, but for an item deleted from a kept property;
- without a sidecar packet to compare with (no sidecar yet, or one exiv2 can't read) the
  list is written and an old sidecar file's legacy homes are kept.

Only the app's sidecar is rewritten; the media file's embedded packet is never touched,
and `mwg_sync.merge_packet` (adoption on index) does not copy legacy region properties
into a sidecar that already holds `mwg-rs:Regions`.

`xmp_import.parse_legacy_iptc_regions(xmp, dims=None)` reads ImageRegion whatever prefix
the packet binds (`Iptc4xmpExt:rbX`, `iptcExt:RbX`): rectangles; circles as their
bounding box (`rbRx` is relative to the width); polygons (`rbVertices`) as their bounding
box with the outline kept as the region's `polygon` (written as `cim:Polygon`); pixel
units divided by the image size (`dims`: the registered dims provider, else the packet's
`exif:PixelXDimension` / `tiff:ImageWidth`; a pixel region is skipped without one). The
Name (lang-alt) is the class; `rId` "unconfirmed" reads unconfirmed.

### Masks outside the regions (`masks`)

The one declared field this package owns itself (`custom_fields`, module id none): `masks`,
home `xmp:cim:Masks`, codec json, a list of `{class_name, cx, cy, w, h, mask_svg,
polygon?, conf?, obb?}`. It is where masks live while there is no region to hold them:
the segmentation module writes it while the boxes module is off, and the boxes module
adopts it into regions and removes it once every mask is a region (boxes README, "Masks
kept outside the regions"). This package only serializes it: `md.read(rel, ["masks"])`,
`md.write(rel, {"masks": [...]})`, `None` deletes. A plain property, so every part rewrite
carries it over verbatim.

### Hooks

The package never imports the modules that give these fields their meaning; they
plug in here:

| hook | signature | registered by |
|---|---|---|
| `register_regions_normalizer(name, fn)` | `fn(filepath, regions) -> regions or None`, before the regions are serialized (in place allowed; None keeps the list); runs on every write | boxes: `settle_obb` (a region with an `angle` gets its `obb` corners and bounds), `yolo_labels` (the YOLO label .txt) |
| `set_regions_merger(fn)` | `fn(*sources) -> regions`; sources are MWG, ACDSee, legacy IPTC, DataOnScreen, in that order | boxes (overlapping regions folded). Default `merge_exact`: the sources in turn, a region in the place (`region_geometry`) of an earlier source's left out, whatever its name |
| `set_legacy_converter(fn)` | `fn(item, written) -> bool`: the converted legacy item is in the written list | boxes. Default none: a legacy item is in mwg-rs when a written region is in its place (above) |
| `set_dims_provider(fn)` | `fn(filepath) -> (width, height)`, (0, 0) when unknown: what legacy pixel regions are divided by (`image_dims`; boxes settles oriented boxes in it) | this package's module (the displayed size: the files row, else a decode) |
| `register_after_write(name, fn)` | `fn(filepath, values)` after the packet is on disk; `values` is every part's value as written | the albums module: `albums` (its album_members mirror) |

`unregister_regions_normalizer(name)` / `unregister_after_write(name)` drop one;
`set_regions_merger(None)` / `set_legacy_converter(None)` / `set_dims_provider(None)`
restore the defaults. `image_dims(filepath, values=None)` is the size lookup and
`unreadable(filepath)` tells a sidecar exiv2 rejects. Merging regions is not offered here:
modules add regions through the boxes service. With the boxes module off: only regions
in exactly the same place fold, legacy homes convert only as above, and a region handed in with an
`angle` keeps it (`cim:Angle` in the region's Extensions, with Area as the unrotated box)
until a write with boxes on settles it into corners (see the boxes README).
The same registry is published to modules as `host.get_service("metadata").sidecar`.

### Writing and reading

- `sidecar.write(filepath, values, mirror=None, on_error=None, carry="")` -> the values
  as written, or None on failure (a release rule that fails fails the write). `mirror(filepath, values, after)` is the caller's DB
  mirror; it calls `after()` (the after-write hooks) inside its own transaction.
  Without a mirror the hooks run directly. `on_error(filepath, exc)` hears of a
  failure (the core records it for the UI). `carry` is extra property XML carried like
  a foreign property: a rebuild with the albums module off carries the album names
  salvaged from the broken sidecar (`mwg_fields.salvage_collection_names`,
  `sidecar.collections_xml`).
- A sidecar that parses as XML but that exiv2 rejects (a duplicate property, XMP Toolkit
  error 203) reads as empty. A write then carries every part it does not name over
  verbatim, hands those parts to the mirror and the after-write hooks as None (unknown:
  the albums module keeps album_members as they are) and runs no regions normalizer.
  Core `update_file` first calls `xmp_export.repair_sidecar`, which backs such a sidecar
  up under `.cim/xmp-backup/` (once per content) like one it cannot clean.
- stArea (the mwg-rs Area fields) is written in `http://ns.adobe.com/xmp/sType/Area#`
  (`mwg_fields.ST_AREA_URI`). Sidecars this app wrote with the URI it once used by
  mistake (`OLD_ST_AREA_URI`) still read, and any rewrite moves them to the right one.
- `sidecar.read_metadata(filepath)` is core `read_metadata` / `host.core.read_metadata`:
  `{regions, artist, language, event, catalog_sets, ai_generated, model_age, persons,
  genre, alt_of, page_count, file_data, analysis, flag, pose}` plus every part a module
  registered (`albums` while the albums module is on). Never raises.
- `sidecar.read_field(path, name)` reads one part (media or sidecar path).
- `sidecar.read_file_data(path)` / `decode_file_data(values)`: the `cim:Data` object
  behind core `file_data`.

Region sources other than MWG are parsed in `xmp_import` from the parsed packet
(`parse_acdsee_regions`, `parse_legacy_iptc_regions`, `parse_dataonscreen_regions`);
`sidecar.read_regions(values, filepath)` folds them. All three match keys without their
prefixes: exiv2 names a struct's fields with the prefix the packet binds (`acdRS:Name`,
`Iptc4xmpExt:RegionText`), not with its own registered one. `region_type` is set on each:
ACDSee's Type (else the Name), the IPTC Name, `text` for DataOnScreen.
