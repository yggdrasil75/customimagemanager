"""! @file
@brief The desktop app's saved servers (no GUI): servers.json beside config.json, readable by
this user only. An entry is a server the app signed in to and, when the user stays signed in,
its session token (the cookie a browser would keep). Passwords and API keys are never written.

Entry: {url, username, auth, token, link}; `link` is the public key of the server the encrypted
link reaches for it ("" while the link was never used), so a token only goes to its own server.
"""

import upload


def load(path):
    """! @brief The saved servers, the last used first."""
    rows = upload.read_link_config(path).get("servers")
    return [s for s in rows if isinstance(s, dict) and s.get("url")] if isinstance(rows, list) else []


def _same(s, url, username):
    return s["url"] == url and (s.get("username") or "").lower() == (username or "").lower()


def find(path, url, username=""):
    """! @brief The entry of `url` for `username` (any user's, the last used, without one), or None."""
    return next((s for s in load(path) if s["url"] == url and
                 (not username or _same(s, url, username))), None)


def put(path, entry):
    """! @brief Save `entry` as the last used, replacing the same server and user's."""
    rest = [s for s in load(path) if not _same(s, entry["url"], entry.get("username"))]
    upload.write_link_config({"servers": [entry] + rest}, path)


def forget(path, url, username):
    """! @brief Drop one server, its token with it."""
    upload.write_link_config({"servers": [s for s in load(path) if not _same(s, url, username)]}, path)
