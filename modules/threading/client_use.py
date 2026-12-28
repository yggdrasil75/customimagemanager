"""! @file
@brief What a client's request is for, so the jobs know what goes first (thread_manager):
0 somebody at work in the browser, the phone or the desktop app, 1 a video, 2 music and
uploads, 4 a bulk upload. A page left open is none of these."""
import collections
import re
import threading
import time

## @brief What a client says about a request: "active" (input within ACTIVE_SECONDS), "idle",
## "video", "music" or "background". The web page uses the cookies instead: they go with
## pictures and players too, and end by themselves.
HEADER = "X-CIM-Use"
ACTIVE_COOKIE = "cim_active"
VIDEO_COOKIE = "cim_video"
## @brief How many files the client uploads in this run.
UPLOAD_COUNT_HEADER = "X-Upload-Count"

SCREEN, VIDEO, MUSIC, UPLOAD, BULK_UPLOAD = 0, 1, 2, 2, 4
## @brief A run of this many files is a bulk upload.
BULK_FILES = 100
ACTIVE_SECONDS = 60
## @brief A playing video is reported with the page's polls (every 2.5 s).
VIDEO_HOLD_SECONDS = 6.0
## @brief The same GET again within this time is a page refreshing itself, not somebody at work.
REPEAT_SECONDS = 15.0
_STAMP = re.compile(r"(?<=[?&])(?:_|t|ts)=\d+&?")


def upload_priority(headers):
    """! @brief 2 for an upload from the web page or of fewer than BULK_FILES files, else 4:
    a script that doesn't say how many it sends counts as bulk."""
    count = str(headers.get(UPLOAD_COUNT_HEADER) or "")
    if count.isdigit():
        return UPLOAD if int(count) < BULK_FILES else BULK_UPLOAD
    return UPLOAD if "Mozilla/" in (headers.get("User-Agent") or "") else BULK_UPLOAD


def active(request):
    """! @brief True while somebody uses the page or app that sent `request`."""
    return request.headers.get(HEADER) == "active" or request.cookies.get(ACTIVE_COOKIE) == "1"


class Repeats:
    """! @brief Tells requests a page sends by itself every few seconds from the others."""

    def __init__(self, keep=4096):
        self._seen, self._keep, self._lock = collections.OrderedDict(), keep, threading.Lock()

    def again(self, who, url):
        """! @brief True when `who` asked for the same `url` (time stamps aside) just now."""
        key, now = (who, _STAMP.sub("", url)), time.monotonic()
        with self._lock:
            last = self._seen.pop(key, None)
            self._seen[key] = now
            if len(self._seen) > self._keep:
                self._seen.popitem(last=False)
        return last is not None and now - last < REPEAT_SECONDS


class Requests:
    """! @brief Holds up the jobs (thread_manager.hold) for the requests of clients in use."""

    def __init__(self, hold, kind):
        """! @param kind  fn(path) -> "video", "audio", ... (media_types.kind)."""
        self._hold, self._kind, self._repeats = hold, kind, Repeats()

    def note(self, request, polls, user):
        """! @brief Sort one request in.
        @param polls  paths the page polls. @param user  false for a stranger, who holds up nothing.
        @return (the request's own priority or None, True when it is use of the app)."""
        path = request.path
        if user and request.cookies.get(VIDEO_COOKIE) == "1":
            self._hold(VIDEO, VIDEO_HOLD_SECONDS)
        if path in polls:
            return None, False
        if path.startswith("/api/upload"):
            return upload_priority(request.headers), True
        if user and path.startswith("/api/"):
            level = {"video": VIDEO, "audio": MUSIC}.get(self._kind(path)) if "Range" in request.headers else None
            if level is not None:
                self._hold(level)
                return level, True
            if active(request) and not (request.method == "GET" and self._repeats.again(
                    (request.remote_addr, request.headers.get("Cookie")), request.full_path)):
                self._hold(SCREEN)
                return None, True
        return None, request.method != "GET"
