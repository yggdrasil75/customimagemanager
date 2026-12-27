"""! @file
@brief Color profiles exiv2 refuses: exiv2 won't open a JPEG or WebP whose ICC profile
is malformed, nor write such a profile, so the picture's other metadata would be lost
with it. Files are only read here.
"""
import struct

## @property SIGNATURE_AT
# Where an ICC profile holds its "acsp" signature.
SIGNATURE_AT = 36

_JPEG_TAG = b"ICC_PROFILE\x00"


def is_refusal(error):
    """! @brief True when an exiv2 error is about the file's color profile."""
    return "icc profile" in str(error).lower()


def usable(profile):
    """! @brief A profile as exiv2 accepts it: padding after its declared size cut off.
    @return the profile's bytes, or None when they are no ICC profile."""
    data = bytes(profile or b"")
    if len(data) < 128 or data[SIGNATURE_AT:SIGNATURE_AT + 4] != b"acsp":
        return None
    size = struct.unpack(">I", data[:4])[0]
    return data[:size] if 128 <= size <= len(data) else None


def _split_jpeg(data):
    """! @brief split() for a JPEG: its APP2 ICC_PROFILE segments."""
    out, parts, pos = [data[:2]], [], 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:
            pos += 1
            continue
        if marker == 0xDA or marker == 0xD9:
            break
        end = pos + 2 + struct.unpack(">H", data[pos + 2:pos + 4])[0]
        body = data[pos + 4:end]
        if marker == 0xE2 and body.startswith(_JPEG_TAG):
            parts.append((body[12:13], body[14:]))
        else:
            out.append(data[pos:end])
        pos = end
    out.append(data[pos:])
    return b"".join(out), b"".join(p for _n, p in sorted(parts, key=lambda x: x[0]))


def _split_webp(data):
    """! @brief split() for a WebP: its ICCP chunk and the VP8X flag that announces it."""
    out, profile, pos = [], b"", 12
    while pos + 8 <= len(data):
        name, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        end = pos + 8 + size + (size & 1)
        chunk = data[pos:end]
        if name == b"ICCP":
            profile = data[pos + 8:pos + 8 + size]
        elif name == b"VP8X" and size:
            out.append(chunk[:8] + bytes([chunk[8] & ~0x20]) + chunk[9:])
        else:
            out.append(chunk)
        pos = end
    body = b"WEBP" + b"".join(out)
    return b"RIFF" + struct.pack("<I", len(body)) + body, profile


def split(data):
    """! @brief A JPEG or WebP without its color profile, and that profile.
    @param data  the file's bytes.
    @return (bytes, profile bytes); other formats come back whole with b""."""
    if data[:2] == b"\xff\xd8":
        return _split_jpeg(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _split_webp(data)
    return data, b""
