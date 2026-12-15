"""! @file
@brief YOLO label files and the class list (classes.txt).

Every picture or video with confirmed regions gets a `<stem>.txt` beside it, one line
per confirmed region: `<class id> <cx> <cy> <w> <h>` (normalized, 6 decimals), the id
being the class's position in `<media>/classes.txt`. The label file follows each
regions write (a regions normalizer of the sidecar writer) and is removed when no
confirmed region is left. Debug regions (trainer validation output) and regions without
a class or a box are never written. Beside a plain-text book or a song, `<stem>.txt` is
the book itself or the song's notes: no label file is written there.

The class list is the app-wide pool of class names (`config["classes"]`): detectors,
the VLM and the pipeline add to it, the trainer renumbers nothing (a class keeps its id
once listed).
"""
import os

# The class list's file name, in the media folder.
CLASSES_FILE = "classes.txt"


def classes_path(media_dir):
    return os.path.join(media_dir, CLASSES_FILE)


def load_classes(media_dir):
    """! @brief The class names in classes.txt (blank lines skipped), [] when absent."""
    p = classes_path(media_dir)
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


def save_classes(media_dir, classes):
    """! @brief Write the class list, one name per line."""
    with open(classes_path(media_dir), "w", encoding="utf-8") as f:
        f.writelines(c + "\n" for c in classes)


def add_classes(classes, names):
    """! @brief Append the names the list lacks (in place). @return True when it grew."""
    grew = False
    for n in names:
        if isinstance(n, str) and n and n not in classes:
            classes.append(n)
            grew = True
    return grew


def label_path(filepath):
    return os.path.splitext(filepath)[0] + ".txt"


def _usable(r):
    """! @brief True for a confirmed, non-debug region with a class and a box."""
    if not isinstance(r, dict):
        return False
    name = r.get("class_name")
    return (r.get("confirmed", True) and not r.get("debug")
            and isinstance(name, str) and name != ""
            and all(k in r for k in ("cx", "cy", "w", "h")))


def label_lines(regions, classes):
    """! @brief The label file's lines for `regions` (the classes must be listed already)."""
    out = []
    for r in regions or []:
        if not _usable(r) or r["class_name"] not in classes:
            continue
        try:
            out.append(f"{classes.index(r['class_name'])} {float(r['cx']):.6f} {float(r['cy']):.6f} "
                       f"{float(r['w']):.6f} {float(r['h']):.6f}\n")
        except (TypeError, ValueError):
            continue
    return out


def sync_label_file(filepath, regions, classes, labelable):
    """! @brief Write the confirmed regions as a YOLO label .txt beside the file, or remove
    it when none is left. New class names are appended to `classes` (in place).
    @param labelable  fn(filepath) -> True for a picture or video (a label file may live
                      beside it).
    @return True when `classes` grew (the caller saves the list)."""
    txt = label_path(filepath)
    if os.path.abspath(txt) == os.path.abspath(filepath) or not labelable(filepath):
        return False
    usable = [r for r in regions or [] if _usable(r)]
    grew = add_classes(classes, [r["class_name"] for r in usable])
    lines = label_lines(usable, classes)
    if not lines:
        if os.path.exists(txt):
            os.remove(txt)
        return grew
    with open(txt, "w") as f:
        f.writelines(lines)
    return grew
