"""! @file
@brief AcoustID - identify a song by its sound (Chromaprint fingerprint), not its tags.
======================================================================
A metasrc music source (candidates for the lookup dialog and import pipelines) and the
`acoustid` service the music identify pipeline uses:

    svc = host.get_service("acoustid")
    svc.status()                 -> {"ok": bool, "reason": str}
    svc.fingerprint(abs_path)    -> (duration, fingerprint)
    svc.lookup(duration, fp)     -> [match]   (acoustid_core.parse_lookup, best first)
    svc.identify(abs_path)       -> [match]
    svc.pick_release, svc.match_fields   (acoustid_core)

Fingerprints come from fpcalc (Chromaprint's command line tool, $FPCALC or on PATH),
else from pyacoustid with the chromaprint library and audioread. Lookups need an
AcoustID application key (free: https://acoustid.org/new-application).
"""
import os

from common import clean_api_key
from optional_deps import optional_import

from . import acoustid_core as core

acoustid, _HAVE_PYACOUSTID = optional_import("acoustid", quiet=True)

MANIFEST = {
    "id": "metasrc_acoustid", "name": "AcoustID (music)", "version": "1.0.1",
    "description": "Identify songs by their sound: a Chromaprint fingerprint looked up on "
                   "acoustid.org gives the MusicBrainz recording, whatever the tags or file "
                   "name say. Needs fpcalc (or pyacoustid with chromaprint) and an AcoustID key.",
    "core": False, "requires": ["metasrc"], "pip": [], "pip_optional": ["pyacoustid:acoustid", "cryptography"],
    "assets": [], "default_enabled": False,
}


class Service:
    """! @brief The `acoustid` service: fingerprint, lookup, identify."""

    def __init__(self, host, reg):
        """! @brief Keep the host and the metasrc registry; expose the pure helpers of acoustid_core."""
        self.host, self.reg = host, reg
        self.pick_release = core.pick_release
        self.match_fields = core.match_fields

    def key(self):
        """! @brief The AcoustID application key ("" when none is set)."""
        return str(self.host.config.get("metasrc_acoustid_key") or "").strip()

    def _pyacoustid_ok(self):
        """! @brief pyacoustid can fingerprint by itself (chromaprint lib + audioread)."""
        return bool(_HAVE_PYACOUSTID and getattr(acoustid, "have_chromaprint", False)
                    and getattr(acoustid, "have_audioread", False))

    def status(self):
        """! @brief {"ok", "reason"}: can a song be identified on this server."""
        if not (core.fpcalc_path() or self._pyacoustid_ok()):
            return {"ok": False, "reason": "no fingerprinter: install fpcalc (Chromaprint) "
                                           "or pyacoustid with the chromaprint library"}
        if not self.key():
            return {"ok": False, "reason": "no AcoustID API key (Settings > Modules > AcoustID)"}
        return {"ok": True, "reason": ""}

    def fingerprint(self, abs_path):
        """! @brief (duration, fingerprint) of an audio file."""
        if core.fpcalc_path():
            return core.fingerprint_fpcalc(abs_path)
        if self._pyacoustid_ok():
            duration, fp = acoustid.fingerprint_file(abs_path, maxlength=core.FP_SECONDS)
            return float(duration), fp.decode() if isinstance(fp, bytes) else str(fp)
        raise RuntimeError("no fingerprinter")

    def lookup(self, duration, fingerprint):
        """! @brief The matches AcoustID knows for a fingerprint, best first."""
        reply = self.reg.http_json(core.LOOKUP_URL,
                                   data=core.lookup_body(self.key(), duration, fingerprint),
                                   headers={"Content-Type": "application/x-www-form-urlencoded"},
                                   timeout=20)
        return core.parse_lookup(reply)

    def identify(self, abs_path):
        """! @brief Fingerprint a file and look it up."""
        duration, fp = self.fingerprint(abs_path)
        return self.lookup(duration, fp)


def register(host):
    """! @brief The AcoustID key setting, the `acoustid` service and the music lookup source."""
    reg = host.get_service("metasrc")
    host.add_config_key("metasrc_acoustid_key", default="", validate=clean_api_key, secret=True)
    host.add_settings_field(key="metasrc_acoustid_key", label="AcoustID application API key",
                            kind="text", pane="module",
                            help="Free from acoustid.org/new-application. Songs are fingerprinted "
                                 "with fpcalc (Chromaprint).")
    svc = Service(host, reg)
    host.provide_service("acoustid", svc)

    def search(q):
        """! @brief Candidates for the file the query is about, by its sound."""
        ap = q.get("abs_path")
        if not ap or not os.path.exists(ap):
            return []
        cur = q.get("current") or {}
        out = []
        for m in svc.identify(ap)[:8]:
            rel = core.pick_release(m, cur.get("album") or q.get("album") or "", cur.get("year") or "")
            fields = core.match_fields(m, rel)
            out.append({"id": m["recording_id"], "title": m["title"],
                        "subtitle": " | ".join(x for x in (m["artist"], (rel or {}).get("title"),
                                                           (rel or {}).get("year"),
                                                           f"{round(m['score'] * 100)}%") if x),
                        "thumb": (f"https://coverartarchive.org/release/{rel['id']}/front-250"
                                  if rel and rel.get("id") else None),
                        "fields": {k: fields[k] for k in ("title", "artist", "album", "albumartist",
                                                          "year", "track", "disc") if fields.get(k)}})
        return out

    reg.register({"id": "acoustid", "label": "AcoustID", "kind": "music", "priority": 20,
                  "available": lambda: svc.status()["ok"], "search": search})
