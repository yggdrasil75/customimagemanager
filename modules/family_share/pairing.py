"""! @file
@brief Quick pairing of a phone: a small QR code, then matching words on both screens.

The old pairing QR carried the whole pairing code (name, address, public key, secret,
remote-access settings): a dense code that phone cameras read badly, and the phone's
half had to be copied back to the server by hand. Quick pairing:

 1. My devices -> Pair: the server starts a session (10 minutes) and shows a QR of
        cimfamily://pair?s=<session>&u=<home address>&u=<public address>
    (a few dozen characters: a sparse code any phone camera reads; the camera's own
    QR reader opens the app with it).
 2. The phone sends its half to one of the addresses (inbound/pair_claim: its public
    key, name, id and secret) and gets the server's public key back.
 3. Both screens show four words with pictures, from SHA-256 of the session and both
    public keys (words()). Someone in the middle has to swap a key, so the words differ.
    The person checks they match on both screens.
 4. Confirmed on the server, the phone's key is pinned on its device row; the phone,
    confirmed there too, collects its pairing code sealed to its own key
    (inbound/pair_result) and is paired, its key always the one the server has.

The app computes the same words (android .../reach.kt Sas; a shared test vector pins both).
"""

import base64
import hashlib
import os
import threading
import time
from urllib.parse import quote

SESSION_TTL = 600
## @brief The same 64 words, in the same order, as the app's Sas.WORDS.
WORDS = ["apple", "anchor", "bear", "bell", "bike", "bird", "boat", "book", "bread", "bus", "cake", "camera",
         "car", "carrot", "cat", "cheese", "cherry", "clock", "cloud", "corn", "cow", "crab", "crown", "dog",
         "drum", "duck", "egg", "fire", "fish", "flower", "fox", "frog", "gift", "grapes", "guitar", "hammer",
         "hat", "heart", "horse", "house", "key", "kite", "lemon", "lion", "lock", "moon", "mouse", "mushroom",
         "owl", "panda", "pear", "pencil", "pig", "pizza", "rabbit", "rocket", "shoe", "snail", "star", "sun",
         "tiger", "train", "tree", "whale"]
PICTURES = ["🍎", "⚓", "🐻", "🔔", "🚲", "🐦", "⛵", "📖", "🍞", "🚌", "🎂", "📷", "🚗", "🥕", "🐱", "🧀", "🍒",
            "⏰", "☁", "🌽", "🐮", "🦀", "👑", "🐶", "🥁", "🦆", "🥚", "🔥", "🐟", "🌸", "🦊", "🐸", "🎁", "🍇",
            "🎸", "🔨", "🎩", "❤", "🐴", "🏠", "🔑", "🪁", "🍋", "🦁", "🔒", "🌙", "🐭", "🍄", "🦉", "🐼", "🍐",
            "✏", "🐷", "🍕", "🐰", "🚀", "👟", "🐌", "⭐", "☀", "🐯", "🚆", "🌳", "🐳"]
assert len(WORDS) == len(PICTURES) == 64


def words(session, server_pub, device_pub):
    """! @brief The four words for a session: indexes from the first 24 bits of
    SHA-256("cimfamily/pair/v1\\n" + session + server_pub + device_pub) (raw key bytes)."""
    h = hashlib.sha256(b"cimfamily/pair/v1\n" + session.encode() + bytes(server_pub) + bytes(device_pub)).digest()
    bits = (h[0] << 16) | (h[1] << 8) | h[2]
    return [WORDS[(bits >> (18 - 6 * i)) & 63] for i in range(4)]


## @brief The words' tag for a key pair swapped by pairing code (no quick-pair session):
# a client that shows them (the desktop app) and My devices show the same four.
CODE_TAG = "code"


def code_words(server_pub, device_pub):
    """! @brief The four check words for keys swapped by pairing code: words() with CODE_TAG
    in place of a session. upload.check_words computes the same on the client."""
    return words(CODE_TAG, server_pub, device_pub)


def pictures(ws):
    return [PICTURES[WORDS.index(w)] for w in ws]


def new_session_id():
    """! @brief 128 random bits as 26 lowercase base32 letters (QR-friendly)."""
    return base64.b32encode(os.urandom(16)).decode().rstrip("=").lower()


def link(session, urls):
    """! @brief The QR's text: cimfamily://pair?s=...&u=...&u=... (addresses deduplicated)."""
    seen, parts = set(), ["s=" + session]
    for u in urls:
        u = str(u or "").strip().rstrip("/")
        if u and u not in seen:
            seen.add(u)
            parts.append("u=" + quote(u, safe=":/"))
    return "cimfamily://pair?" + "&".join(parts)


class Sessions:
    """! @brief Pairing sessions in memory (a restart ends them; they last minutes).

    state: waiting (QR shown) -> claimed (a phone sent its half; words shown) ->
    confirmed (the server side said they match) | rejected (either side said no) | expired.
    The first phone to claim a session owns it; a later claim is refused."""

    def __init__(self, ttl=SESSION_TTL, clock=time.time):
        self._s = {}
        self._lock = threading.Lock()
        self.ttl = ttl
        self.clock = clock

    def _gc(self):
        now = self.clock()
        for k in [k for k, v in self._s.items() if now - v["created"] > self.ttl]:
            del self._s[k]

    def start(self, peer_id, user_id):
        with self._lock:
            self._gc()
            # one live session per device row: a new QR replaces the old one
            for k in [k for k, v in self._s.items() if v["peer_id"] == peer_id]:
                del self._s[k]
            sid = new_session_id()
            self._s[sid] = {"peer_id": peer_id, "user_id": user_id, "created": self.clock(),
                            "state": "waiting", "device": None, "phone_ok": False}
            return sid

    def get(self, sid):
        with self._lock:
            self._gc()
            s = self._s.get(str(sid or ""))
            return dict(s) if s else None

    def claim(self, sid, device):
        """! @brief A phone's half: {pub, name, id, key}. -> (session, error)."""
        with self._lock:
            self._gc()
            s = self._s.get(str(sid or ""))
            if s is None:
                return None, "expired"
            if s["state"] != "waiting":
                if s["device"] and s["device"]["pub"] == device["pub"] and s["state"] == "claimed":
                    return dict(s), None          # the same phone asking again
                return None, "taken"
            s["device"], s["state"] = dict(device), "claimed"
            return dict(s), None

    def set_state(self, sid, state, only_from=("claimed",)):
        with self._lock:
            s = self._s.get(str(sid or ""))
            if s is None or s["state"] not in only_from:
                return False
            s["state"] = state
            return True

    def phone_says(self, sid, pub, ok):
        """! @brief The phone's own "they match" / "they don't"."""
        with self._lock:
            s = self._s.get(str(sid or ""))
            if s is None or not s["device"] or s["device"]["pub"] != pub:
                return None
            if ok:
                s["phone_ok"] = True
            elif s["state"] in ("waiting", "claimed"):
                s["state"] = "rejected"
            return dict(s)

    def end(self, sid):
        with self._lock:
            self._s.pop(str(sid or ""), None)