"""! @file
@brief What an upload is stored as, and the encoders that make it so.

The storage policy per media kind (Settings -> Media: target format and
convert-all / convert-unsafe / keep mode, raws, animations) and every encoder
run: cjxl, Pillow, ffmpeg (video / audio / animation -> video), calibre and the
raw develop step with the configured options. media_types.py keeps the
primitives this builds on (extension registry, sniffing, decoders, tool
probes) and never imports this module; the dependency points from here to it.
The rest of the app reaches these through the `encoding` service.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tarfile
import zipfile
import zlib

import numpy as np

import media_types as mt
from optional_deps import optional_import

from . import settings as S

cv2, _ = optional_import("cv2")
Image, _HAVE_PIL = optional_import("PIL.Image")
ImageCms, _ = optional_import("PIL.ImageCms", quiet=True)
ImageOps, _ = optional_import("PIL.ImageOps")
ImageSequence, _ = optional_import("PIL.ImageSequence")
PngImagePlugin, _ = optional_import("PIL.PngImagePlugin")
py7zr, _ = optional_import("py7zr", quiet=True)
rarfile, _ = optional_import("rarfile", quiet=True)
BytesIOFactory, _ = optional_import("py7zr.io", attr="BytesIOFactory", quiet=True)  # py7zr >= 1.0


def _ext(path: str) -> str:
    """! @brief Lower-case extension with the dot."""
    return os.path.splitext(path)[1].lower()

# Per kind: a storage target and a mode: "all" converts everything, "unsafe"
# converts only what browsers can't show (media_types.SAFE_EXTS), "none" stores
# as uploaded. Raws are always converted to the image target.
MEDIA_KINDS = ('image', 'video', 'audio', 'book')
MEDIA_MODES = ('all', 'unsafe', 'none')
MEDIA_TARGETS = {
    'image': ['.jxl', '.webp', '.avif', '.png', '.jpg'],
    'video': ['.mp4', '.webm', '.mkv'],
    'audio': ['.flac', '.opus', '.ogg', '.mp3'],
    'book':  ['.epub', '.docx', '.pdf', '.cbz'],
}
DEFAULT_MEDIA_PREFS = {
    'image': {'target': '.jxl', 'mode': 'all'},
    'video': {'target': '.mp4', 'mode': 'none'},
    'audio': {'target': '.flac', 'mode': 'none'},
    'book':  {'target': '.epub', 'mode': 'none'},
}
_MEDIA_PREFS = {k: dict(v) for k, v in DEFAULT_MEDIA_PREFS.items()}


def clean_media_prefs(v):
    """! @brief Validate a media_storage setting; missing parts take the defaults."""
    if not isinstance(v, dict):
        raise ValueError("media_storage must be an object")
    out = {}
    for k in MEDIA_KINDS:
        d = v.get(k) if isinstance(v.get(k), dict) else {}
        t = str(d.get('target') or '').lower()
        t = t if t.startswith('.') else '.' + t
        m = d.get('mode')
        out[k] = {'target': t if t in MEDIA_TARGETS[k] else DEFAULT_MEDIA_PREFS[k]['target'],
                  'mode': m if m in MEDIA_MODES else DEFAULT_MEDIA_PREFS[k]['mode']}
    return out


def set_media_prefs(v):
    """! @brief Apply a media_storage value (validated) to the live policy."""
    _MEDIA_PREFS.update(clean_media_prefs(v or {}))


def media_prefs():
    """! @brief A copy of the live media_storage policy."""
    return {k: dict(v) for k, v in _MEDIA_PREFS.items()}


# fn(abs_path) -> True when a browser plays the video (playback.Playback.check); set by
# the module at registration, None before (then the extension decides).
_PLAYABLE = [None]


def set_playability(fn):
    """! @brief Install the codec check "convert only what browsers can't show" uses for videos."""
    _PLAYABLE[0] = fn


def _browser_unsafe(e, k, src):
    """! @brief True when an input of kind k can't be shown by browsers. Videos are judged
    by their codecs when the file is at hand (a .mov is fine with H.264, not with HEVC;
    an .mp4 with 10-bit or HEVC video is not), else by the extension."""
    if k == 'video' and src and _PLAYABLE[0] and os.path.exists(src):
        try:
            return not _PLAYABLE[0](src)
        except Exception:
            pass
    if k == 'book' and e in mt.media_group('book', 'reader'):
        return False  # the books module's reader opens it as it is
    return e not in mt.SAFE_EXTS[k]


## @brief Audio codec -> the audio file it is copied into without re-encoding.
AUDIO_COPY_EXT = {'aac': '.m4a', 'alac': '.m4a', 'mp3': '.mp3', 'opus': '.opus', 'vorbis': '.ogg',
                  'flac': '.flac', 'wmav1': '.wma', 'wmav2': '.wma', 'wmapro': '.wma'}
## @brief Audio containers that can carry album art along.
_COVER_EXTS = ('.m4a', '.mp3', '.flac')


def audio_only(src: str | None):
    """! @brief The stream info of a video file that holds only audio (a song saved as
    .mp4 / .webm / .mkv; album art does not count as video), else None."""
    if not src or not os.path.exists(src):
        return None
    info = S.stream_info(src)
    if info and info.get('video') is None and info.get('audio'):
        return info
    return None


def _audio_copy_ext(info) -> str:
    """! @brief Where an audio-only video's sound goes unchanged (codecs no audio file
    holds go to FLAC, lossless)."""
    c = (info or {}).get('audio_codec') or ''
    if c.startswith('pcm_'):
        return '.wav'
    return AUDIO_COPY_EXT.get(c, '.flac')


def audio_only_target(info) -> str:
    """! @brief The extension an audio-only video is stored under: Settings > Media's audio
    target when audio is converted, else its own sound copied into an audio file."""
    p = _MEDIA_PREFS['audio']
    copy = _audio_copy_ext(info)
    if p['mode'] == 'all' or (p['mode'] == 'unsafe' and copy not in mt.SAFE_EXTS.get('audio', ())):
        return p['target']
    return copy


def target_ext(path: str, src: str | None = None) -> str:
    """! @brief The extension `path` is stored under. A PDF is always kept (calibre takes its
    pages apart), and so is a book the reader opens itself while calibre is not installed.
    @param src  the uploaded file itself, when it is at hand: videos are then judged by
                their codecs under "convert only what browsers can't show"."""
    e = _ext(path)
    k = mt.input_kind(path)
    if k is None:  # unknown: treated as an image
        return _MEDIA_PREFS['image']['target']
    if k == 'video':
        info = audio_only(src)
        if info:
            # a song in a video container is audio: it follows the audio settings and
            # never becomes a picture-less video
            return audio_only_target(info)
    p = _MEDIA_PREFS[k]
    t, mode = p['target'], p['mode']
    if k == 'book':
        if e in mt.media_group('book', 'sidecar'):
            return e  # a book's metadata (calibre's metadata.opf) is kept as it is
        if e in mt.media_group('book', 'comic'):
            # a comic is never handed to calibre (that makes an epub of page_N.xhtml
            # wrappers): the reader opens every comic archive as it is, so it is only
            # repacked when .cbz is the chosen format
            return '.cbz' if mode != 'none' and t == '.cbz' else e
        if t == '.cbz':
            return e  # only comics become a cbz
        if e == '.pdf' or (e in mt.media_group('book', 'reader') and not mt._have('ebook-convert')):
            return e
    if e in mt.RAW_INPUT_EXTS:
        return S.raw_target() or t  # raws are never stored as is
    convert = mode == 'all' or (mode == 'unsafe' and _browser_unsafe(e, k, src or path))
    if not convert or e == t or {e, t} == {'.jpg', '.jpeg'}:
        return e
    return t


def needs_browser_convert(path: str) -> bool:
    """! @brief True when an uploaded video must be re-encoded although it keeps its
    container: "convert only what browsers can't show" and its codecs don't play
    (an HEVC .mp4)."""
    return (mt.input_kind(path) == 'video' and _MEDIA_PREFS['video']['mode'] == 'unsafe'
            and _browser_unsafe(_ext(path), 'video', path))


def stored_name(input_filename: str, src: str | None = None) -> str:
    """! @brief The name an upload is stored under (its extension per Settings > Media).
    @param src  the uploaded file, so a video's codecs can decide (see target_ext)."""
    base, _ = os.path.splitext(input_filename)
    return base + target_ext(input_filename, src)


def stored_image_exts():
    """! @brief Image extensions a library file may have: .jxl always, plus the native
    inputs when the image mode keeps some as uploaded. Installed into media_types
    (set_stored_image_exts) so its library-extension checks follow the settings.
    """
    p = _MEDIA_PREFS['image']
    out = {'.jxl', p['target']}
    if p['mode'] != 'all':
        out |= mt.IMAGE_EXTS
    rt, at = S.raw_target(), S.anim_target()
    if rt:
        out.add(rt)
    if at == 'keep':
        out |= mt.ANIMATED_INPUT_EXTS | {'.png', '.webp'}
    elif at.startswith('.'):
        out.add(at)
    return out


# media_types asks this policy for the stored image extensions from import on
mt.set_stored_image_exts(stored_image_exts)


def animation_ext(in_ext: str, duration_s: float):
    """! @brief Where an animated upload goes (Settings > Media > Animations).
    @return "video", an extension, or None to store it like a still.
    """
    t, cut = S.anim_target(), S.anim_video_cutoff()
    if t == 'video' or (cut > 0 and (duration_s or 0) > cut):
        return 'video'
    if t == 'keep':
        return in_ext
    return t if t.startswith('.') else None


def strips_metadata() -> bool:
    """! @brief True when converted images drop embedded EXIF / XMP (the sidecar keeps
    the capture date and GPS)."""
    return bool(S.strip_metadata())


def av_needs_work(path: str, store_ext: str) -> bool:
    """! @brief True when a video already in its storage container still needs a
    re-encode or remux under the current settings."""
    return bool(S.needs_av_work(path, store_ext))


# Default of Settings > Media > Animations: longer ones become a video at upload
# (animation_ext reads the live setting).
ANIM_VIDEO_CUTOFF_S = 30.0


def anim_video_ext() -> str:
    """! @brief Container for animation -> video transcodes: the video storage target, else .mkv."""
    p = _MEDIA_PREFS['video']
    return p['target'] if p['mode'] != 'none' else '.mkv'


# -- images ---------------------------------------------------------------------
_PIL_FORMAT = {'.webp': 'WEBP', '.avif': 'AVIF', '.png': 'PNG', '.jpg': 'JPEG',
               '.jpeg': 'JPEG', '.gif': 'GIF', '.bmp': 'BMP'}

# What cjxl 0.7 decodes itself; anything else goes through a PNG first.
_CJXL_INPUTS = {'.png', '.apng', '.gif', '.jpg', '.jpeg', '.ppm', '.pfm', '.pgm', '.pnm'}


def cjxl_cmd(src: str, out: str, jpeg_source: bool, threads: int, resized: bool = False) -> list:
    """! @brief cjxl command line for image -> .jxl."""
    return ['cjxl', src, out, f'--num_threads={threads}', *S.cjxl_args(jpeg_source, resized)]


def _image_size(path: str):
    """! @brief (width, height) from the header, or None."""
    try:
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None


def _resize_png16(src: str, out: str, max_dim: int) -> bool:
    """! @brief Downscale a 16-bit PNG (a developed raw / HEIF) keeping 16 bits and its ICC.
    @return False when `src` is not a 16-bit PNG or writing fails.
    """
    if cv2 is None or _ext(src) != '.png':
        return False
    arr = cv2.imread(src, cv2.IMREAD_UNCHANGED)
    if arr is None or arr.dtype != np.uint16:
        return False
    h, w = arr.shape[:2]
    s = max_dim / max(h, w)
    if s < 1:
        arr = cv2.resize(arr, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA)
    if not cv2.imwrite(out, arr):
        return False
    icc = None
    try:
        with Image.open(src) as im:
            icc = im.info.get('icc_profile')
    except Exception:
        icc = None
    if icc:
        mt.png_insert_chunks(out, [(b'iCCP', b'ICC profile\x00\x00' + zlib.compress(icc))])
    return True


def _jpeg_layout(data: bytes):
    """! @brief Walk a JPEG's markers. @return (end, whole): the offset just past its
    end-of-image marker (None when it has none), and whether every coefficient's last
    scan is there (a progressive file cut between two scans decodes, but blurred)."""
    pos, comps, need, progressive = 2, [], {}, False
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        m = data[pos + 1]
        if m == 0xFF:
            pos += 1
            continue
        if m == 0xD9:
            return pos + 2, not any(need.values())
        if m == 0x01 or 0xD0 <= m <= 0xD7:
            pos += 2
            continue
        seg = data[pos + 4:pos + 2 + int.from_bytes(data[pos + 2:pos + 4], 'big')]
        pos += 4 + len(seg)
        if m in (0xC0, 0xC1, 0xC2) and len(seg) >= 6:
            progressive = m == 0xC2
            comps = [seg[6 + 3 * i] for i in range(min(seg[5], (len(seg) - 6) // 3))]
            need = {c: set(range(64)) for c in comps}
        elif m == 0xDA and len(seg) >= 4 and len(seg) == 4 + 2 * seg[0]:
            first, last, approx = seg[-3:]
            for c in seg[1:1 + 2 * seg[0]:2]:
                if not progressive:
                    need[c] = set()
                elif approx & 15 == 0:
                    need.get(c, set()).difference_update(range(first, last + 1))
            nxt = _JPEG_SCAN_END.search(data, pos)
            if nxt is None:
                break
            pos = nxt.start()
    if pos + 2 == len(data) and data[pos:] == b'\xff\xd9':
        return len(data), bool(need) and not any(need.values())
    return None, bool(need) and not any(need.values())


## @brief The first marker after a scan's data (not a stuffed 0xFF, a restart or a fill byte).
_JPEG_SCAN_END = re.compile(rb'\xff[^\x00\xd0-\xd7\xff]')
## @brief Chunks carried into a rebuilt PNG.
_PNG_CHUNKS = re.compile(rb'PLTE|tRNS|cICP|iCCP|sRGB|gAMA|cHRM|sBIT|bKGD|pHYs|tIME|eXIf|tEXt|zTXt|iTXt|IDAT')


def clean_copy(src: str, out: str, drop_tail: bool = False) -> bool:
    """! @brief Write a copy of a JPEG / PNG whose picture is whole but whose file is not well
    formed, without touching the compressed pixels: a JPEG without its end marker (zero
    filled, or a Samsung trailer right after the scan), a PNG with junk between or after its
    chunks.
    @param drop_tail  also cut what follows a JPEG's end marker (a motion photo's video the
                      caller saved already; cjxl refuses more than 4 MB of it).
    @return False when there is nothing to clean or picture data is missing. A JPEG scan cut
            short is not noticed here: cjxl refuses it.
    """
    with open(src, 'rb') as f:
        data = f.read()
    if data[:2] == b'\xff\xd8':
        end, whole = _jpeg_layout(data)
        if end is None and whole:
            # zeros are cut, so cjxl can't read the filling as picture data
            body = data.rstrip(b'\0')
            fixed = body + (b'\0' if body.endswith(b'\xff') else b'') + b'\xff\xd9'
        elif end is not None and drop_tail and end < len(data):
            fixed = data[:end]
        else:
            return False
    elif data[:8] == b'\x89PNG\r\n\x1a\n' and data[12:16] == b'IHDR' and b'acTL' not in data[:4096]:
        parts, stream, done = [data[:33]], zlib.decompressobj(), 33
        for m in _PNG_CHUNKS.finditer(data, 33):
            s = m.start()
            e = s + 4 + int.from_bytes(data[s - 4:s], 'big')
            if s - 4 < done or e + 4 > len(data) or zlib.crc32(data[s:e]) != int.from_bytes(data[e:e + 4], 'big'):
                continue
            parts.append(data[s - 4:e + 4])
            done = e + 4
            if m.group() == b'IDAT':
                try:
                    feed = data[s + 4:e]
                    while feed and not stream.eof:
                        stream.decompress(feed, 1 << 20)
                        feed = stream.unconsumed_tail
                except zlib.error:
                    return False
        if not stream.eof:      # the checksum at the stream's end was read and matched
            return False
        fixed = b''.join(parts) + b'\0\0\0\0IEND\xaeB`\x82'
    else:
        return False
    if fixed == data:
        return False
    with open(out, 'wb') as f:
        f.write(fixed)
    return True


def _is_cmyk(path: str) -> bool:
    try:
        with Image.open(path) as im:
            return im.mode == 'CMYK'
    except Exception:
        return False


def encode_jxl(src: str, out: str, jpeg_source: bool = False, threads: int = 1,
               drop_tail: bool = False) -> str | None:
    """! @brief Encode an image as .jxl with cjxl per Settings > Media: inputs cjxl can't
    read (WebP, AVIF, BMP, JXL, CMYK JPEG, ...) and images over the downscale limit go
    through a PNG first (a JPEG then loses its bit-exact transcode). A file cjxl refuses
    is tried once more from clean_copy(); a picture with data missing stays an error.
    @param drop_tail  see clean_copy().
    @return None on success, else the error.
    """
    if not mt._have('cjxl'):
        return "cjxl not installed"
    md = S.max_dim()
    size = _image_size(src) if md else None
    resize = bool(md and size and max(size) > md)
    feed, tmp = src, None
    try:
        if resize or _ext(src) not in _CJXL_INPUTS or (jpeg_source and _is_cmyk(src)):
            tmp = out + '.src.png'
            if not (resize and _resize_png16(src, tmp, md)):
                err = convert_image(src, tmp, png_level=1)
                if err:
                    return err
            feed, jpeg_source = tmp, False
        p = subprocess.run(cjxl_cmd(feed, out, jpeg_source, threads, resize),
                           capture_output=True, text=True)
        if p.returncode != 0 or not os.path.exists(out):
            err = (p.stderr or '').strip()[-500:] or f"cjxl exit {p.returncode}"
            if tmp is None:
                tmp = out + '.clean' + _ext(src)
                if clean_copy(src, tmp, drop_tail):
                    p = subprocess.run(cjxl_cmd(tmp, out, jpeg_source, threads),
                                       capture_output=True, text=True)
                    if p.returncode == 0 and os.path.exists(out):
                        return None
            return err
        return None
    except Exception as e:
        return str(e) or e.__class__.__name__
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)


def _carry_metadata(frame, info, fmt, kw):
    """! @brief Put a still's EXIF (orientation reset: the pixels are upright now) and XMP
    into Pillow save() options, unless Settings > Media strips them."""
    if S.strip_metadata() or fmt not in ('JPEG', 'PNG', 'WEBP', 'AVIF'):
        return
    try:
        exif = frame.getexif()
        if exif:
            if 0x0112 in exif:
                exif[0x0112] = 1
            kw['exif'] = exif.tobytes()
    except Exception:
        pass
    xmp = info.get('xmp') or info.get('XML:com.adobe.xmp')
    if isinstance(xmp, str):
        xmp = xmp.encode('utf-8')
    if not xmp:
        return
    if fmt == 'PNG' and PngImagePlugin is not None:
        pi = PngImagePlugin.PngInfo()
        pi.add_itxt('XML:com.adobe.xmp', xmp.decode('utf-8', 'replace'))
        kw['pnginfo'] = pi
    elif fmt != 'PNG':
        kw['xmp'] = xmp


def _cmyk_to_rgb(frame, icc):
    """! @brief A CMYK frame as sRGB through its own profile when that works, else Pillow's
    plain conversion; other modes unchanged. The EXIF goes along."""
    if frame.mode != 'CMYK':
        return frame
    exif, rgb = frame.getexif(), None
    if icc and ImageCms is not None:
        try:
            rgb = ImageCms.profileToProfile(frame, ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                            ImageCms.createProfile('sRGB'), outputMode='RGB')
        except Exception:
            rgb = None
    rgb = rgb or frame.convert('RGB')
    rgb.info.pop('icc_profile', None)
    if exif:
        rgb.info['exif'] = exif.tobytes()
    return rgb


def convert_image(src: str, out: str, delays_ms=None, png_level=None) -> str | None:
    """! @brief Convert an image to `out`'s format with Pillow (lossless where possible),
    downscaled and with metadata kept or stripped per Settings > Media; JXL sources
    decode through imagecodecs.
    @param png_level  override the PNG compression (an intermediate PNG is written fast).
    @return None on success, else the error.
    """
    if not _HAVE_PIL:
        return "Pillow not installed"
    try:
        fmt = _PIL_FORMAT[_ext(out)]
        info = {}
        if _ext(src) == '.jxl':
            frames = [Image.fromarray(f) for f in mt.jxl_decode_frames(src, rgba=True)]
            if not frames:
                return "could not decode JXL"
            durs = list(delays_ms or [100] * len(frames))
        else:
            im = Image.open(src)
            info = im.info
            frames, durs = [], []
            icc = info.get('icc_profile')
            if im.mode == 'CMYK':
                info = {k: v for k, v in info.items() if k != 'icc_profile'}  # not an RGB profile
            for f in ImageSequence.Iterator(im):
                durs.append(int(f.info.get('duration', 100) or 100))
                frames.append(f.copy())
            if len(frames) == 1:
                frames = [ImageOps.exif_transpose(_cmyk_to_rgb(frames[0], icc))]
        md = S.max_dim()
        if md:
            for f in frames:
                if max(f.size) > md:
                    f.thumbnail((md, md), Image.LANCZOS)
        alpha = fmt not in ('JPEG', 'BMP') and any(
            'A' in f.mode or 'transparency' in f.info for f in frames)
        meta_src = frames[0]
        frames = [f.convert('RGBA' if alpha else 'RGB') for f in frames]
        kw = S.pillow_kwargs(fmt)
        if fmt == 'PNG' and png_level is not None:
            kw['compress_level'] = int(png_level)
        if info.get('icc_profile'):
            kw['icc_profile'] = info['icc_profile']
        if len(frames) == 1:
            _carry_metadata(meta_src, info, fmt, kw)
        if len(frames) > 1 and fmt in ('WEBP', 'AVIF', 'PNG', 'GIF'):
            kw.update(save_all=True, append_images=frames[1:],
                      duration=durs[:len(frames)], loop=0)
        frames[0].save(out, format=fmt, **kw)
        return None
    except Exception as e:
        return str(e) or e.__class__.__name__


def develop_raw(raw_path: str, out_png_path: str) -> bool:
    """! @brief Develop a raw into a PNG with the Settings > Media > Camera raws options
    (white balance, brightness, bit depth); the PNG then goes through the normal
    encode step.
    @return True on success. Never raises.
    """
    return mt.develop_raw(raw_path, out_png_path, S.raw_options())


# -- video, audio, books ----------------------------------------------------------
def convert_av(src: str, out: str) -> str | None:
    """! @brief ffmpeg transcode or remux per Settings > Media (codec, rate control,
    streams kept, fast start). Each run the settings list is tried in turn:
    a hardware encoder falls back to software, subtitles a container can't hold are
    dropped, a remux that can't fit the container re-encodes.
    @return None on success, else the last error.
    """
    if not mt._have('ffmpeg'):
        return "ffmpeg not installed"
    oe = _ext(out)
    info = audio_only(src) if oe not in mt.VIDEO_EXTS else None
    if info and _audio_copy_ext(info) == oe:
        # the sound goes over unchanged (with its tags, and its album art where it fits)
        cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-i', src, '-map', '0:a:0', '-map_metadata', '0']
        if info.get('cover') and oe in _COVER_EXTS:
            cmd += ['-map', '0:v:0?', '-c:v', 'copy', '-disposition:v:0', 'attached_pic']
        cmd += ['-c:a', 'copy'] + (['-f', 'ipod'] if oe == '.m4a' else ['-f', 'asf'] if oe == '.wma' else [])
        try:
            p = subprocess.run(cmd + [out], capture_output=True, text=True, timeout=6 * 3600)
            if p.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
                return None
        except Exception:
            pass
    attempts = S.av_attempts(oe)
    if info and not attempts and oe == '.flac':
        attempts = [([], ['-map', '0:a:0', '-map_metadata', '0', '-c:a', 'flac'])]
    err = "unsupported target"
    for pre, args in attempts:
        cmd = ['ffmpeg', '-y', '-loglevel', 'error', *pre, '-i', src, *args, out]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=6 * 3600)
        except Exception as ex:
            err = str(ex)
            continue
        if p.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
            return None
        err = (p.stderr or '').strip()[-500:] or f"ffmpeg exit {p.returncode}"
    return err


def convert_book(src: str, out: str) -> str | None:
    """! @brief Comic archive -> .cbz by repacking (whatever the archive really is: a
    .cbr is often a zip and a .cbz a rar); other books -> .epub / .pdf with calibre's
    ebook-convert.
    @return None on success, else the error.
    """
    if _ext(out) == '.cbz':
        try:
            if archive_kind(src) == 'zip':
                shutil.copyfile(src, out)
                return None
            with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED) as z:
                for name, _size, read in archive_members(src):
                    z.writestr(name, read())
            return None
        except Exception as ex:
            return str(ex) or ex.__class__.__name__
    if not mt._have('ebook-convert'):
        return "calibre (ebook-convert) not installed"
    try:
        cmd, env = mt.calibre_command('ebook-convert', src, out)   # away from the app's lxml
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, env=env)
    except Exception as ex:
        return str(ex)
    if p.returncode == 0 and os.path.exists(out):
        return None
    return (p.stderr or p.stdout or '').strip()[-500:] or "ebook-convert failed"


# -- general archives (.zip .rar .7z .tar[.gz|.bz2|.xz]) ------------------------------
# An uploaded archive is unpacked and its contents uploaded one by one; comics repack
# through the same readers. The CONTENT decides how an archive is read.
ARCHIVE_EXTS = ('.tar.gz', '.tar.bz2', '.tar.xz', '.tgz', '.tbz2', '.txz',
                '.zip', '.rar', '.7z', '.tar')


def is_archive_name(name: str) -> bool:
    """! @brief True for a general archive's file name (not a comic, epub or docx, which are
    zips with their own meaning)."""
    return str(name or '').lower().endswith(ARCHIVE_EXTS)


def archive_stem(name: str) -> str:
    """! @brief The name without its archive extension ("trip.tar.gz" -> "trip")."""
    low = str(name or '').lower()
    for e in ARCHIVE_EXTS:
        if low.endswith(e):
            return name[:-len(e)]
    return os.path.splitext(name)[0]


def archive_kind(path: str) -> str | None:
    """! @brief "zip" | "rar" | "7z" | "tar" from the file's bytes, or None."""
    try:
        with open(path, 'rb') as f:
            head = f.read(8)
    except OSError:
        return None
    if head[:4] == b'Rar!':
        return 'rar'
    if head[:6] == b'7z\xbc\xaf\x27\x1c':
        return '7z'
    if zipfile.is_zipfile(path):
        return 'zip'
    try:
        if tarfile.is_tarfile(path):  # plain or gzip / bzip2 / xz compressed
            return 'tar'
    except Exception:
        pass
    return None


def read_7z(path: str, names=None) -> dict:
    """! @brief {name: bytes} for the named members of a .7z (all when names is None),
    on py7zr before 1.0 (read / readall) and after (extract with a BytesIOFactory)."""
    with py7zr.SevenZipFile(path) as a:
        if hasattr(a, 'readall'):
            got = a.readall() if names is None else a.read(list(names))
            return {k: v.read() for k, v in (got or {}).items()}
        f = BytesIOFactory(limit=1 << 40)
        if names is None:
            a.extractall(factory=f)
        else:
            a.extract(targets=list(names), factory=f)
        out = {}
        for k, v in f.products.items():
            v.seek(0)
            out[k] = v.read()
        return out


class ArchiveError(Exception):
    """! @brief An archive that can't be read here (missing reader, password, damaged)."""


def archive_members(path: str):
    """! @brief [(name, size, read())] for every file in an archive, read by its content.
    Names are as stored ("a/b.jpg"); the caller makes them safe.
    @throws ArchiveError when the archive can't be opened."""
    kind = archive_kind(path)
    if kind == 'zip':
        z = zipfile.ZipFile(path)
        if any(i.flag_bits & 0x1 for i in z.infolist()):
            raise ArchiveError("password-protected zip")
        return [(i.filename, i.file_size, (lambda i=i: z.read(i)))
                for i in z.infolist() if not i.is_dir()]
    if kind == 'tar':
        t = tarfile.open(path)
        return [(m.name, m.size, (lambda m=m: t.extractfile(m).read()))
                for m in t.getmembers() if m.isfile()]
    if kind == 'rar':
        if rarfile is None:
            raise ArchiveError("reading .rar needs the rarfile package and unrar (or bsdtar)")
        try:
            r = rarfile.RarFile(path)
            if r.needs_password():
                raise ArchiveError("password-protected rar")
            return [(i.filename, i.file_size, (lambda i=i: r.read(i)))
                    for i in r.infolist() if not i.isdir()]
        except rarfile.Error as ex:
            raise ArchiveError(f"rar: {ex}")
    if kind == '7z':
        if py7zr is None:
            raise ArchiveError("reading .7z needs the py7zr package")
        a = py7zr.SevenZipFile(path)
        if a.needs_password():
            raise ArchiveError("password-protected 7z")
        infos = [i for i in a.list() if not i.is_directory]
        cache = {}

        def _read(name):
            # a 7z is usually solid: one pass reads it all (a comic's pages); expand_archive
            # extracts big ones to disk instead
            if not cache:
                cache.update(read_7z(path))
            return cache.get(name, b'')
        return [(i.filename, i.uncompressed, (lambda n=i.filename: _read(n))) for i in infos]
    raise ArchiveError("not a zip, rar, 7z or tar archive")


_JUNK = {'.ds_store', 'thumbs.db', 'desktop.ini'}


def expand_archive(path: str, dest: str, max_bytes: int, max_files: int = 100000):
    """! @brief Unpack an archive into dest, skipping OS junk (__MACOSX, .DS_Store, dot
    files) and refusing names that would leave dest. Sizes are checked as they are
    written, so a member that lies about its size can't fill the drive.
    @param max_bytes  the most it may write in all (free space minus the floor).
    @return [relative path] of the files written.
    @throws ArchiveError (unreadable, too big, too many files)."""
    members = archive_members(path)
    if len(members) > max_files:
        raise ArchiveError(f"{len(members)} files: more than {max_files}")
    if sum(max(0, s or 0) for _, s, _ in members) > max_bytes:
        raise ArchiveError("its contents don't fit in the free space")
    root = os.path.realpath(dest)

    def target(name):
        parts = [p for p in str(name).replace('\\', '/').split('/') if p not in ('', '.')]
        if not parts or '..' in parts or parts[0] == '__MACOSX' \
                or any(p.startswith('.') for p in parts) or parts[-1].lower() in _JUNK:
            return None
        full = os.path.realpath(os.path.join(root, *parts))
        return full if full.startswith(root + os.sep) else None

    if archive_kind(path) == '7z':
        # straight to disk, not through memory (a 7z of photos can be gigabytes)
        wanted = [n for n, _s, _r in members if target(n)]
        with py7zr.SevenZipFile(path) as a:
            a.extract(path=root, targets=wanted)
        return [os.path.relpath(target(n), root).replace(os.sep, '/') for n in wanted
                if os.path.isfile(target(n))]
    out, written = [], 0
    for name, _size, read in members:
        full = target(name)
        if not full:
            continue
        data = read()
        written += len(data)
        if written > max_bytes:
            raise ArchiveError("its contents don't fit in the free space")
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'wb') as f:
            f.write(data)
        out.append(os.path.relpath(full, root).replace(os.sep, '/'))
    return out


def transcode_animation_to_video(src_path: str, out_path: str,
                                 delays_ms=None, jxl_frames=None) -> bool:
    """! @brief Transcode an animation to a video (codec per Settings > Media > Video;
    dimensions rounded to even, which yuv420p needs).
    GIF / APNG / WebP decode in ffmpeg; animated JXL frames (from
    media_types.jxl_decode_frames) are piped in raw.
    @param delays_ms  frame delays; the mean sets the frame rate (default 12 fps).
    @return True on success. Never raises.
    """
    if not mt._have('ffmpeg'):
        return False
    fps = 12.0
    if delays_ms:
        try:
            mean_ms = sum(delays_ms) / max(1, len(delays_ms))
            if mean_ms > 0:
                fps = max(1.0, min(60.0, 1000.0 / mean_ms))
        except Exception:
            fps = 12.0
    venc = S.video_args(_ext(out_path))
    try:
        if jxl_frames is not None:
            # raw RGB pipe: every frame must share a shape
            if not jxl_frames:
                return False
            h, w = jxl_frames[0].shape[:2]
            cmd = ['ffmpeg', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
                   '-s', f'{w}x{h}', '-r', f'{fps:.4f}', '-i', 'pipe:0',
                   *venc, out_path]
            buf = b''.join(np.ascontiguousarray(f[:, :, :3]).tobytes() for f in jxl_frames)
            p = subprocess.run(cmd, input=buf, capture_output=True, timeout=600)
            return p.returncode == 0 and os.path.exists(out_path)
        else:
            # ffmpeg decodes the source itself
            cmd = ['ffmpeg', '-y', '-i', src_path, *venc, out_path]
            p = subprocess.run(cmd, capture_output=True, timeout=600)
            return p.returncode == 0 and os.path.exists(out_path)
    except Exception:
        return False