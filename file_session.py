import os
import threading
from contextlib import contextmanager

_tls = threading.local()


def key(path):
    """! @brief The form paths are compared in."""
    return os.path.normcase(os.path.abspath(path))


@contextmanager
def session(path, data=None):
    prev = getattr(_tls, "s", None)
    s = {"key": key(path), "data": data, "handles": {}}
    _tls.s = s
    try:
        yield s
    finally:
        _tls.s = prev
        for _sig, h in s["handles"].values():
            close = getattr(h, "close_now", None)
            if close is not None:
                try:
                    close()
                except Exception:
                    pass


def current(path=None):
    s = getattr(_tls, "s", None)
    if s is None or path is None:
        return s
    k = key(path)
    if k == s["key"] or k == os.path.splitext(s["key"])[0] + ".xmp":
        return s
    return None


def data(path):
    s = getattr(_tls, "s", None)
    if s is not None and s["data"] is not None and key(path) == s["key"]:
        return s["data"]
    return None


def set_data(path, blob):
    s = getattr(_tls, "s", None)
    if s is not None and key(path) == s["key"]:
        s["data"] = blob


def stat_sig(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None