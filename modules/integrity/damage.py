"""! @file
@brief Pure helpers of the corruption module: how much of an image or a video is
damaged, as a fraction 0..1, plus a level name for it.

Videos: the demuxer's packet list (no decoding) says how many frames the file
holds and where its keyframes are; a full decode (ffprobe -show_frames) says
which packets produced a frame. A packet without a frame was lost; frames after
a lost one up to the next keyframe predict from broken data (the grey / smeared
blocks of a damaged stream) and count half. Concealment messages ("concealing
N DC ... errors") add the share of macroblocks the decoder had to guess. A file
whose container does not open at all is 1.0.

Images: a format Pillow reads is loaded strictly; when that fails it is loaded
again with truncation allowed and the uniform rows left at the bottom (libjpeg
fills them grey, PNG with zeros) are the lost part, at least one row. Anything
else (JXL, HEIF, ...) goes through the app's own reader: it opens, or it does not
(1.0); a JXL that djxl still renders in part gets a fixed estimate, since libjxl
fills missing groups in at low detail. An image that decodes but ends in a band of
exactly mid-grey rows (8 or more) is a truncated JPEG saved as a whole file (a
conversion on import keeps the grey), and that band is its damage.
"""
import io
import os
import re
import shutil
import subprocess
import threading
import time
import tempfile
import json

import numpy as np
from PIL import Image, ImageFile

## @brief Level names by upper bound of the damage fraction, mildest first.
LEVELS = (("ok", 0.0), ("minor", 0.01), ("moderate", 0.10), ("major", 0.50), ("severe", 0.9999),
          ("unreadable", 1.0))
## @brief Extensions Pillow decodes itself (strict load, then the truncated-row measure).
PIL_EXTS = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
## @brief Seconds per second of video a decode may take before it is given up (plus a floor).
TIMEOUT_FLOOR = 300.0
TIMEOUT_PER_SECOND = 2.0
## @brief Most a video can score when every frame decoded and only decoder messages
# were logged (the top of "minor").
ERRORS_ONLY_CAP = 0.01
## @brief Weight of a decoded frame that predicts from a lost one.
TAINT_WEIGHT = 0.5

## @brief "[h264 @ 0x55d0c1a2b3c0] message" -> ("h264", "message").
_LOG_PREFIX = re.compile(r"^\[([\w.,-]+) @ (?:0x)?[0-9a-fA-F]+\]\s*")
_CONCEAL = re.compile(r"concealing (\d+) DC, (\d+) AC, (\d+) MV errors")
_PIL_LOCK = threading.Lock()


def level(damage):
    """! @brief Level name of a damage fraction (None / negative = not measured)."""
    if damage is None or float(damage) < 0:
        return "unknown"
    d = float(damage)
    if d <= 0:
        return "ok"
    for name, top in LEVELS[1:]:
        if d <= top:
            return name
    return "unreadable"


def level_floor(name):
    """! @brief The smallest damage fraction a level covers (filters "this level or worse")."""
    prev = 0.0
    for n, top in LEVELS:
        if n == name:
            return prev if n != "ok" else 0.0
        prev = top
    return 0.0


def result(damage, detail, **extra):
    """! @brief A check result: {damage, level, detail, ...}.
    damage None with invalid=True: the check itself failed (killed, timed out, out of
    memory, the reader gave up) - nothing is known about the file, it reads "?"."""
    d = None if damage is None else round(max(0.0, min(1.0, float(damage))), 6)
    out = {"damage": d, "level": level(d), "detail": detail}
    out.update(extra)
    return out


# -- images ----------------------------------------------------------------------------
def trailing_uniform_rows(arr):
    """! @brief Rows at the bottom of an HxW(xC) array that are one flat colour, the same
    colour as the last row (what a decoder leaves where the data ran out)."""
    a = np.asarray(arr)
    if a.ndim == 2:
        a = a[:, :, None]
    h = a.shape[0]
    if h == 0:
        return 0
    last = a[-1, 0]
    flat = (a.max(axis=1) == a.min(axis=1)).all(axis=1) & (a[:, 0] == last).all(axis=1)
    n = 0
    for r in range(h - 1, -1, -1):
        if not flat[r]:
            break
        n += 1
    return n


## @brief A decoded image whose bottom this many rows (or more) are exactly mid-grey is
# a truncated JPEG baked into a file that now decodes cleanly (e.g. converted on import).
GREY_TAIL_MIN_ROWS = 8


def grey_tail(arr):
    """! @brief (rows, height) of the flat mid-grey (128) band at the bottom of a decoded
    image, rows 0 when there is none (or it is thinner than one JPEG block row)."""
    a = np.asarray(arr)
    if a.ndim == 3 and a.shape[2] == 4:
        a = a[:, :, :3]
    if a.ndim < 2 or a.shape[0] == 0 or a.dtype != np.uint8:
        return 0, (a.shape[0] if a.ndim else 0)
    if not (a[-1] == 128).all():
        return 0, a.shape[0]
    n = trailing_uniform_rows(a)
    return (n if n >= GREY_TAIL_MIN_ROWS else 0), a.shape[0]


def _grey_result(arr):
    """! @brief The result for an image that decodes: 0, or the baked-in grey band."""
    rows, h = grey_tail(arr)
    if rows:
        return result(rows / float(h), "bottom %d of %d rows are flat grey (a truncated JPEG saved "
                                       "as a complete file)" % (rows, h), rows_lost=rows, rows=h)
    return result(0.0, "")


def jxl_partial_ok(path, timeout=120):
    """! @brief A truncated JXL still renders in part (djxl --allow_partial_files); None
    when djxl is not installed."""
    if shutil.which("djxl") is None:
        return None
    fd, out = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        p = subprocess.run(["djxl", "--allow_partial_files", path, out], capture_output=True,
                           timeout=timeout)
        return p.returncode == 0 and os.path.getsize(out) > 0
    except (OSError, subprocess.TimeoutExpired):
        return False
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


## @brief The damage given to a JXL that decodes only in part: libjxl fills the missing
# groups in at low detail, so how much is gone cannot be measured from the pixels.
JXL_PARTIAL_DAMAGE = 0.25


def invalid(why, **extra):
    """! @brief The result of a check that did not finish: the file's state is unknown."""
    return result(None, "check did not finish: %s" % why, invalid=True, **extra)


def _failed_check(e):
    """! @brief The exception says the check failed, not the file: out of memory, a
    decompression-bomb guard, a read error from the disk, the file vanishing."""
    try:
        bomb = (Image.DecompressionBombError,)
    except Exception:
        bomb = ()
    if isinstance(e, (MemoryError,) + bomb):
        return True
    return isinstance(e, OSError) and getattr(e, "errno", None) is not None


def jxl_strict_ok(path, timeout=300):
    """! @brief djxl decodes the whole file (True), fails on it (False), or is not
    installed / was cut off (None)."""
    if shutil.which("djxl") is None:
        return None
    fd, out = tempfile.mkstemp(suffix=".ppm")
    os.close(fd)
    try:
        p = subprocess.run(["djxl", path, out], capture_output=True, timeout=timeout)
        if p.returncode < 0:
            return None  # killed
        return p.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


def image_damage(path, read_image=None, can_decode=True, data=None):
    """! @brief Damage of an image file.
    @param read_image  fallback reader fn(path) -> array or None for formats Pillow
                       does not know (the app's core.read_image).
    @param can_decode  False when this install lacks the decoder for the format (the
                       file is then skipped, never reported as unreadable).
    @param data        the file's bytes when the caller read them already.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext not in PIL_EXTS:
        if read_image is None or not can_decode:
            return result(None, "no decoder for %s on this install" % ext, skipped=True)
        try:
            arr = read_image(path)
            err = ""
        except Exception as e:
            arr, err = None, str(e) or type(e).__name__
        if arr is not None:
            return _grey_result(arr)
        # the reader gave nothing back: that alone does not say the file is broken (it
        # also happens out of memory, or when a decoder is missing or misbehaves)
        if ext == ".jxl":
            whole = jxl_strict_ok(path)
            if whole is True:
                return invalid("the app's reader failed, but djxl decodes the file" +
                               (" (%s)" % err[:160] if err else ""))
            if whole is False:
                if jxl_partial_ok(path):
                    return result(JXL_PARTIAL_DAMAGE, "truncated: only part of the image decodes, the rest "
                                                      "shows at low detail (extent not measurable for JXL)")
                return result(1.0, "does not decode (djxl fails on it)")
        return invalid("the reader returned no image; it cannot tell whether the file or the "
                       "reader is at fault" + (" (%s)" % err[:160] if err else ""))
    try:
        with Image.open(_src(path, data)) as im:
            im.load()
            frames = getattr(im, "n_frames", 1) or 1
            first = im.convert("RGB") if frames == 1 else None
            if frames > 1:  # animated: every frame must decode
                for i in range(1, frames):
                    im.seek(i)
                    im.load()
        if first is not None and first.mode == "RGB":
            return _grey_result(np.asarray(first))
        return result(0.0, "")
    except Exception as first_err:
        if _failed_check(first_err):
            return invalid("%s: %s" % (type(first_err).__name__, str(first_err)[:160]))
        strict_err = "%s" % first_err
    with _PIL_LOCK:
        old = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        try:
            with Image.open(_src(path, data)) as im:
                im.load()
                h = im.height
                arr = im.convert("RGB")
        except Exception as e:
            if _failed_check(e):
                return invalid("%s: %s" % (type(e).__name__, str(e)[:160]))
            return result(1.0, "does not decode: %s" % (str(e)[:200] or strict_err[:200]))
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = old
    rows = trailing_uniform_rows(np.asarray(arr))
    rows = max(1, rows)
    return result(rows / float(max(1, h)), "%d of %d rows lost (%s)" % (rows, h, strict_err[:160]),
                  rows_lost=rows, rows=h)


def _src(path, data=None):
    """! @brief What a reader opens: the bytes the deep pass already read, else the path."""
    return io.BytesIO(data) if data is not None else path


# -- videos ----------------------------------------------------------------------------
def _run(cmd, timeout, abort=None, poll=1.0, feed=None):
    """! @brief Run a command; (rc, stdout, stderr), rc None on timeout, "aborted" on abort.
    Background checks: the command runs at the lowest CPU priority and, where `ionice`
    exists, in the idle I/O class, so a whole-file read yields the disk to everything else."""
    if os.name == "posix":
        if shutil.which("ionice"):
            cmd = ["ionice", "-c", "3"] + list(cmd)
        if shutil.which("nice"):
            cmd = ["nice", "-n", "19"] + list(cmd)
    rfd = wfd = None
    if feed is not None:
        rfd, wfd = os.pipe()
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             errors="replace", stdin=rfd)
    except BaseException:
        if wfd is not None:
            os.close(wfd)
        raise
    finally:
        if rfd is not None:
            os.close(rfd)
    out, err = [], []
    feeder = None
    if feed is not None:
        # the file goes in on stdin from the caller's own (hashing) read: one read of it
        feeder = threading.Thread(target=feed, args=(os.fdopen(wfd, "wb"),), daemon=True)
        feeder.start()

    def pump(src, dst):
        for line in src:
            dst.append(line)
    ts = [threading.Thread(target=pump, args=(p.stdout, out), daemon=True),
          threading.Thread(target=pump, args=(p.stderr, err), daemon=True)]
    for t in ts:
        t.start()
    stop_at = time.monotonic() + timeout
    rc = None
    while True:
        try:
            rc = p.wait(timeout=poll)
            break
        except subprocess.TimeoutExpired:
            if abort is not None and abort():
                p.kill()
                p.wait()
                return "aborted", "", ""
            if time.monotonic() > stop_at:
                p.kill()
                p.wait()
                rc = None
                break
    for t in ts:
        t.join(5)
    if feeder is not None:
        feeder.join()       # it finishes the caller's hash even when the command ended early
    return rc, "".join(out), "".join(err)


## @brief Prefix of a _stream_info error that is about the check, not the file.
INVALID = "invalid:"


def _audio_codecs(path):
    """! @brief Names of the file's audio decoders (their log lines are not video damage)."""
    try:
        p = subprocess.run(["ffprobe", "-v", "quiet", "-select_streams", "a", "-show_entries",
                            "stream=codec_name", "-of", "csv=p=0", path], capture_output=True, text=True,
                           timeout=60, errors="replace")
        return {ln.strip().split(",")[0] for ln in (p.stdout or "").splitlines() if ln.strip()}
    except (OSError, subprocess.TimeoutExpired):
        return set()


def split_errors(errtext, audio_codecs=()):
    """! @brief ffprobe's error log as (video, audio) lists of "who: message" lines; lines
    from an audio decoder (aac, mp3, opus, ...) say nothing about the picture."""
    video, audio = [], []
    for ln in errtext.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        m = _LOG_PREFIX.match(ln)
        who = m.group(1) if m else ""
        msg = ln[m.end():] if m else ln
        line = ("%s: %s" % (who, msg)) if who and who != "NULL" else msg
        (audio if who and who in audio_codecs else video).append(line)
    return video, audio


def _stream_info(path):
    """! @brief {width, height, nb_frames, duration, fps} of the first video stream, or None
    when the container does not open (the error text instead)."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
           "stream=width,height,nb_frames,avg_frame_rate,duration:format=duration",
           "-of", "default=nw=1", path]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60, errors="replace")
    except subprocess.TimeoutExpired:
        return None, INVALID + "ffprobe timed out"
    except OSError as e:
        return None, INVALID + "ffprobe failed to start: %s" % e
    if p.returncode < 0:
        return None, INVALID + "ffprobe was killed (signal %d)" % -p.returncode
    info = {}
    for line in (p.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info.setdefault(k.strip(), v.strip())
    if p.returncode != 0 or not info.get("width"):
        msg = ((p.stderr or "").strip().splitlines() or ["no video stream"])[-1]
        return None, msg[:300]

    def num(k):
        try:
            return float(info.get(k))
        except (TypeError, ValueError):
            return 0.0
    fps = 0.0
    try:
        a, b = (info.get("avg_frame_rate") or "0/1").split("/")
        fps = float(a) / float(b) if float(b) else 0.0
    except ValueError:
        pass
    return {"width": int(num("width")), "height": int(num("height")), "nb_frames": int(num("nb_frames")),
            "duration": num("duration"), "fps": fps}, ""


def score_video(packets, decoded_pos, expected, conceal_mbs=0, mbs_per_frame=0):
    """! @brief The damage numbers of one video stream.
    @param packets      [(pos, is_key)] in decode order (the demuxer's list).
    @param decoded_pos  set of packet positions that produced a frame.
    @param expected     frames the stream should hold (at least len(packets)).
    @param conceal_mbs  macroblocks the decoder concealed in total.
    @return {damage, lost, tainted, concealed, expected}.
    """
    expected = max(int(expected or 0), len(packets), 1)
    lost = tainted = 0
    broken = False
    for pos, key in packets:
        ok = pos in decoded_pos
        if key and ok:
            broken = False
        if not ok:
            lost += 1
            broken = True
        elif broken:
            tainted += 1
    missing_tail = expected - len(packets)  # the index promises more than the file holds
    lost += missing_tail
    concealed = (conceal_mbs / float(mbs_per_frame)) if mbs_per_frame > 0 else 0.0
    bad = lost + TAINT_WEIGHT * tainted + concealed
    return {"damage": min(1.0, bad / expected), "lost": lost, "tainted": tainted,
            "concealed": round(concealed, 2), "expected": expected, "truncated": missing_tail}


def _probe_once(path, stream, entries, timeout, abort, source):
    """! @brief One ffprobe run over the whole stream listing its packets and its decoded
    frames together (one read of the file; it used to be two runs). Fed on stdin from
    `source` (the deep pass's hashing read) when the container can be read as a stream.
    @return (rc, {"packet": [{key: value}], "frame": [...]}, stderr)."""
    piped = source is not None and getattr(source, "pipeable", False)
    if piped:
        timeout += source.seconds          # its read is throttled to the pass's MB/s
    rc, out, err = _run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries",
                         entries, "-of", "compact=p=1:nk=0", "-" if piped else path],
                        timeout, abort, feed=source.feed if piped else None)
    rows = {"packet": [], "frame": []}
    for line in out.splitlines():
        sect, _, rest = line.strip().partition("|")
        if sect in rows:
            rows[sect].append(dict(x.split("=", 1) for x in rest.split("|") if "=" in x))
    return rc, rows, err


def video_damage(path, abort=None, source=None):
    """! @brief Damage of a video's first video stream (decodes the whole stream).
    @param abort   fn() -> True stops the decode (the result then has aborted=True).
    @param source  the deep pass's read of the file (checks.Source), fed to ffprobe.
    """
    if shutil.which("ffprobe") is None:
        return result(None, "ffprobe not installed", skipped=True)
    info, err = _stream_info(path)
    if info is None:
        if err.startswith(INVALID):
            return invalid(err[len(INVALID):])
        return result(1.0, "does not open: %s" % err)
    expected = info["nb_frames"]
    if not expected and info["duration"] and info["fps"]:
        expected = int(round(info["duration"] * info["fps"]))
    timeout = TIMEOUT_FLOOR + TIMEOUT_PER_SECOND * (info["duration"] or 0)
    rc, rows, errtext = _probe_once(path, "v:0", "packet=pos,flags:frame=pkt_pos", timeout,
                                    abort, source)
    if rc == "aborted":
        return result(None, "aborted", aborted=True)
    if rc is None:
        return invalid("the decode timed out")
    if rc != 0:
        # a damaged stream still decodes with exit 0; anything else (killed by a restart,
        # out of memory, a crash) means the frame list is incomplete, not the file
        why = ("ffprobe was killed (signal %d)" % -rc) if rc < 0 else ("ffprobe exited with %d" % rc)
        return invalid(why + " part-way through the decode")
    packets = [(r["pos"], "K" in r.get("flags", "")) for r in rows["packet"]
               if r.get("pos") not in (None, "", "N/A")]
    decoded = {r.get("pkt_pos", "") for r in rows["frame"] if r.get("pkt_pos")}
    conceal = sum(int(m.group(1)) for m in _CONCEAL.finditer(errtext))
    mbs = ((info["width"] + 15) // 16) * ((info["height"] + 15) // 16)
    errors, audio_errors = split_errors(errtext, _audio_codecs(path))
    if not packets:
        return result(1.0, "no video packets could be read", errors=len(errors))
    s = score_video(packets, decoded, expected, conceal, mbs)
    if s["damage"] <= 0 and errors:
        # the video decoder complained but every frame came out: never more than minor,
        # whatever the clip length (one message in a 10-frame clip is not 10 % damage)
        s["damage"] = min(ERRORS_ONLY_CAP, len(errors) / float(s["expected"]))
    if s["damage"] <= 0:
        # audio decoder errors alone are not picture damage
        note = ("audio decoder: %s" % audio_errors[0][:160]) if audio_errors else ""
        return result(0.0, note, frames=s["expected"], audio_errors=len(audio_errors))
    bits = []
    if s["lost"]:
        bits.append("%d of %d frames lost" % (s["lost"], s["expected"]))
    if s["truncated"]:
        bits.append("file ends %d frames early" % s["truncated"])
    if s["tainted"]:
        bits.append("%d more frames until the next keyframe may show artifacts" % s["tainted"])
    if s["concealed"]:
        bits.append("~%.1f frames' worth of blocks concealed" % s["concealed"])
    if not bits:
        n = len(errors)
        bits.append("every frame decoded, but the video decoder reported %d error%s" % (n, "" if n == 1 else "s"))
    first = errors[0][:160] if errors else ""
    return result(s["damage"], "; ".join(bits) + (" - %s" % first if first else ""),
                  frames=s["expected"], lost=s["lost"], tainted=s["tainted"], errors=len(errors))

# -- audio in a video container ------------------------------------------------------
## @brief Audio codec -> the audio file it is copied into without re-encoding.
AUDIO_CONTAINER = {"aac": ".m4a", "alac": ".m4a", "mp3": ".mp3", "opus": ".opus", "vorbis": ".ogg",
                   "flac": ".flac", "wmav1": ".wma", "wmav2": ".wma", "wmapro": ".wma"}
## @brief Containers that can carry the cover picture along.
COVER_EXTS = {".m4a", ".mp3", ".flac"}


def audio_only(path):
    """! @brief A video file that holds no real video, only audio (a song saved as a "music
    video"). A still cover stored as an attached picture does not count as video.
    @return {codec, ext, cover} for its first audio stream, or None (it has real video,
    no audio, or ffprobe is missing / cannot read it).
    """
    if shutil.which("ffprobe") is None:
        return None
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=index,codec_type,codec_name:stream_disposition=attached_pic",
                            "-of", "json", path], capture_output=True, text=True, timeout=60, errors="replace")
        streams = json.loads(p.stdout or "{}").get("streams") or []
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    video = [s for s in streams if s.get("codec_type") == "video"]
    real = [s for s in video if not (s.get("disposition") or {}).get("attached_pic")]
    if not audio or real:
        return None
    codec = (audio[0].get("codec_name") or "").lower()
    if codec.startswith("pcm_"):
        ext = ".wav"
    else:
        ext = AUDIO_CONTAINER.get(codec, ".flac")  # anything else: lossless FLAC of the decode
    return {"codec": codec, "ext": ext, "cover": bool(video)}


def extract_audio(path, out, info, timeout=600):
    """! @brief Write the first audio stream of `path` to `out` (its extension from
    audio_only), copied as is (re-encoded to FLAC only for codecs no audio file holds),
    with the file's tags and, where the format allows, its cover.
    @return "" on success, else the error text (`out` is then removed).
    """
    ext = os.path.splitext(out)[1].lower()
    copy = info["ext"] != ".flac" or info["codec"] == "flac"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path, "-map", "0:a:0", "-map_metadata", "0"]
    if info.get("cover") and ext in COVER_EXTS:
        cmd += ["-map", "0:v:0?", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
    cmd += ["-c:a", "copy" if copy else "flac"]
    if ext == ".m4a":
        cmd += ["-f", "ipod"]
    elif ext == ".wma":
        cmd += ["-f", "asf"]
    cmd.append(out)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
        err = "" if p.returncode == 0 else ((p.stderr or "").strip().splitlines() or ["ffmpeg failed"])[-1]
    except (OSError, subprocess.TimeoutExpired) as e:
        err = str(e) or "ffmpeg failed"
    if not err:
        # the result must open and hold the audio
        try:
            q = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                                "stream=codec_type", "-of", "csv=p=0", out], capture_output=True,
                               text=True, timeout=60)
            if "audio" not in (q.stdout or ""):
                err = "the extracted file holds no audio"
        except (OSError, subprocess.TimeoutExpired) as e:
            err = str(e)
    if err:
        try:
            os.remove(out)
        except OSError:
            pass
    return err[:300]

# -- audio ---------------------------------------------------------------------------
# A track is scored in seconds: how much of the length its own header promises
# actually decodes. The demuxer's packet list (with each packet's duration) against the
# decoded frame list gives the packets that did not decode (garbled bytes); the header's
# duration (MP3 Xing / VBRI frame count, FLAC STREAMINFO samples, the MP4 moov) against
# the packets' total gives a file that was cut short. Containers whose length is read
# from the data itself (Ogg, Opus, a WAV whose header ffprobe distrusts) are checked by
# their own framing instead: a WAV data chunk declaring more bytes than are there, an
# Ogg stream whose last page lacks the end-of-stream flag.
AUDIO_EXTS = {".mp3", ".m4a", ".m4p", ".mp4", ".aac", ".flac", ".ogg", ".oga", ".opus", ".wav",
              ".wma", ".aiff", ".aif"}
## @brief Seconds of shortfall below which a header / packet mismatch is rounding, not damage.
AUDIO_SLACK_S = 0.5
## @brief Fixed estimate for an Ogg stream cut short (the missing length is not recorded).
OGG_TRUNCATED_ESTIMATE = 0.01
_ESTIMATED = "Estimating duration from bitrate"


def _audio_info(path):
    """! @brief ({codec, duration, trusted}, "") for the first audio stream, or (None, why).
    trusted: the duration comes from the file's header, not a bitrate estimate."""
    cmd = ["ffprobe", "-v", "warning", "-select_streams", "a:0", "-show_entries",
           "stream=codec_name,duration:format=duration", "-of", "default=nw=1", path]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60, errors="replace")
    except subprocess.TimeoutExpired:
        return None, INVALID + "ffprobe timed out"
    except OSError as e:
        return None, INVALID + "ffprobe failed to start: %s" % e
    if p.returncode < 0:
        return None, INVALID + "ffprobe was killed (signal %d)" % -p.returncode
    info = {}
    for line in (p.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info.setdefault(k.strip(), v.strip())
    if p.returncode != 0 or not info.get("codec_name"):
        errs = [ln for ln in (p.stderr or "").strip().splitlines() if ln.strip()]
        return None, (errs[-1] if errs else "no audio stream")[:300]
    try:
        dur = float(info.get("duration"))
    except (TypeError, ValueError):
        dur = 0.0
    return {"codec": info["codec_name"], "duration": dur,
            "trusted": _ESTIMATED not in (p.stderr or "")}, ""


def wav_shortfall(path):
    """! @brief (declared, missing) bytes of a RIFF/WAVE (or AIFF) data chunk that runs past
    the end of the file; (0, 0) when it fits or the file is no such container."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(12)
            if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
                little, want = True, b"data"
            elif head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
                little, want = False, b"SSND"
            else:
                return 0, 0
            pos = 12
            while pos + 8 <= size:
                fh.seek(pos)
                hdr = fh.read(8)
                n = int.from_bytes(hdr[4:8], "little" if little else "big")
                if hdr[:4] == want:
                    if n in (0, 0xFFFFFFFF):          # streaming writers leave it open
                        return 0, 0
                    have = size - (pos + 8)
                    return n, max(0, n - have)
                pos += 8 + n + (n & 1)
    except OSError:
        pass
    return 0, 0


def ogg_ends_cleanly(path):
    """! @brief False when an Ogg file's last page lacks the end-of-stream flag (the file was
    cut short); True when it has it, or the file is no Ogg."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if fh.read(4) != b"OggS":
                return True
            fh.seek(max(0, size - 65536))
            tail = fh.read()
    except OSError:
        return True
    i = tail.rfind(b"OggS")
    while i >= 0:
        if i + 27 <= len(tail) and tail[i + 4] == 0:  # stream structure version 0: a real page
            return bool(tail[i + 5] & 0x04)
        i = tail.rfind(b"OggS", 0, i)
    return False


def audio_damage(path, abort=None, source=None):
    """! @brief Damage of a track's first audio stream, as the share of its promised length
    that does not decode (decodes the whole stream; audio is cheap to decode)."""
    if shutil.which("ffprobe") is None:
        return result(None, "ffprobe not installed", skipped=True)
    info, err = _audio_info(path)
    if info is None:
        if err.startswith(INVALID):
            return invalid(err[len(INVALID):])
        return result(1.0, "does not open: %s" % err)
    timeout = TIMEOUT_FLOOR + 0.5 * (info["duration"] or 0)
    # keyed output: ffprobe prints fields in its own order, not the order asked for
    rc, rows, errtext = _probe_once(path, "a:0", "packet=pos,duration_time:frame=pkt_pos", timeout,
                                    abort, source)
    if rc == "aborted":
        return result(None, "aborted", aborted=True)
    if rc is None:
        return invalid("the decode timed out")
    if rc != 0:
        why = ("ffprobe was killed (signal %d)" % -rc) if rc < 0 else ("ffprobe exited with %d" % rc)
        return invalid(why + " part-way through the decode")
    packets = []
    for kv in rows["packet"]:
        if "pos" not in kv:
            continue
        try:
            d = float(kv.get("duration_time")) if kv.get("duration_time") not in (None, "", "N/A") else None
        except ValueError:
            d = None
        packets.append((kv["pos"], d))
    out = "\n".join(r.get("pkt_pos", "") for r in rows["frame"])
    if not packets:
        return result(1.0, "no audio could be read")
    known = [d for _p, d in packets if d]
    each = (sum(known) / len(known)) if known else 0.0
    durs = [(p, d if d else each) for p, d in packets]
    decoded_pos = [ln.strip().split(",")[0] for ln in out.splitlines() if ln.strip()]
    if all(p != "N/A" for p, _d in durs) and decoded_pos and decoded_pos[0] != "N/A":
        got = set(decoded_pos)
        lost_s = sum(d for p, d in durs if p not in got)
        lost_n = sum(1 for p, _d in durs if p not in got)
    else:                                   # no byte positions: count frames instead
        lost_n = max(0, len(durs) - len(decoded_pos))
        lost_s = lost_n * each
    packet_s = sum(d for _p, d in durs)
    errors = [ln.strip() for ln in errtext.splitlines() if ln.strip()]
    if not errors and lost_s < AUDIO_SLACK_S:
        # an encoder's priming / padding packets give no output (AAC's first one): not damage
        lost_n, lost_s = 0, 0.0
    bits = []
    short_s = 0.0
    if info["trusted"] and info["duration"] > packet_s + AUDIO_SLACK_S:
        short_s = info["duration"] - packet_s
    expected_s = max(packet_s + short_s, info["duration"] or 0.0, 1e-6)
    dmg = (lost_s + short_s) / expected_s
    ext = os.path.splitext(path)[1].lower()
    declared, missing = wav_shortfall(path) if ext in (".wav", ".aiff", ".aif") else (0, 0)
    if missing and declared:
        frac = missing / float(declared)
        if frac > dmg:
            dmg = frac
            short_s = frac * expected_s / max(1e-6, 1 - frac) if not short_s else short_s
        bits.append("its data chunk declares %d bytes, %d are missing" % (declared, missing))
    if ext in (".ogg", ".oga", ".opus") and not ogg_ends_cleanly(path):
        dmg = max(dmg, OGG_TRUNCATED_ESTIMATE)
        bits.append("the stream ends without its end mark (cut short; how much is not recorded)")
    if lost_n:
        bits.insert(0, "%d of %d audio frames did not decode (~%.1f s)" % (lost_n, len(durs), lost_s))
    if short_s > AUDIO_SLACK_S and not missing:
        bits.insert(0, "%.1f s of its %.1f s are not in the file (cut short, or bytes lost)"
                    % (short_s, expected_s))
    if dmg <= 0 and errors:
        # the decoder complained but every frame came out: at most minor
        dmg = min(ERRORS_ONLY_CAP, len(errors) / float(max(1, len(durs))))
        bits.append("every frame decoded, but the decoder reported %d error%s"
                    % (len(errors), "" if len(errors) == 1 else "s"))
    dmg = min(1.0, max(0.0, dmg))
    first = (" - %s" % errors[0][:160]) if errors and dmg > 0 else ""
    return result(dmg, ("; ".join(bits) + first) if dmg > 0 else "",
                  seconds=round(expected_s, 1), lost=lost_n, errors=len(errors))


# -- books ---------------------------------------------------------------------------
# What can be verified depends on the format; damage is the share of the book that is
# lost, measured in the format's own units:
#   zip family (epub, cbz, docx, zip)  members whose bytes fail their CRC / don't inflate,
#                                      by compressed size; an EPUB also counts reading-order
#                                      (spine) files that are missing from the archive
#   pdf                                pages that fail to load / extract (PyMuPDF); a broken
#                                      cross-reference table the reader had to rebuild is minor
#   cbt (tar), cb7, cbr                members that fail to read / test
#   mobi / azw3 / palm                 PalmDB records that lie past the end of the file
#   fb2                                the XML must parse (the reader needs all of it)
# Plain text, HTML, RTF, DOC and formats read through calibre are not checked.
BOOK_FORMATS_CHECKED = {"epub", "cbz", "docx", "zip", "pdf", "cbt", "cb7", "cbr",
                        "mobi", "azw3", "palmdoc", "fb2"}
## @brief A PDF whose xref table had to be rebuilt but whose pages all load.
PDF_REPAIRED_DAMAGE = 0.005


def _zip_damage(path, fmt, data=None):
    import zipfile
    try:
        z = zipfile.ZipFile(_src(path, data))
    except zipfile.BadZipFile as e:
        return result(1.0, "the archive does not open (%s): its directory is missing, the file "
                           "was cut short or overwritten" % e)
    except OSError as e:
        return invalid("could not read the file (%s)" % e)
    with z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if not infos:
            return result(1.0, "the archive is empty")
        total = sum(max(1, i.compress_size) for i in infos)
        bad, bad_size = [], 0
        for i in infos:
            try:
                with z.open(i) as fh:
                    while fh.read(1 << 20):
                        pass
            except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError) as e:
                if isinstance(e, (RuntimeError, NotImplementedError)) and "encrypt" in str(e).lower():
                    return result(None, "encrypted archive (not checked)", skipped=True)
                bad.append(i.filename)
                bad_size += max(1, i.compress_size)
            except Exception:                       # zlib.error and the like
                bad.append(i.filename)
                bad_size += max(1, i.compress_size)
        names = {i.filename for i in infos}
        missing = []
        if fmt == "epub":
            missing = _epub_missing(z, names)
    dmg = bad_size / float(total)
    bits = []
    if bad:
        bits.append("%d of %d files in the archive are damaged (%s%s)"
                    % (len(bad), len(infos), ", ".join(bad[:3]), ", ..." if len(bad) > 3 else ""))
    if missing:
        share = missing[1] / float(max(1, missing[2]))
        dmg = max(dmg, share)
        bits.append("%d of %d chapters in the reading order are missing (%s)"
                    % (missing[1], missing[2], ", ".join(missing[0][:3])))
    return result(min(1.0, dmg), "; ".join(bits), members=len(infos), bad=len(bad))


def _epub_missing(z, names):
    """! @brief ([missing hrefs], n missing, n in spine) of an EPUB's reading order, or []."""
    import posixpath
    import xml.etree.ElementTree as ET
    try:
        c = ET.fromstring(z.read("META-INF/container.xml"))
        rf = next((e.get("full-path") for e in c.iter() if e.tag.endswith("rootfile")), None)
        if not rf:
            return []
        opf = ET.fromstring(z.read(rf))
    except Exception:
        return [["the package file (OPF)"], 1, 1]
    base = posixpath.dirname(rf)
    manifest = {}
    for e in opf.iter():
        if e.tag.endswith("}item") or e.tag == "item":
            manifest[e.get("id")] = e.get("href") or ""
    spine = [e.get("idref") for e in opf.iter() if e.tag.endswith("itemref") or e.tag == "itemref"]
    from urllib.parse import unquote
    gone = []
    for idref in spine:
        href = manifest.get(idref)
        if href is None:
            gone.append(idref or "?")
            continue
        full = posixpath.normpath(posixpath.join(base, unquote(href.split("#")[0])))
        if full not in names:
            gone.append(href)
    return [gone, len(gone), len(spine)] if gone else []


def _pdf_damage(path, abort=None, data=None):
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError:
            return result(None, "PyMuPDF not installed", skipped=True)
    try:
        doc = fitz.open(stream=data, filetype="pdf") if data is not None else fitz.open(path)
    except Exception as e:
        return result(1.0, "does not open as a PDF: %s" % str(e)[:200])
    try:
        if doc.needs_pass:
            return result(None, "password-protected PDF (not checked)", skipped=True)
        n = doc.page_count
        if n <= 0:
            return result(1.0, "the PDF has no pages")
        bad = []
        for i in range(n):
            if abort is not None and i % 50 == 0 and abort():
                return result(None, "aborted", aborted=True)
            try:
                page = doc.load_page(i)
                page.get_text("text")
                if not _pdf_page_content_ok(doc, page):
                    bad.append(i + 1)
            except Exception:
                bad.append(i + 1)
        repaired = bool(getattr(doc, "is_repaired", False))
    finally:
        doc.close()
    if bad:
        return result(len(bad) / float(n), "%d of %d pages do not load (page %s%s)"
                      % (len(bad), n, ", ".join(map(str, bad[:5])), ", ..." if len(bad) > 5 else ""),
                      pages=n, bad=len(bad))
    if repaired:
        return result(PDF_REPAIRED_DAMAGE, "the cross-reference table is broken; readers rebuild it "
                                           "(every page loads)", pages=n)
    return result(0.0, "", pages=n)


def _pdf_page_content_ok(doc, page):
    """! @brief The page's declared content streams are all there and readable. A page with
    no /Contents at all is blank, not damaged; one that names streams the file no longer
    holds (it was cut short; a repaired xref drops them) is."""
    try:
        key = doc.xref_get_key(page.xref, "Contents")
    except Exception:
        return False
    if not key or key[0] == "null":
        return True
    xs = page.get_contents()
    if not xs:
        return False
    for x in xs:
        try:
            if not doc.xref_stream(x):
                return False
        except Exception:
            return False
    return True


def _palm_damage(path):
    """! @brief A PalmDB (MOBI / AZW3 / PDB): records whose offsets lie past the end."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(78)
            if len(head) < 78:
                return result(1.0, "the file is too short for a PalmDB header")
            n = int.from_bytes(head[76:78], "big")
            table = fh.read(8 * n)
    except OSError as e:
        return invalid("could not read the file (%s)" % e)
    if n == 0 or len(table) < 8 * n:
        return result(1.0, "the record table is cut off")
    offs = [int.from_bytes(table[8 * i:8 * i + 4], "big") for i in range(n)]
    past = sum(1 for o in offs if o >= size)
    out_of_order = sum(1 for a, b in zip(offs, offs[1:]) if b < a)
    if not past and not out_of_order:
        return result(0.0, "", records=n)
    bits = []
    if past:
        bits.append("%d of %d records lie past the end of the file (cut short)" % (past, n))
    if out_of_order:
        bits.append("%d record offsets go backwards (overwritten)" % out_of_order)
    return result(min(1.0, (past + out_of_order) / float(n)), "; ".join(bits), records=n)


def _tar_damage(path, data=None):
    import tarfile
    try:
        t = tarfile.open(fileobj=io.BytesIO(data)) if data is not None else tarfile.open(path)
    except (tarfile.TarError, OSError) as e:
        return result(1.0, "the archive does not open: %s" % e)
    bad, total = 0, 0
    try:
        with t:
            for m in t:
                if not m.isfile():
                    continue
                total += 1
                try:
                    fh = t.extractfile(m)
                    got = 0
                    while True:
                        b = fh.read(1 << 20)
                        if not b:
                            break
                        got += len(b)
                    if got != m.size:
                        bad += 1
                except (tarfile.TarError, OSError, EOFError):
                    bad += 1
    except (tarfile.TarError, OSError, EOFError):
        bad += 1                                 # the listing itself broke off
        total += 1
    if not total:
        return result(1.0, "the archive holds no files")
    return result(bad / float(total), ("%d of %d files in the archive are damaged" % (bad, total)) if bad else "",
                  members=total, bad=bad)


def _test_archive(path, fmt):
    """! @brief cb7 (py7zr) / cbr (rarfile): the library's own test of every member."""
    try:
        if fmt == "cb7":
            import py7zr
            with py7zr.SevenZipFile(path) as a:
                ok = a.testzip()            # None when every member's CRC matches
            return result(0.0, "") if ok is None else result(0.5, "a damaged file in the archive: %s" % ok)
        import rarfile
        with rarfile.RarFile(path) as a:
            a.testrar()
        return result(0.0, "")
    except ImportError:
        return result(None, "%s support is not installed" % fmt, skipped=True)
    except Exception as e:
        msg = str(e)
        if "unrar" in msg.lower() and "not" in msg.lower():
            return result(None, "no RAR tool installed (not checked)", skipped=True)
        return result(1.0, "the archive fails its test: %s" % msg[:200])


def book_damage(path, fmt, abort=None, data=None):
    """! @brief Damage of a book file by its canonical format (the books table's `fmt`).
    @param data  the file's bytes when the caller read them already (cb7 / cbr read the path)."""
    fmt = (fmt or "").lower()
    if fmt not in BOOK_FORMATS_CHECKED:
        return result(None, "%s books are not checked" % (fmt or "these"), skipped=True)
    if fmt in ("epub", "cbz", "docx", "zip"):
        return _zip_damage(path, fmt, data)
    if fmt == "pdf":
        return _pdf_damage(path, abort, data)
    if fmt in ("mobi", "azw3", "palmdoc"):
        return _palm_damage(path)          # its header only: not a whole read
    if fmt == "cbt":
        return _tar_damage(path, data)
    if fmt in ("cb7", "cbr"):
        return _test_archive(path, fmt)
    if fmt == "fb2":
        import xml.etree.ElementTree as ET
        try:
            ET.parse(_src(path, data))
            return result(0.0, "")
        except ET.ParseError as e:
            return result(1.0, "the XML does not parse (%s): the reader cannot open it" % e)
        except OSError as e:
            return invalid("could not read the file (%s)" % e)
    return result(None, "not checked", skipped=True)