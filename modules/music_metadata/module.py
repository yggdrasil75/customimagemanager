"""! @file
@brief Music metadata module - audio-format metadata (mutagen), moved out of the music
module.
======================================================================
Owns, for audio files (by extension, audio_tags.MUSIC_EXTS):
  - the tag read / write layer (audio_tags.py): the easy fields (title, artist, ...,
    comment, keywords), the raw tag block, the keyword slot, embedded cover art and
    lyrics;
  - the "audio" metadata container (ID3 frames, Vorbis comments, MP4 atoms), so any
    module reads and writes its own keys through the metadata service;
  - the audio kind's writer for update_file(set=...): the fields go into the file,
    then every on_written listener hears what was written (the music module mirrors
    them into its own index);
  - the format's keyword slot (ID3 TKWD, Vorbis / ASF KEYWORDS, MP4 keyw) as the native
    home of XMP dc:subject (metadata register_native): adopted into the sidecar when the
    song is indexed, written whenever dc:subject changes (the tagging module, an editor);
  - the description contract (`description`): a song's description is its comment
    (ID3 COMM, Vorbis COMMENT, MP4 (c)cmt, ASF), read and written in the file (a video
    in a shared container is the video_metadata module's).
It knows nothing about a music library, albums, tables or tags.

Service "music_metadata" (a SimpleNamespace): MUSIC_EXTS, is_audio, HAVE_MUTAGEN,
read_tags, write_tags, read_raw, write_raw, read_keywords, keyword_patch,
split_keywords, embedded_cover, sniff_mime, write_cover, generated_cover,
COVER_EXTS, embedded_lyrics, WRITER_FIELDS, write_meta, on_written, description.
"""
import os
from types import SimpleNamespace

from . import audio_tags as at

MANIFEST = {
    "id":          "music_metadata",
    "name":        "Music metadata",
    "version":     "1.0.0",
    "description": "Audio-format metadata: ID3, Vorbis, MP4 and ASF tags, cover art, "
                   "keywords and descriptions of audio files.",
    "core":        False,
    "requires":    [],
    "pip":         ["mutagen"],
    "assets":      [],
}

## @property _FORMAT_FIELDS
# The easy fields write_audio_metadata puts into a file.
_FORMAT_FIELDS = ("title", "artist", "album", "albumartist", "track", "disc",
                  "year", "genre", "composer", "comment")
## @property WRITER_FIELDS
# Fields the audio writer owns in update_file(set=...): the format fields plus the
# description every media kind answers to, stored in the file itself:
#   description  -> the comment (ID3 COMM, Vorbis COMMENT, MP4 \xa9cmt, ASF)
# The keyword slot is not a writer field: it is written only through the keyword
# contract (`keywords.write`).
WRITER_FIELDS = _FORMAT_FIELDS + ("description",)


def format_fields(d):
    """! @brief update_file's set= fields as the format fields write_audio_metadata takes:
    description becomes the comment."""
    d = dict(d)
    if "description" in d and "comment" not in d:
        d["comment"] = d.pop("description")
    d.pop("description", None)
    return {k: d[k] for k in _FORMAT_FIELDS if k in d}


def is_song(host, rel):
    """! @brief An audio file: an audio extension, and not a video (.mp4 / .ogg serve both)."""
    if not at.is_audio(rel):
        return False
    try:
        return not host.media.is_video(rel)
    except Exception:
        return True


def description_home(host):
    """! @brief The description contract for audio files: the comment, in the file.
    @param host  the module host.
    @return SimpleNamespace(applies, read, write)."""

    def _abs(rel):
        """! @brief The absolute path of a rel or absolute path (None when unsafe)."""
        return rel if os.path.isabs(str(rel)) else host.safe_path(host.media_dir, rel)

    def read(rel):
        """! @brief The song's comment ('' when none or unreadable)."""
        ap = _abs(rel)
        if not ap or not os.path.exists(ap):
            return ""
        return str((at.read_audio_metadata(ap) or {}).get("comment") or "").strip()

    def write(rel, text):
        """! @brief Set ('' clears) the comment, through update_file and the audio writer
        (so the on_written listeners hear it). @return update_file's result."""
        return host.update_file(rel, set={"description": str(text or "").strip()})

    return SimpleNamespace(applies=lambda rel: is_song(host, rel), read=read, write=write)


def register(host):
    """! @brief Register the audio writer, the "audio" container, its feature and the
    music_metadata service."""
    listeners = []

    def on_written(fn):
        """! @brief Hear about every write of the audio writer / keyword slot:
        fn(rel, abs_path, fields, written) with the format fields (title, ..., comment,
        keywords) and whether the file itself was written (False for a DB-only write).
        @return fn."""
        listeners.append(fn)
        return fn

    def _fire(rel, ap, fields, written):
        """! @brief Call every on_written listener; one failing does not stop the rest."""
        for fn in list(listeners):
            try:
                fn(rel, ap, dict(fields), written)
            except Exception as e:
                host.logger.warning(f"music_metadata: on_written listener on {rel}: {e}")

    def write_meta(rp, ap, d, dont_write=False):
        """! @brief The audio kind's writer for core update_file(set=...): the fields go
        into the file (unless dont_write), then the on_written listeners hear them.
        Returns {"file_written"} or None when the file does not exist."""
        if not ap or not os.path.exists(ap):
            return None
        fields = format_fields(d)
        wrote = False if dont_write else (at.write_audio_metadata(ap, fields) if fields else True)
        if not dont_write and not wrote:
            # a change the file refused is not passed on (the listeners mirror the file)
            host.logger.warning(f"music_metadata: could not write {sorted(fields)} into {rp}")
            return {"file_written": False, "file_error": "the file could not be written"}
        if fields:
            _fire(rp, ap, fields, bool(wrote) and not dont_write)
        return {"file_written": bool(wrote)}
    # claims: an audio file is this writer's even while no module registers the "audio"
    # media kind (the music library off); a video in a shared container (.mp4, .ogg) is not
    host.register_metadata_writer("audio", write_meta, fields=WRITER_FIELDS,
                                  claims=lambda rel: is_song(host, rel))

    # raw audio tags are a format of their own, permissioned like EXIF / XMP / PNG text
    host.register_feature("meta.audio", "Audio tags (read=view, write=edit)",
                          section="metadata_tabs", section_label="Metadata editors",
                          default="read", role_defaults={"viewer": "read", "uploader": "block"})
    # the file's raw tags as a metadata container, so any module can read and write its
    # own keys ("audio:TXXX:mood", "audio:----:com.apple.iTunes:mood", "audio:MOOD")
    meta_svc = host.get_service("metadata")
    if meta_svc is not None and hasattr(meta_svc, "register_container"):
        meta_svc.register_container(
            "audio", read=at.read_raw_tags, write=at.write_raw_tags,
            applies=at.is_audio, feature="meta.audio", label="Audio tags",
            description="ID3 frames (TIT2, TXXX:<desc>), Vorbis comments, MP4 atoms "
                        "(----:com.apple.iTunes:<name>)")

    def _abs(rel):
        """! @brief The absolute path of a rel or absolute path (None when unsafe)."""
        return rel if os.path.isabs(str(rel)) else host.safe_path(host.media_dir, rel)

    def slot_read(rel):
        """! @brief The keyword slot's list (None when the file has none to read)."""
        ap = _abs(rel)
        return at.read_keywords(ap) if ap and os.path.exists(ap) else None

    def slot_write(rel, value):
        """! @brief The keyword slot set to `value` (a list; None empties it), through
        update_file and the "audio" container; the on_written listeners hear it."""
        ap = _abs(rel)
        if not ap or not os.path.exists(ap):
            return {"success": False, "error": host.core.t("errors.file_not_found", None)}
        kws = [str(k) for k in (value or [])]
        if kws == list(at.read_keywords(ap) or []):
            return {"success": True, "changed": []}
        patch = at.keyword_patch(ap, kws)
        if not patch:
            return {"success": True, "changed": []}           # a format without the slot
        res = host.update_file(rel, patch={"audio": patch})
        if res.get("success"):
            _fire(host.core.rel(ap) if os.path.isabs(str(rel)) else rel, ap,
                  {"keywords": at.split_keywords(kws)}, True)
        return res

    if meta_svc is not None and hasattr(meta_svc, "register_native"):
        meta_svc.register_native("Xmp.dc.subject", applies=lambda rel: is_song(host, rel),
                                 read=slot_read, write=slot_write)

    host.provide_service("music_metadata", SimpleNamespace(
        MUSIC_EXTS=at.MUSIC_EXTS, is_audio=at.is_audio, HAVE_MUTAGEN=at.HAVE_MUTAGEN,
        read_tags=at.read_audio_metadata, write_tags=at.write_audio_metadata,
        read_raw=at.read_raw_tags, write_raw=at.write_raw_tags,
        read_keywords=at.read_keywords, keyword_patch=at.keyword_patch,
        split_keywords=at.split_keywords,
        embedded_cover=at.embedded_cover, sniff_mime=at.sniff_mime,
        write_cover=at.write_cover, generated_cover=at.generated_cover,
        COVER_EXTS=at.COVER_EXTS, embedded_lyrics=at.embedded_lyrics,
        WRITER_FIELDS=WRITER_FIELDS, write_meta=write_meta, on_written=on_written,
        keyword_slot=SimpleNamespace(read=slot_read, write=slot_write),
        description=description_home(host),
    ))
