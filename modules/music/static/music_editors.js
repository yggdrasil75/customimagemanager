// music_editors.js - the right panel's Album / Artist editors and the Track editor's
// identify section (module "music"). Talks to /api/music/editor/* and
// /api/music/identify. music.js shows the editor that matches what is picked in the
// Music tab: a track -> Track, an album -> Album, an artist -> Artist.

const _medT = (k, p) => _t('music.ui.editor.' + k, p);
let _medAlbum = null;      // {album, artist} the Album editor shows
let _medArtist = null;     // the artist name the Artist editor shows
let _medView = 'track';
let _medLoaded = {};       // {album, artist}: what those editors show, as the server sent it

/** @brief The element with an id. */
function _med(id) { return document.getElementById(id); }

/** @brief POST JSON (or a FormData) and read the reply; a failure becomes {success: false}. */
async function _medPost(url, body) {
  const opts = body instanceof FormData ? { method: 'POST', body }
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  try {
    const r = await fetch(url, opts);
    return await r.json();
  } catch (e) { return { success: false, error: String(e) }; }
}

/** @brief The album or artist the right panel shows goes in the editor's top (gallery.js
 *  showEditorSubject) with its description, the text file in its folder; on the Track tab
 *  the top is the track's. */
function _medTop() {
  if (typeof showEditorSubject !== 'function') return;
  const view = _medView, d = _medLoaded[view];
  const player = typeof mediaMode !== 'undefined' && mediaMode === 'music';
  if (!d || !(player || currentPane === 'music')) { clearEditorSubject('music'); return; }
  const album = view === 'album', f = d.fields || {}, of = album ? _medAlbum : { name: _medArtist };
  showEditorSubject({
    owner: 'music', pane: player ? null : 'music', gate: 'tab.music', kind: _medT('tab_' + view),
    title: album ? [f.album || of.album, f.albumartist || of.artist].filter(Boolean).join(' - ') : of.name,
    // without a folder of its own there is nowhere to keep a description
    fields: [{ key: 'description', label: _medT(album ? 'description' : 'bio'), value: d.description, rows: 4, save: !d.folder ? null : async text => {
      const r = await _medPost(`/api/music/editor/${view}/save`, Object.assign({}, of, { description: text }));
      if (!r.success) return false;
      d.description = text;
      const box = _medLoaded[view] === d && _med(album ? 'ma_desc' : 'mr_desc');
      if (box) box.value = text;
      return true;
    } }],
  });
}

/** @brief Show one of the three editors (track | album | artist) in the right panel. */
function musicEditorShow(view) {
  _medView = view;
  _med('music_detail')?.classList.toggle('hidden', view !== 'track');
  _med('music_album_editor')?.classList.toggle('hidden', view !== 'album');
  _med('music_artist_editor')?.classList.toggle('hidden', view !== 'artist');
  document.querySelectorAll('#music_editor_tabs [data-medit]').forEach(b => {
    const on = b.dataset.medit === view;
    b.classList.toggle('bg-gray-700', on);
    b.classList.toggle('bg-gray-800', !on);
  });
  _medTop();
}

/** @brief The Music tab picked an album or artist: its editor, in the right panel. */
function musicEditorPick(kind, value, artist) {
  if (kind === 'album') { musicLoadAlbumEditor(value, artist); musicEditorShow('album'); }
  else if (kind === 'artist') { musicLoadArtistEditor(value); musicEditorShow('artist'); }
  if (typeof setControlsTab === 'function') setControlsTab('music');
}

/* -- track: identify section ------------------------------------------------- */

/** @brief Fill the Track editor's identify section for a song. */
async function musicLoadTrackIdentify(rel) {
  const box = _med('mt_identify');
  if (!box) return;
  box.querySelectorAll('[data-mraw]').forEach(i => { i.value = ''; });
  _med('mt_credits').innerHTML = '';
  _med('mt_locked').textContent = '';
  _med('mt_id_src').textContent = '';
  if (!rel) return;
  const d = await fetch('/api/music/editor/track?rel_path=' + encodeURIComponent(rel))
    .then(r => r.json()).catch(() => null);
  if (!d || !d.success || musicEditRel() !== rel) return;
  const raw = d.raw || {}, locked = d.locked || [];
  box.querySelectorAll('[data-mraw]').forEach(i => {
    const v = raw[i.dataset.mraw];
    i.value = Array.isArray(v) ? v.join(', ') : (v || '');
  });
  _med('mt_lock_all').checked = !!d.lock_all;
  _med('mt_locked').textContent = locked.length ? _medT('locked', { fields: locked.join(', ') }) : '';
  const info = d.info || {};
  if (info.source) _med('mt_id_src').textContent = _medT('identified_by',
    { source: info.source, score: Math.round((info.score || 0) * 100) });
  const lines = [];
  const cr = info.credits || {};
  const names = l => (l || []).map(x => typeof x === 'string' ? x : `${x.name} (${x.role})`).join(', ');
  for (const k of ['composers', 'lyricists', 'writers', 'performers', 'producers'])
    if (cr[k] && cr[k].length) lines.push(`${_medT('credit_' + k)}: ${names(cr[k])}`);
  const rl = info.release || {};
  if (rl.labels) lines.push(`${_medT('label')}: ${rl.labels.join(', ')}${rl.catalog_numbers ? ' (' + rl.catalog_numbers.join(', ') + ')' : ''}`);
  if (rl.date) lines.push(`${_medT('release_date')}: ${rl.date}${rl.country ? ' (' + rl.country + ')' : ''}`);
  if (rl.original_date) lines.push(`${_medT('original_date')}: ${rl.original_date}`);
  _med('mt_credits').innerHTML = lines.map(l => `<span>${escHtml(l)}</span>`).join('');
}

/** @brief Save the identify section: the ids / label into the file, the lock flag. */
async function musicSaveTrackIdentify() {
  const rel = musicEditRel();
  if (!rel) return;
  const raw = {};
  document.querySelectorAll('#mt_identify [data-mraw]').forEach(i => { raw[i.dataset.mraw] = i.value.trim(); });
  const r = await _medPost('/api/music/editor/track/save',
    { rel_path: rel, raw, lock_all: _med('mt_lock_all').checked });
  showToastM(r.success ? r.message : (r.error || _t('errors.save_failed')));
  if (r.success) musicLoadTrackIdentify(rel);
}

/** @brief Run the identify pipeline on the song in the Track editor. */
async function musicReidentify() {
  const rel = musicEditRel();
  if (!rel) return;
  showToastM(_medT('identifying'));
  const r = await _medPost('/api/music/identify', { rel_paths: [rel] });
  if (!r.success) { showToastM(r.error || _t('errors.failed')); return; }
  const it = (r.items || [])[0] || {};
  showToastM(r.message + (it.log && it.log.length ? ' - ' + it.log.join('; ') : ''));
  if (it.rel_path && it.rel_path !== rel && _musicEditSong) _musicEditSong.rel_path = it.rel_path;
  musicLoadTrackIdentify(it.rel_path || rel);
  if (typeof musicReload === 'function') musicReload(true);
}

/* -- album ------------------------------------------------------------------- */

/** @brief The <select> of images a folder already holds, to pick as its cover / picture. */
function _medPickList(sel, images, label) {
  if (!sel) return;
  sel.innerHTML = `<option value="">${escHtml(label)}</option>` +
    (images || []).map(r => `<option value="${escAttr(r)}">${escHtml(r.split('/').pop())}</option>`).join('');
  sel.classList.toggle('hidden', !(images || []).length);
}

/** @brief Fill the Album editor for one album (as the Albums view groups it). */
async function musicLoadAlbumEditor(album, artist) {
  _medAlbum = { album, artist };
  _medLoaded.album = null;
  const p = new URLSearchParams({ album: album || '', artist: artist || '' });
  const d = await fetch('/api/music/editor/album?' + p).then(r => r.json()).catch(() => null);
  const ok = !!(d && d.success);
  if (!_medAlbum || _medAlbum.album !== album || _medAlbum.artist !== artist) return;   // another picked meanwhile
  _medLoaded.album = ok ? d : null;
  if (_medView === 'album') _medTop();
  _med('ma_empty')?.classList.toggle('hidden', ok);
  _med('ma_body')?.classList.toggle('hidden', !ok);
  if (!ok) return;
  const fields = d.fields || {};
  document.querySelectorAll('#music_album_editor [data-ma]').forEach(i => {
    const v = fields[i.dataset.ma];
    i.value = Array.isArray(v) ? v.join(', ') : (v || '');
  });
  if (!fields.tracktotal) _med('music_album_editor').querySelector('[data-ma="tracktotal"]').placeholder = d.track_count;
  if (!fields.disctotal) _med('music_album_editor').querySelector('[data-ma="disctotal"]').placeholder = d.disc_count;
  _med('ma_desc').value = d.description || '';
  _med('ma_counts').textContent = _medT('album_counts', { tracks: d.track_count, discs: d.disc_count });
  _med('ma_folder').textContent = d.folder || _medT('no_folder');
  _med('ma_rename_row').classList.toggle('hidden', !d.folder_is_album);
  _med('ma_rename').checked = false;
  const img = _med('ma_art');
  if (img) img.src = d.art_rel ? '/api/file/' + encodeURI(d.art_rel) + '?t=' + Date.now() : '';
  _medPickList(_med('ma_pick'), d.images, _medT('pick_image'));
}

/** @brief Save the Album editor onto every track of the album. */
async function musicSaveAlbum() {
  if (!_medAlbum) return;
  const fields = {};
  document.querySelectorAll('#music_album_editor [data-ma]').forEach(i => { fields[i.dataset.ma] = i.value.trim(); });
  const r = await _medPost('/api/music/editor/album/save', Object.assign({}, _medAlbum,
    { fields, description: _med('ma_desc').value, rename_folder: _med('ma_rename').checked }));
  if (!r.success) { showToastM(r.error || (r.errors || []).join('; ') || _t('errors.save_failed')); return; }
  showToastM(r.message + (r.errors && r.errors.length ? ' - ' + r.errors.join('; ') : ''));
  musicLoadAlbumEditor(r.album, r.artist);
  if (typeof musicReload === 'function') musicReload(true);
}

/** @brief Set the album's cover: {fetch: true} (Cover Art Archive) or {pick: rel}. */
async function musicAlbumCover(how) {
  if (!_medAlbum) return;
  const r = await _medPost('/api/music/editor/album/cover', Object.assign({}, _medAlbum, how));
  showToastM(r.success ? r.message : (r.error || _t('errors.failed')));
  if (r.success) musicLoadAlbumEditor(_medAlbum.album, _medAlbum.artist);
}

/** @brief Upload a picture as the album's cover. */
async function musicAlbumCoverUpload(input) {
  const f = input.files && input.files[0];
  if (!f || !_medAlbum) return;
  const fd = new FormData();
  fd.append('file', f);
  fd.append('album', _medAlbum.album || '');
  fd.append('artist', _medAlbum.artist || '');
  input.value = '';
  const r = await _medPost('/api/music/editor/album/cover', fd);
  showToastM(r.success ? r.message : (r.error || _t('errors.failed')));
  if (r.success) musicLoadAlbumEditor(_medAlbum.album, _medAlbum.artist);
}

/* -- artist ------------------------------------------------------------------ */

/** @brief Fill the Artist editor for one artist (as the Artists view groups it). */
async function musicLoadArtistEditor(name) {
  _medArtist = name;
  _medLoaded.artist = null;
  const d = await fetch('/api/music/editor/artist?name=' + encodeURIComponent(name || ''))
    .then(r => r.json()).catch(() => null);
  const ok = !!(d && d.success);
  if (_medArtist !== name) return;           // another picked meanwhile
  _medLoaded.artist = ok ? d : null;
  if (_medView === 'artist') _medTop();
  _med('mr_empty')?.classList.toggle('hidden', ok);
  _med('mr_body')?.classList.toggle('hidden', !ok);
  if (!ok) return;
  const fields = d.fields || {};
  document.querySelectorAll('#music_artist_editor [data-mr]').forEach(i => {
    const v = fields[i.dataset.mr];
    i.value = Array.isArray(v) ? v.join(', ') : (v || '');
  });
  _med('mr_desc').value = d.description || '';
  _med('mr_counts').textContent = _medT('artist_counts', { albums: d.albums, tracks: (d.tracks || []).length });
  _med('mr_folder').textContent = d.folder || _medT('no_folder');
  _med('mr_rename_row').classList.toggle('hidden', !d.folder_is_artist);
  _med('mr_rename').checked = false;
  const img = _med('mr_pic');
  if (img) img.src = d.picture_rel ? '/api/file/' + encodeURI(d.picture_rel) + '?t=' + Date.now() : '';
  _medPickList(_med('mr_pick'), d.images, _medT('pick_image'));
}

/** @brief Save the Artist editor onto every track of the artist. */
async function musicSaveArtist() {
  if (_medArtist == null) return;
  const fields = {};
  document.querySelectorAll('#music_artist_editor [data-mr]').forEach(i => { fields[i.dataset.mr] = i.value.trim(); });
  const r = await _medPost('/api/music/editor/artist/save',
    { name: _medArtist, fields, description: _med('mr_desc').value, rename_folder: _med('mr_rename').checked });
  if (!r.success) { showToastM(r.error || (r.errors || []).join('; ') || _t('errors.save_failed')); return; }
  showToastM(r.message + (r.errors && r.errors.length ? ' - ' + r.errors.join('; ') : ''));
  musicLoadArtistEditor(r.name);
  if (typeof musicReload === 'function') musicReload(true);
}

/** @brief Set the artist's picture: {fetch: true} (Wikidata) or {pick: rel}. */
async function musicArtistPicture(how) {
  if (_medArtist == null) return;
  const r = await _medPost('/api/music/editor/artist/picture', Object.assign({ name: _medArtist }, how));
  showToastM(r.success ? r.message : (r.error || _t('errors.failed')));
  if (r.success) musicLoadArtistEditor(_medArtist);
}

/** @brief Upload a picture as the artist's. */
async function musicArtistPictureUpload(input) {
  const f = input.files && input.files[0];
  if (!f || _medArtist == null) return;
  const fd = new FormData();
  fd.append('file', f);
  fd.append('name', _medArtist);
  input.value = '';
  const r = await _medPost('/api/music/editor/artist/picture', fd);
  showToastM(r.success ? r.message : (r.error || _t('errors.failed')));
  if (r.success) musicLoadArtistEditor(_medArtist);
}
