"""! @file
@brief Turn an MP4 / MOV video a quarter without touching its streams: players take the
picture's rotation from the display matrix in the video track's header (moov/trak/tkhd),
36 bytes rewritten in place. Every other byte of the file stays as it was, sound, GPS
track and 360 metadata included.
"""
import os
import struct

EXTS = (".mp4", ".m4v", ".mov", ".3gp")
_ONE = 1 << 16
## @brief (a, b, c, d) of the display matrix per clockwise turn in degrees.
_TURNS = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}


class RotateError(Exception):
    """! @brief The video can't be turned this way; the message says why."""


def _boxes(f, start, end):
    """! @brief (type, payload start, box end) of the boxes between two offsets."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", f.read(8))[0], 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            raise RotateError("damaged MP4 structure")
        yield kind, pos + head, pos + size
        pos += size


def _child(f, box, kind):
    """! @brief The first box of `kind` inside `box`, or None."""
    return next((b for b in _boxes(f, box[1], box[2]) if b[0] == kind), None)


def _matrix(f, path):
    """! @brief (offset of the display matrix, its degrees, the picture's width and height as
    the header's 16.16 numbers) of the first video track."""
    moov = next((b for b in _boxes(f, 0, os.path.getsize(path)) if b[0] == b"moov"), None)
    for trak in _boxes(f, moov[1], moov[2]) if moov else ():
        mdia = _child(f, trak, b"mdia") if trak[0] == b"trak" else None
        hdlr = _child(f, mdia, b"hdlr") if mdia else None
        if not hdlr:
            continue
        f.seek(hdlr[1] + 8)
        if f.read(4) != b"vide":
            continue
        tkhd = _child(f, trak, b"tkhd")
        if not tkhd:
            break
        f.seek(tkhd[1])
        at = tkhd[1] + (52 if f.read(1) == b"\x01" else 40)     # version 1 has 64-bit times
        f.seek(at)
        m = struct.unpack(">9i", f.read(36))
        w, h = struct.unpack(">2I", f.read(8))
        abcd = tuple(round(m[i] / _ONE, 4) for i in (0, 1, 3, 4))
        deg = next((d for d, t in _TURNS.items() if t == abcd), None)
        if deg is None:
            raise RotateError("this video has a mirrored or scaled display matrix")
        return at, deg, w, h
    raise RotateError("no video track found")


def rotation(path):
    """! @brief The clockwise degrees a player turns the picture by. @throws RotateError."""
    with open(path, "rb") as f:
        return _matrix(f, path)[1]


def rotate(path, degrees):
    """! @brief Turn the video in `path` (a copy the caller owns) by `degrees` clockwise
    (a multiple of 90) on top of its rotation. @throws RotateError."""
    with open(path, "r+b") as f:
        at, deg, w, h = _matrix(f, path)
        deg = (deg + degrees) % 360
        a, b, c, d = _TURNS[deg]
        # the turned picture is moved back to the origin
        tx, ty = {0: (0, 0), 90: (h, 0), 180: (w, h), 270: (0, w)}[deg]
        f.seek(at)
        f.write(struct.pack(">iiiiiiIIi", a * _ONE, b * _ONE, 0, c * _ONE, d * _ONE, 0, tx, ty, 1 << 30))
