"""! @file
@brief Settings -> Media: how uploads are stored and encoded, per media kind
(images, animations, video, audio, camera raws, books) plus thumbnails.

Every knob is declared here (schema.py holds them as data: default, range,
hover hint, when it applies, which tool it needs); the pane is drawn by this
module's static/media_settings.js from GET /api/encoding/schema in a simple view
(output format + one quality slider per kind) or an expert view (everything),
remembered per user. settings.py turns the values into cjxl / Pillow / ffmpeg /
rawpy arguments; convert.py holds the storage policy (what an upload becomes)
and runs the encoders, published to the core and other modules as the
`encoding` service; media_types.py keeps only the primitives it builds on.
Options whose tool is missing (probe.py) are hidden. Admins can re-encode
existing files and regenerate thumbnails as cancellable background jobs.
demux.py stores videos as separate raw streams when "Store as separate streams"
is on (new uploads; existing videos with a job), and rebuilds them for playing,
downloading and publishing. originals.py keeps, links and shows what a file was
before the app changed it. Core module, registered by manager.py before the plugins.
"""
import json
import os
import re
from types import SimpleNamespace

from flask import jsonify, request

from modules import ui_kit as ui

from . import convert, demux, originals, playback, probe, schema, song_art
from .jobs import Jobs, REENCODE_KINDS
from .schema import DEFAULTS
from .settings import _state, needs_av_work, thumb_params, values

MANIFEST = {
    "id":          "encoding",
    "name":        "Encoding",
    "version":     "2.2.4",
    "description": "Storage format, codecs, quality and thumbnails per media kind (Settings -> Media).",
    "core":        True,
    "requires":    [],
    "pip":         [],
    "assets":      ["media_settings.js", "video_tracks.js"],
}

VIEW_KEY = "media_settings_view"
KEEP_KEY = "enc_reencode_keep_originals"   # the old single choice: the default of each kind's


def keep_key(kind):
    """! @brief The saved "keep originals" key of one re-encodable kind."""
    return f"{KEEP_KEY}_{kind}"


# -- registration ---------------------------------------------------------------
def _clean_view(v):
    """! @brief Validate the per-user view choice."""
    if v not in ("simple", "expert"):
        raise ValueError("simple or expert")
    return v


def _migrate(host):
    """! @brief One-time settings migration (enc_settings_version 0 -> 2): the video
    soundtrack bitrate used to be the audio bitrate, so it starts from that value.
    """
    if int(host.config.get("enc_settings_version") or 0) >= 2:
        return
    try:
        host.set_config("enc_video_audio_bitrate", host.config.get("enc_audio_bitrate") or 160, save=False)
        host.set_config("enc_settings_version", 2)
    except ValueError as e:
        host.logger.warning(f"media settings migration: {e}")


def _keep_originals(host, kind):
    """! @brief The saved "keep originals" choice of Re-encode existing files for one kind
    (images and videos each have their own); unset, the old shared choice, else on."""
    v = host.config.get(keep_key(kind))
    if v is None:
        v = host.config.get(KEEP_KEY)
    return True if v is None else bool(v)


def _kinds(host):
    """! @brief Media kinds registered by modules (audio, book) on this install."""
    reg = getattr(host.media, "_MEDIA_TYPES", {}) or {}
    return tuple(reg.keys())


def service():
    """! @brief The `encoding` service: storage policy, encoders and thumbnail parameters.
    The core (upload, re-encode, thumbnails) and modules (export, stacks) call these
    instead of reaching into media_types.
    """
    c = convert
    return SimpleNamespace(
        # storage policy (Settings -> Media)
        media_prefs=c.media_prefs, set_media_prefs=c.set_media_prefs,
        clean_media_prefs=c.clean_media_prefs, media_targets=c.MEDIA_TARGETS,
        target_ext=c.target_ext, stored_name=c.stored_name,
        stored_image_exts=c.stored_image_exts, animation_ext=c.animation_ext,
        anim_video_ext=c.anim_video_ext, strips_metadata=c.strips_metadata,
        av_needs_work=c.av_needs_work, needs_browser_convert=c.needs_browser_convert,
        # encoders
        cjxl_cmd=c.cjxl_cmd, encode_jxl=c.encode_jxl, convert_image=c.convert_image,
        convert_av=c.convert_av, convert_book=c.convert_book, develop_raw=c.develop_raw,
        transcode_animation_to_video=c.transcode_animation_to_video,
        # uploaded archives (.zip .rar .7z .tar...): unpacked, their contents uploaded
        is_archive_name=c.is_archive_name, archive_stem=c.archive_stem,
        archive_kind=c.archive_kind, expand_archive=c.expand_archive, ArchiveError=c.ArchiveError,
        read_7z=c.read_7z,
        # thumbnails
        thumb_params=thumb_params,
        # songs (the music module keeps what these make): a waveform for a song with no
        # cover art, and a song picture scaled to the thumbnail settings
        song_waveform=song_art.waveform, song_thumbnail=song_art.thumbnail,
        song_wave_ratio=song_art.WAVE_RATIO,
        # videos the browser can play (playback.py): what /api/file sends for a video
        video_serve_path=lambda rel, abs_path: _video().serve_path(rel, abs_path),
        video_status=lambda rel, abs_path: _video().status(rel, abs_path),
        video_check=lambda abs_path: _video().check(abs_path)[:2],
        # videos stored as separate streams (demux.py)
        is_demuxed=demux.is_demuxed,
        video_original_path=lambda rel, abs_path: _demuxer().source(abs_path),
        stream_tracks=lambda rel: _demuxer().tracks(rel),
        mux_in_place=lambda rel: _demuxer().mux_rel(rel) if demux.is_demuxed(
            _state["host"].safe_path(_state["host"].media_dir, rel) or "") else rel,
        # what a file was before the app changed it (originals.py)
        originals=lambda rel: _state["originals"].find(rel),
        view_original=lambda path, name: _state["originals"].view(path, name),
        keep_original=lambda rel, abs_path, store: _state["originals"].keep(rel, abs_path, store),
        link_original=lambda rel, link: _state["originals"].link(rel, link))


def _demuxer():
    return _state["demuxer"]


def _video():
    return _state["playback"]


def register(host):
    """! @brief Declare the settings, the per-user view, the pane, its routes, the job
    worker and the `encoding` service."""
    _state["host"] = host
    jobs = _state["jobs"] = Jobs(host, needs_av_work)
    pb = _state["playback"] = playback.Playback(host.media_dir, encoders=probe.ffmpeg_encoders, logger=host.logger)
    dm = _state["demuxer"] = demux.Demuxer(
        host, scopes=lambda: schema.clean("enc_video_demux", host.config.get("enc_video_demux")),
        after=lambda rel, ap: pb.enqueue(rel, ap) if ap else None)
    jobs.demuxer = dm
    kept = _state["originals"] = jobs.originals = dm.originals = originals.Originals(host, convert.develop_raw)
    originals.register(host, kept)
    pb.source = dm.source

    def _tier_files():
        """! @brief The browser copies, placed on the storage tiers by their bitrate."""
        return pb.tier_files({r["rel_path"]: r["duration"] for r in host.db().execute(
            "SELECT rel_path, duration FROM files WHERE media_kind='video'")})
    host.register_storage(".cim/play", "copies", files=_tier_files)
    host.register_storage(".cim/reencoded", "originals")
    convert.set_playability(lambda abs_path: pb.check(abs_path)[0] == "ok")
    host.provide_service("encoding", service())
    host.add_config_key("media_storage", default=convert.media_prefs(), validate=convert.clean_media_prefs,
                        on_change=lambda new, old: convert.set_media_prefs(new), tab="media")
    for key in schema.CONFIG_KEYS:
        host.add_config_key(key, default=DEFAULTS[key], validate=schema.validator(key), tab="media")
    host.add_config_key("enc_settings_version", default=0, validate=int, tab="media")
    # Re-encode existing files: copy each original to media/.cim/reencoded first
    # (the checkbox next to the button; saved with the pane so it stays as set).
    def _bool(v):
        return v.strip().lower() in ("1", "true", "yes", "on") if isinstance(v, str) else bool(v)
    host.add_config_key(KEEP_KEY, default=True, tab="media", validate=_bool)
    for k in REENCODE_KINDS:  # one checkbox per kind: keep the videos, not the images
        host.add_config_key(keep_key(k), default=None, tab="media", validate=_bool)
    host.on_startup(lambda: _migrate(host))
    host.add_user_setting(
        VIEW_KEY, label="Media settings view", kind="select", default="simple",
        options=[{"value": "simple", "label": "Simple"}, {"value": "expert", "label": "Expert"}],
        validate=_clean_view, listed=False,
        help="Settings -> Media: simple shows output formats and one quality slider per kind; "
             "expert shows every codec option.", order=200)

    def _reason(cap, english):
        """! @brief probe.reason(cap) in the request's language ("encoding.reason.<cap>")."""
        if not cap:
            return english
        parts = []
        for c in str(cap).split("|"):
            c = c.strip()
            if c.startswith("enc:"):
                parts.append(host.core.t("encoding.reason.no_encoder", None, name=c[4:]))
            elif c in probe.REASONS:
                parts.append(host.core.t("encoding.reason." + c, probe.REASONS[c]))
            else:
                parts.append(host.core.t("encoding.reason.missing", None, cap=c))
        return " / ".join(parts)

    def _localize(out):
        """! @brief schema.build's texts in the request's language: labels and hints are
        looked up under "encoding.schema.<group id>." / "encoding.schema.<field key>.", with
        schema.py's English as the default (locales/en.json holds the same text)."""
        t = host.core.t

        def opt_id(v):
            return re.sub(r"\W", "_", str(v)) or "_"

        def tr_keys(d, base, keys):
            for k in keys:
                if isinstance(d.get(k), str) and d[k]:
                    d[k] = t(base + k, d[k])

        for g in out.get("groups") or []:
            gid = g["id"]
            tr_keys(g, f"encoding.schema.{gid}.", ("label", "hint"))
            if g.get("reason"):
                g["reason"] = _reason(schema.GROUP_NEEDS.get(gid), g["reason"])
            if g.get("simple"):
                tr_keys(g["simple"], f"encoding.schema.{gid}.simple.", ("label", "hint"))
            for f in g.get("fields") or []:
                base = f"encoding.schema.{f['key']}."
                tr_keys(f, base, ("label", "hint", "long_hint", "notice", "warn"))
                if f.get("reason"):
                    f["reason"] = _reason(f.get("needs"), f["reason"])
                src = {o["value"]: o for o in (schema.BY_KEY.get(f["key"]) or {}).get("options") or []}
                for o in f.get("options") or []:
                    tr_keys(o, f"{base}options.{opt_id(o['value'])}.", ("label", "hint"))
                for o in f.get("unavailable") or []:
                    tr_keys(o, f"{base}options.{opt_id(o['value'])}.", ("label",))
                    need = (src.get(o["value"]) or {}).get("needs")
                    o["reason"] = (_reason(need, o["reason"]) if need else
                                   t("encoding.reason.no_encoder", None, name=o["label"]))
        return out

    def api_schema():
        """! @brief GET: the pane's fields, values, options and the viewer's view."""
        refresh = request.args.get("refresh") == "1" and host.is_admin()
        c = probe.capabilities(refresh=refresh)
        view = host.user_setting(VIEW_KEY) or "simple"
        out = _localize(schema.build(host.config, c, _kinds(host), expert=view == "expert"))
        for k in REENCODE_KINDS:
            out["values"][keep_key(k)] = _keep_originals(host, k)
        out.update(success=True, view=view, is_admin=host.is_admin(), streams_available=demux.available(),
                   reencode_kinds=list(REENCODE_KINDS), job=jobs.status(),
                   encoders=sorted(k[4:] for k, ok in c.items() if k.startswith("enc:") and ok))
        return jsonify(out)

    def api_simple():
        """! @brief POST {group, quality, values}: the expert settings a simple slider stands for."""
        d = request.get_json(silent=True) or {}
        vals = dict(values())
        vals.update(d.get("values") or {})
        return jsonify({"success": True, "values": schema.simple_apply(d.get("group"), d.get("quality"), vals)})

    def api_reencode():
        """! @brief POST {kind, dry_run, keep_originals, folder}: count, or queue, a re-encode."""
        d = request.get_json(silent=True) or {}
        kind, folder = d.get("kind"), str(d.get("folder") or "")
        if kind not in REENCODE_KINDS:
            return jsonify({"success": False, "error": "kind must be one of " + ", ".join(REENCODE_KINDS)}), 400
        try:
            if d.get("dry_run", True):
                return jsonify({"success": True, "dry_run": True, **jobs.dry_run(kind, folder)})
            jobs.plan(kind, folder)  # refuse early when the kind is kept as uploaded
        except ValueError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        ok, err = jobs.start("reencode", kind, d.get("keep_originals", _keep_originals(host, kind)), folder)
        return jsonify({"success": ok, "error": err or None, "job": jobs.status()}), (200 if ok else 409)

    def api_thumbs():
        """! @brief POST: regenerate every thumbnail now at the current settings."""
        ok, err = jobs.start("thumbs")
        return jsonify({"success": ok, "error": err or None, "job": jobs.status()}), (200 if ok else 409)

    def api_streams():
        """! @brief POST {action: demux|mux, dry_run, keep_originals, folder}: count, or queue,
        splitting existing videos into separate streams (or putting them back together)."""
        d = request.get_json(silent=True) or {}
        action, folder = d.get("action"), str(d.get("folder") or "")
        if action not in ("demux", "mux"):
            return jsonify({"success": False, "error": "action must be demux or mux"}), 400
        if not demux.available():
            return jsonify({"success": False, "error": "needs mkvtoolnix (mkvmerge, mkvextract)"}), 400
        if d.get("dry_run", True):
            p = jobs.streams_plan(action, folder)
            return jsonify({"success": True, "dry_run": True, "todo": len(p["todo"]), "skip": p["skip"]})
        ok, err = jobs.start(action, "video", d.get("keep_originals", False), folder)
        return jsonify({"success": ok, "error": err or None, "job": jobs.status()}), (200 if ok else 409)

    def _split_rel():
        d = request.get_json(silent=True) or request.form or {}
        rel = str(d.get("rel") or request.args.get("rel") or "")
        ap = host.safe_path(host.media_dir, rel)
        if not ap or not os.path.isfile(ap):
            return None, d
        return rel, d

    def api_tracks():
        """! @brief GET ?rel=: a video's tracks when it is stored as separate streams
        ({split: false} for a single file)."""
        rel, _d = _split_rel()
        if rel is None:
            return jsonify({"success": False, "error": "not found"}), 404
        ap = host.safe_path(host.media_dir, rel)
        if not host.media.is_video(ap):
            return jsonify({"success": False, "error": "not a video"}), 400
        if not demux.is_demuxed(ap):
            return jsonify({"success": True, "split": False, "available": demux.available(),
                            "public": dm.public(rel)})
        try:
            return jsonify({"success": True, "split": True, **dm.tracks(rel)})
        except demux.DemuxError as e:
            return jsonify({"success": False, "error": str(e)}), 400

    def api_tracks_save():
        """! @brief POST {rel, tracks: [{file, language, name, default, forced, start_ms}], title?}:
        reorder / relabel / remove the audio and subtitle tracks."""
        rel, d = _split_rel()
        if rel is None:
            return jsonify({"success": False, "error": "not found"}), 404
        try:
            out = dm.set_tracks(rel, d.get("tracks") or [], d.get("title"))
        except demux.DemuxError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        pb.drop(rel)
        return jsonify({"success": True, "split": True, **out})

    def api_tracks_add():
        """! @brief POST multipart {rel, file, language, name, default, forced, start_ms}: add an
        audio or subtitle track; or JSON {rel, from_rel, ...}: take a file already beside it
        (an external subtitle) as a track."""
        rel, d = _split_rel()
        if rel is None:
            return jsonify({"success": False, "error": "not found"}), 404
        tmp_dir = os.path.join(host.media_dir, ".cim", "demux_tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        up, move, src = request.files.get("file"), False, None
        try:
            if up is not None:
                ext = os.path.splitext(up.filename or "")[1].lower()
                src = os.path.join(tmp_dir, "add-" + os.urandom(8).hex() + ext)
                up.save(src)
            else:
                src = host.safe_path(host.media_dir, str(d.get("from_rel") or ""))
                if not src or not os.path.isfile(src) or \
                        os.path.dirname(src) != os.path.dirname(host.safe_path(host.media_dir, rel)):
                    return jsonify({"success": False, "error": "from_rel must be a file beside the video"}), 400
                move = True
            yes = lambda k: str(d.get(k) or "").lower() in ("1", "true", "yes", "on")
            out = dm.add_track(rel, src, language=str(d.get("language") or "und"), name=str(d.get("name") or ""),
                               default=yes("default"), forced=yes("forced"),
                               start_ms=float(d.get("start_ms") or 0), move=move)
        except (demux.DemuxError, ValueError) as e:
            return jsonify({"success": False, "error": str(e)}), 400
        finally:
            if up is not None and src and os.path.exists(src):
                os.remove(src)
        pb.drop(rel)
        return jsonify({"success": True, "split": True, **out})

    def api_split_one():
        """! @brief POST {rel, action: demux|mux}: split one video now, or put it back together."""
        rel, d = _split_rel()
        if rel is None:
            return jsonify({"success": False, "error": "not found"}), 404
        try:
            new_rel = dm.demux_rel(rel) if d.get("action") != "mux" else dm.mux_rel(rel)
        except demux.DemuxError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        return jsonify({"success": True, "rel": new_rel})

    def api_job():
        """! @brief GET: the media job's progress."""
        return jsonify({"success": True, "job": jobs.status()})

    def api_cancel():
        """! @brief POST: cancel the media job."""
        return jsonify({"success": True, "was_running": jobs.cancel(), "job": jobs.status()})

    host.add_route("/api/encoding/schema", api_schema, feature="settings.media")
    host.add_route("/api/encoding/simple", api_simple, methods=["POST"], feature="settings.media")
    host.add_route("/api/encoding/reencode", api_reencode, methods=["POST"], feature="settings.media",
                   level="write", admin=True, action="media_reencode", fields=("kind", "dry_run"))
    host.add_route("/api/encoding/thumbs/regenerate", api_thumbs, methods=["POST"], feature="settings.media",
                   level="write", admin=True, action="thumbs_regenerate")
    host.add_route("/api/encoding/streams", api_streams, methods=["POST"], feature="settings.media",
                   level="write", admin=True, action="media_streams", fields=("action", "dry_run"))
    # -- Tracks: the button for every front end; the desktop app's editor of a split video's
    #    tracks (the page keeps video_tracks.js's dialog, which can also upload a track) ------
    TT = lambda k, **p: host.core.t("encoding.ui.tracks." + k, None, **p)

    def _file_arg(src):
        rel = str(src.get("filename") or "")
        ap = host.safe_path(host.media_dir, rel)
        return (rel, ap) if ap and os.path.isfile(ap) else (None, None)

    def tracks_view():
        rel, ap = _file_arg(request.args)
        if not rel or not host.media.is_video(ap):
            return {"view": {"lines": [TT("open_first")], "forms": {"tracks": {"hidden": True}}}}
        if not demux.is_demuxed(ap):
            lines = [TT("one_file"), TT("split_note")]
            if not demux.available():
                lines.append(TT("needs_mkvtoolnix"))
            if dm.public(rel):
                lines.append(TT("public_folder"))
            return {"view": {"lines": lines, "disabled": ["save", "join"] + ([] if demux.available() else ["split"]),
                             "forms": {"tracks": {"values": {"split": "0"}}}}}
        try:
            t = dm.tracks(rel)
        except demux.DemuxError as e:
            return {"success": False, "error": str(e)}
        fields, values = [], {"split": "1", "title": t.get("title") or "",
                              "files": json.dumps([x["file"] for x in t["tracks"]])}
        for i, x in enumerate(t["tracks"]):
            g = "{} {}: {}".format(i + 1, x.get("label") or "", x["file"])
            fields += [ui.field(f"keep_{i}", g, "toggle", default=True, help=TT("remove")),
                       ui.field(f"language_{i}", TT("col.language"), placeholder="en", help=TT("language_tip")),
                       ui.field(f"name_{i}", TT("col.name"), placeholder=TT("name_ph")),
                       ui.field(f"default_{i}", TT("default"), "toggle", help=TT("default_tip")),
                       ui.field(f"forced_{i}", TT("forced"), "toggle", help=TT("forced_tip"))]
            values.update({f"keep_{i}": True, f"language_{i}": x.get("language") or "und",
                           f"name_{i}": x.get("name") or "", f"default_{i}": bool(x.get("default")),
                           f"forced_{i}": bool(x.get("forced"))})
        return {"view": {"lines": [TT("picture") + " " + os.path.basename(rel)] +
                         ([] if t["tracks"] else [TT("no_tracks")]), "disabled": ["split"],
                         "forms": {"tracks": {"fields": fields, "values": values}}}}

    def tracks_save(body):
        rel, _ap = _file_arg(body)
        if not rel:
            return {"success": False, "error": TT("open_first")}
        files = json.loads(body.get("files") or "[]")
        keep = [{"file": f, "language": body.get(f"language_{i}") or "und", "name": body.get(f"name_{i}") or "",
                 "default": bool(body.get(f"default_{i}")), "forced": bool(body.get(f"forced_{i}"))}
                for i, f in enumerate(files) if body.get(f"keep_{i}", True)]
        try:
            dm.set_tracks(rel, keep, body.get("title"))
        except demux.DemuxError as e:
            return {"success": False, "error": str(e)}
        pb.drop(rel)
        return {"success": True, "message": TT("saved")}

    def tracks_split(action):
        def run(body):
            rel, _ap = _file_arg(body)
            if not rel:
                return {"success": False, "error": TT("open_first")}
            try:
                new_rel = dm.demux_rel(rel) if action == "demux" else dm.mux_rel(rel)
            except demux.DemuxError as e:
                return {"success": False, "error": TT("stays_one", error=e) if action == "demux" else str(e)}
            return {"success": True, "relist": True, "refile": True,
                    "message": TT("joined", rel=new_rel) if action == "mux" else TT("splitting")}
        return run
    host.add_panel("video_tracks", TT("title"), place="dialog", feature="data.move", blocks=[
        ui.status(tracks_view, id="now"),
        ui.form("tracks", [ui.field("split", "", "hidden"), ui.field("files", "", "hidden"),
                           ui.field("title", TT("title_label"), show=[["split", ["1"]]])],
                actions=[ui.action("save", host.core.t("common.save", "Save"), run=tracks_save, variant="primary"),
                         ui.action("split", TT("split"), run=tracks_split("demux"), confirm=TT("split_confirm")),
                         ui.action("join", TT("join"), run=tracks_split("mux"), confirm=TT("join_confirm"),
                                   on_done="close")]),
    ])
    host.add_button("edit_tools", "video_tracks", TT("title"), needs="file", feature="data.move",
                    variant="neutral", title=TT("button_tip"), web_call="videoTracksOpen()", desktop="video_tracks",
                    kinds=("video",))

    host.add_route("/api/encoding/streams/tracks", api_tracks, feature="tab.gallery")
    host.add_route("/api/encoding/streams/tracks/save", api_tracks_save, methods=["POST"], feature="data.move",
                   level="write", action="video_tracks", fields=("rel",))
    host.add_route("/api/encoding/streams/tracks/add", api_tracks_add, methods=["POST"], feature="data.move",
                   level="write", action="video_track_add", fields=("rel",))
    host.add_route("/api/encoding/streams/one", api_split_one, methods=["POST"], feature="data.move",
                   level="write", action="video_split", fields=("rel", "action"))
    host.add_route("/api/encoding/job", api_job, feature="settings.media", admin=True)
    host.add_route("/api/encoding/job/cancel", api_cancel, methods=["POST"], feature="settings.media",
                   level="write", admin=True)
    def api_video():
        """! @brief GET ?rel=: can the browser play this video, and is its browser copy ready."""
        rel = request.args.get("rel") or ""
        abs_path = host.safe_path(host.media_dir, rel)
        if not abs_path or not os.path.exists(abs_path):
            return jsonify({"success": False, "error": "not found"}), 404
        return jsonify({"success": True, **pb.status(rel, abs_path)})

    def api_video_prepare():
        """! @brief POST: queue a browser copy for every video in the library that needs one."""
        n = 0
        for (rel,) in host.db().execute("SELECT rel_path FROM files WHERE media_kind='video'").fetchall():
            abs_path = host.safe_path(host.media_dir, rel)
            if abs_path and os.path.exists(abs_path) and pb.enqueue(rel, abs_path):
                n += 1
        return jsonify({"success": True, "queued": n, "queue": pb.queue_status()})

    def video_stored(rel_path, **_kw):
        if host.media.is_video(rel_path):
            abs_path = host.safe_path(host.media_dir, rel_path)
            if not abs_path:
                return
            if dm.wanted(rel_path) and not convert.audio_only(abs_path):
                dm.enqueue(rel_path)          # its browser copy is queued once it is split
            else:
                pb.enqueue(rel_path, abs_path)

    def video_deleted(rel_path, **_kw):
        pb.drop(rel_path)
        if os.path.splitext(rel_path)[1].lower() in demux.ES_EXTS:
            dm.drop(rel_path)                # its parts went with it (media_types.related_exts)

    host.on("upload.stored", video_stored)
    host.on("file.deleted", video_deleted)
    def video_renamed(old_rel, new_rel, **_kw):
        pb.drop(old_rel)
        dm.drop(old_rel)
        dm.renamed(old_rel, new_rel)         # the parts were renamed with it: so is the manifest
    host.on("file.renamed", video_renamed)
    host.add_route("/api/encoding/video", api_video, feature="tab.gallery")
    host.add_route("/api/encoding/video/prepare", api_video_prepare, methods=["POST"], feature="settings.media",
                   level="write", admin=True)
    host.add_asset("media_settings.js")
    host.add_asset("video_tracks.js")
    host.on_startup(lambda: host.add_worker_source("encoding_jobs", jobs.claim, jobs.handle, priority=5))