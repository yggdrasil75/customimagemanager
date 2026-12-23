"""! @file
@brief A Word document (.docx) as HTML sections: headings, character formatting, links,
lists, tables, footnotes and pictures, read from the package's own XML. The result still goes
through the reader's sanitizer (book_index.sanitize_html)."""
import html
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from urllib.parse import unquote

_EMU_PER_PX = 9525
_MARKS = (("b", "strong"), ("i", "em"), ("u", "u"), ("s", "s"), ("sub", "sub"), ("sup", "sup"),
          ("mark", "mark"))
_SKIP = {"del", "moveFrom", "pPr", "rPr", "tblPr", "sdtPr", "sdtEndPr", "instrText", "delText", "rt",
         "tblGrid", "sectPr"}
_WRAPPERS = {"sdt", "sdtContent", "customXml", "ins", "moveTo", "smartTag"}
_LIST_TYPE = {"lowerLetter": "a", "upperLetter": "A", "lowerRoman": "i", "upperRoman": "I"}


def _name(el):
    """! @brief An element's name without its namespace (transitional and strict differ)."""
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _attr(el, name, default=None):
    """! @brief An attribute by its name without the namespace."""
    if el is None:
        return default
    return next((v for k, v in el.attrib.items() if k.rsplit("}", 1)[-1] == name), default)


def _child(el, *path):
    """! @brief The first descendant along a path of child names, or None."""
    for n in path:
        el = next((c for c in el if _name(c) == n), None) if el is not None else None
    return el


def _int(v, default=0):
    """! @brief A number out of an attribute."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _on(el):
    """! @brief A toggle property's state: None when it is absent."""
    return None if el is None else str(_attr(el, "val", "1")).lower() not in ("0", "false", "none", "off")


class _Document:
    """! @brief One package being converted.
    @property is_image  fn(name) -> True for a picture the reader can show.
    @property asset     fn(member) -> the src of a picture inside the package."""

    def __init__(self, z, is_image, asset):
        """! @brief Read the parts a conversion needs."""
        self.z, self.is_image, self.asset = z, is_image, asset
        self.names = set(z.namelist())
        self.styles = self._styles()
        self.numbering = self._numbering()
        self.notes = {"footnoteReference": self._notes("word/footnotes.xml", "footnote"),
                      "endnoteReference": self._notes("word/endnotes.xml", "endnote")}
        self.rels = self._rels("word/document.xml")
        self.counters, self.boxes, self.used, self.note_no = {}, [], [], 0

    # -- parts ------------------------------------------------------------------------
    def _part(self, name):
        """! @brief A part's root element, or None when it is missing or damaged."""
        try:
            return ET.fromstring(self.z.read(name))
        except (KeyError, ET.ParseError, zipfile.BadZipFile):
            return None

    def _rels(self, part):
        """! @brief {relationship id: (target, external)} of a part; inside targets are
        member names."""
        d, f = posixpath.split(part)
        root, out = self._part(f"{d}/_rels/{f}.rels"), {}
        for r in root if root is not None else ():
            target, ext = r.get("Target") or "", r.get("TargetMode") == "External"
            if not ext:
                target = unquote(target)
                target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(f"{d}/{target}")
            out[r.get("Id")] = (target, ext)
        return out

    def _styles(self):
        """! @brief {style id: its element's name, parent and properties}."""
        root, out = self._part("word/styles.xml"), {}
        for s in root if root is not None else ():
            if _name(s) == "style":
                out[_attr(s, "styleId")] = {"name": str(_attr(_child(s, "name"), "val", "")).lower(),
                                            "parent": _attr(_child(s, "basedOn"), "val"),
                                            "p": _child(s, "pPr"), "r": _child(s, "rPr")}
        return out

    def _numbering(self):
        """! @brief {(list id, level): (format, first number)}."""
        root, abstract, out = self._part("word/numbering.xml"), {}, {}
        if root is None:
            return out
        for a in root:
            if _name(a) == "abstractNum":
                abstract[_attr(a, "abstractNumId")] = {
                    _int(_attr(lvl, "ilvl")): (_attr(_child(lvl, "numFmt"), "val", "decimal"),
                                               _int(_attr(_child(lvl, "start"), "val"), 1))
                    for lvl in a if _name(lvl) == "lvl"}
        for n in root:
            if _name(n) == "num":
                for lvl, spec in abstract.get(_attr(_child(n, "abstractNumId"), "val"), {}).items():
                    out[(_attr(n, "numId"), lvl)] = spec
        return out

    def _notes(self, part, tag):
        """! @brief {note id: element} of the footnotes or the endnotes."""
        root = self._part(part)
        return {_attr(n, "id"): (n, part) for n in root if _name(n) == tag} if root is not None else {}

    # -- styles -----------------------------------------------------------------------
    def _chain(self, style):
        """! @brief A style and the styles it is based on, nearest first."""
        seen = []
        while style in self.styles and style not in seen:
            seen.append(style)
            style = self.styles[style]["parent"]
        return [self.styles[s] for s in seen]

    def _level(self, ppr):
        """! @brief A paragraph's heading level 1..6, 0 for body text."""
        style = _attr(_child(ppr, "pStyle"), "val") if ppr is not None else None
        m = re.fullmatch(r"heading\s?([1-9])", (style or "").lower()) if style not in self.styles else None
        if m:
            return min(6, int(m.group(1)))
        for s in self._chain(style):
            m = re.fullmatch(r"heading ([1-9])", s["name"])
            if m:
                return min(6, int(m.group(1)))
            if s["name"] == "title":
                return 1
        for p in [ppr] + [s["p"] for s in self._chain(style)]:
            lvl = _attr(_child(p, "outlineLvl"), "val") if p is not None else None
            if lvl is not None:
                return _int(lvl, 9) + 1 if _int(lvl, 9) < 6 else 0
        return 0

    def _marks(self, rpr, base):
        """! @brief The character formatting of a run over its paragraph's.
        @return {mark: bool}, with "hide" and "caps"."""
        out = dict(base)
        style = _attr(_child(rpr, "rStyle"), "val") if rpr is not None else None
        for props in [s["r"] for s in reversed(self._chain(style))] + [rpr]:
            if props is None:
                continue
            for key, tag in (("b", "b"), ("i", "i"), ("u", "u"), ("s", "strike"), ("hide", "vanish"),
                             ("caps", "caps"), ("mark", "highlight")):
                state = _on(_child(props, tag))
                if state is not None:
                    out[key] = state
            v = _attr(_child(props, "vertAlign"), "val")
            if v:
                out["sub"], out["sup"] = v == "subscript", v == "superscript"
        return out

    # -- text -------------------------------------------------------------------------
    def _picture(self, el, rid):
        """! @brief The <img> of a drawing's relationship, '' when it can't be shown."""
        target, external = self.rels.get(rid, ("", True))
        if external or target not in self.names or not self.is_image(target):
            return ""
        size = next((e for e in el.iter() if _name(e) == "extent"), None)
        alt = next((_attr(e, "descr") for e in el.iter() if _name(e) == "docPr" and _attr(e, "descr")), "")
        px = _int(_attr(size, "cx")) // _EMU_PER_PX
        width = f' width="{px}"' if px > 0 else ""
        return f'<img src="{html.escape(self.asset(target))}" alt="{html.escape(alt)}"{width}>'

    def _drawing(self, el):
        """! @brief A drawing's pictures; the text of its boxes is kept for after the
        paragraph."""
        out = []
        for e in el.iter():
            n = _name(e)
            if n == "blip":
                out.append(self._picture(el, _attr(e, "embed")))
            elif n == "imagedata":
                out.append(self._picture(el, _attr(e, "id")))
            elif n == "txbxContent":
                self.boxes.append(self.blocks(e))
        return "".join(out)

    def _note(self, el):
        """! @brief The mark of a footnote or an endnote; its text goes to the section's end."""
        note = self.notes[_name(el)].get(_attr(el, "id"))
        if note is None:
            return ""
        self.note_no += 1
        self.used.append((self.note_no, note))
        return f'<sup><a href="#note{self.note_no}">{self.note_no}</a></sup>'

    def _run(self, r, base):
        """! @brief [(marks, html)] of one run."""
        marks = self._marks(_child(r, "rPr"), base)
        if marks.get("hide"):
            return []
        key = tuple(k for k, _t in _MARKS if marks.get(k))
        out = []
        for c in r:
            n = _name(c)
            if n == "t":
                text = c.text or ""
                out.append((key, html.escape(text.upper() if marks.get("caps") else text, quote=False)))
            elif n in ("tab", "ptab"):
                out.append((key, "\u2003"))
            elif n in ("br", "cr"):
                if _attr(c, "type") not in ("page", "column"):
                    out.append(((), "<br>"))
            elif n == "noBreakHyphen":
                out.append((key, "\u2011"))
            elif n in self.notes:
                out.append(((), self._note(c)))
            elif n in ("drawing", "pict", "object"):
                out.append(((), self._drawing(c)))
            elif n == "AlternateContent":
                out.append(((), self._alternate(c)))
            elif n == "ruby":
                base_el, rt = _child(c, "rubyBase"), _child(c, "rt")
                out.append((key, "<ruby>" + (self.inline(base_el, base) if base_el is not None else "")
                            + "<rt>" + (self.inline(rt, base) if rt is not None else "") + "</rt></ruby>"))
        return out

    def _alternate(self, el):
        """! @brief The first version of an alternate content block that shows something."""
        for option in el:
            had = len(self.boxes)
            got = self._drawing(option)
            if got or len(self.boxes) > had:
                return got
        return ""

    def _pieces(self, el, base):
        """! @brief [(marks, html)] of everything readable under an element."""
        out = []
        for c in el:
            n = _name(c)
            if n == "r":
                out += self._run(c, base)
            elif n == "hyperlink":
                target, external = self.rels.get(_attr(c, "id"), ("", False))
                text = self.inline(c, base)
                out.append(((), f'<a href="{html.escape(target)}">{text}</a>' if external and text else text))
            elif n not in _SKIP:
                out += self._pieces(c, base)
        return out

    def inline(self, el, base):
        """! @brief The formatted text of a paragraph or a part of one."""
        joined = []
        for key, text in self._pieces(el, base):
            if not text:
                continue
            if joined and joined[-1][0] == key:
                joined[-1][1].append(text)
            else:
                joined.append((key, [text]))
        out = []
        for key, texts in joined:
            tags = [t for k, t in _MARKS if k in key]
            out.append("".join(f"<{t}>" for t in tags) + "".join(texts)
                       + "".join(f"</{t}>" for t in reversed(tags)))
        return "".join(out)

    # -- blocks -----------------------------------------------------------------------
    def _list_item(self, ppr):
        """! @brief (level, tag, type, number) of a list paragraph, else None."""
        if ppr is None:
            return None
        style = self._chain(_attr(_child(ppr, "pStyle"), "val"))
        num = next((n for n in [_child(ppr, "numPr")] + [_child(s["p"], "numPr") for s in style
                                                         if s["p"] is not None] if n is not None), None)
        if num is None:
            return None
        ident = next((v for v in [_attr(_child(num, "numId"), "val")]
                      + [_attr(_child(s["p"], "numPr", "numId"), "val") for s in style if s["p"] is not None]
                      if v is not None), None)
        level = max(0, min(8, _int(_attr(_child(num, "ilvl"), "val"))))
        if ident in (None, "0"):
            return None
        fmt, start = self.numbering.get((ident, level), ("bullet", 1))
        if fmt in ("bullet", "none"):
            return level, "ul", "", 0
        for key in [k for k in self.counters if k[0] == ident and k[1] > level]:
            del self.counters[key]
        no = self.counters[(ident, level)] = self.counters.get((ident, level), start - 1) + 1
        return level, "ol", _LIST_TYPE.get(fmt, ""), no

    def _paragraph(self, p):
        """! @brief (kind, html, extra) of a paragraph: kind "h", "li" or "p"; [] for a blank one."""
        ppr = _child(p, "pPr")
        level = self._level(ppr)
        style = self._chain(_attr(_child(ppr, "pStyle"), "val")) if ppr is not None else []
        base = {}
        if not level:
            for s in reversed(style):
                base = self._marks(s["r"], base)
        self.boxes = []
        text = self.inline(p, base)
        boxes, self.boxes = [b for b in self.boxes if b], []
        out = []
        if re.sub(r"<(?!img\b)[^>]+>|\s", "", text):
            item = None if level else self._list_item(ppr)
            jc = _attr(_child(ppr, "jc"), "val") if ppr is not None else None
            cls = {"center": ' class="cim-center"', "right": ' class="cim-right"',
                   "end": ' class="cim-right"'}.get(jc, "")
            if level:
                out.append(("h", f"<h{level}{cls}>{text}</h{level}>", level))
            elif item:
                out.append(("li", text, item))
            elif any(s["name"] in ("quote", "intense quote") for s in style):
                out.append(("p", f"<blockquote><p{cls}>{text}</p></blockquote>", None))
            else:
                out.append(("p", f"<p{cls}>{text}</p>", None))
        return out + [("p", f"<div>{b}</div>", None) for b in boxes]

    def _descend(self, el, wanted):
        """! @brief The children with a wanted name, also inside content controls and
        tracked insertions."""
        for c in el:
            if _name(c) in wanted:
                yield c
            elif _name(c) in _WRAPPERS:
                yield from self._descend(c, wanted)

    def _table(self, tbl):
        """! @brief A table with its merged cells and heading rows."""
        rows, open_cells = [], {}
        for tr in self._descend(tbl, {"tr"}):
            trpr = _child(tr, "trPr")
            if trpr is not None and _child(trpr, "del") is not None:
                continue
            head = trpr is not None and bool(_on(_child(trpr, "tblHeader")))
            col = _int(_attr(_child(trpr, "gridBefore"), "val")) if trpr is not None else 0
            cells = []
            for tc in self._descend(tr, {"tc"}):
                tcpr = _child(tc, "tcPr")
                span = max(1, _int(_attr(_child(tcpr, "gridSpan"), "val"), 1)) if tcpr is not None else 1
                merge = _child(tcpr, "vMerge") if tcpr is not None else None
                if merge is not None and _attr(merge, "val") != "restart" and col in open_cells:
                    open_cells[col]["rows"] += 1
                else:
                    cell = {"html": self.blocks(tc, tight=True), "cols": span, "rows": 1,
                            "tag": "th" if head else "td"}
                    cells.append(cell)
                    open_cells.pop(col, None)
                    if merge is not None:
                        open_cells[col] = cell
                col += span
            rows.append(cells)
        out = []
        for cells in rows:
            line = "\n".join(
                f'<{c["tag"]}' + (f' colspan="{c["cols"]}"' if c["cols"] > 1 else "")
                + (f' rowspan="{c["rows"]}"' if c["rows"] > 1 else "") + f'>{c["html"]}</{c["tag"]}>'
                for c in cells)
            out.append(f"<tr>{line}</tr>")
        return "<table>\n" + "\n".join(out) + "\n</table>" if any(rows) else ""

    def items(self, body):
        """! @brief [(kind, html, extra)] of a body's paragraphs and tables."""
        out = []
        for el in self._descend(body, {"p", "tbl"}):
            if _name(el) == "p":
                out += self._paragraph(el)
            else:
                table = self._table(el)
                if table:
                    out.append(("p", table, None))
        return out

    def blocks(self, body, tight=False):
        """! @brief A cell's, a note's or a box's content as HTML.
        @param tight  leave out the <p> of a single plain paragraph."""
        boxes = self.boxes
        got = self.items(body)
        self.boxes = boxes
        text = render(got)
        if tight and len(got) == 1:
            m = re.fullmatch(r"<p>(.*)</p>", text, re.S)
            return m.group(1) if m and "<p" not in m.group(1) else text
        return text

    def take_notes(self):
        """! @brief The text of the notes referred to since the last call."""
        out = []
        while self.used:
            used, self.used = self.used, []
            for no, (el, part) in used:
                rels, self.rels = self.rels, self._rels(part)
                out.append(f'<div id="note{no}" class="cim-note"><sup>{no}</sup> '
                           f'{self.blocks(el, tight=True)}</div>')
                self.rels = rels
        return "\n".join(out)


def render(items):
    """! @brief HTML of a list of blocks, list paragraphs nested by their level."""
    out, stack = [], []

    def close(level):
        """! @brief End the lists deeper than a level."""
        while stack and stack[-1][0] > level:
            out.append(f"</li></{stack.pop()[1]}>")
    for kind, text, extra in items:
        if kind != "li":
            close(-1)
            out.append(text)
            continue
        level, tag, style, no = extra
        close(level)
        if stack and stack[-1] != (level, tag, style):
            if stack[-1][0] == level:
                close(level - 1)
        if stack and stack[-1][0] == level:
            out.append("</li>")
        else:
            stack.append((level, tag, style))
            out.append(f"<{tag}" + (f' type="{style}"' if style else "")
                       + (f' start="{no}"' if tag == "ol" and no != 1 else "") + ">")
        out.append(f"<li>{text}")
    close(-1)
    return "\n".join(out)


def convert(path, is_image, asset):
    """! @brief The document split at its level 1 and 2 headings.
    @param is_image  fn(name) -> True for a picture the reader can show.
    @param asset     fn(member) -> the src written for a picture in the package.
    @return [{"title", "html"}].
    @throws ValueError, KeyError or a zip / XML error for a file that is no document."""
    with zipfile.ZipFile(path) as z:
        doc = _Document(z, is_image, asset)
        body = _child(ET.fromstring(z.read("word/document.xml")), "body")
        if body is None:
            raise ValueError("no document body")
        parts, cur, title, text_seen = [], [], "", False

        def finish():
            """! @brief End the current section."""
            notes = doc.take_notes()
            markup = "\n".join(x for x in (render(cur), notes) if x)
            if markup:
                parts.append({"title": title, "html": markup})
        for el in doc._descend(body, {"p", "tbl"}):
            holder = ET.Element("part")
            holder.append(el)
            used, doc.used = doc.used, []
            got = doc.items(holder)
            fresh, doc.used = doc.used, used
            for item in got:
                if item[0] == "h" and item[2] <= 2:
                    if text_seen:
                        finish()
                        cur, title, text_seen = [], "", False
                    title = title or html.unescape(re.sub(r"<[^>]+>", "", item[1])).strip()[:120]
                else:
                    text_seen = True
                cur.append(item)
            doc.used += fresh
        finish()
        return parts
