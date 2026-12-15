"""! @file
@brief PNG text chunks (tEXt / zTXt / iTXt): read them, and write them without
touching anything else in the file.

A write parses the whole file first and refuses one whose structure or CRCs are
already broken (writing on top of damage hides it). The new file is built from
the original chunks, with the patched keywords' chunks removed and the new ones
inserted before the first IDAT; it is written to a temporary file beside the
original, read back and checked (every other chunk byte-identical and in order,
every patched value read back as written), and only then moved over the original.
Character cards (SillyTavern `chara`, `ccv3`), Stable Diffusion `parameters`,
ComfyUI `prompt` / `workflow` all live in these chunks.
"""
import os
import struct
import tempfile
import zlib

try:
    import tiering              # a tier link's object is what gets rewritten
except Exception:  # pragma: no cover
    tiering = None

SIGNATURE = b"\x89PNG\r\n\x1a\n"
TEXT_TYPES = (b"tEXt", b"zTXt", b"iTXt")
## @brief Largest decompressed text read from a zTXt / iTXt chunk (a zip bomb guard).
MAX_TEXT = 64 * 1024 * 1024

def write_path(path):
    """! @brief The file to rewrite for library file `path`: its tier object when it is a
    tier link. Replacing the link itself would pull the whole file back into media/
    and strand the object on its tier. (The one copy: exif_export and custom_fields use
    it too.)"""
    if tiering is None:
        return path
    try:
        return tiering.write_target(path)
    except Exception:
        return path



class PNGError(ValueError):
    """! @brief The file is not a PNG, or not an intact one."""


def is_png(path):
    """! @brief True when the file starts with the PNG signature."""
    try:
        with open(path, "rb") as fh:
            return fh.read(8) == SIGNATURE
    except OSError:
        return False


def _chunks(data):
    """! @brief [(type, body, raw bytes)] of a PNG, CRCs checked.
    @throws PNGError on a bad signature, truncation, a CRC mismatch or no IEND."""
    if data[:8] != SIGNATURE:
        raise PNGError("not a PNG file")
    out, pos, n = [], 8, len(data)
    while pos < n:
        if pos + 12 > n:
            raise PNGError("truncated chunk header")
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + length
        if end > n:
            raise PNGError(f"truncated {ctype!r} chunk")
        body = data[pos + 8:pos + 8 + length]
        crc = struct.unpack(">I", data[end - 4:end])[0]
        if zlib.crc32(ctype + body) & 0xFFFFFFFF != crc:
            raise PNGError(f"CRC mismatch in {ctype!r} chunk")
        out.append((ctype, body, data[pos:end]))
        pos = end
        if ctype == b"IEND":
            break
    if not out or out[0][0] != b"IHDR":
        raise PNGError("IHDR is not the first chunk")
    if out[-1][0] != b"IEND":
        raise PNGError("no IEND chunk")
    return out


def _inflate(blob):
    """! @brief Inflate a zlib stream."""
    d = zlib.decompressobj()
    text = d.decompress(blob, MAX_TEXT)
    if d.unconsumed_tail:
        raise PNGError("compressed text too large")
    return text


def _decode(ctype, body):
    """! @brief (keyword, text) of one text chunk; text is str."""
    kw, sep, rest = body.partition(b"\x00")
    if not sep:
        raise PNGError(f"{ctype!r} chunk without a keyword separator")
    keyword = kw.decode("latin-1")
    if ctype == b"tEXt":
        return keyword, rest.decode("latin-1")
    if ctype == b"zTXt":
        if not rest or rest[0] != 0:
            raise PNGError("zTXt with an unknown compression method")
        return keyword, _inflate(rest[1:]).decode("latin-1")
    # iTXt: flag, method, language\0, translated keyword\0, text (UTF-8)
    if len(rest) < 2:
        raise PNGError("short iTXt chunk")
    flag, method = rest[0], rest[1]
    _lang, _, rest = rest[2:].partition(b"\x00")
    _tkw, _, text = rest.partition(b"\x00")
    if flag:
        if method != 0:
            raise PNGError("iTXt with an unknown compression method")
        text = _inflate(text)
    return keyword, text.decode("utf-8", errors="replace")


def _valid_keyword(kw):
    """! @brief The PNG keyword rules: 1-79 Latin-1 printable characters, no leading,
    trailing or doubled spaces."""
    if not isinstance(kw, str) or not 1 <= len(kw) <= 79:
        return False
    try:
        raw = kw.encode("latin-1")
    except UnicodeEncodeError:
        return False
    if any(b < 32 or 126 < b < 161 for b in raw):
        return False
    return not (kw.startswith(" ") or kw.endswith(" ") or "  " in kw)


def _chunk(ctype, body):
    """! @brief A PNG chunk with its length and CRC."""
    return struct.pack(">I", len(body)) + ctype + body + \
        struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF)


def _encode(keyword, text):
    """! @brief One chunk for (keyword, text): tEXt when the text is Latin-1 (what every
    reader handles, character cards included), else uncompressed iTXt (UTF-8)."""
    kw = keyword.encode("latin-1")
    try:
        return _chunk(b"tEXt", kw + b"\x00" + text.encode("latin-1"))
    except UnicodeEncodeError:
        return _chunk(b"iTXt", kw + b"\x00\x00\x00" + b"\x00" + b"\x00" + text.encode("utf-8"))


def read_text(path, keys=None):
    """! @brief {keyword: text} of a PNG's text chunks (the first chunk wins when a
    keyword repeats); only `keys` when given. {} for a file that is not a PNG.
    @throws PNGError for a damaged PNG."""
    if not is_png(path):
        return {}
    with open(path, "rb") as fh:
        data = fh.read()
    want = set(keys) if keys is not None else None
    out = {}
    for ctype, body, _raw in _chunks(data):
        if ctype not in TEXT_TYPES:
            continue
        kw = body.partition(b"\x00")[0].decode("latin-1")
        if kw in out or (want is not None and kw not in want):
            continue
        out[kw] = _decode(ctype, body)[1]
    return out


def write_text(path, patch):
    """! @brief Set (str) or delete (None) text chunks by keyword.
    @return {"success", "written": [kw], "deleted": [kw], "skipped": [{key, reason}],
             "error"?}. The file is replaced only when everything checks out."""
    result = {"success": False, "written": [], "deleted": [], "skipped": []}
    if not is_png(path):
        result["error"] = "not a PNG file"
        return result
    sets, dels = {}, set()
    for kw, val in (patch or {}).items():
        if not _valid_keyword(kw):
            result["skipped"].append({"key": kw, "reason": "invalid PNG keyword"})
        elif val is None:
            dels.add(kw)
        elif isinstance(val, (bytes, bytearray)):
            result["skipped"].append({"key": kw, "reason": "text chunks hold text, not bytes"})
        else:
            sets[kw] = str(val)
    if not sets and not dels:
        result["success"] = True
        return result
    with open(path, "rb") as fh:
        data = fh.read()
    try:
        chunks = _chunks(data)
    except PNGError as e:
        result["error"] = f"refusing to write a damaged PNG: {e}"
        return result
    touched = set(sets) | dels

    def _kw(ctype, body):
        """! @brief A text chunk's keyword, or None."""
        return body.partition(b"\x00")[0].decode("latin-1") if ctype in TEXT_TYPES else None

    present = {_kw(t, b) for t, b, _r in chunks} - {None}
    kept = [(t, raw) for t, b, raw in chunks if _kw(t, b) not in touched]
    new = [_encode(k, v) for k, v in sets.items()]
    at = next((i for i, (t, _r) in enumerate(kept) if t in (b"IDAT", b"IEND")), len(kept) - 1)
    out = SIGNATURE + b"".join(r for _t, r in kept[:at]) + b"".join(new) + \
        b"".join(r for _t, r in kept[at:])

    path = write_path(path)            # a tier link: rewrite its object in place
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".", suffix=".png.tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(out)
            fh.flush()
            os.fsync(fh.fileno())
        # read back: the other chunks byte for byte, and every value as written
        with open(tmp, "rb") as fh:
            back = _chunks(fh.read())
        if [raw for t, b, raw in back if _kw(t, b) not in touched] != [r for _t, r in kept]:
            raise PNGError("verification failed: other chunks changed")
        got = read_text(tmp, touched)
        if any(got.get(k) != v for k, v in sets.items()) or any(k in got for k in dels):
            raise PNGError("verification failed: values did not read back")
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        except OSError:
            pass
        os.replace(tmp, path)
        tmp = None
    except (OSError, PNGError) as e:
        result["error"] = str(e)
        return result
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    result["written"] = sorted(sets)
    result["deleted"] = sorted(k for k in dels if k in present)
    result["success"] = True
    return result