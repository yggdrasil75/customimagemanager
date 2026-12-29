"""! @file
@brief What an audio file's bytes are: the identify hook of the media registry's "audio"
kind (the core's own and the music module's), asked by uploads and by the integrity
module when they check a file's name against its content.

identify(path, declared_ext) -> (fmt, ext, exts) for a positive match, else None. `exts`
lists every extension that rightly names the content (an Ogg Opus stream is fine as
.opus, .ogg or .oga). ID3v2 tags are skipped to the sound behind them (a FLAC with an ID3
tag in front is a FLAC); MPEG audio and ADTS AAC count only with two consecutive frame
headers. MP4 / Matroska containers are the core's (pictures and video); ASF is claimed
here, since the core's upload sniffing leaves it alone.
"""

HEAD = 8192


def _read(path, offset=0, n=HEAD):
    try:
        with open(path, "rb") as f:
            if offset:
                f.seek(offset)
            return f.read(n)
    except OSError:
        return b""


def _id3_end(path, head):
    """! @brief Offset just past the ID3v2 tag(s) at the start, 0 when there are none."""
    off = 0
    for _ in range(4):                    # a file may carry more than one tag
        h = head[off:off + 10] if off < len(head) - 10 else _read(path, off, 10)
        if len(h) < 10 or h[:3] != b"ID3" or h[3] not in (2, 3, 4) or any(b & 0x80 for b in h[6:10]):
            break
        size = (h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]
        off += 10 + size + (10 if h[5] & 0x10 else 0)
    return off


_BITRATE = {  # (MPEG-1?, layer bits) -> kbps by index; layer bits 3/2/1 = layer I/II/III
    (True, 3): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 1): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 3): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 1): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_RATE = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _mpeg_frame(b, i):
    """! @brief (layer 1-3, frame length) of an MPEG audio frame header at b[i], or None."""
    if i + 4 > len(b) or b[i] != 0xFF or (b[i + 1] & 0xE0) != 0xE0:
        return None
    ver, bits = (b[i + 1] >> 3) & 3, (b[i + 1] >> 1) & 3
    br_i, sr_i, pad = b[i + 2] >> 4, (b[i + 2] >> 2) & 3, (b[i + 2] >> 1) & 1
    if ver == 1 or bits == 0 or br_i in (0, 15) or sr_i == 3:
        return None
    layer, v1 = 4 - bits, ver == 3
    kbps, rate = _BITRATE[(v1, bits)][br_i], _RATE[ver][sr_i]
    if layer == 1:
        n = (12 * kbps * 1000 // rate + pad) * 4
    elif layer == 3 and not v1:
        n = 72 * kbps * 1000 // rate + pad
    else:
        n = 144 * kbps * 1000 // rate + pad
    return (layer, n) if n > 4 else None


def _adts_frame(b, i):
    """! @brief The length of an ADTS (AAC) frame at b[i], or None."""
    if i + 7 > len(b) or b[i] != 0xFF or (b[i + 1] & 0xF6) != 0xF0 or ((b[i + 2] >> 2) & 0xF) > 12:
        return None
    n = ((b[i + 3] & 3) << 11) | (b[i + 4] << 3) | (b[i + 5] >> 5)
    return n if n >= 7 else None


def _frames(b):
    """! @brief An MPEG audio or ADTS stream at the start of b, confirmed by the next frame."""
    n = _adts_frame(b, 0)
    if n is not None and _adts_frame(b, n) is not None:
        return ("aac", ".aac", {".aac", ".adts"})
    f = _mpeg_frame(b, 0)
    if f is not None:
        nxt = _mpeg_frame(b, f[1])
        if nxt is not None and nxt[0] == f[0]:
            return {3: ("mp3", ".mp3", {".mp3"}), 2: ("mp2", ".mp2", {".mp2", ".mpa"}),
                    1: ("mp1", ".mp1", {".mp1", ".mpa"})}[f[0]]
    return None


def _ogg(b):
    """! @brief An Ogg stream by the codec on its first page."""
    p = b[27 + b[26]:] if len(b) >= 28 else b""
    for magic, found in ((b"\x01vorbis", ("vorbis", ".ogg", {".ogg", ".oga"})),
                         (b"OpusHead", ("opus", ".opus", {".opus", ".ogg", ".oga"})),
                         (b"\x7fFLAC", ("oggflac", ".oga", {".oga", ".ogg"})),
                         (b"Speex   ", ("speex", ".spx", {".spx", ".ogg", ".oga"})),
                         (b"\x80theora", ("theora", ".ogv", {".ogv", ".ogg"}))):
        if p.startswith(magic):
            return found
    return ("ogg", ".ogg", {".ogg", ".oga", ".ogv", ".ogx", ".opus", ".spx"})  # skeleton first


_MAGIC = ((b"fLaC", ("flac", ".flac", {".flac"})),
          (b"MAC ", ("ape", ".ape", {".ape"})), (b"wvpk", ("wavpack", ".wv", {".wv"})),
          (b"TTA1", ("tta", ".tta", {".tta"})), (b"MPCK", ("musepack", ".mpc", {".mpc"})),
          (b"DSD ", ("dsf", ".dsf", {".dsf"})), (b"FRM8", ("dff", ".dff", {".dff"})),
          (b"MThd", ("midi", ".mid", {".mid", ".midi", ".kar"})), (b"caff", ("caf", ".caf", {".caf"})),
          (b"ADIF", ("aac", ".aac", {".aac"})), (b"#!AMR", ("amr", ".amr", {".amr", ".3ga"})),
          (b".snd", ("au", ".au", {".au", ".snd"})))


def _sound(b):
    """! @brief An audio format at the start of b."""
    for magic, found in _MAGIC:
        if b.startswith(magic):
            return found
    if b[:4] == b"OggS":
        return _ogg(b)
    if b[:4] in (b"RIFF", b"RIFX", b"RF64", b"BW64") and b[8:12] == b"WAVE":
        return ("wav", ".wav", {".wav", ".wave", ".bwf"})
    if b[:4] == b"FORM" and b[8:12] in (b"AIFF", b"AIFC"):
        return ("aiff", ".aiff", {".aiff", ".aif", ".aifc"} if b[8:12] == b"AIFC" else {".aiff", ".aif"})
    if b[:16] == b"\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c":
        return ("asf", ".wma", {".wma", ".wmv", ".asf"})
    if b[:3] == b"MP+" and len(b) > 3 and b[3] & 0x0F in (7, 8):
        return ("musepack", ".mpc", {".mpc"})
    return _frames(b)


def identify(path, declared_ext=""):
    """! @brief (fmt, ext, exts) of the audio the file holds, or None."""
    b = _read(path)
    if len(b) < 4:
        return None
    off = _id3_end(path, b)
    if off:
        rest = _read(path, off)
        start = len(rest) - len(rest.lstrip(b"\x00"))      # padding after the tag
        return _sound(rest[start:]) if start < 4096 else None
    return _sound(b)