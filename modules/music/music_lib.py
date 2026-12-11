"""! @file
@brief music_lib.py - the music module's library.
==========================================
Tables, folder art / descriptions, offline audio embeddings (librosa),
k-means clustering and shuffle-by. The routes, indexer and UI wiring are in
module.py; the audio-format tags are the music_metadata module's (its service), a
track's user tags the tagging module's;
nothing here touches the app.
"""
from __future__ import annotations
import os
import re
import struct
import unicodedata
import numpy as np
from optional_deps import optional_import

librosa, HAVE_LIBROSA = optional_import("librosa")
KMeans, HAVE_SKLEARN = optional_import("sklearn.cluster", attr="KMeans", quiet=True)

EMB_DIM = 62          # MFCC(20*2) + chroma(12) + contrast(7) + tempo(1) + zcr(1) + rms(1)
EMB_SIG = "librosa-v1"  # bump to invalidate every cached embedding


# -- schema --------------------------------------------------------------------
DDL = """
        CREATE TABLE IF NOT EXISTS music (
            rel_path     TEXT PRIMARY KEY,
            mtime        REAL,
            size         INTEGER,
            duration     REAL,           -- seconds
            bitrate      INTEGER,
            samplerate   INTEGER,
            channels     INTEGER,
            -- editable metadata --
            title        TEXT DEFAULT '',
            artist       TEXT DEFAULT '',
            album        TEXT DEFAULT '',
            albumartist  TEXT DEFAULT '',
            track        INTEGER,
            disc         INTEGER,
            year         TEXT DEFAULT '',
            genre        TEXT DEFAULT '',
            composer     TEXT DEFAULT '',
            comment      TEXT DEFAULT '',
            tags         TEXT DEFAULT '[]',   -- unused (legacy): tags are the tagging module's
            -- derived --
            emb          BLOB,
            emb_sig      TEXT,
            cluster      INTEGER DEFAULT -1,
            has_cover    INTEGER,        -- 1 / 0 once checked, NULL until indexed
            created      REAL
        );
        CREATE INDEX IF NOT EXISTS idx_music_artist  ON music(artist);
        CREATE INDEX IF NOT EXISTS idx_music_album   ON music(album);
        CREATE INDEX IF NOT EXISTS idx_music_cluster ON music(cluster);

        -- cached cluster labels (k chosen at run time)
        CREATE TABLE IF NOT EXISTS music_clusters (
            cluster   INTEGER PRIMARY KEY,
            label     TEXT DEFAULT '',
            size      INTEGER DEFAULT 0,
            created   REAL
        );
    """

# -- cover art -------------------------------------------------------------------
# Folder images a ripper / tagger leaves beside the tracks, best first.
_FOLDER_COVERS = ("cover", "folder", "front", "album", "albumart", "albumartsmall")
_IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".jxl", ".avif")
# description formats whose text is read straight into the API reply
_TEXT_EXTS = (".txt", ".md", ".nfo")


def folder_image(abs_dir: str, any_image: bool = False):
    """! @brief The image that stands for a folder: cover.jpg / folder.png / front.* ...
    first; with `any_image` (an album or artist folder in a music section, laid out
    like Plex) any image in it, by name. None when there is none."""
    try:
        entries = sorted(os.listdir(abs_dir))
    except OSError:
        return None
    names = {n.lower(): n for n in entries}
    for stem in _FOLDER_COVERS:
        for ext in _IMG_EXTS:
            n = names.get(stem + ext)
            if n:
                return os.path.join(abs_dir, n)
    if any_image:
        for n in entries:
            if not n.startswith(".") and os.path.splitext(n)[1].lower() in _IMG_EXTS:
                return os.path.join(abs_dir, n)
    return None


def folder_cover_path(abs_path: str, any_image: bool = False):
    """! @brief A cover image beside the track (cover.jpg, folder.png, ...), or None."""
    return folder_image(os.path.dirname(abs_path), any_image)


def folder_description(abs_dir: str, book_exts):
    """! @brief The description file of an album / artist folder: the first book-kind
    file in it by name (`book_exts`: lower-case extensions with the dot, the book
    media kind's), or None."""
    try:
        entries = sorted(os.listdir(abs_dir))
    except OSError:
        return None
    exts = set(book_exts or ())
    for n in entries:
        if not n.startswith(".") and os.path.splitext(n)[1].lower() in exts:
            return os.path.join(abs_dir, n)
    return None


def read_description(abs_path: str, limit: int = 4000) -> str | None:
    """! @brief The text of a plain-text description (.txt / .md / .nfo), up to `limit`
    characters; None for any other format (the file is still linked by path)."""
    if os.path.splitext(abs_path)[1].lower() not in _TEXT_EXTS:
        return None
    try:
        with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit).strip()
    except OSError:
        return None


def read_cover(audio, abs_path: str, any_image: bool = False):
    """! @brief (bytes, mime) of a track's cover: the embedded art, else the folder's
    cover image (any image in the folder with `any_image`); None when it has
    neither. Never raises.
    @param audio  the music_metadata service (embedded_cover, sniff_mime)."""
    try:
        emb = audio.embedded_cover(abs_path)
        if emb:
            return emb
        fp = folder_cover_path(abs_path, any_image)
        if fp:
            with open(fp, "rb") as f:
                data = f.read()
            return data, audio.sniff_mime(data)
    except Exception:
        pass
    return None


# -- song identity: one song across albums, versions and copies -------------------
# A song a band put on 15 albums (studio, live, remaster, best-of) is 15 rows with
# near-identical embeddings, so a walk through embedding space plays them back to
# back. song_key() names the song itself: artist + title with the version noise
# (remaster / live / edit / feat. / "Official Video" ...) taken off, so every
# version of it, and its music video, share one key.
_VERSION_RX = re.compile(
    r"\b(re-?master\w*|live|version|ver|edit|mix|remix|mono|stereo|demo|single|radio|acoustic|"
    r"extended|instrumental|feat|ft|featuring|bonus|deluxe|anniversary|take|session|unplugged|"
    r"explicit|clean|re-?recorded|re-?record|original|official|video|music\s+video|lyrics?|"
    r"audio|visuali[sz]er|hd|hq|4k|1080p|720p|mv|clip|\d{4})\b", re.I)
_BRACKET_RX = re.compile(r"[\(\[\{]([^\(\)\[\]\{\}]*)[\)\]\}]")
_YT_ID_RX = re.compile(r"^[A-Za-z0-9_-]{11}$")
_DASH_RX = re.compile(r"\s+[-–—]\s+")
_TRACKNO_RX = re.compile(r"^\s*\d{1,3}\s*(?:[-._)]\s*|\s+-\s+)(?=\S)")
_FEAT_RX = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.I)


def _fold(s: str) -> str:
    """! @brief Lower-case, accents off, '&' as 'and', punctuation as spaces."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace("&", " and ").replace("'", "").replace("’", "").replace("`", "")
    return " ".join(re.sub(r"[\W_]+", " ", s).split())


def clean_title(title: str) -> str:
    """! @brief A title with its version / release noise taken off (still readable):
    'Saturday in the Park (2002 Remaster)' -> 'Saturday in the Park';
    'Chicago - 25 or 6 to 4 (Official Video) [dQw4w9WgXcQ]' keeps '25 or 6 to 4'
    once the artist part is split off by the caller."""
    t = str(title or "").strip()

    def br(m):
        inner = m.group(1).strip()
        if not inner or _YT_ID_RX.match(inner) or _VERSION_RX.search(inner):
            return " "
        return " " + inner + " "
    prev = None
    while prev != t:                     # nested / repeated brackets
        prev, t = t, _BRACKET_RX.sub(br, t)
    parts = _DASH_RX.split(t)
    if len(parts) > 1:                   # "Title - 2002 Remaster", "Title - Live at ..."
        keep = [parts[0]]
        for p in parts[1:]:
            if _VERSION_RX.search(p):
                break
            keep.append(p)
        t = " - ".join(keep)
    t = _TRACKNO_RX.sub("", t)
    t = _FEAT_RX.sub("", t)
    return " ".join(t.split())


def clean_artist(artist: str) -> str:
    a = _FEAT_RX.sub("", str(artist or "").strip())
    a = _fold(a)
    return a[4:] if a.startswith("the ") else a


def song_key(title: str, artist: str = "", albumartist: str = "") -> str:
    """! @brief The song's identity across albums and versions: '<artist>\\x1f<title>',
    both folded; "" when the title folds to nothing (the caller then treats the
    track as its own song). The track artist wins over the album artist, so a
    track on a 'Various Artists' compilation still matches the band's albums."""
    t = _fold(clean_title(title))
    if not t:
        return ""
    return clean_artist(artist or albumartist) + "\x1f" + t


def spread_versions(order, key_of, window=1):
    """! @brief Reorder as little as possible so no two tracks of the same song sit
    within `window` places of each other: a clashing track swaps with the nearest
    later track that does not clash. `key_of(item)` gives the song key ("" = unique)."""
    out = list(order)
    n = len(out)
    for i in range(1, n):
        k = key_of(out[i])
        if not k or not any(key_of(out[j]) == k for j in range(max(0, i - window), i)):
            continue
        for j in range(i + 1, n):
            kj = key_of(out[j])
            if not kj or not any(key_of(out[m]) == kj for m in range(max(0, i - window), i)):
                out[i], out[j] = out[j], out[i]
                break
    return out


# -- embedding ------------------------------------------------------------------
def _pack_emb(vec: np.ndarray) -> bytes:
    v = np.asarray(vec, dtype=np.float32).ravel()
    return struct.pack("<I", v.size) + v.tobytes()

def unpack_emb(blob) -> np.ndarray | None:
    if not blob:
        return None
    try:
        n = struct.unpack("<I", blob[:4])[0]
        return np.frombuffer(blob[4:4 + n * 4], dtype=np.float32).copy()
    except Exception:
        return None

def compute_embedding(abs_path: str, max_seconds: float = 90.0) -> np.ndarray | None:
    """! @brief Deterministic offline audio fingerprint suitable for similarity/clustering.

    Loads up to `max_seconds` (mono, 22.05 kHz), takes summary statistics of
    timbral + harmonic + rhythmic features, and concatenates them into a single
    fixed-length vector. No network, no model weights.
    """
    if not HAVE_LIBROSA:
        return None
    try:
        y, sr = librosa.load(abs_path, sr=22050, mono=True, duration=max_seconds)
        if y is None or y.size < sr:          # < 1s of audio -> skip
            return None

        mfcc      = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=20)
        chroma    = librosa.feature.chroma_stft(y=y, sr=sr)
        contrast  = librosa.feature.spectral_contrast(y=y, sr=sr)
        zcr       = librosa.feature.zero_crossing_rate(y)
        rms       = librosa.feature.rms(y=y)
        tempo, _  = librosa.beat.beat_track(y=y, sr=sr)

        parts = [
            mfcc.mean(axis=1), mfcc.std(axis=1),   # 40
            chroma.mean(axis=1),                   # 12
            contrast.mean(axis=1),                 # 7
            np.array([float(np.atleast_1d(tempo)[0]) / 250.0]),  # 1 (normalised)
            np.array([float(zcr.mean())]),         # 1
            np.array([float(rms.mean())]),         # 1
        ]
        vec = np.concatenate(parts).astype(np.float32)
        # guard against NaN/inf from silent or corrupt files
        vec = np.nan_to_num(vec, nan=0.0, posinf=0.0, neginf=0.0)
        return vec
    except Exception:
        return None

# -- segments: how a track starts, sounds, and ends -------------------------------
# The radio joins tracks end to start, so a track is described three ways: its first,
# middle and last SEGMENT_SECONDS of sound, after the silence at either end (a quiet
# lead-in, a fade to nothing, a hidden-track gap) is cut away.
SEGMENT_SECONDS = 20.0
SEGMENT_NAMES = ("intro", "middle", "outro")
_EDGE_SECONDS = 90.0       # how much of each end is searched for where the sound starts / stops
_EDGE_SR = 11025
_SILENCE_DB = 50.0         # quieter than the loudest part by this much counts as silence


def audio_bounds(abs_path: str, top_db: float = _SILENCE_DB):
    """! @brief (start_s, end_s, total_s): where the sound starts and stops, the silence at
    either end left out. Only the first and last _EDGE_SECONDS are decoded.
    None when the file can't be read or holds no sound."""
    if not HAVE_LIBROSA:
        return None
    try:
        total = float(librosa.get_duration(path=abs_path))
    except Exception:
        return None
    if total <= 0:
        return None
    try:
        head, sr = librosa.load(abs_path, sr=_EDGE_SR, mono=True, duration=min(total, _EDGE_SECONDS))
        tail_off = max(0.0, total - _EDGE_SECONDS)
        tail, _ = librosa.load(abs_path, sr=_EDGE_SR, mono=True, offset=tail_off)
    except Exception:
        return None
    if head.size == 0 or tail.size == 0:
        return None
    hop = 512
    rh = librosa.feature.rms(y=head, frame_length=2048, hop_length=hop)[0]
    rt = librosa.feature.rms(y=tail, frame_length=2048, hop_length=hop)[0]
    # one loudness reference for both ends: the loudest frame of either
    ref = max(float(rh.max(initial=0.0)), float(rt.max(initial=0.0)))
    if ref <= 1e-6:
        return None                                      # all silence
    floor = ref * (10.0 ** (-top_db / 20.0))
    loud_h = np.flatnonzero(rh > floor)
    loud_t = np.flatnonzero(rt > floor)
    if loud_h.size == 0 and loud_t.size == 0:
        return None
    # the first loud frame of the head (else of the tail), the last loud one of the tail
    # (else of the head); rms frames are centred, so half a frame either side is kept
    half = 1024 / sr
    start = (loud_h[0] * hop / sr) if loud_h.size else (tail_off + loud_t[0] * hop / sr)
    end = (tail_off + loud_t[-1] * hop / sr) if loud_t.size else (loud_h[-1] * hop / sr)
    start, end = max(0.0, float(start) - half), float(end) + half
    if end - start < 1.0:
        return None
    return round(start, 3), round(min(end, total), 3), round(total, 3)


def segment_spans(bounds, seconds: float = SEGMENT_SECONDS):
    """! @brief {name: (offset_s, duration_s)} for intro / middle / outro inside the sound
    (start_s, end_s, _). A track shorter than `seconds` gives its whole sound to each;
    the segments overlap when it is shorter than three of them."""
    start, end = float(bounds[0]), float(bounds[1])
    length = end - start
    d = min(seconds, length)
    mid = start + (length - d) / 2.0
    return {"intro": (start, d), "middle": (mid, d), "outro": (end - d, d)}


def write_clip(abs_path: str, offset: float, duration: float, out_path: str) -> bool:
    """! @brief Decode [offset, offset + duration) of the track to a 16-bit WAV at
    out_path (mono, its own sample rate), for embedding models that take a file."""
    if not HAVE_LIBROSA:
        return False
    try:
        import soundfile
        y, sr = librosa.load(abs_path, sr=None, mono=True, offset=max(0.0, offset), duration=duration)
        if y is None or y.size < sr // 2:
            return False
        soundfile.write(out_path, y, sr, subtype="PCM_16")
        return True
    except Exception:
        return False


def normalize_matrix(M: np.ndarray, zscore: bool = True) -> np.ndarray:
    """! @brief Rows L2-normalised -> cosine == dot product. zscore=True first z-scores
    each column: right for the hand-crafted librosa fingerprint (features on
    wildly different scales), wrong for a model space (CLAP, MuQ) where text
    queries must stay comparable to the stored vectors."""
    M = np.asarray(M, dtype=np.float32)
    if zscore:
        mu = M.mean(axis=0, keepdims=True)
        sd = M.std(axis=0, keepdims=True) + 1e-6
        M = (M - mu) / sd
    n = np.linalg.norm(M, axis=1, keepdims=True) + 1e-9
    return M / n

def is_fingerprint_space(space) -> bool:
    return str(space or "") == EMB_SIG

# -- clustering ------------------------------------------------------------------
def _kmeans_np(X, k, iters=25, seed=0):
    """! @brief Plain numpy k-means (cosine rows): the no-sklearn fallback."""
    rng = np.random.default_rng(seed)
    C = X[rng.choice(len(X), size=k, replace=False)].copy()
    labels = np.zeros(len(X), dtype=int)
    for _ in range(iters):
        new = np.argmax(X @ C.T, axis=1)
        if np.array_equal(new, labels) and _:
            break
        labels = new
        for c in range(k):
            m = labels == c
            if m.any():
                v = X[m].mean(axis=0); C[c] = v / (np.linalg.norm(v) + 1e-9)
    return labels

def kmeans_labels(X, k, seed=0):
    if HAVE_SKLEARN:
        return KMeans(n_clusters=k, n_init=4, random_state=seed).fit(X).labels_
    return _kmeans_np(X, k, seed=seed)

def cluster_embeddings(paths, embs, k=None, zscore=True):
    """! @brief KMeans over a list of embeddings. Returns {rel_path: cluster_id} and k."""
    X = normalize_matrix(np.vstack(embs), zscore=zscore)
    n = len(paths)
    if k is None:
        k = max(2, min(40, int(round(np.sqrt(n / 2)))))
    k = min(k, n)
    labels = kmeans_labels(X, k)
    return {p: int(c) for p, c in zip(paths, labels)}, k

# -- similarity / shuffle --------------------------------------------------------
def shuffle_by(seed_vecs, all_paths, all_embs, temperature=0.25, limit=500, zscore=True):
    """! @brief Order tracks by similarity to the seed centroid, with controlled noise.

    seed_vecs : list of embeddings defining the seed (one song, or every song by
                an artist). Their mean is the centroid.
    Returns rel_paths ordered most->least similar, jittered so repeated presses
    give a fresh-but-coherent playlist.
    """
    if not all_embs:
        return []
    M = normalize_matrix(np.vstack(all_embs), zscore=zscore)
    centroid = normalize_matrix(np.vstack(seed_vecs), zscore=zscore).mean(axis=0)
    centroid = centroid / (np.linalg.norm(centroid) + 1e-9)
    sims = M @ centroid                      # cosine, already row-normalised
    # add gaussian jitter scaled by temperature so the order is a playlist
    noise = np.random.normal(0, temperature, size=sims.shape)
    score = sims + noise
    order = np.argsort(-score)
    return [all_paths[i] for i in order[:limit]]
# -- radio: one route through the whole library ---------------------------------
def _nn_tour(X, start=0):
    """! @brief Greedy nearest-unvisited tour over rows of X (cosine). O(n^2) time, O(n)
    memory. Returns index order."""
    n = len(X)
    visited = np.zeros(n, dtype=bool)
    order = [start]; visited[start] = True
    cur = start
    for _ in range(n - 1):
        sims = X @ X[cur]
        sims[visited] = -np.inf
        cur = int(np.argmax(sims)); visited[cur] = True
        order.append(cur)
    return order

def _two_opt(X, order, rounds=3):
    """! @brief Cheap 2-opt on a short tour (cluster centroids): uncross edges."""
    D = 1.0 - X @ X.T
    o = list(order); n = len(o)
    if n < 4:
        return o
    for _ in range(rounds):
        improved = False
        for i in range(1, n - 2):
            for j in range(i + 1, n - 1):
                a, b, c, d = o[i - 1], o[i], o[j], o[j + 1]
                if D[a, c] + D[b, d] < D[a, b] + D[c, d] - 1e-9:
                    o[i:j + 1] = o[i:j + 1][::-1]; improved = True
        if not improved:
            break
    return o

def route_playlist(paths, embs, start_vec=None, zscore=True, seed=None):
    """! @brief Every track once, ordered as one smooth walk through embedding space:
    rock -> blues -> jazz -> classical, each step to a near neighbour.

    Cluster (k ~ sqrt(n/2)), tour the centroids (greedy + 2-opt), then walk each
    cluster greedily from the member nearest the previous cluster's last
    track. `start_vec` picks the first track (the one nearest it), so a new
    round can begin where the previous one ended; otherwise a random track.
    """
    n = len(paths)
    if n == 0:
        return []
    if n <= 3:
        return list(paths)
    X = normalize_matrix(np.vstack(embs), zscore=zscore)
    rng = np.random.default_rng(seed)
    if start_vec is not None and np.asarray(start_vec).size == X.shape[1]:
        q = np.asarray(start_vec, np.float32); q = q / (np.linalg.norm(q) + 1e-9)
        first = int(np.argmax(X @ q))
    else:
        first = int(rng.integers(n))
    k = max(2, min(60, int(round(np.sqrt(n / 2)))))
    labels = kmeans_labels(X, min(k, n), seed=int(rng.integers(1 << 30)))
    members = {c: np.flatnonzero(labels == c) for c in np.unique(labels)}
    cids = sorted(members)
    C = np.vstack([X[members[c]].mean(axis=0) for c in cids])
    C = C / (np.linalg.norm(C, axis=1, keepdims=True) + 1e-9)
    c_start = cids.index(int(labels[first]))
    c_order = _two_opt(C, _nn_tour(C, start=c_start))
    # rotate so the tour starts at the cluster holding `first`
    c_order = c_order[c_order.index(c_start):] + c_order[:c_order.index(c_start)]
    out = []
    prev = X[first]; entry = first
    for ci in c_order:
        idx = members[cids[ci]]
        Xi = X[idx]
        if entry is not None and entry in set(idx.tolist()):
            s0 = int(np.flatnonzero(idx == entry)[0])
        else:
            s0 = int(np.argmax(Xi @ prev))
        local = _nn_tour(Xi, start=s0) if len(idx) > 1 else [0]
        out.extend(int(idx[i]) for i in local)
        prev = X[out[-1]]; entry = None
    return [paths[i] for i in out]

# -- radio: one round as a chain of good joins --------------------------------------
## @brief Tracks per cluster of the broad tour: large enough that the joins (chosen inside
## a cluster) have real choice, small enough that a round still moves across the library.
ROUTE_CLUSTER_SIZE = 250

## @brief How much a step weighs the join (this track's outro -> the next one's intro)
## against the two tracks' overall sound (middles): the join is what is heard.
JOIN_WEIGHT = 0.7


def route_transitions(paths, middles, intros=None, outros=None, start_vec=None, zscore=True,
                      seed=None, join_weight=JOIN_WEIGHT):
    """! @brief Every track once, ordered so each one leads into the next: the cost of
    playing B after A is mostly how far A's ending (outro) is from B's opening (intro),
    and partly how far apart the two sound overall (middles), so the round still moves
    through the library in broad strokes rather than hopping between styles.

    Clusters of the middles (~ROUTE_CLUSTER_SIZE tracks each) are toured as in
    route_playlist (the broad strokes); inside a cluster the next track is the cheapest
    join from the current one (greedy: O(size^2) per cluster), and each cluster is
    entered at the cheapest join from the track before it. `start_vec` (the last round's
    final outro) picks the first track by its intro. A track without segment vectors
    stands in with its middle for both ends.
    """
    n = len(paths)
    if n == 0:
        return []
    if n <= 2:
        return list(paths)
    intros = [m if v is None else v for v, m in zip(intros or [None] * n, middles)]
    outros = [m if v is None else v for v, m in zip(outros or [None] * n, middles)]
    # one normalisation for all three, so they are comparable to one another
    X = normalize_matrix(np.vstack(list(middles) + intros + outros), zscore=zscore)
    M, I, O = X[:n], X[n:2 * n], X[2 * n:]
    rng = np.random.default_rng(seed)
    w = float(join_weight)

    def cost_from(a, cand):
        """Step costs from track a to each of `cand` (indices)."""
        return w * (1.0 - I[cand] @ O[a]) + (1.0 - w) * (1.0 - M[cand] @ M[a])

    if start_vec is not None and np.asarray(start_vec).size == X.shape[1]:
        q = np.asarray(start_vec, np.float32)
        q = q / (np.linalg.norm(q) + 1e-9)
        first = int(np.argmax(I @ q))
    else:
        first = int(rng.integers(n))
    k = max(1, min(400, int(round(n / ROUTE_CLUSTER_SIZE))))
    # rough clusters are enough for the broad strokes: one quick numpy pass (sklearn's
    # several restarts cost ~10 s at 20k tracks for no audible gain)
    labels = _kmeans_np(M, k, iters=12, seed=int(rng.integers(1 << 30))) if k > 1 else np.zeros(n, int)
    members = {c: np.flatnonzero(labels == c) for c in np.unique(labels)}
    cids = sorted(members)
    c_start = cids.index(int(labels[first]))
    if len(cids) > 1:
        C = np.vstack([M[members[c]].mean(axis=0) for c in cids])
        C = C / (np.linalg.norm(C, axis=1, keepdims=True) + 1e-9)
        c_order = _two_opt(C, _nn_tour(C, start=c_start))
        c_order = c_order[c_order.index(c_start):] + c_order[:c_order.index(c_start)]
    else:
        c_order = [0]
    out, cur = [], None
    for ci in c_order:
        idx = members[cids[ci]]
        # every join inside the cluster at once (m x m), then a greedy walk over it
        Cm = w * (1.0 - O[idx] @ I[idx].T) + (1.0 - w) * (1.0 - M[idx] @ M[idx].T)
        np.fill_diagonal(Cm, np.inf)
        if cur is None:
            j = int(np.flatnonzero(idx == first)[0])
        else:
            j = int(np.argmin(cost_from(cur, idx)))
        used = np.zeros(len(idx), bool)
        while True:
            out.append(int(idx[j]))
            used[j] = True
            Cm[:, j] = np.inf                  # nothing joins into a played track again
            if used.all():
                break
            j = int(np.argmin(Cm[j]))
        cur = out[-1]
    return [paths[i] for i in out]


def join_costs(order_idx, middles, intros, outros, zscore=True, join_weight=JOIN_WEIGHT):
    """! @brief The step cost of each join in an order (for tests and the round's info)."""
    n = len(middles)
    X = normalize_matrix(np.vstack(list(middles) + list(intros) + list(outros)), zscore=zscore)
    M, I, O = X[:n], X[n:2 * n], X[2 * n:]
    w = float(join_weight)
    return [float(w * (1 - I[b] @ O[a]) + (1 - w) * (1 - M[b] @ M[a]))
            for a, b in zip(order_idx, order_idx[1:])]