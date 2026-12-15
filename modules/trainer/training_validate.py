"""! @file
@brief training_validate.py - compare a trained model's predictions against the
ground-truth boxes on the same images, classify the differences, and score it.

Per image we greedily match predicted boxes to ground-truth boxes of the SAME
class by highest IoU, then label each box:

    correct    matched, IoU >= iou_ok
    tightened  matched, IoU in [iou_min, iou_ok), prediction is smaller than GT
    loosened   matched, IoU in [iou_min, iou_ok), prediction is larger than GT
    shifted    matched, IoU in [iou_min, iou_ok), similar area (moved, not resized)
    dropped    a GT box with no prediction (model missed it)
    added      a prediction with no GT box (model invented it)
    dup_gt     a GT box that duplicates an earlier GT box of the same class
               (double-tagged). Not scored: the model isn't blamed for it.
    dup_pred   an unmatched prediction sitting on another prediction of the
               same class (the model boxed one object twice). Scored as FP.
    (Duplicates follow the boxes module's "contain" rule; with it off there are none.)

Accuracy is reported two ways so callers can pick a bound:
    mean_iou   average IoU over matched pairs (0..1)
    f1         detection F1 at iou_ok (added=FP, dropped=FN, correct=TP)

overlay_items() turns one image's diff into core overlay draw items.

Nothing here writes anything; it just reports. The trainer route decides what to
do with the diffs (show them, let the user confirm, maybe retrain).
"""
import common
from modules import overlay_kit as ov


_iou = common.iou_center


def _area(b):
    return max(1e-9, b["w"] * b["h"])


COUNT_KEYS = ("correct", "tightened", "loosened", "shifted", "dropped", "added",
              "dup_gt", "dup_pred")

def diff_image(gt, pred, iou_ok=0.7, iou_min=0.3, area_tol=0.15, bx=None):
    """! @brief Compare one image's ground-truth vs predicted boxes.

    Returns {boxes:[...], counts:{...}, matched:[(iou)], mean_iou}. Each box entry
    carries enough to draw it and to explain the verdict.
    @param bx  the boxes service, whose duplicate rule (duplicates / same_object) finds
               dup_gt and dup_pred; None (the module off): no duplicates are told apart.
    """
    gt, gt_dups = bx.duplicates(gt) if bx else (list(gt or []), [])
    pred = list(pred or [])
    used_pred = set()
    boxes = []
    counts = dict.fromkeys(COUNT_KEYS, 0)
    ious = []
    for g in gt_dups:
        counts["dup_gt"] += 1
        boxes.append({"verdict": "dup_gt", "class_name": (g.get("class_name") or "").strip(),
                      "iou": 0.0, "gt": g, "pred": None})

    # Greedy: for each GT box, take the best-IoU unused prediction of same class.
    for gi, g in enumerate(gt):
        gname = (g.get("class_name") or "").strip()
        best_j, best_iou = -1, 0.0
        for j, p in enumerate(pred):
            if j in used_pred:
                continue
            if (p.get("class_name") or "").strip() != gname:
                continue
            v = _iou(g, p)
            if v > best_iou:
                best_iou, best_j = v, j
        if best_j >= 0 and best_iou >= iou_min:
            used_pred.add(best_j)
            p = pred[best_j]
            ious.append(best_iou)
            if best_iou >= iou_ok:
                verdict = "correct"
            else:
                ar = _area(p) / _area(g)
                if ar < 1 - area_tol:
                    verdict = "tightened"   # prediction smaller than truth
                elif ar > 1 + area_tol:
                    verdict = "loosened"    # prediction larger than truth
                else:
                    verdict = "shifted"
            counts[verdict] += 1
            boxes.append({"verdict": verdict, "class_name": gname, "iou": round(best_iou, 3),
                          "gt": g, "pred": p})
        else:
            counts["dropped"] += 1
            boxes.append({"verdict": "dropped", "class_name": gname, "iou": 0.0,
                          "gt": g, "pred": None})

    # Any prediction not matched to a GT box is an addition. If it sits on a GT
    # box of a DIFFERENT class it's a misclassification (the model saw the logo
    # but named it wrong) rather than a detection on background - tag it.
    matched = [pred[j] for j in used_pred]
    for j, p in enumerate(pred):
        if j in used_pred:
            continue
        pname = (p.get("class_name") or "").strip()
        if bx and any(bx.same_object(m, p) for m in matched):
            counts["dup_pred"] += 1
            boxes.append({"verdict": "dup_pred", "class_name": pname, "iou": 0.0,
                          "gt": None, "pred": p})
            continue
        matched.append(p)     # a later same-object pred is a dup of THIS one
        counts["added"] += 1
        best_g, best_iou = None, 0.0
        for g in gt:
            if (g.get("class_name") or "").strip() == pname:
                continue
            v = _iou(g, p)
            if v > best_iou:
                best_iou, best_g = v, g
        row = {"verdict": "added", "class_name": pname, "iou": 0.0, "gt": None, "pred": p}
        if best_g is not None and best_iou >= iou_min:
            row["confused_with"] = (best_g.get("class_name") or "").strip()
            row["iou"] = round(best_iou, 3)
        boxes.append(row)

    mean_iou = sum(ious) / len(ious) if ious else (1.0 if not gt and not pred else 0.0)
    return {"boxes": boxes, "counts": counts, "mean_iou": round(mean_iou, 4)}


def propose_image(pred):
    """! @brief For a NEW image with no ground truth: turn the model's raw predictions
    into review rows without scoring anything. Every predicted box is a proposal
    the human can Accept as the image's first label. Returns the same shape as
    diff_image so the frontend renders it identically, but carries no verdicts
    that would pollute the accuracy score - the caller must NOT feed this into
    aggregate().
    """
    pred = list(pred or [])
    counts = dict.fromkeys(COUNT_KEYS, 0)
    boxes = []
    for p in pred:
        # 'added' verdict + pred set is exactly what trAccept() writes as the new
        # label, and it renders under the existing 'added' chip/colour.
        boxes.append({"verdict": "added",
                      "class_name": (p.get("class_name") or "").strip(),
                      "iou": 0.0, "gt": None, "pred": p})
    counts["added"] = len(boxes)
    return {"boxes": boxes, "counts": counts, "mean_iou": None, "n_pred": len(boxes)}


def aggregate(per_image, iou_ok=0.7):
    """! @brief Roll per-image diffs into a dataset score.

    TP = correct (matched at/above iou_ok); everything matched below counts as a
    localisation issue but still a detection (so it's a TP for F1, tracked
    separately as 'loc_issues'); FP = added; FN = dropped.
    """
    c = dict.fromkeys(COUNT_KEYS, 0)
    ious = []
    wrong_class = 0
    for r in per_image:
        for k in c:
            c[k] += r["counts"].get(k, 0)
        for b in r["boxes"]:
            if b["pred"] is not None and b["gt"] is not None:
                ious.append(b["iou"])
            if b.get("confused_with"):
                wrong_class += 1

    tp = c["correct"] + c["tightened"] + c["loosened"] + c["shifted"]  # detected
    fp = c["added"] + c["dup_pred"]
    fn = c["dropped"]
    strict_tp = c["correct"]  # detected AND well-localised
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    strict_prec = strict_tp / (strict_tp + fp + (tp - strict_tp)) if (strict_tp + fp + (tp - strict_tp)) else 0.0
    mean_iou = sum(ious) / len(ious) if ious else 0.0
    loc_issues = c["tightened"] + c["loosened"] + c["shifted"]
    return {
        "counts": c,
        "mean_iou": round(mean_iou, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "strict_precision": round(strict_prec, 4),
        "loc_issues": loc_issues,
        "added_wrong_class": wrong_class,   # subset of 'added' landing on another class's GT
        "n_gt": tp + fn,
        "n_pred": tp + fp,
    }

## @brief Overlay tone of each verdict: matched well (ok), matched but off (warn), missed
# (danger), a prediction with no truth (accent2: a false positive), your own duplicate
# (accent3).
VERDICT_TONES = {"correct": "ok", "tightened": "warn", "loosened": "warn", "shifted": "warn",
                 "dropped": "danger", "added": "accent2", "dup_pred": "accent2", "dup_gt": "accent3"}


def _xywh(b):
    """! @brief A centre-form box {cx, cy, w, h} as [x, y, w, h], or None."""
    try:
        w, h = float(b["w"]), float(b["h"])
        return [float(b["cx"]) - w / 2, float(b["cy"]) - h / 2, w, h]
    except (KeyError, TypeError, ValueError):
        return None


def overlay_items(boxes, text):
    """! @brief One image's diff (diff_image / propose_image "boxes") as core overlay draw
    items (modules/overlay_kit.py) over the editor's own boxes (your ground truth): a missed
    truth box a heavy solid rect in "danger", your duplicate a thick dotted one in
    "accent3", each prediction a dashed rect in its VERDICT_TONES tone ("danger" when it
    landed on another class), each labeled above its top edge.
    @param text  text(key, default, **params) -> the translated label; keys
                 overlay_missed / overlay_your_dup (cls), overlay_dup / overlay_added (cls,
                 conf), overlay_wrong (cls, conf, other), overlay_match (cls, conf, iou).
    @return [draw item]."""
    out = []
    for b in boxes or []:
        verdict, cls = b.get("verdict"), b.get("class_name") or ""
        if verdict in ("dropped", "dup_gt"):
            box = _xywh(b.get("gt") or {})
            if box:
                miss = verdict == "dropped"
                out.append(ov.rect(box, tone=VERDICT_TONES[verdict], line="heavy" if miss else "thick",
                                   dash="solid" if miss else "dotted", label_at="above", ink="ink_dark",
                                   label=text("overlay_missed" if miss else "overlay_your_dup", None, cls=cls)))
            continue
        pred = b.get("pred") or {}
        box = _xywh(pred)
        if not box:
            continue
        conf = f" {float(pred['conf']):.2f}" if pred.get("conf") is not None else ""
        tone = VERDICT_TONES.get(verdict, "muted")
        if verdict == "dup_pred":
            label = text("overlay_dup", None, cls=cls, conf=conf)
        elif verdict == "added" and b.get("confused_with"):
            tone = "danger"
            label = text("overlay_wrong", "{cls}{conf} != {other}", cls=cls, conf=conf, other=b["confused_with"])
        elif verdict == "added":
            label = text("overlay_added", "+ {cls}{conf}", cls=cls, conf=conf)
        else:
            label = text("overlay_match", "{cls}{conf} IoU {iou}", cls=cls, conf=conf,
                         iou=f"{float(b.get('iou') or 0):.2f}")
        out.append(ov.rect(box, tone=tone, line="normal", dash="dashed", label=label,
                           label_at="above", ink="ink_dark"))
    return out
