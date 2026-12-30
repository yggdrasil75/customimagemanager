// music.js - the Music tab (module "music"). Talks to /api/music/*.
//
// Same layout as books and comics:
//   1. the left-pane browser (albums / artists / songs / genres / clusters,
//      search, sort, pager) in music_pane.html;
//   2. the player as a centre-pane media mode ('music', music_player.html):
//      cover, visualizer, scrub bar, transport, up-next;
//   3. the track's tags as a controls tab ('music', music_editor.html).
// It also renders audio tiles in the gallery (gallery.js asks
// window.musicGalleryTile / musicOpenFile) so a track is one more kind of
// thing in a folder, like a book.

/* ==========================================================================
 * STATE
 * ========================================================================== */

let musicCurrentView = 'albums';
/** @brief No drill-down filter: genre is one genre value, genre_path a place in the genre
 *  tree ("Rock|Hard Rock": the whole subtree, or with genre_exact just that genre). */
function _emptyCtx() { return { artist: '', album: '', genre: '', genre_path: '', genre_exact: '', cluster: '' }; }
let musicCtx = _emptyCtx();   // drill-down filters
let musicGenreParent = [];    // the genre tree level the Genres view shows
let musicPageNum = 0;
let musicTotal = 0;
let musicListSongs = [];      // the songs the list shows right now
let musicListLabel = '';      // non-browse list (similar / shuffled / radio): its label
let musicQueue = [];          // what the player plays (array of song dicts)
let musicQueueIdx = -1;
let musicQueueSource = '';
let musicRadio = false;       // radio: the library as one route through embedding space
let musicRadioInfo = null;
let musicRadioSeason = '';    // '' = the normal radio, else one season's own radio (its id)
let musicAutoSimilar = false; // when a track ends, pick the next by embedding similarity
let musicSimilarSeed = '';    // rel_path the current list is "similar to"
let musicRepeat = 'off';      // off | all | one
let musicShuffle = false;
let musicVideos = true;       // a track with a music video shows it in place of the visualizer
let _mpVideoOn = false;       // the player element is showing a video right now
let _musicSearchTimer = null;
let _musicEditSong = null;    // the song the Track tab shows
let _musicPrevFile = null;    // the image the player replaced in the centre
let _musicStatus = null;
let _musicPlaylist = null;    // the open playlist (Playlists view): {id, name, songs}

const MUSIC_PER_PAGE = 200;
const _musT = (k, p) => _t('music.ui.' + k, p);

// sort keys per view: [value, label]; the first is the view's default
const MUSIC_SORTS = {
  albums:   [['artist', _musT('sort.artist')], ['album', _musT('sort.album')], ['year', _musT('sort.year')], ['added', _musT('sort.added')],
             ['tracks', _musT('sort.tracks')], ['duration', _musT('sort.length')], ['genre', _musT('sort.genre')]],
  artists:  [['artist', _musT('sort.name')], ['tracks', _musT('sort.tracks')], ['albums', _musT('sort.albums')],
             ['added', _musT('sort.added')], ['duration', _musT('sort.length')]],
  songs:    [['default', _musT('sort.artist_album')], ['title', _musT('sort.title')], ['album', _musT('sort.album')], ['year', _musT('sort.year')],
             ['genre', _musT('sort.genre')], ['duration', _musT('sort.length')], ['added', _musT('sort.added')],
             ['bitrate', _musT('sort.bitrate')], ['size', _musT('sort.size')], ['path', _musT('sort.path')]],
  genres:   [['genre', _musT('sort.name')], ['tracks', _musT('sort.tracks')], ['albums', _musT('sort.albums')],
             ['added', _musT('sort.added')]],
  clusters: [['size', _musT('sort.size')], ['label', _musT('sort.name')]],
  playlists: [['name', _musT('sort.name')]],
};
const _musicSortState = {};   // view -> {key, desc}
(function () {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem('cim.music.sort') || '{}') || {}; } catch (e) {}
  for (const v in MUSIC_SORTS) {
    const s = saved[v] || {};
    const ok = MUSIC_SORTS[v].some(k => k[0] === s.key) || (v === 'songs' && s.key === 'track');
    _musicSortState[v] = { key: ok ? s.key : MUSIC_SORTS[v][0][0], desc: !!s.desc };
  }
})();
function _saveSort() { try { localStorage.setItem('cim.music.sort', JSON.stringify(_musicSortState)); } catch (e) {} }

// Centre-pane mode: the player replaces the image viewer and the Track tab
// shows (core registry in panes.js). The Track tab and Music left tab are
// declared in module.py.
if (window.registerMediaMode)
  registerMediaMode({ id: 'music', centreId: 'music_player' });   // lands on its declared 'music' tab

/* ==========================================================================
 * HELPERS
 * ========================================================================== */

function _mq(id) { return document.getElementById(id); }
function musicActive() { return typeof currentPane !== 'undefined' && currentPane === 'music'; }
function fmtDur(sec) {
  sec = Math.round(sec || 0);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
           : `${m}:${String(s).padStart(2, '0')}`;
}
function fmtLong(sec) {
  sec = Math.round(sec || 0);
  const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min`;
}
function esc(s) { return JSON.stringify(String(s ?? '')); }
function escHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function escAttr(s) { return escHtml(s); }
// a JS string literal safe inside a double-quoted HTML attribute
function jsArg(s) { return escHtml(JSON.stringify(String(s ?? ''))); }
function showToastM(msg) {
  if (typeof showToast === 'function') { showToast(msg); return; }
  const st = _mq('music_stat'); if (st) st.textContent = msg;
}
function musicCoverUrl(rel) { return rel ? '/api/music/cover/' + encodeURI(rel) : ''; }
function musicStreamUrl(rel) { return '/api/music/stream/' + encodeURI(rel); }
/** @brief The song a track is a version of (server song_key; else the track itself). */
function songKey(s) { return (s && (s.song_key || ('path:' + s.rel_path))) || ''; }
function songArtist(s) { return (s && (s.artist || s.albumartist)) || ''; }

/** @brief Deterministic gradient from a name, so a cover-less album / artist always
 *  gets the same tile (the books shelf does the same for spines). */
function musicTint(name) {
  let h = 0;
  for (const ch of String(name || '')) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return `linear-gradient(140deg,hsl(${h},38%,32%),hsl(${(h + 50) % 360},38%,16%))`;
}

/** @brief A cover box: the art when there is (or may be) some, over a tinted square
 *  with a glyph that shows when the art is missing or fails to load. */
function musicCoverBox(rel, name, glyph, rounded) {
  const r = rounded || 'rounded';
  const fb = `<div class="absolute inset-0 flex items-center justify-center text-2xl text-white/60"
                   style="background:${musicTint(name)}">${glyph || '♪'}</div>`;
  if (!rel) return `<div class="relative w-full h-full ${r} overflow-hidden">${fb}</div>`;
  return `<div class="relative w-full h-full ${r} overflow-hidden">${fb}
    <img src="${musicCoverUrl(rel)}" loading="lazy" alt="" class="absolute inset-0 w-full h-full object-cover"
         onerror="this.remove()"></div>`;
}

function _musicQs(extra) {
  const p = new URLSearchParams();
  for (const k of ['artist', 'album', 'genre', 'genre_path', 'genre_exact', 'cluster'])
    if (musicCtx[k] !== '' && musicCtx[k] != null) p.set(k, musicCtx[k]);
  const q = (_mq('music_search')?.value || '').trim();
  if (q) p.set('q', q);
  const s = _musicSortState[musicCurrentView];
  if (s) { p.set('sort', s.key); if (s.desc) p.set('dir', 'desc'); }
  Object.entries(extra || {}).forEach(([k, v]) => p.set(k, v));
  return p.toString();
}

async function _musicPost(url, body) {
  return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify(body || {}) })
    .then(r => r.json()).catch(() => ({ success: false, error: _t('errors.network_error') }));
}

/* ==========================================================================
 * STATUS + WORKERS
 * ========================================================================== */

async function musicRefreshStatus() {
  try {
    const d = await fetch('/api/music/status').then(r => r.json());
    if (!d.success) return;
    _musicStatus = d;
    const s = d.state;
    let txt = _musT('status.counts', { tracks: d.tracks, artists: d.artists, albums: d.albums }) +
              (d.hours ? ` | ${d.hours} h` : '');
    if (s.indexing) txt = _musT('status.scanning', { done: s.indexed, total: s.total });
    else if (s.embedding) txt = _musT('status.embedding', { done: s.emb_done, total: s.emb_total });
    else if (s.clustering) txt = _musT('status.clustering');
    const st = _mq('music_stat');
    if (st) {
      st.textContent = txt;
      st.title = _musT('status.title', { embedded: d.embedded, clusters: d.clusters }) +
                 (d.space ? `${d.space}${d.text_search ? _musT('status.sem_on') : ''}` : _musT('status.no_model'));
    }
    const inp = _mq('music_search');
    if (inp) inp.placeholder = d.text_search
      ? _musT('search_sem_placeholder')
      : _musT('search_placeholder');
    if (s.indexing || s.embedding || s.clustering) {
      setTimeout(musicRefreshStatus, 1500);
      if (musicActive() && !musicListLabel && s.indexing) musicReload(true);
    }
  } catch (e) { /* non-fatal */ }
}

async function musicReindex() {
  await _musicPost('/api/music/reindex');
  showToastM(_musT('toast.reindexing')); musicRefreshStatus();
}
async function musicEmbed() {
  const d = await _musicPost('/api/music/embed');
  if (!d.success) { showToastM(d.error || _musT('toast.embed_failed')); return; }
  showToastM(_musT('toast.embedding')); musicRefreshStatus();
}
async function musicCluster() {
  showToastM(_musT('status.clustering'));
  const d = await _musicPost('/api/music/cluster');
  if (d.success) {
    showToastM(_musT('toast.built_clusters', { k: d.k })); musicRefreshStatus();
    if (musicCurrentView === 'clusters') musicReload();
  } else showToastM(d.error || _musT('toast.cluster_failed'));
}

/* ==========================================================================
 * BROWSING
 * ========================================================================== */

function _setTab(view) {
  ['albums', 'artists', 'songs', 'genres', 'clusters', 'playlists'].forEach(v => {
    const b = _mq('mtab_' + v);
    if (b) b.className = 'px-3 py-1 ' + (v === view ? 'bg-blue-600' : 'bg-gray-700 hover:bg-gray-600');
  });
}

function _syncSortUi() {
  const sel = _mq('music_sort'), dir = _mq('music_sort_dir');
  const opts = MUSIC_SORTS[musicCurrentView] || [];
  const st = _musicSortState[musicCurrentView] || { key: '', desc: false };
  if (sel) {
    sel.innerHTML = opts.map(([v, l]) => `<option value="${v}">${escHtml(l)}</option>`).join('') +
      (musicCurrentView === 'songs' ? `<option value="track">${escHtml(_musT('sort.track_number'))}</option>` : '');
    sel.value = st.key;
    sel.disabled = !!musicListLabel;
  }
  if (dir) {
    dir.innerHTML = st.desc ? '&#8595;' : '&#8593;';
    dir.title = st.desc ? _musT('sort.descending') : _musT('sort.ascending');
    dir.disabled = !!musicListLabel;
  }
}

/** @brief Switch the list's view. Drill-down filters stay (they narrow every view)
 *  until cleared from the filter chips; a special list (similar / radio) ends. */
function musicView(view) {
  if (view !== 'playlists' || musicCurrentView !== 'playlists') _musicPlaylist = null;
  musicCurrentView = view;
  musicPageNum = 0;
  musicListLabel = ''; musicSimilarSeed = '';
  _setTab(view);
  _syncSortUi();
  musicReload();
}

function musicSortChanged() {
  const sel = _mq('music_sort');
  _musicSortState[musicCurrentView].key = sel.value;
  _saveSort(); musicPageNum = 0; musicReload();
}
function musicToggleDir() {
  const st = _musicSortState[musicCurrentView];
  st.desc = !st.desc; _saveSort(); _syncSortUi(); musicPageNum = 0; musicReload();
}
/** @brief Column-header sort in the songs table: the same key flips the direction. */
function musicSortBy(key) {
  const st = _musicSortState.songs;
  if (st.key === key) st.desc = !st.desc; else { st.key = key; st.desc = false; }
  _saveSort();
  if (musicCurrentView !== 'songs') { musicView('songs'); return; }
  _syncSortUi(); musicPageNum = 0; musicReload();
}

function musicSearchDebounced() {
  clearTimeout(_musicSearchTimer);
  _musicSearchTimer = setTimeout(() => {
    musicPageNum = 0;
    musicListLabel = ''; musicSimilarSeed = '';
    const q = (_mq('music_search')?.value || '').trim();
    // semantic search answers with tracks; plain text filters the view you're on
    if ((/^sem:/i.test(q) || q.startsWith('~')) && musicCurrentView !== 'songs') { musicView('songs'); return; }
    _syncSortUi();
    musicReload();
  }, 250);
}

function musicPage(delta) {
  const max = Math.max(0, Math.ceil(musicTotal / MUSIC_PER_PAGE) - 1);
  musicPageNum = Math.min(max, Math.max(0, musicPageNum + delta));
  musicReload();
  const l = _mq('music_list'); if (l) l.scrollTop = 0;
}

/** @param quiet  refresh without the "Loading..." flash (background job polling) */
function musicReload(quiet) {
  _renderCrumbs();
  latestDrop('music_list');
  if (musicListLabel) { _renderSongList(_mq('music_list'), musicListSongs, musicListSongs.length); return; }
  const v = musicCurrentView;
  if (v === 'albums') return loadAlbums(quiet);
  if (v === 'artists') return loadArtists(quiet);
  if (v === 'genres') return loadGenres(quiet);
  if (v === 'clusters') return loadClusters(quiet);
  if (v === 'playlists') return loadPlaylists(quiet);
  return loadSongs(quiet);
}
function refreshCurrentView() { musicReload(true); }

function _loading(el, quiet) {
  if (!quiet && el) el.innerHTML = `<div class="text-gray-500 text-sm p-1">${escHtml(_t('common.loading'))}</div>`;
}
function _pager(show) {
  const pager = _mq('music_pager'); if (!pager) return;
  const pages = Math.ceil(musicTotal / MUSIC_PER_PAGE);
  pager.classList.toggle('hidden', !show || pages <= 1);
  const lbl = _mq('music_page_label');
  if (lbl) lbl.textContent = _musT('page_label', { page: musicPageNum + 1, pages: Math.max(1, pages), total: musicTotal });
}

function emptyMsg() {
  const anyFilter = musicCtx.artist || musicCtx.album || musicCtx.genre || musicCtx.genre_path ||
                    musicCtx.cluster !== '' ||
                    (_mq('music_search')?.value || '').trim();
  if (anyFilter)
    return `<div class="text-gray-500 text-sm p-1">${escHtml(_musT('empty.no_match'))} ` +
           `<button onclick="musicClearAll()" class="text-blue-400 hover:underline">${escHtml(_musT('empty.clear_filters'))}</button></div>`;
  return `<div class="text-gray-500 text-sm p-1 leading-relaxed">${escHtml(_musT('empty.no_music'))}<br><span class="text-gray-600">
    ${_musT('empty.no_music_hint')}</span></div>`;
}

// -- filters (chips) -----------------------------------------------------------
const _CTX_LABEL = { artist: _musT('sort.artist'), album: _musT('sort.album'), genre: _musT('sort.genre'),
                    genre_path: _musT('sort.genre'), cluster: _musT('ctx_cluster') };
/** @brief A genre tree path ("Rock|Hard Rock") as the chips and crumbs show it. */
function _genrePathLabel(path) { return String(path || '').split('|').join(' › '); }
let _clusterNames = {};
function _clusterName(c) { return _clusterNames[c] || _musT('cluster_n', { n: c }); }

function _renderCrumbs() {
  const el = _mq('music_crumbs'); if (!el) return;
  const chips = [];
  if (musicListLabel)
    chips.push(`<span class="px-2 py-0.5 rounded-full bg-indigo-800 text-indigo-100 flex items-center gap-1">
      ${escHtml(musicListLabel)}<button onclick="musicEndSpecial()" title="${escAttr(_musT('back_to_browsing'))}" class="hover:text-white">✕</button></span>`);
  for (const k of ['artist', 'album', 'genre', 'genre_path', 'cluster']) {
    const v = musicCtx[k];
    if (v === '' || v == null) continue;
    const shown = k === 'cluster' ? _clusterName(v)
      : k === 'genre_path' ? (musicCtx.genre_exact ? _musT('genre_only', { name: _genrePathLabel(v) }) : _genrePathLabel(v))
      : v;
    chips.push(`<span class="px-2 py-0.5 rounded-full bg-gray-700 text-gray-200 flex items-center gap-1">
      <span class="text-gray-400">${escHtml(_CTX_LABEL[k])}:</span> ${escHtml(shown)}
      <button onclick="musicClearCtx('${k}')" title="${escAttr(_musT('remove_filter'))}" class="text-gray-400 hover:text-white">✕</button></span>`);
  }
  const n = chips.length;
  if (n > 1) chips.push(`<button onclick="musicClearAll()" class="text-blue-400 hover:underline ml-1">${escHtml(_musT('clear_all'))}</button>`);
  el.classList.toggle('hidden', !n);
  el.classList.toggle('flex', !!n);
  el.innerHTML = chips.join('');
}

function musicClearCtx(k) {
  musicCtx[k] = '';
  if (k === 'genre_path') musicCtx.genre_exact = '';
  if (k === 'artist') musicCtx.album = '';       // an album is (album, artist)
  musicPageNum = 0;
  musicReload();
}
function musicClearAll() {
  musicCtx = _emptyCtx();
  const s = _mq('music_search'); if (s) s.value = '';
  musicListLabel = ''; musicSimilarSeed = '';
  musicPageNum = 0;
  _syncSortUi();
  musicReload();
}
function musicEndSpecial() {
  musicListLabel = ''; musicSimilarSeed = '';
  _syncSortUi(); musicReload();
}

/** @brief Narrow the browser to one artist / album / genre / cluster: an artist or
 *  genre opens its albums, an album or cluster its tracks. `extra`: more filters to set
 *  with it (genre_exact). */
function musicFilterBy(key, value, artist, extra) {
  if (value === '' || value == null) return;
  if (typeof setPane === 'function' && !musicActive()) setPane('music');
  musicListLabel = ''; musicSimilarSeed = '';
  const s = _mq('music_search'); if (s) s.value = '';
  musicCtx = _emptyCtx();
  musicCtx[key] = String(value);
  Object.assign(musicCtx, extra || {});
  if (key === 'album') { musicCtx.artist = artist || ''; musicView('songs'); }
  else if (key === 'cluster') musicView('songs');
  else musicView('albums');
  // the right panel edits what was picked (music_editors.js)
  if (window.musicEditorPick && (key === 'album' || key === 'artist')) musicEditorPick(key, String(value), artist);
}
function drillAlbum(album, artist) {
  musicCtx = Object.assign({}, musicCtx, { artist: artist, album: album });
  musicView('songs');
  if (window.musicEditorPick) musicEditorPick('album', album, artist);
}
function drillArtist(name) { musicFilterBy('artist', name); }
function drillCluster(cluster) { musicFilterBy('cluster', String(cluster)); }

// -- albums: cover grid ---------------------------------------------------------
async function loadAlbums(quiet) {
  const el = _mq('music_list'); _loading(el, quiet);
  const d = await latestJson('music_list', '/api/music/albums?' + _musicQs());
  if (d === undefined) return;
  if (!d || !d.success) { el.innerHTML = `<div class="text-red-400 p-1">${escHtml(_t('errors.failed'))}</div>`; return; }
  _pager(false);
  if (!d.albums.length) { el.innerHTML = emptyMsg(); return; }
  const tracks = d.albums.reduce((a, b) => a + b.tracks, 0);
  el.innerHTML = `<div class="text-[10px] text-gray-500 mb-2">${escHtml(_musT('albums_tracks', { albums: d.albums.length, tracks }))}</div>
    <div class="grid gap-3" style="grid-template-columns:repeat(auto-fill,minmax(120px,1fr))">
    ${d.albums.map(a => `
      <div class="cursor-pointer group" title="${escAttr(a.album)} - ${escAttr(a.artist)}"
           onclick="drillAlbum(${jsArg(a.album)},${jsArg(a.artist)})">
        <div class="relative aspect-square bg-gray-800 rounded overflow-hidden border border-gray-700
                    group-hover:border-blue-500 transition">
          ${musicCoverBox(a.cover_rel, a.album + a.artist, '💿')}
          <button onclick="event.stopPropagation();musicPlayAlbum(${jsArg(a.album)},${jsArg(a.artist)})"
            title="${escAttr(_musT('play_album'))}"
            class="absolute bottom-1 right-1 w-8 h-8 rounded-full bg-blue-600 hover:bg-blue-500 text-sm shadow
                   opacity-0 group-hover:opacity-100 transition">▶</button>
        </div>
        <div class="mt-1 text-[11px] text-gray-200 truncate">${escHtml(a.album)}</div>
        <div class="text-[10px] text-gray-500 truncate">${escHtml(a.artist)}</div>
        <div class="text-[9px] text-gray-600 truncate">${a.year ? escHtml(a.year) + ' | ' : ''}${escHtml(_musT('n_tracks', { n: a.tracks }))} | ${fmtLong(a.duration)}</div>
      </div>`).join('')}
    </div>`;
}
async function musicPlayAlbum(album, artist) {
  const p = new URLSearchParams({ album, artist, sort: 'track', per: 2000 });
  const d = await fetch('/api/music/songs?' + p).then(r => r.json()).catch(() => null);
  if (!d || !d.success || !d.songs.length) { showToastM(_musT('nothing_to_play')); return; }
  musicPlay(d.songs, 0, `${album} - ${artist}`);
}

// -- artists / genres: rows with a small cover ----------------------------------
function _groupRows(items, kind) {
  return items.map(a => {
    const sub = kind === 'genre'
      ? _musT('genre_sub', { artists: a.artists, albums: a.albums, tracks: a.tracks })
      : _musT('albums_tracks', { albums: a.albums, tracks: a.tracks }) + ` | ${fmtLong(a.duration)}`;
    return `
    <div onclick="musicFilterBy('${kind}', ${jsArg(a.name)})"
         class="group px-2 py-1.5 rounded hover:bg-gray-800 cursor-pointer flex items-center gap-3 border-b border-gray-800">
      <div class="w-10 h-10 flex-shrink-0">${musicCoverBox(a.cover_rel, a.name, kind === 'genre' ? '♫' : '♪',
                                                           kind === 'genre' ? 'rounded' : 'rounded-full')}</div>
      <div class="min-w-0 flex-1">
        <div class="text-sm truncate">${escHtml(a.name)}</div>
        <div class="text-[10px] text-gray-500 truncate">${escHtml(sub)}</div>
      </div>
      <button onclick="event.stopPropagation();musicPlayFiltered('${kind}', ${jsArg(a.name)}, true)"
        title="${escAttr(_musT('shuffle_all'))}" class="text-xs text-gray-400 hover:text-white opacity-0 group-hover:opacity-100 px-1">⇄</button>
      <button onclick="event.stopPropagation();musicPlayFiltered('${kind}', ${jsArg(a.name)})"
        title="${escAttr(_musT('play_all'))}" class="w-7 h-7 rounded-full bg-blue-600 hover:bg-blue-500 text-xs opacity-0 group-hover:opacity-100">▶</button>
    </div>`;
  }).join('');
}
async function loadArtists(quiet) {
  const el = _mq('music_list'); _loading(el, quiet);
  const d = await latestJson('music_list', '/api/music/artists?' + _musicQs());
  if (d === undefined) return;
  if (!d || !d.success) { el.innerHTML = `<div class="text-red-400 p-1">${escHtml(_t('errors.failed'))}</div>`; return; }
  _pager(false);
  el.innerHTML = d.artists.length
    ? `<div class="text-[10px] text-gray-500 mb-2">${escHtml(_musT('n_artists', { n: d.artists.length }))}</div>` + _groupRows(d.artists, 'artist')
    : emptyMsg();
}
/** @brief The Genres view: one level of the genre tree (musicGenreParent), a crumb trail
 *  back up. A genre with subgenres opens its level; one without, its albums. */
async function loadGenres(quiet) {
  const el = _mq('music_list'); _loading(el, quiet);
  const qs = _musicQs({ tree: 1, parent: musicGenreParent.join('|') });
  const d = await latestJson('music_list', '/api/music/genres?' + qs);
  if (d === undefined) return;
  if (!d || !d.success) { el.innerHTML = `<div class="text-red-400 p-1">${escHtml(_t('errors.failed'))}</div>`; return; }
  _pager(false);
  const crumbs = [`<button onclick="musicGenreUp(0)" class="hover:underline ${musicGenreParent.length ? 'text-blue-400' : 'text-gray-300'}">${escHtml(_musT('all_genres'))}</button>`]
    .concat(musicGenreParent.map((g, i) => i === musicGenreParent.length - 1
      ? `<span class="text-gray-300">${escHtml(g)}</span>`
      : `<button onclick="musicGenreUp(${i + 1})" class="text-blue-400 hover:underline">${escHtml(g)}</button>`));
  const head = `<div class="text-[11px] mb-1 flex flex-wrap items-center gap-1">${crumbs.join('<span class="text-gray-600">›</span>')}</div>`;
  el.innerHTML = head + (d.genres.length
    ? `<div class="text-[10px] text-gray-500 mb-2">${escHtml(_musT('n_genres', { n: d.genres.filter(g => !g.self).length }))}</div>` + _genreRows(d.genres)
    : emptyMsg());
}
/** @brief Back up the genre tree to its first `depth` levels (0: the top). */
function musicGenreUp(depth) {
  musicGenreParent = musicGenreParent.slice(0, depth);
  loadGenres();
}
/** @brief Open a genre tree row: into its subgenres, or its albums (with exact, the songs
 *  of that genre alone; with all, the albums of its whole subtree). */
function musicGenreOpen(path, hasChildren, exact, all) {
  if (hasChildren && !exact && !all) {
    musicGenreParent = String(path).split('|');
    loadGenres();
    return;
  }
  musicFilterBy('genre_path', path, '', exact ? { genre_exact: '1' } : null);
}
/** @brief The genre tree rows: a cover, the counts, open / all albums / shuffle / play. */
function _genreRows(items) {
  return items.map(a => {
    const name = a.self ? _musT('genre_only', { name: a.name }) : a.name;
    const path = a.path || a.name;
    const exact = a.self || a.name === '(none)';
    const open = a.name === '(none)' ? `musicFilterBy('genre', '(none)')`
      : `musicGenreOpen(${jsArg(path)}, ${!!a.has_children}, ${!!a.self})`;
    const play = (shuffle) => a.name === '(none)'
      ? `musicPlayFiltered('genre', '(none)'${shuffle ? ', true' : ''})`
      : `musicPlayGenrePath(${jsArg(path)}, ${!!exact}, ${!!shuffle})`;
    return `
    <div onclick="${open}"
         class="group px-2 py-1.5 rounded hover:bg-gray-800 cursor-pointer flex items-center gap-3 border-b border-gray-800">
      <div class="w-10 h-10 flex-shrink-0">${musicCoverBox(a.cover_rel, a.name, '♫', 'rounded')}</div>
      <div class="min-w-0 flex-1">
        <div class="text-sm truncate">${escHtml(name)}${a.has_children ? ' <span class="text-gray-500">›</span>' : ''}</div>
        <div class="text-[10px] text-gray-500 truncate">${escHtml(_musT('genre_sub', { artists: a.artists, albums: a.albums, tracks: a.tracks }))}</div>
      </div>
      ${a.has_children ? `<button onclick="event.stopPropagation();musicGenreOpen(${jsArg(path)}, true, false, true)"
        title="${escAttr(_musT('genre_all_albums', { name: a.name }))}" class="text-[10px] text-gray-400 hover:text-white opacity-0 group-hover:opacity-100 px-1">${escHtml(_musT('genre_all'))}</button>` : ''}
      <button onclick="event.stopPropagation();${play(true)}"
        title="${escAttr(_musT('shuffle_all'))}" class="text-xs text-gray-400 hover:text-white opacity-0 group-hover:opacity-100 px-1">⇄</button>
      <button onclick="event.stopPropagation();${play(false)}"
        title="${escAttr(_musT('play_all'))}" class="w-7 h-7 rounded-full bg-blue-600 hover:bg-blue-500 text-xs opacity-0 group-hover:opacity-100">▶</button>
    </div>`;
  }).join('');
}
/** @brief Queue every track under a genre tree path (exact: that genre alone). */
async function musicPlayGenrePath(path, exact, shuffle) {
  const p = new URLSearchParams(_musicQs({ per: 2000, page: 0 }));
  p.delete('genre'); p.delete('sort'); p.delete('dir');
  p.set('genre_path', path);
  if (exact) p.set('genre_exact', '1'); else p.delete('genre_exact');
  const d = await fetch('/api/music/songs?' + p).then(r => r.json()).catch(() => null);
  if (!d || !d.success || !d.songs.length) { showToastM(_musT('nothing_to_play')); return; }
  musicPlay(shuffle ? _shuffled(d.songs) : d.songs, 0, _genrePathLabel(path));
}
function _fillGenreList(genres) {
  const dl = _mq('music_genre_list');
  if (dl) dl.innerHTML = genres.filter(g => g.name !== '(none)')
    .map(g => `<option value="${escAttr(g.name)}">`).join('');
}
/** @brief Queue every track of an artist / genre / cluster (inside the other active filters). */
async function musicPlayFiltered(kind, value, shuffle) {
  const p = new URLSearchParams(_musicQs({ per: 2000, page: 0 }));
  p.set(kind, value); p.delete('sort'); p.delete('dir');
  if (kind === 'artist') p.delete('album');
  const d = await fetch('/api/music/songs?' + p).then(r => r.json()).catch(() => null);
  if (!d || !d.success || !d.songs.length) { showToastM(_musT('nothing_to_play')); return; }
  musicPlay(shuffle ? _shuffled(d.songs) : d.songs, 0, kind === 'cluster' ? _clusterName(value) : value);
}

// -- clusters ------------------------------------------------------------------
async function loadClusters(quiet) {
  const el = _mq('music_list'); _loading(el, quiet);
  const c = await latestJson('music_list', '/api/music/clusterlist');
  if (c === undefined) return;
  let clusters = (c && c.success) ? c.clusters : [];
  _pager(false);
  clusters.forEach(cl => { _clusterNames[cl.cluster] = cl.label || _musT('cluster_n', { n: cl.cluster }); });
  if (!clusters.length) {
    el.innerHTML = `<div class="text-gray-500 text-sm p-1">${_musT('empty.no_clusters')}</div>`;
    return;
  }
  const q = (_mq('music_search')?.value || '').trim().toLowerCase();
  if (q) clusters = clusters.filter(cl => String(cl.label || '').toLowerCase().includes(q));
  const st = _musicSortState.clusters;
  clusters = clusters.slice().sort((a, b) => st.key === 'label'
    ? String(a.label).localeCompare(String(b.label)) : a.size - b.size);
  if ((st.key === 'size') !== st.desc) clusters.reverse();   // size: biggest first unless flipped
  el.innerHTML = `<div class="text-[10px] text-gray-500 mb-2">${escHtml(_musT('n_clusters', { n: clusters.length }))}</div>` +
    clusters.map(cl => `
      <div onclick="musicFilterBy('cluster', '${cl.cluster}')"
           class="group px-2 py-1.5 rounded hover:bg-gray-800 cursor-pointer flex items-center gap-3 border-b border-gray-800">
        <div class="w-10 h-10 flex-shrink-0 rounded flex items-center justify-center text-white/70"
             style="background:${musicTint('c' + cl.cluster)}">◎</div>
        <div class="min-w-0 flex-1">
          <div class="text-sm truncate">${escHtml(cl.label || _musT('cluster_n', { n: cl.cluster }))}</div>
          <div class="text-[10px] text-gray-500">${escHtml(_musT('n_tracks', { n: cl.size }))}</div>
        </div>
        <button onclick="event.stopPropagation();musicPlayFiltered('cluster', '${cl.cluster}', true)"
          title="${escAttr(_musT('shuffle_cluster'))}" class="w-7 h-7 rounded-full bg-blue-600 hover:bg-blue-500 text-xs opacity-0 group-hover:opacity-100">▶</button>
      </div>`).join('');
}

// -- playlists: the account's own ordered lists (duplicates allowed) -------------------
async function loadPlaylists(quiet) {
  const el = _mq('music_list'); _loading(el, quiet);
  _pager(false);
  if (_musicPlaylist) return _openPlaylist(_musicPlaylist.id, quiet);
  const d = await latestJson('music_list', '/api/music/playlists');
  if (d === undefined) return;
  if (!d || !d.success) { el.innerHTML = `<div class="text-red-400 p-1">${escHtml(_t('errors.failed'))}</div>`; return; }
  const q = (_mq('music_search')?.value || '').trim().toLowerCase();
  const lists = d.playlists.filter(p => !q || p.name.toLowerCase().includes(q));
  const st = _musicSortState.playlists;
  if (st && st.desc) lists.reverse();
  el.innerHTML = `<div class="flex items-center gap-2 mb-2">
      <span class="text-[10px] text-gray-500">${escHtml(_musT('n_playlists', { n: lists.length }))}</span>
      <button onclick="musicNewPlaylist()" class="ml-auto text-[10px] bg-blue-600 hover:bg-blue-500 font-bold px-2 py-1 rounded">${escHtml(_musT('new_playlist'))}</button>
    </div>` + (lists.length ? lists.map(p => `
      <div onclick="_openPlaylist(${p.id})"
           class="group px-2 py-1.5 rounded hover:bg-gray-800 cursor-pointer flex items-center gap-3 border-b border-gray-800">
        <div class="w-10 h-10 flex-shrink-0 rounded flex items-center justify-center text-white/70"
             style="background:${musicTint('p' + p.name)}">☰</div>
        <div class="min-w-0 flex-1">
          <div class="text-sm truncate">${escHtml(p.name)}</div>
          <div class="text-[10px] text-gray-500">${escHtml(_musT('n_tracks', { n: p.count }))} | ${fmtLong(p.seconds)}</div>
        </div>
        <button onclick="event.stopPropagation();musicPlayPlaylist(${p.id})" title="${escAttr(_musT('play'))}"
          class="w-7 h-7 rounded-full bg-blue-600 hover:bg-blue-500 text-xs opacity-0 group-hover:opacity-100">▶</button>
      </div>`).join('')
      : `<div class="text-gray-500 text-sm p-1 leading-relaxed">${escHtml(_musT('empty.no_playlists'))}<br><span class="text-gray-600">
         ${_musT('empty.no_playlists_hint')}</span></div>`);
}

async function _fetchPlaylist(id) {
  const d = await fetch('/api/music/playlist?id=' + encodeURIComponent(id)).then(r => r.json()).catch(() => null);
  return d && d.success ? { id: d.playlist.id, name: d.playlist.name, songs: d.songs } : null;
}

async function _openPlaylist(id, quiet) {
  const el = _mq('music_list');
  if (!quiet) _loading(el);
  latestDrop('music_list');
  const seq = latestSeq('music_list');
  const pl = await _fetchPlaylist(id);
  if (seq !== latestSeq('music_list')) return;
  if (!pl) { _musicPlaylist = null; showToastM(_musT('playlist_not_found')); return loadPlaylists(); }
  _musicPlaylist = pl;
  musicListSongs = pl.songs;
  const playing = musicQueue[musicQueueIdx];
  const btn = 'text-xs text-gray-500 hover:text-white opacity-0 group-hover:opacity-100 px-1';
  el.innerHTML = `<div class="flex items-center gap-2 mb-2 flex-wrap">
      <button onclick="_musicPlaylist=null;loadPlaylists()" class="text-[11px] text-blue-400 hover:underline">‹ ${escHtml(_musT('playlists'))}</button>
      <span class="text-sm font-bold truncate">${escHtml(pl.name)}</span>
      <span class="text-[10px] text-gray-500">${escHtml(_musT('n_tracks', { n: pl.songs.length }))} | ${fmtLong(pl.songs.reduce((a, s) => a + (s.duration || 0), 0))}</span>
      <span class="ml-auto"></span>
      <button onclick="musicPlayPlaylist(${pl.id})" class="text-[10px] bg-blue-600 hover:bg-blue-500 font-bold px-2 py-1 rounded">▶ ${escHtml(_musT('play'))}</button>
      <button onclick="musicPlayPlaylist(${pl.id}, true)" class="text-[10px] bg-gray-700 hover:bg-gray-600 font-bold px-2 py-1 rounded">⇄ ${escHtml(_musT('shuffle'))}</button>
      <button onclick="musicRenamePlaylist()" class="text-[10px] bg-gray-700 hover:bg-gray-600 px-2 py-1 rounded">${escHtml(_t('common.rename'))}</button>
      <button onclick="musicDeletePlaylist()" class="text-[10px] bg-red-800 hover:bg-red-700 px-2 py-1 rounded">${escHtml(_t('common.delete'))}</button>
    </div>` + (pl.songs.length ? pl.songs.map((s, i) => {
      const cur = !!playing && playing.rel_path === s.rel_path;
      return `<div onclick="musicPlay(_musicPlaylist.songs.slice(), ${i}, ${jsArg(pl.name)})"
          class="group px-2 py-1 rounded hover:bg-gray-800 cursor-pointer flex items-center gap-2 border-b border-gray-800 text-sm ${cur ? 'bg-blue-900/40' : ''}">
        <span class="w-6 text-right text-gray-500 tabular-nums text-xs">${i + 1}</span>
        <div class="w-7 h-7 flex-shrink-0">${musicCoverBox(s.has_cover === false ? '' : s.rel_path, s.album + songArtist(s), '♪')}</div>
        <div class="min-w-0 flex-1">
          <div class="truncate ${cur ? 'text-blue-300' : ''}">${escHtml(s.title)}</div>
          <div class="text-[10px] text-gray-500 truncate">${escHtml([songArtist(s), s.album].filter(Boolean).join(' - '))}</div>
        </div>
        <span class="text-[10px] text-gray-500 tabular-nums">${fmtDur(s.duration)}</span>
        <button onclick="event.stopPropagation();musicMovePlaylistItem(${i}, -1)" title="${escAttr(_musT('move_up'))}" class="${btn}">↑</button>
        <button onclick="event.stopPropagation();musicMovePlaylistItem(${i}, 1)" title="${escAttr(_musT('move_down'))}" class="${btn}">↓</button>
        <button onclick="event.stopPropagation();musicMovePlaylistItem(${i}, 0)" title="${escAttr(_musT('remove_from_playlist'))}"
          class="text-xs text-gray-500 hover:text-red-400 opacity-0 group-hover:opacity-100 px-1">✕</button>
      </div>`;
    }).join('') : `<div class="text-gray-500 text-sm p-1">${_musT('empty.playlist')}</div>`);
}

async function _savePlaylist(body) {
  const d = await _musicPost('/api/music/playlists/save', body);
  if (!d.success) showToastM(d.error || _musT('save_playlist_failed'));
  return d.success ? d.id : null;
}

async function musicNewPlaylist(items) {
  const name = (prompt(_musT('prompt.new_playlist')) || '').trim();
  if (!name) return null;
  const id = await _savePlaylist({ name, items: items || [] });
  if (id != null && musicCurrentView === 'playlists' && !_musicPlaylist) loadPlaylists(true);
  return id;
}

/** @brief Append tracks to a playlist picked by name (a new name makes a new list). */
async function musicAddToPlaylist(rels) {
  const d = await fetch('/api/music/playlists').then(r => r.json()).catch(() => null);
  const lists = (d && d.success) ? d.playlists : [];
  const hint = lists.length ? '\n' + _musT('prompt.existing', { names: lists.map(p => p.name).join(', ') }) : '';
  const name = (prompt(_musT('prompt.add_to_playlist') + hint, lists[0] ? lists[0].name : '') || '').trim();
  if (!name) return;
  const hit = lists.find(p => p.name.toLowerCase() === name.toLowerCase());
  let items = rels.slice();
  if (hit) {
    const pl = await _fetchPlaylist(hit.id);
    if (!pl) { showToastM(_musT('playlist_not_found')); return; }
    items = pl.songs.map(s => s.rel_path).concat(rels);
  }
  const id = await _savePlaylist(hit ? { id: hit.id, name: hit.name, items } : { name, items });
  if (id == null) return;
  showToastM(_musT('added_to_playlist', { n: rels.length, name: hit ? hit.name : name }));
  if (musicCurrentView === 'playlists') musicReload(true);
}

function musicSaveQueueAsPlaylist() {
  if (!musicQueue.length) { showToastM(_musT('queue_empty')); return; }
  musicNewPlaylist(musicQueue.map(s => s.rel_path)).then(id => { if (id != null) showToastM(_musT('queue_saved')); });
}

async function musicPlayPlaylist(id, shuffle) {
  const pl = await _fetchPlaylist(id);
  if (!pl || !pl.songs.length) { showToastM(_musT('nothing_to_play')); return; }
  musicPlay(shuffle ? _shuffled(pl.songs) : pl.songs, 0, pl.name + (shuffle ? _musT('shuffled_suffix') : ''));
}

/** @brief Reorder (delta -1 / +1) or remove (delta 0) one item of the open playlist. */
async function musicMovePlaylistItem(i, delta) {
  const pl = _musicPlaylist; if (!pl) return;
  const items = pl.songs.map(s => s.rel_path);
  if (delta === 0) items.splice(i, 1);
  else {
    const j = i + delta;
    if (j < 0 || j >= items.length) return;
    [items[i], items[j]] = [items[j], items[i]];
  }
  if (await _savePlaylist({ id: pl.id, name: pl.name, items }) != null) _openPlaylist(pl.id, true);
}

async function musicRenamePlaylist() {
  const pl = _musicPlaylist; if (!pl) return;
  const name = (prompt(_musT('prompt.rename_playlist'), pl.name) || '').trim();
  if (!name || name === pl.name) return;
  if (await _savePlaylist({ id: pl.id, name }) != null) _openPlaylist(pl.id, true);
}

async function musicDeletePlaylist() {
  const pl = _musicPlaylist; if (!pl) return;
  if (!confirm(_musT('confirm_delete_playlist', { name: pl.name }))) return;
  const d = await _musicPost('/api/music/playlists/delete', { id: pl.id });
  if (!d.success) { showToastM(d.error || _t('errors.delete_failed')); return; }
  _musicPlaylist = null; loadPlaylists();
}

// -- songs: sortable table ---------------------------------------------------------
async function loadSongs(quiet) {
  const el = _mq('music_list'); _loading(el, quiet);
  const q = (_mq('music_search')?.value || '').trim();
  const d = await latestJson('music_list', '/api/music/songs?' + _musicQs({ page: musicPageNum, per: MUSIC_PER_PAGE }));
  if (d === undefined) return;
  if (!d) { el.innerHTML = `<div class="text-red-400 p-1">${escHtml(_t('errors.failed'))}</div>`; return; }
  if (!d.success) {
    el.innerHTML = `<div class="text-amber-400 text-sm p-1">${escHtml(d.error || _t('errors.failed'))}</div>`;
    _pager(false); return;
  }
  musicTotal = d.total;
  musicListSongs = d.songs;
  const semantic = d.mode === 'semantic';
  _renderSongList(el, d.songs, d.total, d.duration, semantic ? 'sem: ' + q.replace(/^(sem:|~)/i, '').trim() : '');
  _pager(!semantic);
}

function _sortHead(key, label, cls) {
  if (musicListLabel) return `<th class="${cls} px-2 py-1 font-normal">${label}</th>`;
  const st = _musicSortState.songs;
  const on = st.key === key;
  const arrow = on ? (st.desc ? ' ↓' : ' ↑') : '';
  return `<th class="${cls} px-2 py-1 font-normal cursor-pointer select-none hover:text-gray-200 ${on ? 'text-blue-400' : ''}"
              onclick="musicSortBy('${key}')">${label}${arrow}</th>`;
}

/** @brief The track table, shared by browsing and the special lists (similar,
 *  shuffled, radio). Clicking a row plays the list from there. */
function _renderSongList(el, songs, total, secs, semLabel) {
  if (!el) return;
  if (!songs.length) { el.innerHTML = emptyMsg(); return; }
  const inAlbum = !!musicCtx.album && !musicListLabel;
  const showScore = songs.some(s => s.score !== undefined);
  const playing = musicQueue[musicQueueIdx];
  const base = musicListLabel ? 0 : musicPageNum * MUSIC_PER_PAGE;
  const rows = songs.map((s, i) => {
    const cur = !!playing && playing.rel_path === s.rel_path;
    return `
    <tr data-rel="${escAttr(s.rel_path)}"
        class="music-row border-b border-gray-800 hover:bg-gray-800 cursor-pointer group ${cur ? 'bg-blue-900/40' : ''}"
        onclick="musicPlayList(${i})">
      <td class="px-2 py-1 text-gray-500 text-right tabular-nums">
        <span class="group-hover:hidden">${cur ? '<span class="text-blue-400">♪</span>' : (inAlbum ? (s.track || '') : i + 1 + base)}</span>
        <span class="hidden group-hover:inline text-blue-400">▶</span></td>
      <td class="px-2 py-1">
        <div class="flex items-center gap-2 min-w-0">
          ${inAlbum ? '' : `<div class="w-7 h-7 flex-shrink-0">${musicCoverBox(s.has_cover === false ? '' : s.rel_path, s.album + songArtist(s), '♪')}</div>`}
          <div class="min-w-0">
            <div class="truncate ${cur ? 'text-blue-300' : ''}">${escHtml(s.title)}${s.video}${s.has_emb ? '' :
              ` <span class="text-[9px] text-amber-500" title="${escAttr(_musT('no_embedding_yet'))}">●</span>`}</div>
            ${inAlbum ? '' : `<div class="text-[10px] text-gray-500 truncate">${escHtml(songArtist(s))}</div>`}
          </div>
        </div></td>
      <td class="px-2 py-1 text-gray-400 truncate">${inAlbum ? escHtml(songArtist(s)) : escHtml(s.album)}</td>
      <td class="px-2 py-1 text-gray-500 tabular-nums">${escHtml(String(s.year || '').slice(0, 4))}</td>
      <td class="px-2 py-1 text-gray-500 text-right tabular-nums">${fmtDur(s.duration)}</td>
      ${showScore ? `<td class="px-2 py-1 text-indigo-300 text-right tabular-nums">${s.score !== undefined ? s.score.toFixed(2) : ''}</td>` : ''}
      <td class="px-1 py-1 text-right whitespace-nowrap">
        <button onclick="event.stopPropagation();musicSimilarTo(${jsArg(s.rel_path)})" title="${escAttr(_musT('similar_tracks'))}"
          class="text-xs text-gray-500 hover:text-indigo-300 opacity-0 group-hover:opacity-100 px-1">≈</button><button
          onclick="event.stopPropagation();musicAddToPlaylist([${jsArg(s.rel_path)}])" title="${escAttr(_musT('add_to_playlist'))}"
          class="text-xs text-gray-500 hover:text-green-300 opacity-0 group-hover:opacity-100 px-1">+</button><button
          onclick="event.stopPropagation();openMusicEditor(${i})" title="${escAttr(_musT('edit_tags'))}"
          class="text-xs text-gray-500 hover:text-blue-300 opacity-0 group-hover:opacity-100 px-1">✎</button></td>
    </tr>`;
  }).join('');
  const sum = secs || songs.reduce((a, s) => a + (s.duration || 0), 0);
  el.innerHTML = `
    <div class="flex items-center gap-2 mb-2">
      <span class="text-[10px] text-gray-500">${semLabel ? escHtml(semLabel) + ' | ' : ''}${escHtml(_musT('n_tracks_s', { n: total }))} | ${fmtLong(sum)}</span>
      <button onclick="musicPlayList(0)" class="ml-auto text-[10px] bg-blue-600 hover:bg-blue-500 font-bold px-2 py-1 rounded">▶ ${escHtml(_musT('play'))}</button>
      <button onclick="musicPlayList(-1)" class="text-[10px] bg-gray-700 hover:bg-gray-600 font-bold px-2 py-1 rounded">⇄ ${escHtml(_musT('shuffle'))}</button>
    </div>
    <table class="w-full text-sm table-fixed">
      <colgroup><col style="width:2.5rem"><col><col style="width:30%"><col style="width:3rem"><col style="width:3.5rem">
        ${showScore ? '<col style="width:3rem">' : ''}<col style="width:4.5rem"></colgroup>
      <thead class="text-gray-500 text-[10px] uppercase tracking-wider"><tr>
        ${_sortHead(inAlbum ? 'track' : 'default', '#', 'text-right')}
        ${_sortHead('title', escHtml(_musT('sort.title')), 'text-left')}
        ${inAlbum ? _sortHead('default', escHtml(_musT('sort.artist')), 'text-left') : _sortHead('album', escHtml(_musT('sort.album')), 'text-left')}
        ${_sortHead('year', escHtml(_musT('sort.year')), 'text-left')}
        ${_sortHead('duration', escHtml(_musT('col.time')), 'text-right')}
        ${showScore ? `<th class="text-right px-2 font-normal">${escHtml(_musT('col.score'))}</th>` : ''}<th></th></tr>
      </thead><tbody>${rows}</tbody></table>`;
}

/** @brief Show a list that isn't a browse result (similar / shuffled / radio). */
function _showSpecial(songs, label) {
  if (typeof setPane === 'function' && !musicActive()) setPane('music');
  latestDrop('music_list');
  musicListLabel = label;
  musicListSongs = songs;
  musicCurrentView = 'songs'; _setTab('songs'); _syncSortUi();
  _pager(false);
  _renderCrumbs();
  _renderSongList(_mq('music_list'), songs, songs.length);
}

/** @brief Play the shown list from row i (-1 = shuffled). */
function musicPlayList(i) {
  if (!musicListSongs.length) return;
  if (i < 0) { musicPlay(_shuffled(musicListSongs), 0, (musicListLabel || _ctxLabel()) + _musT('shuffled_suffix')); return; }
  musicPlay(musicListSongs.slice(), i, musicListLabel || _ctxLabel());
}
function _ctxLabel() {
  return musicCtx.album || musicCtx.artist || musicCtx.genre ||
         (musicCtx.cluster !== '' ? _clusterName(musicCtx.cluster) : '') ||
         (_mq('music_search')?.value || '').trim() || _musT('library');
}
function _shuffled(list) {
  const a = list.slice();
  for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
  return _spreadVersions(a);
}
/** @brief Keep versions of one song (the same song on several albums) from playing
 *  within a few tracks of each other: a clashing track swaps with the nearest
 *  later one that doesn't clash. */
function _spreadVersions(a) {
  const w = Math.min(5, Math.max(1, Math.floor(a.length / 4)));
  const clashes = (i, k) => { for (let m = Math.max(0, i - w); m < i; m++) if (songKey(a[m]) === k) return true; return false; };
  for (let i = 1; i < a.length; i++) {
    if (!clashes(i, songKey(a[i]))) continue;
    for (let j = i + 1; j < a.length; j++)
      if (!clashes(i, songKey(a[j]))) { [a[i], a[j]] = [a[j], a[i]]; break; }
  }
  return a;
}

/** @brief Re-mark the playing row in whatever list is on screen. */
function _markPlayingRow() {
  if (!musicActive()) return;
  const el = _mq('music_list');
  if (el && el.querySelector('.music-row')) _renderSongList(el, musicListSongs,
    musicListLabel ? musicListSongs.length : musicTotal);
}

/* ==========================================================================
 * PLAYER (centre pane)
 * ========================================================================== */

function _audio() { return _mq('audio_el'); }

/** @brief Start playing `list` at index i and bring the player into the centre.
 *  @param ranOn  the music got here by itself (the last track ended), not by the user:
 *                what they have in the centre and in the editor stays. */
function musicPlay(list, i, source, ranOn) {
  if (!list || !list.length) return;
  i = Math.max(0, Math.min(list.length - 1, i || 0));
  musicQueue = list;
  musicQueueSource = source || '';
  if (musicShuffle && list.length > 1) {
    musicQueue = [list[i]].concat(_shuffled(list.filter((_, k) => k !== i)));
    i = 0;
  }
  if (!ranOn) musicShowPlayer();
  playFromQueue(i, ranOn);
}

function playFromQueue(i, ranOn) {
  const s = musicQueue[i];
  const a = _audio();
  if (!s || !a) return;
  musicQueueIdx = i;
  _visInit();
  _setSource(s);
  _showNowPlaying(s, ranOn);
  if (musicRadio) {
    _musicPost('/api/music/radio/played', { rel_path: s.rel_path });
    const row = _mq('music_radio_pos');
    if (row) row.textContent = `${i + 1}/${musicQueue.length}`;
  }
}

/** @brief Point the player at track `s`: its music video (through the gallery's
 *  CIMVideo, which serves the browser copy and shows its progress) when it has one
 *  and videos are on, else the audio stream with the visualizer. */
function _setSource(s, video) {
  const a = _audio();
  const v = video === undefined ? (musicVideos && window.CIMVideo ? s.video : null) : video;
  _mpVideoOn = !!v;
  _mq('mp_video_wrap')?.classList.toggle('hidden', !v);
  for (const id of ['mp_vis', 'mp_backdrop', 'mp_cover_layer', 'mp_title_layer'])
    _mq(id)?.classList.toggle('hidden', !!v);
  a.autoplay = true;                      // CIMVideo sets the source when the copy is ready
  if (v) { window.CIMVideo.load(a, v); return; }
  if (window.CIMVideo) window.CIMVideo.clear(a);
  a.src = musicStreamUrl(s.rel_path);
  a.play().catch(() => {});
}

function musicToggleVideos() {
  musicVideos = !musicVideos;
  try { localStorage.setItem('cim.music.videos', musicVideos ? '1' : '0'); } catch (e) {}
  _videosButton();
  const s = musicQueue[musicQueueIdx];
  if (s && s.video) { _setSource(s); _visStart(); }
}
function _videosButton() {
  const b = _mq('mp_videos_btn'); if (!b) return;
  b.classList.toggle('bg-indigo-700', musicVideos); b.classList.toggle('bg-gray-700', !musicVideos);
  b.title = musicVideos ? _musT('videos_on') : _musT('videos_off');
}

let _musicNowRel = null;      // the track the player last showed as playing
let _musicEditTouched = false;   // something was typed in the editor since a track was put in it
document.addEventListener('input', e => {
  if (e.target.closest && e.target.closest('#controls_pane')) _musicEditTouched = true;
}, true);
/** @brief Must the editor stay as it is when the next track starts by itself? Yes once
 *  something was typed in it, and while it shows anything but the track that was playing
 *  (another track, an album, another module's item): an edit belongs to the open item. */
function _musicEditorHeld() {
  if (!_musicEditSong) return false;
  return _musicEditTouched || _musicEditSong.rel_path !== _musicNowRel
    || (typeof _medView !== 'undefined' && _medView !== 'track')
    || !!document.querySelector('#editor_panel.editor-subject');
}

function _showNowPlaying(s, ranOn) {
  const artist = songArtist(s);
  const sub = [artist, s.album].filter(Boolean).join(' - ') || '-';
  const set = (id, t) => { const e = _mq(id); if (e) e.textContent = t; };
  set('mp_title', s.title || s.rel_path); set('mp_sub', sub);
  set('mp_title_h', s.title || s.rel_path);
  set('mp_sub_h', [sub, s.year ? String(s.year).slice(0, 4) : ''].filter(Boolean).join(' | '));
  set('music_np_chip_text', `${s.title || ''}${artist ? ' - ' + artist : ''}`);
  _mq('music_np_chip')?.classList.remove('hidden');
  // cover + blurred backdrop
  const img = _mq('mp_cover'), fb = _mq('mp_cover_fallback'), bd = _mq('mp_backdrop');
  if (fb) fb.style.background = musicTint(s.album + artist);
  if (bd) bd.style.backgroundImage = '';
  _visColor = null;
  if (img) {
    img.classList.add('hidden');
    if (s.has_cover !== false) {
      const url = musicCoverUrl(s.rel_path);
      img.onload = () => {
        img.classList.remove('hidden');
        if (bd) bd.style.backgroundImage = `url("${url}")`;
        _visPickColor(img);
      };
      img.onerror = () => { img.classList.add('hidden'); };
      img.src = url;
    } else img.removeAttribute('src');
  }
  _renderQueue();
  _markPlayingRow();
  if (!(ranOn && _musicEditorHeld())) fillMusicEditor(s);
  _musicNowRel = s.rel_path;
  _mediaSession(s);
}

/** @brief Show the player in the centre (the image it replaced comes back on Back). */
function musicShowPlayer() {
  if ((typeof mediaMode === 'undefined' || mediaMode === 'image') && !window.isAudioFile(window.currentFile))
    _musicPrevFile = window.currentFile || null;
  if (typeof setMediaMode === 'function') setMediaMode('music');
  if (!_musicEditSong && musicQueue[musicQueueIdx]) fillMusicEditor(musicQueue[musicQueueIdx]);
  else _musicOpenEdited();
  if (typeof _medTop === 'function') _medTop();     // an album or artist picked before
  _visResize();
  _visStart();
}

/** @brief Back to the image viewer; the music keeps playing (the chip in the Music
 *  tab or any track tile brings the player back). */
function closeMusicPlayer() {
  if (typeof setMediaMode === 'function') setMediaMode('image');
  const prev = _musicPrevFile; _musicPrevFile = null;
  if (prev && !window.isAudioFile(prev) && typeof selectFile === 'function') selectFile(prev);
  else if (window.isAudioFile(window.currentFile)) {
    window.currentFile = null;
    if (typeof refreshSelectionUI === 'function') refreshSelectionUI();
  }
}

function musicTogglePlay() {
  const a = _audio(); if (!a) return;
  if (!a.getAttribute('src')) { if (musicListSongs.length) musicPlayList(0); return; }
  if (a.paused) a.play().catch(() => {}); else a.pause();
}

function playNext(fromEnd) {
  const a = _audio();
  if (fromEnd === true && musicRepeat === 'one' && a) { a.currentTime = 0; a.play().catch(() => {}); return; }
  if (musicAutoSimilar) { playNextSimilar(fromEnd === true); return; }
  if (musicQueueIdx + 1 < musicQueue.length) { playFromQueue(musicQueueIdx + 1, fromEnd === true); return; }
  if (musicRadio) { radioNextRound(true, fromEnd === true); return; }
  if (musicRepeat !== 'off' && musicQueue.length) { playFromQueue(0, fromEnd === true); return; }
  if (fromEnd !== true) showToastM(_musT('end_of_queue'));
}
function playPrev() {
  const a = _audio();
  if (a && a.currentTime > 3) { a.currentTime = 0; return; }
  if (musicQueueIdx > 0) playFromQueue(musicQueueIdx - 1);
  else if (a) a.currentTime = 0;
}

function musicCycleRepeat() {
  musicRepeat = { off: 'all', all: 'one', one: 'off' }[musicRepeat];
  const b = _mq('mp_repeat');
  if (b) {
    b.title = _musT('repeat_' + musicRepeat);
    b.textContent = musicRepeat === 'one' ? '↻1' : '↻';
    b.classList.toggle('text-blue-400', musicRepeat !== 'off');
    b.classList.toggle('text-gray-400', musicRepeat === 'off');
  }
}
function musicToggleShuffle() {
  musicShuffle = !musicShuffle;
  const b = _mq('mp_shuffle');
  if (b) { b.classList.toggle('text-blue-400', musicShuffle); b.classList.toggle('text-gray-400', !musicShuffle); }
  // shuffle what's still to come; what already played stays where it is
  if (musicShuffle && musicQueue.length > 1 && musicQueueIdx >= 0) {
    musicQueue = musicQueue.slice(0, musicQueueIdx + 1).concat(_shuffled(musicQueue.slice(musicQueueIdx + 1)));
    _renderQueue();
  }
}

function musicSetVolume(v) {
  const a = _audio(); if (!a) return;
  a.volume = Math.max(0, Math.min(1, +v)); a.muted = false;
  try { localStorage.setItem('cim.music.volume', String(a.volume)); } catch (e) {}
  _syncVolumeUi();
}
function musicToggleMute() { const a = _audio(); if (a) { a.muted = !a.muted; _syncVolumeUi(); } }
function _syncVolumeUi() {
  const a = _audio(); if (!a) return;
  const m = _mq('mp_mute'), v = _mq('mp_volume');
  if (v) v.value = a.muted ? 0 : a.volume;
  if (m) m.textContent = (a.muted || a.volume === 0) ? '🔇' : a.volume < 0.5 ? '🔉' : '🔊';
}

// -- up next ------------------------------------------------------------------
function musicToggleQueue() {
  const q = _mq('mp_queue'); if (!q) return;
  q.classList.toggle('hidden');
  try { localStorage.setItem('cim.music.queue', q.classList.contains('hidden') ? '0' : '1'); } catch (e) {}
  _renderQueue(); _visResize();
}
function _renderQueue() {
  const lbl = _mq('mp_queue_label');
  if (lbl) lbl.textContent = musicQueue.length
    ? `${musicQueueIdx + 1} / ${musicQueue.length}${musicQueueSource ? ' | ' + musicQueueSource : ''}` : '';
  const cnt = _mq('mp_queue_count');
  if (cnt) cnt.textContent = musicQueue.length ? _musT('n_left', { n: Math.max(0, musicQueue.length - musicQueueIdx - 1) }) : '';
  const el = _mq('mp_queue_list');
  if (!el || _mq('mp_queue')?.classList.contains('hidden')) return;
  // a window around the current track keeps a 5000-track radio round cheap
  const from = Math.max(0, musicQueueIdx - 3), to = Math.min(musicQueue.length, musicQueueIdx + 200);
  el.innerHTML = musicQueue.slice(from, to).map((s, k) => {
    const i = from + k, cur = i === musicQueueIdx, past = i < musicQueueIdx;
    return `<div onclick="playFromQueue(${i})" ${cur ? 'id="mp_queue_cur"' : ''}
      class="flex items-center gap-2 px-2 py-1 cursor-pointer hover:bg-gray-800 ${cur ? 'bg-blue-900/40' : ''} ${past ? 'opacity-50' : ''}">
      <div class="w-8 h-8 flex-shrink-0">${musicCoverBox(s.has_cover === false ? '' : s.rel_path, s.album + songArtist(s), '♪')}</div>
      <div class="min-w-0 flex-1">
        <div class="truncate ${cur ? 'text-blue-300' : 'text-gray-200'}">${escHtml(s.title)}${s.video}</div>
        <div class="truncate text-[10px] text-gray-500">${escHtml(songArtist(s))}</div>
      </div>
      <button onclick="event.stopPropagation();musicAddToPlaylist([${jsArg(s.rel_path)}])" title="${escAttr(_musT('add_to_playlist'))}"
        class="text-gray-500 hover:text-green-300 px-1">+</button>
      <span class="text-[10px] text-gray-500 tabular-nums">${fmtDur(s.duration)}</span>
    </div>`;
  }).join('') + (to < musicQueue.length
    ? `<div class="px-2 py-1 text-[10px] text-gray-600">${escHtml(_musT('n_more', { n: musicQueue.length - to }))}</div>` : '');
  _mq('mp_queue_cur')?.scrollIntoView({ block: 'nearest' });
}

// -- scrub bar + audio events -------------------------------------------------------
function _scrubInit() {
  const bar = _mq('mp_scrub'), a = _audio();
  if (!bar || !a || bar._wired) return;
  bar._wired = true;
  let dragging = false;
  const frac = e => {
    const r = bar.getBoundingClientRect();
    return Math.max(0, Math.min(1, (e.clientX - r.left) / (r.width || 1)));
  };
  const show = f => {
    _mq('mp_played').style.width = (f * 100) + '%';
    _mq('mp_knob').style.left = (f * 100) + '%';
    _mq('mp_cur').textContent = fmtDur(f * (a.duration || 0));
  };
  bar.addEventListener('pointerdown', e => {
    if (!a.duration) return;
    dragging = true;
    try { bar.setPointerCapture(e.pointerId); } catch (_) {}
    show(frac(e));
  });
  bar.addEventListener('pointermove', e => { if (dragging) show(frac(e)); });
  bar.addEventListener('pointerup', e => {
    if (!dragging) return;
    dragging = false;
    if (a.duration) a.currentTime = frac(e) * a.duration;
  });
  bar.addEventListener('pointercancel', () => { dragging = false; });
  const tick = () => {
    if (dragging) return;
    const d = a.duration || 0, t = a.currentTime || 0;
    show(d ? t / d : 0);
    _mq('mp_dur').textContent = fmtDur(d);
    try {
      const b = a.buffered;
      _mq('mp_buffered').style.width = (d && b.length ? (b.end(b.length - 1) / d) * 100 : 0) + '%';
    } catch (e) {}
  };
  a.addEventListener('timeupdate', tick);
  a.addEventListener('durationchange', tick);
  a.addEventListener('progress', tick);
  a.addEventListener('ended', () => playNext(true));
  const playState = () => {
    const b = _mq('mp_play'); if (b) b.textContent = a.paused ? '▶' : '❚❚';
    const ic = _mq('music_np_chip_icon'); if (ic) ic.textContent = a.paused ? '❚❚' : '♪';
    if (!a.paused) _visStart();
    if ('mediaSession' in navigator) navigator.mediaSession.playbackState = a.paused ? 'paused' : 'playing';
  };
  a.addEventListener('play', playState);
  a.addEventListener('pause', playState);
  a.addEventListener('error', () => {
    if (!a.getAttribute('src')) return;
    const s = musicQueue[musicQueueIdx];
    if (_mpVideoOn && s && s.video !== s.rel_path) {
      // the track's video won't play: the track's own audio does
      showToastM(_musT('video_unavailable'));
      _setSource(s, null);
      return;
    }
    showToastM(_musT('cannot_play'));
    setTimeout(() => playNext(true), 800);
  });
  try { musicVideos = localStorage.getItem('cim.music.videos') !== '0'; } catch (e) {}
  _videosButton();
  a.addEventListener('dblclick', () => {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else if (_mpVideoOn && a.requestFullscreen) a.requestFullscreen().catch(() => {});
  });
  let vol = 1;
  try { const v = parseFloat(localStorage.getItem('cim.music.volume')); if (!isNaN(v)) vol = v; } catch (e) {}
  a.volume = Math.max(0, Math.min(1, vol)); _syncVolumeUi();
  try { if (localStorage.getItem('cim.music.queue') === '1') _mq('mp_queue')?.classList.remove('hidden'); } catch (e) {}
  try {
    const vm = localStorage.getItem('cim.music.vis');
    if (vm) { _visMode = vm; const s = _mq('mp_vis_mode'); if (s) s.value = vm; }
  } catch (e) {}
}

// -- keyboard (player in the centre, nothing typed into) -------------------------
document.addEventListener('keydown', e => {
  if (typeof mediaMode === 'undefined' || mediaMode !== 'music') return;
  const ae = document.activeElement;
  const t = ae && ae.tagName;
  if (t === 'INPUT' || t === 'TEXTAREA' || t === 'SELECT' || (ae && ae.isContentEditable)) return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const a = _audio(); if (!a) return;
  if (e.key === ' ' || e.key === 'k') { e.preventDefault(); musicTogglePlay(); }
  else if (e.key === 'ArrowRight' && e.shiftKey) { e.preventDefault(); playNext(); }
  else if (e.key === 'ArrowLeft' && e.shiftKey) { e.preventDefault(); playPrev(); }
  else if (e.key === 'ArrowRight') { e.preventDefault(); if (a.duration) a.currentTime = Math.min(a.duration, a.currentTime + 5); }
  else if (e.key === 'ArrowLeft') { e.preventDefault(); a.currentTime = Math.max(0, a.currentTime - 5); }
  else if (e.key === 'ArrowUp') { e.preventDefault(); musicSetVolume(a.volume + 0.05); }
  else if (e.key === 'ArrowDown') { e.preventDefault(); musicSetVolume(a.volume - 0.05); }
  else if (e.key === 'm') musicToggleMute();
});

// -- OS media keys / lock screen -------------------------------------------------
function _mediaSession(s) {
  if (!('mediaSession' in navigator) || typeof MediaMetadata === 'undefined') return;
  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: s.title || '', artist: songArtist(s), album: s.album || '',
      artwork: s.has_cover === false ? [] : [{ src: musicCoverUrl(s.rel_path) }],
    });
    if (!_mediaSession._wired) {
      _mediaSession._wired = true;
      const a = _audio();
      const h = {
        play: () => a.play().catch(() => {}), pause: () => a.pause(),
        previoustrack: () => playPrev(), nexttrack: () => playNext(),
        seekto: d => { if (d && d.seekTime != null) a.currentTime = d.seekTime; },
      };
      for (const k in h) { try { navigator.mediaSession.setActionHandler(k, h[k]); } catch (e) {} }
    }
  } catch (e) {}
}

/* ==========================================================================
 * VISUALIZER
 * ========================================================================== */

let _visCtx = null, _visAnalyser = null, _visData = null, _visWave = null;
let _visMode = 'bars', _visRaf = 0, _visColor = null;

/** @brief Wire the analyser on the first play (an AudioContext needs a user gesture).
 *  The element is routed through it for good, so this happens once. */
function _visInit() {
  _scrubInit();
  if (_visCtx) return;
  const AC = window.AudioContext || window.webkitAudioContext;
  const a = _audio();
  if (!AC || !a) return;
  try {
    _visCtx = new AC();
    const src = _visCtx.createMediaElementSource(a);
    _visAnalyser = _visCtx.createAnalyser();
    _visAnalyser.fftSize = 2048;
    _visAnalyser.smoothingTimeConstant = 0.8;
    src.connect(_visAnalyser);
    _visAnalyser.connect(_visCtx.destination);
    _visData = new Uint8Array(_visAnalyser.frequencyBinCount);
    _visWave = new Uint8Array(_visAnalyser.fftSize);
  } catch (e) { _visAnalyser = null; }
}

function musicSetVisMode(m) {
  _visMode = m;
  try { localStorage.setItem('cim.music.vis', m); } catch (e) {}
  const c = _mq('mp_vis');
  if (c) c.getContext('2d').clearRect(0, 0, c.width, c.height);
  if (m !== 'off') _visStart();
}

/** @brief Tint the visualizer from the cover: the hue of its average colour. */
function _visPickColor(img) {
  try {
    const c = document.createElement('canvas'); c.width = c.height = 8;
    const g = c.getContext('2d'); g.drawImage(img, 0, 0, 8, 8);
    const d = g.getImageData(0, 0, 8, 8).data;
    let r = 0, gg = 0, b = 0;
    for (let i = 0; i < d.length; i += 4) { r += d[i]; gg += d[i + 1]; b += d[i + 2]; }
    const n = d.length / 4; r /= n; gg /= n; b /= n;
    const mx = Math.max(r, gg, b), mn = Math.min(r, gg, b);
    if (mx - mn < 8) { _visColor = null; return; }     // greyscale cover: keep the accent
    let h;
    if (mx === r) h = ((gg - b) / (mx - mn)) % 6;
    else if (mx === gg) h = (b - r) / (mx - mn) + 2;
    else h = (r - gg) / (mx - mn) + 4;
    h = Math.round(h * 60); if (h < 0) h += 360;
    _visColor = h;
  } catch (e) { _visColor = null; }
}

function _visResize() {
  const c = _mq('mp_vis'); if (!c) return;
  const r = c.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
}
window.addEventListener('resize', () => {
  if (typeof mediaMode !== 'undefined' && mediaMode === 'music') _visResize();
});

/** @brief Run the draw loop while the player is on screen and audio plays; it stops
 *  by itself when paused or hidden. */
function _visStart() {
  if (_visCtx && _visCtx.state === 'suspended') _visCtx.resume().catch(() => {});
  if (_visRaf || _visMode === 'off' || !_visAnalyser || _mpVideoOn) return;
  const loop = () => {
    _visRaf = 0;
    const a = _audio();
    const showing = typeof mediaMode !== 'undefined' && mediaMode === 'music';
    if (!a || _visMode === 'off' || !showing || _mpVideoOn) return;
    _visDraw(a.paused);
    if (!a.paused) _visRaf = requestAnimationFrame(loop);
  };
  _visRaf = requestAnimationFrame(loop);
}

function _visDraw(paused) {
  const c = _mq('mp_vis'); if (!c) return;
  _visResize();
  const g = c.getContext('2d'), W = c.width, H = c.height;
  g.clearRect(0, 0, W, H);
  const hue = _visColor == null ? 215 : _visColor;
  const dpr = window.devicePixelRatio || 1;
  if (_visMode === 'wave') {
    _visAnalyser.getByteTimeDomainData(_visWave);
    g.lineWidth = 2 * dpr;
    g.strokeStyle = `hsla(${hue},85%,62%,0.85)`;
    g.shadowColor = `hsla(${hue},90%,60%,0.8)`; g.shadowBlur = 12 * dpr;
    g.beginPath();
    const n = _visWave.length, step = W / n;
    for (let i = 0; i < n; i++) {
      const y = H / 2 + ((_visWave[i] - 128) / 128) * (H * 0.35);
      if (i) g.lineTo(i * step, y); else g.moveTo(0, y);
    }
    g.stroke(); g.shadowBlur = 0;
  } else {
    _visAnalyser.getByteFrequencyData(_visData);
    // log-spaced bands, so the bass gets room instead of one bar
    const bands = _visMode === 'radial' ? 64 : Math.max(24, Math.min(128, Math.floor(W / (10 * dpr))));
    const nyq = _visData.length, vals = new Array(bands);
    for (let b = 0; b < bands; b++) {
      const lo = Math.floor(Math.pow(nyq, b / bands));
      const hi = Math.max(lo + 1, Math.floor(Math.pow(nyq, (b + 1) / bands)));
      let m = 0; for (let k = lo; k < hi && k < nyq; k++) m = Math.max(m, _visData[k]);
      vals[b] = m / 255;
    }
    if (_visMode === 'radial') {
      // a ring hugging the cover, mirrored left / right
      let cx = W / 2, cy = H / 2, r0 = Math.min(W, H) * 0.24;
      const cr = _mq('mp_cover_wrap')?.getBoundingClientRect(), vr = c.getBoundingClientRect();
      if (cr && cr.width) {
        cx = (cr.left - vr.left + cr.width / 2) * dpr;
        cy = (cr.top - vr.top + cr.height / 2) * dpr;
        r0 = (cr.width / 2) * Math.SQRT2 * dpr + 6 * dpr;        // clears the square's corners
      }
      const span = Math.max(20 * dpr, Math.min(cx, W - cx, cy, H - cy) - r0 - 4 * dpr);
      g.lineCap = 'round';
      g.lineWidth = Math.max(2, (Math.PI * r0 / bands) * 0.55);
      for (let b = 0; b < bands; b++) {
        const v = vals[b], off = (b / bands) * Math.PI;
        for (const ang of [-Math.PI / 2 + off, -Math.PI / 2 - off]) {
          const x0 = cx + Math.cos(ang) * r0, y0 = cy + Math.sin(ang) * r0;
          const r1 = r0 + 4 * dpr + v * span;
          g.strokeStyle = `hsla(${(hue + b * 1.5) % 360},85%,${45 + v * 25}%,${0.35 + v * 0.6})`;
          g.beginPath(); g.moveTo(x0, y0); g.lineTo(cx + Math.cos(ang) * r1, cy + Math.sin(ang) * r1); g.stroke();
        }
      }
    } else {
      // bars along the bottom, with a faint reflection
      const gap = 2 * dpr, bw = (W - gap * (bands - 1)) / bands, base = H * 0.78;
      for (let b = 0; b < bands; b++) {
        const v = vals[b], h = Math.max(2 * dpr, v * H * 0.55), x = b * (bw + gap);
        const grad = g.createLinearGradient(0, base - h, 0, base);
        grad.addColorStop(0, `hsla(${(hue + 40) % 360},90%,65%,${0.5 + v * 0.5})`);
        grad.addColorStop(1, `hsla(${hue},85%,45%,0.6)`);
        g.fillStyle = grad;
        g.fillRect(x, base - h, bw, h);
        g.fillStyle = `hsla(${hue},85%,45%,0.15)`;
        g.fillRect(x, base + gap, bw, h * 0.25);
      }
    }
  }
  if (paused) { g.fillStyle = 'rgba(0,0,0,0.35)'; g.fillRect(0, 0, W, H); }
}

/* ==========================================================================
 * RADIO / SIMILAR / SHUFFLE-BY
 * ========================================================================== */

/** @brief Play `list` in its own order whatever the shuffle toggle says (a radio
 *  round or a shuffle-by list is already an order). */
function _playOrdered(list, i, source, ranOn) {
  const keep = musicShuffle; musicShuffle = false;
  musicPlay(list, i, source, ranOn);
  musicShuffle = keep;
}

async function radioNextRound(autoplay, ranOn) {
  const d = await _musicPost('/api/music/radio/next', musicRadioSeason ? { season: musicRadioSeason } : {});
  if (!d.success) { showToastM(d.error || _musT('radio.failed')); musicRadio = false; _radioButton(); return; }
  musicRadio = true; musicAutoSimilar = false; musicRadioInfo = d.info; _autoSimilarButton();
  const inf = d.info;
  const label = (inf.season
      ? _musT('radio.season_label', { season: inf.season, round: inf.round, tracks: inf.tracks, hours: inf.hours })
      : _musT('radio.label', { round: inf.round, tracks: inf.tracks, hours: inf.hours })) +
    (inf.repeats ? ' | ' + _musT('radio.repeats', { n: inf.repeats }) : '') +
    (inf.seasonal_skipped ? ' | ' + _musT('radio.seasonal_out', { n: inf.seasonal_skipped }) : '') +
    (inf.rating_skipped ? ' | ' + _musT('radio.sat_out', { n: inf.rating_skipped }) : '') +
    (inf.versions_skipped ? ' | ' + _musT('radio.versions_held', { n: inf.versions_skipped }) : '');
  if (!ranOn || musicActive()) _showSpecial(d.songs, label);   // not over another tab by itself
  _radioButton();
  showToastM(_musT('radio.toast', { round: inf.round, tracks: inf.tracks, hours: inf.hours }) +
    (inf.playlist ? ' | ' + _musT('radio.saved_as', { name: inf.playlist.name }) : ''));
  if (inf.playlist && musicCurrentView === 'playlists' && !_musicPlaylist) loadPlaylists(true);
  if (autoplay !== false) _playOrdered(d.songs, 0, _musT('radio.round', { round: inf.round }), ranOn);
}
/** @brief Fill the radio picker: the normal radio, then each season (its song count,
 *  "in season" when today is in its range). */
async function musicRadioSeasons() {
  const sel = _mq('radio_season'); if (!sel) return;
  const d = await fetch('/api/music/radio/seasons').then(r => r.json()).catch(() => null);
  if (!d || !d.success) return;
  sel.innerHTML = '';
  const add = (v, txt) => { const o = document.createElement('option'); o.value = v; o.textContent = txt; sel.appendChild(o); };
  add('', _musT('radio.normal'));
  for (const s of d.seasons)
    add(s.id, _musT('radio.season_option', { name: s.name, n: s.songs }) + (s.on ? ' - ' + _musT('radio.season_on') : ''));
  sel.value = d.seasons.some(s => s.id === musicRadioSeason) ? musicRadioSeason : '';
  musicRadioSeason = sel.value;
}
/** @brief Pick which radio plays; a playing radio switches with its next round, now. */
function musicRadioSeasonPick(v) {
  musicRadioSeason = v || '';
  if (musicRadio) radioNextRound(true);
}
window.musicRadioSeasons = musicRadioSeasons;
window.musicRadioSeasonPick = musicRadioSeasonPick;

function toggleRadio() {
  if (musicRadio) {
    musicRadio = false; musicRadioInfo = null; _radioButton();
    showToastM(_musT('radio.off'));
    return;
  }
  radioNextRound(true);
}
function _radioButton() {
  for (const id of ['radio_btn', 'radio_btn_pane']) {
    const b = _mq(id); if (!b) continue;
    b.classList.toggle('bg-red-600', musicRadio); b.classList.toggle('bg-gray-700', !musicRadio);
    b.textContent = musicRadio ? _musT('radio.button') + ' ●' : _musT('radio.button');
  }
  _mq('mp_radio_badge')?.classList.toggle('hidden', !musicRadio);
  const pos = _mq('music_radio_pos');
  if (pos && !musicRadio) pos.textContent = '';
}

const _musicPlayed = new Set();   // songs (song keys) played under auto-similar, so none comes back

function toggleAutoSimilar() {
  musicAutoSimilar = !musicAutoSimilar;
  _musicPlayed.clear();
  _autoSimilarButton();
  showToastM(musicAutoSimilar ? _musT('auto_similar_on') : _musT('auto_similar_off'));
}
function _autoSimilarButton() {
  const b = _mq('auto_similar_btn');
  if (b) { b.classList.toggle('bg-indigo-600', musicAutoSimilar); b.classList.toggle('bg-gray-700', !musicAutoSimilar); }
}

async function fetchSimilar(rel, topK) {
  const d = await _musicPost('/api/music/similar', { rel_path: rel, top_k: topK || 60 });
  if (!d.success) { showToastM(d.error || _musT('similar_failed')); return null; }
  return d.songs;
}

async function playNextSimilar(ranOn) {
  const s = musicQueue[musicQueueIdx];
  if (!s) return;
  _musicPlayed.add(songKey(s));
  // the server leaves out other versions of this song; skip songs played so far too
  const songs = await fetchSimilar(s.rel_path, 30);
  if (!songs) return;
  const next = songs.find(x => !_musicPlayed.has(songKey(x))) || songs[0];
  if (!next) return;
  musicQueue = musicQueue.slice(0, musicQueueIdx + 1).concat([next]);
  playFromQueue(musicQueueIdx + 1, ranOn);
}

/** @brief Show the tracks nearest to `rel` as the list. */
function musicShowSimilar(rel, songs) {
  musicSimilarSeed = rel;
  _showSpecial(songs, _musT('similar_to', { name: rel.split('/').pop() }));
  showToastM(_musT('n_similar', { n: songs.length }));
}
window.musicShowSimilar = musicShowSimilar;
// the editor's Similar on an audio file (a declared button, on_done "show_files"):
// the tracks go to the music list rather than the gallery
document.addEventListener('cim:show-files', ev => {
  const { body, reply } = ev.detail || {};
  if (!reply || reply.kind !== 'audio' || !body || !body.filename) return;
  ev.preventDefault();
  musicShowSimilar(body.filename, reply.files || []);
});

async function musicSimilarTo(rel) {
  if (!rel) return;
  const songs = await fetchSimilar(rel);
  if (songs) musicShowSimilar(rel, songs);
}
function similarToCurrent() {
  const s = musicQueue[musicQueueIdx];
  if (!s) { showToastM(_musT('play_first')); return; }
  musicSimilarTo(s.rel_path);
}

async function shuffleByCurrent(kind) {
  const s = musicQueue[musicQueueIdx];
  if (!s) { showToastM(_musT('play_first')); return; }
  const seed = (kind === 'artist') ? (s.albumartist || s.artist || '(unknown)') : s.rel_path;
  const d = await _musicPost('/api/music/shuffle', { seed_type: kind, seed: seed });
  if (!d.success) { showToastM(d.error || _musT('shuffle_failed')); return; }
  const list = d.songs || d.playlist || [];
  const label = _musT('shuffled_by', { kind, name: kind === 'artist' ? seed : (s.title || seed) });
  _showSpecial(list, label);
  showToastM(_musT('shuffled_n_by', { n: list.length, kind }));
  _playOrdered(list, 0, label);
}

/* ==========================================================================
 * TRACK TAB (tag editor in the controls pane)
 * ========================================================================== */

function musicEditRel() { return _musicEditSong ? _musicEditSong.rel_path : ''; }
function musicEditField(k) {
  const inp = document.querySelector(`#music_detail [data-mk="${k}"]`);
  return inp ? inp.value.trim() : '';
}

/** @brief The Track tab's song is the open file while the player has the centre, so the
 *  editor's top (description, tags, albums, quality) shows it. Behind another viewer the
 *  music plays on without touching the file open there. */
function _musicOpenEdited() {
  if (!_musicEditSong || typeof mediaMode === 'undefined' || mediaMode !== 'music') return;
  if (window.currentFile === _musicEditSong.rel_path) return;
  window.currentFile = _musicEditSong.rel_path;
  if (typeof refreshSelectionUI === 'function') refreshSelectionUI();
}

let _genresLoaded = false;
function fillMusicEditor(s) {
  _musicEditSong = s || null;
  _musicEditTouched = false;
  _musicOpenEdited();
  _mq('music_detail_empty')?.classList.toggle('hidden', !!s);
  _mq('music_detail_body')?.classList.toggle('hidden', !s);
  _mq('music_detail_actions')?.classList.toggle('hidden', !s);
  if (!s) return;
  const set = (k, v) => {
    const inp = document.querySelector(`#music_detail [data-mk="${k}"]`);
    if (inp) inp.value = v == null ? '' : v;
  };
  for (const k of ['rel_path', 'title', 'artist', 'albumartist', 'album', 'track', 'disc',
                   'year', 'genre', 'composer', 'comment']) set(k, s[k]);
  _loadMusicTags(s.rel_path);
  const t = (id, v) => { const e = _mq(id); if (e) e.textContent = v; };
  t('mt_fmt', (s.rel_path.split('.').pop() || '').toUpperCase());
  t('mt_tech', [fmtDur(s.duration), s.samplerate ? `${(s.samplerate / 1000).toFixed(1)} kHz` : '',
                s.channels ? `${s.channels}ch` : '', s.bitrate ? `${Math.round(s.bitrate / 1000)} kbps` : '',
                s.size ? `${(s.size / 1048576).toFixed(1)} MB` : ''].filter(Boolean).join(' | '));
  const emb = _mq('mt_emb');
  if (emb) emb.innerHTML = s.has_emb
    ? `<span class="text-green-400">${escHtml(_musT('embedded'))}</span>` : `<span class="text-amber-500">${escHtml(_musT('no_embedding'))}</span>`;
  t('mt_path', s.rel_path);
  const mv = _mq('mt_video');
  if (mv) { mv.classList.toggle('hidden', !s.video || s.video === s.rel_path); mv.textContent = s.video ? s.video : ''; }
  t('mt_saved', '');
  const dl = _mq('music_download');
  if (dl) { dl.href = musicStreamUrl(s.rel_path); dl.setAttribute('download', s.rel_path.split('/').pop()); }
  if (!_genresLoaded) {
    _genresLoaded = true;
    fetch('/api/music/genres').then(r => r.json()).then(d => { if (d.success) _fillGenreList(d.genres); }).catch(() => {});
  }
  if (window.refreshControlButtons) refreshControlButtons();   // module buttons (metasrc lookup)
  if (window.musicLoadTrackIdentify) { musicEditorShow('track'); musicLoadTrackIdentify(s.rel_path); }
}

/** @brief A tag as the editor shows it: the tagging page script's form when it is loaded
 *  (general tags without "general:"), else the canonical text. */
function _musicTagText(t) {
  return window.CIMTagging && CIMTagging.display ? CIMTagging.display(t) : t;
}

/** @brief The track's tags from the tagging module into the editor's tag field; the field
 *  is hidden while tagging is off (or the user may not read tags). */
async function _loadMusicTags(rel) {
  const inp = document.querySelector('#music_detail [data-mk="tags"]');
  if (!inp) return;
  const row = inp.closest('label') || inp;
  inp.value = '';
  inp.dataset.loaded = '';
  let d = null;
  try {
    const r = await fetch('/api/tagging/file?filename=' + encodeURIComponent(rel));
    d = r.ok ? await r.json() : null;
  } catch (e) { d = null; }
  if (!_musicEditSong || _musicEditSong.rel_path !== rel) return;   // another track opened meanwhile
  const ok = !!(d && d.success);
  row.classList.toggle('hidden', !ok);
  if (!ok) return;
  inp.value = (d.tags || []).map(t => _musicTagText(t.tag)).join(', ');
  inp.disabled = !d.can_write;
  inp.dataset.loaded = '1';
}

/** @brief Edit a row's tags without playing it: the player comes to the centre so
 *  its Track tab is on screen, and the tab shows that row. */
function openMusicEditor(i) {
  const s = musicListSongs[i];
  if (!s) return;
  musicShowPlayer();
  fillMusicEditor(s);
  if (typeof setControlsTab === 'function') setControlsTab('music');
}
function closeMusicEditor() { fillMusicEditor(musicQueue[musicQueueIdx] || null); }

async function saveMusicMeta() {
  const s = _musicEditSong;
  if (!s) return;
  const payload = {};
  document.querySelectorAll('#music_detail [data-mk]').forEach(inp => {
    const k = inp.getAttribute('data-mk');
    let v = inp.value;
    if (k === 'tags') {
      // the tagging module's: sent only when it gave the field its tags
      if (!inp.dataset.loaded || inp.disabled) return;
      v = v.split(',').map(x => x.trim()).filter(Boolean);
    }
    else if (k === 'track' || k === 'disc') v = v === '' ? null : parseInt(v, 10);
    payload[k] = v;
  });
  const r = await _musicPost('/api/music/meta', payload);
  if (!r.success) { showToastM(r.error || _t('errors.save_failed')); return; }
  showToastM(r.tags_error ? r.tags_error : (r.file_written ? _musT('saved_file') : _musT('saved_index')));
  const saved = _mq('mt_saved'); if (saved) saved.textContent = _t('common.saved');
  delete payload.rel_path;
  delete payload.tags;                 // not a song field: the tagging module keeps them
  _loadMusicTags(s.rel_path);          // the saved tags as the tagging module now has them
  // the song may sit in the queue and the list as separate objects: update each
  for (const arr of [musicQueue, musicListSongs])
    arr.forEach(x => { if (x.rel_path === s.rel_path) Object.assign(x, payload); });
  Object.assign(s, payload);
  const cur = musicQueue[musicQueueIdx];
  if (cur && cur.rel_path === s.rel_path) _showNowPlaying(cur);
  if (musicActive() && !musicListLabel) musicReload(true);
}

/* ==========================================================================
 * GALLERY INTEGRATION
 * ========================================================================== */

const AUDIO_RE = /\.(mp3|flac|m4a|m4p|aac|ogg|oga|opus|wav|wma|aiff?)$/i;   // music_lib.MUSIC_EXTS less .mp4
window.isAudioFile = fn => AUDIO_RE.test(fn || '');

/** @brief A track tile for the gallery grid (gallery.js calls this for kind 'audio'):
 *  square, the cover over a tinted note, a ♪ badge with the length, the title. */
window.musicGalleryTile = function (item) {
  const div = document.createElement('div');
  div.className = 'gallery-item';
  div.dataset.kind = 'audio';
  div.dataset.filename = item.rel_path;
  div.title = `${item.title}${item.artist ? ' - ' + item.artist : ''}${item.album ? ' (' + item.album + ')' : ''}`;
  // the song's picture: its cover art, or a short waveform strip when it has none (the
  // tile takes its shape). Asked for even when the list knows of none: the server makes
  // it on first view for songs that were in the library before pictures. None: the note.
  const a = item.art;
  div.style.aspectRatio = a && a.w && a.h ? `${a.w}/${a.h}` : '1/1';
  const pic = musicArtUrl(item.rel_path);
  div.innerHTML = `
    <div class="absolute inset-0 flex flex-col items-center justify-center gap-1 p-2 text-center"
         style="background:${musicTint((item.album || '') + (item.artist || ''))}">
      <span class="text-3xl text-white/70">♪</span>
      ${a ? '' : `<span class="text-[10px] leading-tight text-white/80 break-words">${escHtml(item.title)}</span>`}
    </div>
    ${pic ? `<img alt="" src="${pic}" loading="lazy"
        class="absolute inset-0" onload="musicArtLoaded(this)" onerror="this.remove()">` : ''}
    <span class="comic-badge">♪ ${fmtDur(item.duration)}</span>
    <span class="label">${escHtml(item.title)}${item.artist ? ' - ' + escHtml(item.artist) : ''}</span>`;
  div.addEventListener('click', () => musicOpenFile(item.rel_path));
  return div;
};

/** @brief A song picture arrived: show it, and give its tile the picture's shape when the
 *  list did not know it (a picture made on this view). */
window.musicArtLoaded = function (img) {
  img.classList.add('loaded');
  const tile = img.closest('.gallery-item');
  if (tile && img.naturalWidth && img.naturalHeight)
    tile.style.aspectRatio = `${img.naturalWidth}/${img.naturalHeight}`;
};

/** @brief A song's gallery picture (/api/music/art: made on index, or on first view). */
function musicArtUrl(rel) {
  return '/api/music/art/' + encodeURI(rel) + (window.CIM_THUMB_V ? '?v=' + window.CIM_THUMB_V : '');
}

/** @brief Audio outside the music sections is listed as a file: its tile shows the
 *  song's picture (song_art, from this module's file enricher) at its own shape, or a
 *  note while it has none - never the core's thumbnail, which audio does not have. */
function musicSongTileHook(tile, item) {
  if (!item || item.kind !== 'image' || !window.isAudioFile(item.filename)) return;
  tile.dataset.kind = 'audio';           // the player queues the page's songs
  const a = item.song_art;
  if (a && a.w && a.h) {
    tile.style.aspectRatio = `${a.w}/${a.h}`;
    tile.dataset.src = musicArtUrl(item.filename);
    return;
  }
  // no picture known yet: the note, with the picture asked for over it (the server makes
  // it now for a song that was in the library before pictures; a 404 leaves the note)
  delete tile.dataset.src;
  tile.style.aspectRatio = '1/1';
  tile.querySelector('.skeleton')?.remove();
  tile.querySelector('img')?.remove();
  tile.insertAdjacentHTML('afterbegin', `<div class="absolute inset-0 flex items-center justify-center"
    style="background:${musicTint(item.filename)}"><span class="text-3xl text-white/70">♪</span></div>
    <img alt="" src="${musicArtUrl(item.filename)}" loading="lazy" class="absolute inset-0"
      onload="musicArtLoaded(this)" onerror="this.remove()">`);
}
if (typeof registerGalleryTileHook === 'function') registerGalleryTileHook(musicSongTileHook);

/** @brief Play a track from the gallery (or selectFile on an audio path). The queue
 *  is the tracks on the gallery page in grid order, so next / prev walk the folder. */
async function musicOpenFile(rel) {
  const tiles = [...document.querySelectorAll('#gallery_grid .gallery-item[data-kind="audio"]')]
    .map(el => el.dataset.filename);
  const want = tiles.includes(rel) ? tiles : [rel];
  let songs = [];
  const folder = rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : '';
  if (want.length > 1) {
    // one round trip for the page's tracks
    const p = new URLSearchParams({ per: 2000 });
    if (folder && want.every(x => x.startsWith(folder + '/'))) p.set('q', folder);
    const d = await fetch('/api/music/songs?' + p).then(r => r.json()).catch(() => null);
    const by = {};
    if (d && d.success) d.songs.forEach(s => { by[s.rel_path] = s; });
    // songs outside the music sections are no tracks of the library: asked one by one
    const loose = want.filter(x => !by[x]);
    if (loose.length && loose.length <= MUSIC_PER_PAGE) {
      const got = await Promise.all(loose.map(x =>
        fetch('/api/music/track?rel_path=' + encodeURIComponent(x)).then(r => r.json()).catch(() => null)));
      got.forEach(g => { if (g && g.success) by[g.song.rel_path] = g.song; });
    }
    songs = want.map(x => by[x]).filter(Boolean);
  }
  if (!songs.some(s => s.rel_path === rel)) {
    const d = await fetch('/api/music/track?rel_path=' + encodeURIComponent(rel)).then(r => r.json()).catch(() => null);
    if (!d || !d.success) { showToastM(_musT('cannot_open')); return; }
    songs = [d.song];
  }
  if ((typeof mediaMode === 'undefined' || mediaMode === 'image') && !window.isAudioFile(window.currentFile))
    _musicPrevFile = window.currentFile || null;
  window.currentFile = rel;
  if (typeof refreshSelectionUI === 'function') refreshSelectionUI();
  _playOrdered(songs, Math.max(0, songs.findIndex(s => s.rel_path === rel)), folder || _musT('gallery'));
}
window.musicOpenFile = musicOpenFile;

/* ==========================================================================
 * REGISTRATION
 * ========================================================================== */

(function () {
  function init() {
    _scrubInit();
    if (!window.registerLeftTab) return;
    registerLeftTab({
      id: 'music',
      onShow: () => {
        musicRefreshStatus(); musicRadioSeasons();
        _setTab(musicCurrentView); _syncSortUi();
        musicReload();
        // the player is the Music tab's centre, as the reader is the Books tab's
        musicShowPlayer();
      },
    });
  }
  if (document.readyState === 'loading') window.addEventListener('DOMContentLoaded', init);
  else init();
})();