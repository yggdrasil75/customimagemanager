"""! @file
@brief Artwork download for video libraries: a poster, fanart or episode thumb fetched
from an image URL (a metadata source's) to a path beside the video. The write is atomic
(a temporary file in the same folder, then os.replace), so a library walk never sees a
half-written picture, and only image bytes are kept.
"""
import os
import tempfile
import urllib.error
import urllib.request

USER_AGENT = "customimagemanager/1.0 (+https://github.com/yggdrasil75/customimagemanager)"
## @property MAX_BYTES
# @brief The largest picture kept (bigger downloads are dropped).
MAX_BYTES = 40 * 1024 * 1024
## @brief Leading bytes of the image formats a source serves.
_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a", b"RIFF", b"\x00\x00\x00\x0cJXL ",
          b"\xff\x0a", b"BM")

## @property opener
# @brief The function that opens a request (tests replace it).
opener = urllib.request.urlopen


def looks_like_image(head):
    """! @brief Do the first bytes of a download look like a picture (JPEG, PNG, GIF,
    WebP, JPEG XL, BMP, AVIF / HEIF)?"""
    head = bytes(head or b"")
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis", b"heic", b"heix", b"mif1"):
        return True
    return any(head.startswith(m) for m in _MAGIC) and (not head.startswith(b"RIFF") or head[8:12] == b"WEBP")


def download_image(url, dest_path, timeout=30):
    """! @brief Fetch an image URL to `dest_path` (the folder is created).
    @return True when the picture was written, False on any failure (network, not an
            image, too large); the destination is untouched then."""
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")) or not dest_path:
        return False
    folder = os.path.dirname(os.path.abspath(dest_path))
    tmp = None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
        with opener(req, timeout=timeout) as r:
            data = r.read(MAX_BYTES + 1)
        if not data or len(data) > MAX_BYTES or not looks_like_image(data[:16]):
            return False
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".dl-", suffix=os.path.splitext(dest_path)[1])
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dest_path)
        tmp = None
        return True
    except (OSError, ValueError, urllib.error.URLError):
        return False
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
