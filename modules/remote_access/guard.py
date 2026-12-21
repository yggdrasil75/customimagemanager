"""! @file
@brief Who knocks on the encrypted link and fails: logged, counted per address, slowed down and
blocked. One Guard serves both ways in, the UDP link (link.Server) and sealed.py.

An attempt is one distinct packet that proves no paired key; the same packet sent again (a dial
repeats its HELLO four times a second) is not another guess. LIMIT attempts within WINDOW hold
the address for HOLD seconds.

Held is not cut off. A UDP source address can be forged and many homes can share one, so a held
address could be a paired phone's. Held means: an unknown device is dropped unread, and a HELLO
naming a paired device is still tried, once per SLOW seconds. A real phone gets in with its
first; a guesser has no use for that rate. Only the admin's own list ("blocked") refuses an
address outright, live links included.

IPv6 clients pick their own last 64 bits, so there an "address" is the /64.
"""

import hashlib
import ipaddress
import threading
import time
from collections import OrderedDict, deque

WINDOW = 15 * 60.0
LIMIT = 10                    # attempts within WINDOW before an address is held
HOLD = 60 * 60.0
SLOW = 1.0
FLOOD = 100                   # attempts within WINDOW from all addresses together: worth a notice
ALERTS_PER_HOUR = 5
LINES_PER_MINUTE = 60         # log lines about failures; the rest are only counted
# ponytail: the longest quiet address is forgotten beyond this, held or not (someone forging
# thousands of addresses can push one out; it starts again at zero)
MAX_SOURCES = 1024


def key_of(ip):
    """! @brief The address failures are counted under: an IPv4 address, or an IPv6 /64."""
    try:
        a = ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return "?"
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return str(a) if a.version == 4 else str(ipaddress.ip_network((a, 64), strict=False))


def clean_blocked(text):
    """! @brief A list of addresses and networks (lines, commas or spaces) -> one per line, tidied.
    @throws ValueError for one that is neither, or that would block this machine itself."""
    out = []
    for part in str(text or "").replace(",", " ").split():
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise ValueError("not an address or network: %r" % part)
        if net.version == 6 and net.network_address.ipv4_mapped and net.prefixlen >= 96:
            net = ipaddress.ip_network((net.network_address.ipv4_mapped, net.prefixlen - 96))
        if net.overlaps(ipaddress.ip_network("127.0.0.0/8" if net.version == 4 else "::1/128")):
            raise ValueError("%s includes this machine itself" % part)
        s = str(net.network_address) if net.num_addresses == 1 else str(net)
        if s not in out:
            out.append(s)
    return "\n".join(out)


class Source:
    """! @brief One address that failed."""
    __slots__ = ("key", "first", "last", "total", "times", "seen", "ids", "how", "who", "why",
                 "until", "tried", "dropped")

    def __init__(self, key, now):
        self.key, self.first, self.last = key, now, now
        self.total = 0                 # every distinct attempt
        self.times = deque()           # those within WINDOW
        self.seen = set()              # digests of their packets
        self.ids = set()               # who they claimed to be (a few)
        self.how = self.who = self.why = ""
        self.until = 0.0               # held until then
        self.tried = 0.0
        self.dropped = 0               # packets dropped unread while held


class Guard:
    """! @brief The counts, the held addresses and the admin's blocklist. Thread-safe.
    @param on_alert  fn(kind, info): "source" (an address was just held) or "flood" (many
                     addresses), at most ALERTS_PER_HOUR; called on the thread that saw the
                     packet, so it must return at once."""

    def __init__(self, log=None, on_alert=None, clock=time.time):
        self.log, self.on_alert, self.clock = log, on_alert, clock
        self.lock = threading.Lock()
        self.sources = OrderedDict()   # key -> Source, the longest quiet first
        self.nets = ()
        self._barred = {}              # address -> bool, for this list
        self.recent = deque(maxlen=FLOOD)
        self.flooded = 0.0             # the last "flood": one an hour, it must not use up the alerts
        self.alerts = deque(maxlen=ALERTS_PER_HOUR)
        self.minute, self.lines, self.skipped = 0, 0, 0

    # -- the admin's list --------------------------------------------------------
    def set_blocked(self, text):
        """! @brief Replace the blocklist (clean_blocked's text)."""
        nets = tuple(ipaddress.ip_network(s) for s in str(text or "").split())
        with self.lock:
            self.nets, self._barred = nets, {}

    def barred(self, ip):
        """! @brief Is `ip` on the admin's list? Asked for every packet, so remembered."""
        if not self.nets:
            return False
        with self.lock:
            hit = self._barred.get(ip)
            if hit is None:
                try:
                    a = ipaddress.ip_address(str(ip).split("%")[0])
                    a = getattr(a, "ipv4_mapped", None) or a
                    hit = any(a.version == n.version and a in n for n in self.nets)
                except ValueError:
                    hit = False
                if len(self._barred) > 4096:
                    self._barred.clear()
                self._barred[ip] = hit
            return hit

    # -- attempts ----------------------------------------------------------------
    def allow(self, ip, known):
        """! @brief May this HELLO be looked at? @param known  it names a paired device."""
        if self.barred(ip):
            return False
        with self.lock:
            s, now = self.sources.get(key_of(ip)), self.clock()
            if s is None or s.until <= now:
                return True
            if known and now - s.tried >= SLOW:
                s.tried = now
                return True
            s.last = now
            s.dropped += 1
            return False

    def fail(self, addr, how, who, why, packet, counts=True):
        """! @brief A packet that proved no paired key.
        @param addr    (ip, port or None)
        @param how     the way it came: "direct", "gateway", "DHT", "URL"
        @param who     the device it named, or the id of an unknown one
        @param counts  False: logged only (a paired device with a wrong clock)."""
        alerts = []
        with self.lock:
            now, key = self.clock(), key_of(addr[0])
            s = self.sources.get(key)
            if s is None:
                s = self.sources[key] = Source(key, now)
                if len(self.sources) > MAX_SOURCES:
                    self.sources.popitem(last=False)
            self.sources.move_to_end(key)
            if s.until and s.until <= now:
                self._line("%s is no longer held; %d packet(s) were dropped" % (key, s.dropped))
                s.until, s.dropped = 0.0, 0
            while s.times and now - s.times[0] > WINDOW:
                s.times.popleft()
            digest = hashlib.blake2b(bytes(packet), digest_size=8).digest()
            if digest in s.seen:
                return
            if len(s.seen) >= 64:
                s.seen.clear()
            s.seen.add(digest)
            s.last, s.how, s.who, s.why = now, how, who, why
            where = addr[0] if addr[1] is None else "%s port %s" % addr
            if not counts:
                self._line("refused %s from %s (%s): %s" % (who, where, how, why))
                return
            s.total += 1
            if len(s.ids) < 16:
                s.ids.add(who)
            self.recent.append(now)
            if len(self.recent) == FLOOD and now - self.recent[0] < WINDOW and now - self.flooded >= 3600:
                self.flooded = now
                self._line("%d failed attempts within %d min from all addresses together"
                           % (FLOOD, WINDOW // 60), True)
                alerts.append(("flood", {"n": FLOOD}))
            if s.until <= now:
                s.times.append(now)
                self._line("refused %s from %s (%s): %s; attempt %d of %d, %d in all"
                           % (who, where, how, why, len(s.times), LIMIT, s.total))
                if len(s.times) >= LIMIT:
                    s.until = now + HOLD
                    s.times.clear()
                    self._line("%s held for %d min after %d failed attempts as %d device(s)"
                               % (key, HOLD // 60, LIMIT, len(s.ids)), True)
                    alerts.append(("source", self._public(s, now)))
            due = []
            for a in alerts:
                if len(self.alerts) < ALERTS_PER_HOUR or now - self.alerts[0] >= 3600:
                    self.alerts.append(now)
                    due.append(a)
        for a in due:
            if self.on_alert is not None:
                self.on_alert(*a)

    def note(self, text):
        """! @brief Log something that did not fail, under the same limit on lines."""
        with self.lock:
            self._line(text)

    def release(self, key):
        """! @brief Forget an address: no longer held, its count at zero."""
        with self.lock:
            return self.sources.pop(str(key), None) is not None

    def snapshot(self):
        """! @brief The addresses that failed, the latest first."""
        with self.lock:
            now = self.clock()
            return sorted((self._public(s, now) for s in self.sources.values()), key=lambda s: -s["last"])

    @staticmethod
    def _public(s, now):
        return {"address": s.key, "first": s.first, "last": s.last, "attempts": s.total, "how": s.how,
                "who": s.who, "why": s.why, "devices": len(s.ids), "dropped": s.dropped,
                "held_until": s.until if s.until > now else None}

    def _line(self, text, warn=False):
        """! @brief One log line, the lock held; a flood of them is cut to a count."""
        if self.log is None:
            return
        minute = int(self.clock() // 60)
        if minute != self.minute:
            if self.skipped:
                self.log.warning("remote_access: %d more line(s) like these were not logged" % self.skipped)
            self.minute, self.lines, self.skipped = minute, 0, 0
        if self.lines >= LINES_PER_MINUTE and not warn:
            self.skipped += 1
            return
        self.lines += 1
        (self.log.warning if warn else self.log.info)("remote_access: " + text)