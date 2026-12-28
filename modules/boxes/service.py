"""! @file
@brief The `boxes` service: a file's regions read, changed and written through core
update_file (the metadata package's sidecar writer serializes them as mwg-rs), the
sidecar writer's regions policy (merger, legacy converter, oriented-box settling, YOLO
label files), the overlay draw items and the class list.

Every index this service takes or returns is a canonical index: the position in the
list `get(rel)` returns, which is the list /api/metadata serves (see regions.order).
"""
import os
import threading

import common

from . import labels as L
from . import regions as R

# How closely a written region must cover a legacy item for the item to count as converted.
REPRESENT_IOU = 0.9


class Boxes:

    def __init__(self, host):
        self.host = host
        self._classes_lock = threading.Lock()

    @staticmethod
    def merge(*sources, rule="overlap"):
        """! @brief Region lists folded into one, earlier sources winning: a duplicate fills
        the kept region's empty fields. `rule`: regions.MERGE_RULES ("overlap", or
        "same_kind" for a detection run's boxes)."""
        return R.merge_regions(*sources, rule=rule)

    @staticmethod
    def overlap(a, b, iou_thresh=0.5, center_thresh=0.04):
        return R.regions_overlap(a, b, iou_thresh, center_thresh)

    @staticmethod
    def same_object(a, b):
        """! @brief The "contain" duplicate rule (regions.same_object): same class and the
        same object by IoU or containment."""
        return R.same_object(a, b)

    @staticmethod
    def duplicates(regions, rule="contain"):
        """! @brief (kept, duplicates) of one region list (regions.split_duplicates)."""
        return R.split_duplicates(regions, rule)

    @staticmethod
    def order(regions, by="stored"):
        """! @brief The regions in an order (regions.ORDERS); "stored" keeps the canonical one."""
        return R.order(regions, by)

    def _abs(self, rel):
        """! @brief The media path of a library-relative path (an absolute one is kept)."""
        if os.path.isabs(str(rel)):
            return rel
        return self.host.safe_path(self.host.media_dir, rel)

    def get(self, rel):
        """! @brief A file's regions in canonical order ([] when it has none or is missing)."""
        fp = self._abs(rel)
        if not fp or not os.path.exists(fp):
            return []
        return list(self.host.core.read_metadata(fp).get("regions") or [])

    def _write(self, rel, regions, extra=None):
        """! @brief Replace a file's regions through update_file.
        @param extra  counts of what the write does ({"added": 2}); 0 when it failed.
        @return {"success", "regions", "changed", "error"?}: after a failure `regions` is
                what the file still holds."""
        fp = self._abs(rel)
        if not fp or not os.path.exists(fp):
            return self._failed(rel, self.host.core.t("errors.file_not_found", None), extra)
        res = self.host.update_file(fp, set={"regions": regions})
        out = {"success": bool(res.get("success")), "regions": regions,
               "changed": res.get("changed", [])}
        if not out["success"]:
            return self._failed(rel, res.get("error") or self.host.core.t("errors.save_failed", None), extra)
        out.update(extra or {})
        return out

    def _failed(self, rel, error, extra=None):
        """! @brief The reply for a change that did not reach the file."""
        return {"success": False, "regions": self.get(rel), "changed": [], "error": error, **dict.fromkeys(extra or {}, 0)}

    def _unknown(self, regions, indices):
        """! @brief The error text when an index names no region of the file, else None: the
        file's boxes changed since the caller read them."""
        bad = sorted(i for i in indices if not 0 <= i < len(regions))
        return self.host.core.t("boxes.errors.no_such_box", None, index=bad[0]) if bad else None

    def set(self, rel, regions):
        """! @brief Replace a file's regions (as given, in that order)."""
        return self._write(rel, [dict(r) for r in regions or []])

    def add(self, rel, regions, merge=True, rule="overlap"):
        """! @brief Add regions after the file's own. With `merge`, one that is the same
        region as an existing one (regions.MERGE_RULES[rule]) fills that region's empty
        fields instead of being added."""
        cur = self.get(rel)
        new = [dict(r) for r in regions or []]
        out = R.merge_regions(cur, new, rule=rule) if merge else cur + new
        return self._write(rel, out, {"added": len(out) - len(cur)})

    def remove(self, rel, which):
        """! @brief Drop regions: `which` is a canonical index, a list of them, or
        fn(region) -> True for the ones to drop."""
        cur = self.get(rel)
        if callable(which):
            drop = {i for i, r in enumerate(cur) if which(r)}
        else:
            drop = {int(i) for i in ([which] if isinstance(which, int) else which or [])}
            bad = self._unknown(cur, drop)
            if bad:
                return self._failed(rel, bad, {"removed": 0})
        kept = [r for i, r in enumerate(cur) if i not in drop]
        return self._write(rel, kept, {"removed": len(cur) - len(kept)})

    def confirm(self, rel, indices=None):
        """! @brief Confirm regions by canonical index (None: every one)."""
        cur = self.get(rel)
        pick = None if indices is None else {int(i) for i in indices}
        bad = self._unknown(cur, pick or ())
        if bad:
            return self._failed(rel, bad, {"confirmed": 0})
        n = 0
        for i, r in enumerate(cur):
            if pick is None or i in pick:
                r["confirmed"] = True
                n += 1
        return self._write(rel, cur, {"confirmed": n})

    def review(self, rel, decisions):
        """! @brief Apply review decisions [{index, action, name?}]: "accept" confirms
        (renamed when a name is given), "deny" removes, "rename" renames.
        A decision on a box the file does not have refuses them all.
        @return {"success", "accepted", "denied", "remaining_unconfirmed", "error"?}."""
        def left(regions):
            return sum(1 for r in regions if not r.get("confirmed"))
        cur = self.get(rel)
        by_idx = {}
        for dec in decisions or []:
            try:
                by_idx[int(dec.get("index"))] = dec
            except (TypeError, ValueError, AttributeError):
                continue
        bad = self._unknown(cur, by_idx)
        if bad:
            return {"success": False, "accepted": 0, "denied": 0, "remaining_unconfirmed": left(cur), "error": bad}
        kept, accepted, denied = [], 0, 0
        for i, r in enumerate(cur):
            dec = by_idx.get(i)
            if not dec:
                kept.append(r)
                continue
            act = (dec.get("action") or "").lower()
            nm = (dec.get("name") or "").strip()
            if act == "deny":
                denied += 1
                continue
            if act == "accept":
                if nm:
                    r["class_name"] = nm
                r["confirmed"] = True
                accepted += 1
            elif act == "rename" and nm:
                r["class_name"] = nm
            kept.append(r)
        res = self._write(rel, kept, {"accepted": accepted, "denied": denied})
        return {"remaining_unconfirmed": left(res["regions"]),
                **{k: res[k] for k in ("success", "accepted", "denied", "error") if k in res}}

    def dims(self, filepath):
        """! @brief A picture's displayed (width, height): the metadata package's
        sidecar.image_dims (its files row, else a decode); (0, 0) when unknown."""
        return self.host.get_service("metadata").sidecar.image_dims(filepath) or (0, 0)

    def overlay(self, rel, by="area", regions=None, **opts):
        """! @brief The overlay draw items of a file's regions (regions.draw_items).
        @param regions  draw these (a front end's live, unsaved list) instead of the
                        file's own; `rel` may then be None.
        @param opts     regions.draw_items' active / pinned / decisions / pinned_text."""
        if regions is None:
            regions = self.get(rel) if rel else []
        return R.draw_items(regions, by, **opts)

    def provider(self, rel, context):
        """! @brief The core overlay provider (host.register_overlay): the regions the viewer
        holds (context `regions`, else the file's saved ones) with its `active`, `pinned`
        and `decisions`, in context `order` (default "stored": what the viewers pass)."""
        regions = context.get("regions")
        by = context.get("order") or "stored"
        active, decisions = context.get("active"), context.get("decisions")
        return self.overlay(rel, by if by in R.ORDERS else "stored",
                            regions=regions if isinstance(regions, list) else None,
                            active=active if isinstance(active, int) and not isinstance(active, bool) else None,
                            pinned=context.get("pinned"),
                            decisions=decisions if isinstance(decisions, dict) else None,
                            pinned_text=self.host.core.t("boxes.ui.this_one", None),
                            unnamed=self.host.core.t("boxes.ui.unnamed", None))

    def represented(self, item, written):
        """! @brief The legacy converter: True when a converted legacy region is in the
        written list, as a region whose class or name (mwg-rs:Name) is the item's name and
        whose box covers it (IoU >= REPRESENT_IOU), with an outline when it has one."""
        if item is None or not R.region_valid(item):
            return False
        for w in written or []:
            if not isinstance(w, dict) or not R.region_valid(w):
                continue
            if (item.get("class_name") or "") not in (w.get("class_name") or "", w.get("region_name") or ""):
                continue
            if item.get("polygon") and len(w.get("polygon") or ()) != len(item["polygon"]):
                continue
            if common.iou_center(w, item) >= REPRESENT_IOU:
                return True
        return False

    def adopt_masks(self, rel):
        """! @brief Fold a file's `masks` field (masks kept outside the regions while this
        module was off, metadata README) into its regions: a mask already there is skipped,
        one over a maskless region of its class (`represented`) fills its mask, any other is
        added as an unconfirmed region. The field is removed only when every mask is in the
        regions as written (masked_in), else kept.
        @return {"adopted": number of masks, "released": field removed}."""
        md = self.host.get_service("metadata")
        fp = self._abs(rel)
        if not fp or not os.path.exists(fp):
            return {"adopted": 0, "released": False}
        masks = [m for m in md.read(fp, ["masks"]).get("masks") or []
                 if isinstance(m, dict) and R.region_valid(m) and m.get("mask_svg")]
        if not masks:
            return {"adopted": 0, "released": False}
        new = [{**m, "confirmed": False, "region_tags": [], "region_description": ""} for m in masks]
        cur = self.get(fp)
        out = [dict(r) for r in cur]
        for n in new:
            if self.masked_in(n, out):
                continue
            bare = {k: v for k, v in n.items() if k != "polygon"}
            hit = next((r for r in out if not R.mask_d(r) and self.represented(bare, [r])
                        and (not r.get("polygon") or r["polygon"] == n.get("polygon"))), None)
            if hit is None:
                out.append(n)
                continue
            hit["mask_svg"] = n["mask_svg"]
            for k in ("polygon", "conf", "obb"):
                if n.get(k) is not None and not hit.get(k):
                    hit[k] = n[k]
        if out != cur and not self._write(fp, out).get("success"):
            return {"adopted": 0, "released": False}
        written = self.get(fp)
        if not all(self.masked_in(m, written) for m in masks):
            return {"adopted": len(masks), "released": False}
        released = bool(md.write(fp, {"masks": None}).get("success"))
        return {"adopted": len(masks), "released": released}

    def masked_in(self, mask, regions):
        """! @brief True when a mask is in `regions` losslessly: a region of its class (or
        name) over its box (IoU >= REPRESENT_IOU) holding exactly its mask paths (a bare
        path is the underscan one; empty variants do not count) and outline."""
        want = R.mask_paths(mask.get("mask_svg"))
        for r in regions or []:
            if (isinstance(r, dict) and want and R.mask_paths(r.get("mask_svg")) == want
                    and (not mask.get("polygon") or r.get("polygon") == mask["polygon"])
                    and self.represented(mask, [r])):
                return True
        return False

    def adopt_all_masks(self):
        """! @brief adopt_masks for every file the metadata search index lists with a
        `masks` field (cim:Masks). @return the number of files whose masks were adopted."""
        rels = [r[0] for r in self.host.db().execute(
            "SELECT rel_path FROM metadata_index WHERE ns='xmp' AND tag='cim:Masks'").fetchall()]
        n = 0
        for rel in self.host.thread_manager.paced(rels):
            try:
                n += bool(self.adopt_masks(rel)["adopted"])
            except Exception as e:
                self.host.logger.error(f"boxes: adopting the masks of {rel}: {e}")
        return n

    @staticmethod
    def settle_in(regions, width, height):
        """! @brief Oriented boxes (an `angle`) settled into corners and bounds in a picture of
        width x height pixels, in place (what a detection pass needs before its masks).
        @return regions."""
        return R.settle_obb(regions, width, height)

    @staticmethod
    def fold_background(insts, person_regions, out):
        """! @brief Background detection instances into the people pass's region lists
        (regions.fold_background): a person mask joins the person box it overlaps."""
        R.fold_background(insts, person_regions, out)

    def settle(self, filepath, regions):
        """! @brief The `settle_obb` regions normalizer: a region handed in with an `angle`
        (a detector's xywhr) gets its 4 corners and axis-aligned bounds in the displayed
        picture's pixels (dims); with the size unknown it keeps the angle for later."""
        if not R.needs_settle(regions):
            return None
        W, H = self.dims(filepath)
        return R.settle_obb(regions, W, H)

    def labelable(self, filepath):
        """! @brief True for a picture or video (a YOLO label file may live beside it)."""
        media = self.host.media
        ext = os.path.splitext(filepath)[1].lower()
        return bool(media.is_video(filepath) or ext in media.IMAGE_EXTS
                    or ext in media.library_image_exts())

    def sync_labels(self, filepath, regions):
        """! @brief The `yolo_labels` regions normalizer: the label .txt follows the regions."""
        with self._classes_lock:
            if L.sync_label_file(filepath, regions, self.classes(), self.labelable):
                self.save_classes()
        return None

    def classes(self):
        """! @brief The live class list (config["classes"]; mutate through add_classes)."""
        cls = self.host.config.get("classes")
        if not isinstance(cls, list):
            cls = ["object"]
            self.host.config["classes"] = cls
        return cls

    def load_classes(self):
        """! @brief Read classes.txt into the class list (kept as is when the file is absent)."""
        names = L.load_classes(self.host.media_dir)
        if names:
            self.classes()[:] = names

    def save_classes(self):
        L.save_classes(self.host.media_dir, self.classes())

    def add_classes(self, names):
        """! @brief Add class names the list lacks and save it. @return True when it grew."""
        with self._classes_lock:
            grew = L.add_classes(self.classes(), list(names or []))
            if grew:
                self.save_classes()
        return grew

    def labels(self):
        """! @brief The box label pool: the class list (without "object") plus every
        `labels.pool` answer (people's names, ...), sorted."""
        pool = {n for n in self.classes() if n and n != "object"}
        for extra in self.host.emit("labels.pool"):
            pool.update(extra or [])
        return sorted(pool)
