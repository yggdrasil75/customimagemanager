"""! @file
@brief The metadata records (EXTH) in the header of a MOBI / AZW / AZW3 book: read, and
rewritten in place. A file that holds an old and a KF8 book has two headers; both are kept
in step. A book with copy protection is read but never rewritten."""
import html
import re
import struct

## @property MOBI_FMTS
# Format ids whose header may hold EXTH records.
MOBI_FMTS = ("mobi", "azw3")

_NONE = 0xFFFFFFFF
_BOUNDARY = 121
_TITLE = 503
_LANGUAGE = 524
_AUTHOR, _SUBJECT = 100, 105
_COVER = 201
## @property _FIRST_IMAGE
# Where a header record names the first picture record; the cover counts from there.
_FIRST_IMAGE = 0x6C
_PICTURES = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"BM")
## @property _FIELDS
# Book field -> its EXTH record type.
_FIELDS = {"authors": _AUTHOR, "publisher": 101, "description": 103, "isbn": 104,
           "subjects": _SUBJECT, "published": 106, "title": _TITLE, "language": _LANGUAGE}
## @property SLOTS
# The book fields a MOBI header can hold.
SLOTS = tuple(_FIELDS)


def _u32(b, at):
    """! @brief The big-endian 32-bit number at an offset."""
    return struct.unpack_from(">I", b, at)[0]


def _offsets(data):
    """! @brief The start of every record of a Palm database.
    @throws ValueError when the list does not fit the file."""
    if len(data) < 86:
        raise ValueError("not a Palm database")
    n = struct.unpack_from(">H", data, 76)[0]
    if not n or 78 + 8 * n > len(data):
        raise ValueError("bad record list")
    offs = [_u32(data, 78 + 8 * i) for i in range(n)]
    if offs != sorted(offs) or offs[0] < 78 + 8 * n or offs[-1] > len(data):
        raise ValueError("bad record list")
    return offs


class Header:
    """! @brief One MOBI header record.
    @property records  [(type, bytes)] of its EXTH block.
    @property title    the full name.
    @property protected  the text is encrypted (DRM)."""

    def __init__(self, rec):
        """! @brief Parse a header record. @throws ValueError when it is not one."""
        if len(rec) < 0x84 or rec[16:20] != b"MOBI":
            raise ValueError("no MOBI header")
        self.rec = rec
        self.end = 16 + _u32(rec, 20)
        if self.end < 0x84 or self.end > len(rec):
            raise ValueError("bad MOBI header length")
        self.codec = "utf-8" if _u32(rec, 28) == 65001 else "cp1252"
        self.protected = struct.unpack_from(">H", rec, 12)[0] != 0
        at, size = _u32(rec, 0x54), _u32(rec, 0x58)
        self.title = self.text(rec[at:at + size]) if size and at + size <= len(rec) else ""
        self.records = self._exth()

    def _exth(self):
        """! @brief The EXTH records, [] without a block."""
        if not _u32(self.rec, 0x80) & 0x40:
            return []
        if self.rec[self.end:self.end + 4] != b"EXTH" or self.end + 12 > len(self.rec):
            raise ValueError("bad EXTH block")
        out, pos = [], self.end + 12
        for _ in range(_u32(self.rec, self.end + 8)):
            if pos + 8 > len(self.rec):
                raise ValueError("bad EXTH record")
            kind, size = struct.unpack_from(">II", self.rec, pos)
            if size < 8 or pos + size > len(self.rec):
                raise ValueError("bad EXTH record")
            out.append((kind, self.rec[pos + 8:pos + size]))
            pos += size
        return out

    def text(self, raw):
        """! @brief A record's bytes as text, in the book's encoding."""
        try:
            s = raw.decode(self.codec)
        except UnicodeDecodeError:
            s = raw.decode("utf-8", "replace")
        return s.strip("\0").strip()

    def values(self, kind):
        """! @brief Every non-empty text of one record type."""
        return [v for v in (self.text(p) for k, p in self.records if k == kind) if v]

    def number(self, kind):
        """! @brief A 4-byte record as a number, or None."""
        return next((_u32(p, 0) for k, p in self.records if k == kind and len(p) == 4), None)

    def build(self, title, records):
        """! @brief The header record with another title and other EXTH records."""
        body = b"".join(struct.pack(">II", k, len(p) + 8) + p for k, p in records)
        exth = b"EXTH" + struct.pack(">II", 12 + len(body), len(records)) + body
        exth += b"\0" * (-len(exth) % 4)
        name = title.encode(self.codec, "xmlcharrefreplace")
        head = bytearray(self.rec[:self.end])
        struct.pack_into(">I", head, 0x80, _u32(head, 0x80) | 0x40)
        struct.pack_into(">II", head, 0x54, self.end + len(exth), len(name))
        out = bytes(head) + exth + name + b"\0\0"
        return out + b"\0" * (-len(out) % 4)


def _headers(data):
    """! @brief (record offsets, {record index: Header}) of a MOBI file."""
    offs = _offsets(data)
    ends = offs[1:] + [len(data)]
    out = {0: Header(data[offs[0]:ends[0]])}
    second = out[0].number(_BOUNDARY)
    if second not in (None, 0, _NONE) and second < len(offs):
        try:
            out[second] = Header(data[offs[second]:ends[second]])
        except ValueError:
            pass
    return offs, out


def _load(path):
    """! @brief A file's bytes."""
    with open(path, "rb") as f:
        return f.read()


def first_header(path):
    """! @brief The book's first Header, read without the rest of the file.
    @throws ValueError or OSError."""
    with open(path, "rb") as f:
        head = f.read(78)
        if len(head) < 78:
            raise ValueError("not a Palm database")
        head += f.read(8 * struct.unpack_from(">H", head, 76)[0])
        n = struct.unpack_from(">H", head, 76)[0]
        if n < 1 or len(head) < 78 + 8 * n:
            raise ValueError("bad record list")
        start = _u32(head, 78)
        end = _u32(head, 86) if n > 1 else None
        if end is not None and end < start:
            raise ValueError("bad record list")
        f.seek(start)
        return Header(f.read(end - start if end is not None else -1))


def writable(path):
    """! @brief True when the book's metadata can be written into the file itself."""
    try:
        return not first_header(path).protected
    except (OSError, ValueError, struct.error):
        return False


def _plain(v):
    """! @brief Text without markup and with single spaces, to compare two values."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", v or ""))).strip()


def _wanted(fields, key):
    """! @brief A field's values as a list of texts, [] for an empty one."""
    v = fields.get(key)
    items = v if isinstance(v, (list, tuple)) else [v]
    return [str(x).strip() for x in items if x not in (None, "") and str(x).strip()]


def _same(old, new, key):
    """! @brief True when the stored texts already say what the field does."""
    if key == "published" and old and new:
        return old[0][:10] == new[0][:10]
    if key == "isbn":
        old = [re.sub(r"[^0-9Xx]", "", x) for x in old]
    return [_plain(x) for x in old] == [_plain(x) for x in new]


def _edited(header, fields):
    """! @brief (title, records) of a header with the given fields replaced; records whose
    text is unchanged keep their bytes."""
    title, records = header.title, list(header.records)
    for key, kind in _FIELDS.items():
        if key not in fields:
            continue
        new = _wanted(fields, key)
        if key == "title":
            if not new:
                continue
            title = new[0]
        if _same(header.values(kind), new, key):
            continue
        at = next((i for i, (k, _p) in enumerate(records) if k == kind), len(records))
        records = [r for r in records if r[0] != kind]
        records[at:at] = [(kind, x.encode(header.codec, "xmlcharrefreplace")) for x in new]
    return title, records


def _joined(data, offs, parts):
    """! @brief A Palm database put together again from its records, some of a new size."""
    head = bytearray(data[:offs[0]])
    pos, moved = offs[0], []
    for i, part in enumerate(parts):
        struct.pack_into(">I", head, 78 + 8 * i, pos)
        moved.append(pos - offs[i])
        pos += len(part)
    for at in (52, 56):
        old = _u32(head, at)
        if old >= offs[0]:
            struct.pack_into(">I", head, at,
                             old + next(m for o, m in reversed(list(zip(offs, moved))) if o <= old))
    return bytes(head) + b"".join(parts)


def rewrite(data, fields):
    """! @brief The bytes of a MOBI file with the given fields in its header(s).
    @throws ValueError for a protected or damaged book."""
    offs, headers = _headers(data)
    if any(h.protected for h in headers.values()):
        raise ValueError("copy-protected book")
    ends = offs[1:] + [len(data)]
    parts = [data[a:b] for a, b in zip(offs, ends)]
    for i, h in headers.items():
        parts[i] = h.build(*_edited(h, fields))
    return _joined(data, offs, parts)


def _cover_at(data):
    """! @brief (record offsets, first Header, the index of the record with the cover picture
    or None)."""
    offs = _offsets(data)
    ends = offs[1:] + [len(data)]
    h = Header(data[offs[0]:ends[0]])
    at = h.number(_COVER)
    if at in (None, _NONE) or h.end < _FIRST_IMAGE + 4:
        return offs, h, None
    at += _u32(h.rec, _FIRST_IMAGE)
    found = at < len(offs) and data[offs[at]:ends[at]].startswith(_PICTURES)
    return offs, h, at if found else None


def cover(path):
    """! @brief The book's cover picture as bytes, or None."""
    data = _load(path)
    offs, _h, at = _cover_at(data)
    return None if at is None else data[offs[at]:(offs[1:] + [len(data)])[at]]


def set_cover(path, picture, replace):
    """! @brief Put another picture in the place of the book's cover.
    @param replace  fn(path, writer) that swaps a finished copy in.
    @return False when the book has no cover to replace or is copy-protected."""
    data = _load(path)
    offs, h, at = _cover_at(data)
    if at is None or h.protected:
        return False
    parts = [data[a:b] for a, b in zip(offs, offs[1:] + [len(data)])]
    parts[at] = picture
    _save(path, _joined(data, offs, parts), replace)
    return True


def write(path, fields, replace):
    """! @brief Write the fields into the book.
    @param replace  fn(path, writer) that swaps a finished copy in."""
    _save(path, rewrite(_load(path), fields), replace)
    return path


def _save(path, data, replace):
    """! @brief Swap in a copy of the book with these bytes."""
    def save(tmp):
        """! @brief The new bytes into the copy."""
        with open(tmp, "wb") as f:
            f.write(data)
    replace(path, save)
