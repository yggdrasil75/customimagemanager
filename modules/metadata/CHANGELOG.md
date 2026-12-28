# metadata changelog

## 0.9.2

- The sidecar packet moved here from the core (`sidecar.py`): the one writer that rewrites a sidecar as a whole (core `update_file` calls `sidecar.write`), with a registry of sidecar parts and hooks for regions normalizers, the regions merger, the legacy region converter, the dims provider and after-write work. Published as `metadata.sidecar`; core `read_metadata` is `sidecar.read_metadata`.
- No region policy of its own: without the boxes module the default merger hides a legacy region in exactly the place of an earlier one (whatever its name) and an oriented box keeps its rotation as `cim:Angle`, so no region data is lost.
- Legacy regions (ACDSee, IPTC ImageRegion, DataOnScreen) are read with any namespace prefix, in pixels or normalized, circles and polygons included; a legacy property is dropped only when every item converts losslessly and is in mwg-rs or was deleted by the user.
- Parts can carry their owned properties over verbatim on writes that leave them alone; the `albums` part (mwg-coll) is built here and registered by the albums module, and a sidecar rebuild with the albums module off keeps album names salvaged from the old sidecar.
- Pixel-size tags stay read-only except a write that sets one to the picture's stored size; property patches keep an exiv2 `.exv` sidecar in step.
- The service's `xmp_packet(target)` (the XMP a file resolves to) and feature actions on `annot.description` (`get`, `write`, `append`, `clear`) that check the file's access.
- Shared helpers instead of copies: namespace URIs, the xpacket wrapper, packet parsing, `try_int` and `png_text.write_path`.
- With the boxes module off, renaming, describing or deleting a legacy region sticks (no duplicate, no dropped edit), an mwg-rs region written while boxes was on is never dropped as a copy of a legacy one, and an appended region no longer moves ahead of legacy ones.
- A sidecar that parses as XML but that exiv2 rejects no longer loses its regions, analysis, flag, pose, animation timing or albums on an unrelated write: those parts are carried over verbatim; `repair_sidecar` backs such a sidecar up first. `sidecar.unreadable(path)` tells one.
- stArea is written with its real namespace `http://ns.adobe.com/xmp/sType/Area#`, so other programs read the region areas; sidecars written with the old URI still read and are migrated by any rewrite.
- The region merger is no longer offered through the service (`merge_regions` dropped); modules add regions through the boxes service.
- Error messages from the description feature actions and the album salvage on rebuild are translated.
- The `meta:` / `exif:` / `iptc:` / `xmp:` search tokens and the `/api/<format>/schema` routes are gated on the matching metadata feature.
- The declared field `masks` (`cim:Masks`, JSON): masks with no region to hold them, written by segmentation while the boxes module is off and adopted into regions by boxes.
- The description feature actions' access errors and the album salvage error no longer fail with a NameError.
- Removed the unused `static/metadata_tabs.js` (the EXIF / IPTC / XMP tabs are registered with `register_controls_pane`).

## 0.9.3

- The EXIF, IPTC and XMP tabs are declared panels (editors.py), so the desktop app has them too (it only offered the web app before). EXIF edits writable tags in the kind their type asks for (enums as dropdowns, dates with the core date-time picker) and Save writes only what changed; camera-recorded tags show read-only in place. exif_editor / iptc_editor / xmp_editor (.js, .css, templates) are no longer loaded.
- Date taken is declared for both front ends (the row under the description and its editor, with the core date and time pickers); metadata_dates.js is no longer loaded.

## 0.9.4

- `exif_export.copy_embedded(..., orientation=)` writes the given EXIF orientation instead of the source file's (the actions module's image tools store upright JXL pixels with orientation 1).

## 0.9.5

- Image tools and upscales keep the file's metadata again: `copy_embedded` gave up on all of it when the picture had no color profile, a padded or a broken one, and for every WebP and TIFF. It copies each block on its own now.
- A JPEG or WebP with a broken color profile shows its EXIF, IPTC and XMP; exiv2 refused the whole file.
- A CMYK profile is not put onto a result that is no longer CMYK.
- The EXIF, IPTC and XMP tabs declare that they are for images and videos (`kinds`); the web page and the desktop app no longer know them by name.

## 0.9.6

- The metadata reindex is the job `metadata_reindex` (live, priority 3).
