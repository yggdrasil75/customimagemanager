"""! @file
@brief Settings > Storage: what each disk holds (the page's Usage, static/tiers.js _diskRow).

Both front ends draw the `disks` of GET /api/tiers/status as they come: the sections, their
parts, labels and shades are the server's, so a library a module adds shows in both.
"""
import dearpygui.dearpygui as dpg

from . import schema

BAR_W, BAR_H = 680, 8
POLL_SECONDS = 4


def fmt_gb(b):
    """! @brief Bytes as the page's fmtGB writes them."""
    if b is None:
        return "-"
    return "{} GB".format(int(b / 1e9 + 0.5)) if b >= 1e10 else "{:.2f} GB".format(b / 1e9)


def fmt_count(n):
    """! @brief A file count in the server's words."""
    if n == 1:
        return schema.t("storage.file_count_one", "{n} file", n=1)
    return schema.t("storage.file_count", "{n} files", n="{:,}".format(n or 0))


def facts(disk):
    """! @brief The line beside a disk's name: its target and free space."""
    drive, out = disk.get("drive") or {}, []
    if disk.get("target") is not None:
        out.append(schema.t("storage.usage.target", "target {size}", size=fmt_gb(disk["target"])))
    if drive.get("total"):
        out.append(schema.t("storage.usage.drive", "{free} free of {total}",
                            free=fmt_gb(drive["free"]), total=fmt_gb(drive["total"])))
    return " - ".join(out)


def segments(disk, look, width=BAR_W):
    """! @brief A disk's bar: ([(x0, x1, color)], x of its target or None), the whole width being
    the whole disk."""
    cap = (disk.get("drive") or {}).get("total") or max(disk["bytes"], disk.get("target") or 0) or 1
    out, x = [], 0.0
    parts = [(p["bytes"], look.storage(g["color"], p["shade"])) for g in disk["groups"] for p in g["parts"]]
    for size, color in parts or [(disk["bytes"], look.c("gray", 400))]:
        end = min(width, x + width * size / cap)
        out.append((x, end, color))
        x = end
    target = disk.get("target")
    return out, None if target is None else min(width, width * target / cap)


class Usage:
    """! @brief The Usage part of the Storage page, read again every few seconds while it shows."""

    def __init__(self, app, parent):
        self.app = app
        dpg.add_text(schema.t("storage.usage.title", "Usage"), parent=parent, color=app.colors["warn"])
        dpg.add_group(parent=parent, tag="storage_usage")
        self.box = dpg.add_group(parent="storage_usage")
        self.drawn = None
        dpg.add_text(schema.t("common.loading", "Loading..."), parent=self.box, color=app.colors["muted"])
        dpg.add_separator(parent=parent)
        self.refresh()

    def refresh(self):
        """! @brief Read the status again, unless the page was left."""
        if dpg.does_item_exist(self.box):
            client = self.app.client
            self.app.bg(lambda: client.get("/api/tiers/status"), self.show, self.failed)

    def failed(self, _error):
        """! @brief The status could not be read: say so and try again."""
        if dpg.does_item_exist(self.box):
            self.drawn = None
            dpg.delete_item(self.box, children_only=True)
            dpg.add_text(schema.t("storage.usage.unavailable", "Status unavailable."), parent=self.box,
                         color=self.app.colors["muted"])
            self.app.after(POLL_SECONDS, self.refresh)

    def show(self, st):
        """! @brief Draw a status reply."""
        if not dpg.does_item_exist(self.box):
            return
        if not st.get("success"):
            self.failed(None)
            return
        self.app.after(POLL_SECONDS, self.refresh)
        usage = st.get("usage") or {}
        state = (st.get("disks"), usage.get("partial"), usage.get("refreshing"), st.get("tiers_measuring"), self.app.look)
        if state == self.drawn:
            return
        self.drawn = state
        dpg.delete_item(self.box, children_only=True)
        if usage.get("partial") or usage.get("refreshing") or st.get("tiers_measuring"):
            key, text = ("counting", "Counting...") if usage.get("partial") else ("remeasuring", "Measuring...")
            dpg.add_text(schema.t("storage.usage." + key, text), parent=self.box, color=self.app.colors["muted"])
        disks = st.get("disks") or []
        for disk in disks:
            self._disk(disk)
        self._row(self._table(), schema.t("storage.usage.total", "Total"), sum(d["bytes"] for d in disks),
                  sum(d["files"] for d in disks), self.app.colors["text"])

    def _table(self):
        """! @brief A name / size / files table."""
        t = dpg.add_table(parent=self.box, header_row=False, width=BAR_W, policy=dpg.mvTable_SizingFixedFit)
        dpg.add_table_column(parent=t, width_stretch=True)
        dpg.add_table_column(parent=t, width_fixed=True, init_width_or_weight=90)
        dpg.add_table_column(parent=t, width_fixed=True, init_width_or_weight=110)
        return t

    def _row(self, table, label, size, files, text, swatch=None, indent=0):
        """! @brief One line of a table, with its color in front."""
        with dpg.table_row(parent=table):
            with dpg.group(horizontal=True):
                if indent:
                    dpg.add_spacer(width=indent)
                if swatch is not None:
                    with dpg.drawlist(width=10, height=14):
                        dpg.draw_rectangle((0, 4), (9, 13), fill=swatch, color=swatch, rounding=2)
                dpg.add_text(label, color=text)
            dpg.add_text(fmt_gb(size), color=text)
            dpg.add_text(fmt_count(files), color=self.app.colors["muted"])

    def _disk(self, disk):
        """! @brief One disk: its name and facts, its bar with the target line, its list."""
        look, col = self.app.look, self.app.colors
        with dpg.table_row(parent=self._table()):
            with dpg.group(horizontal=True):
                dpg.add_text(disk["name"], color=col["text"])
                if disk.get("over"):
                    dpg.add_text(schema.t("storage.usage.over", "{size} over target", size=fmt_gb(disk["over"])),
                                 color=col["err"])
                dpg.add_text(facts(disk), color=col["muted"])
            dpg.add_text(fmt_gb(disk["bytes"]), color=col["text"])
            dpg.add_text(fmt_count(disk["files"]), color=col["muted"])
        bars, target = segments(disk, look)
        with dpg.drawlist(width=BAR_W + 2, height=BAR_H + 4, parent=self.box):
            dpg.draw_rectangle((0, 2), (BAR_W, 2 + BAR_H), fill=look.c("gray", 900), color=look.c("gray", 700))
            for x0, x1, color in bars:
                dpg.draw_rectangle((x0, 2), (x1, 2 + BAR_H), fill=color, color=color, thickness=0)
            if target is not None:
                dpg.draw_line((target, 0), (target, BAR_H + 4), color=col["text"], thickness=2)
        table = self._table()
        for g in disk["groups"]:
            self._row(table, g["label"], g["bytes"], g["files"], col["text"], look.storage(g["color"]))
            for p in g["parts"]:
                self._row(table, p["label"], p["bytes"], p["files"], col["muted"],
                          look.storage(g["color"], p["shade"]), indent=14)
        dpg.add_spacer(height=6, parent=self.box)