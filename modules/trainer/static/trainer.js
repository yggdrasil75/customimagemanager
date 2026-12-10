/* trainer.js - the Trainer tab.
 *
 * Owns only what's genuinely new: building persistent numbered subsets, the
 * media filter, and the training controls. Reviewing/boxing an image is NOT
 * reimplemented here - clicking a tile calls the app's own selectFile(), which
 * loads the image into the shared editor pane with its real canvas box drawing,
 * region_modal, renderRegionsList() and autosave. When the user saves boxes
 * there, _sync_yolo writes the YOLO .txt, so the set's images become trainable.
 */
(function () {
  let currentSet = null;
  let items = [];        // [{rel_path(work copy), src_path, thumb, checked, with_data, color}]
  let logTimer = null;

  const $ = id => document.getElementById(id);
  const jget = u => fetch(u).then(r => r.json());
  const jpost = (u, b, m) => fetch(u, {
    method: m || 'POST', headers: { 'Content-Type': 'application/json' },
    body: b ? JSON.stringify(b) : undefined
  }).then(r => r.json());
  const enc = s => encodeURIComponent(s);
  const T = (k, p) => _t('trainer.ui.' + k, p);

  // -- sets ------------------------------------------------------------------
  async function loadSets(preferred) {
    const sel = $('tr_set_select');
    if (!sel) { console.warn('[trainer] pane not in DOM yet'); return; }
    let d;
    try { d = await jget('/api/trainer/sets'); }
    catch (e) { trStatus(T('load_sets_failed', { error: e })); return; }
    if (!d || d.success === false) { trStatus(d && d.error ? T('load_sets_failed', { error: d.error }) : T('load_sets_failed_plain')); return; }
    const sets = d.sets || [];
    if (!sets.length) {
      sel.innerHTML = `<option value="">${esc(T('no_sets'))}</option>`;
      currentSet = null; items = []; renderCounts(); renderGrid();
      return;
    }
    sel.innerHTML = sets.map(s => `<option value="${s.name}">${s.name} (${s.count})</option>`).join('');
    currentSet = (preferred && sets.some(s => s.name === preferred)) ? preferred
               : (sets.some(s => s.name === currentSet) ? currentSet : sets[0].name);
    sel.value = currentSet;
    await loadMembers();
    trLoadRuns();
  }

  let gallerySafe = false;

  async function loadMembers() {
    if (!currentSet) { items = []; renderCounts(); renderGrid(); return; }
    // Scope colours to the classes the user has checked (empty = all).
    const cls = selectedClasses();
    const qs = '/api/trainer/set?set=' + enc(currentSet) +
      cls.map(c => '&class=' + enc(c)).join('');
    const d = await jget(qs);
    items = d.files || [];
    gallerySafe = !!d.gallery_safe;
    if (trPage >= trPageCount()) trPage = 0;
    const gs = $('tr_gallery_safe'); if (gs) gs.checked = gallerySafe;
    const lbl = $('tr_gsafe_label');
    if (lbl) lbl.innerText = gallerySafe ? T('gsafe_on') : T('gsafe_off');
    renderCounts(); renderGrid();
    loadLabelSummary();
    resumeJob();
  }

  async function trSetGallerySafe() {
    if (!currentSet) return;
    const on = $('tr_gallery_safe').checked;
    await jpost('/api/trainer/gallery_safe', { set: currentSet, gallery_safe: on });
    gallerySafe = on;
    const lbl = $('tr_gsafe_label');
    if (lbl) lbl.innerText = on ? T('gsafe_on') : T('gsafe_off');
  }

  async function trDeleteSet() {
    if (!currentSet) return;
    if (!confirm(T('delete_set_confirm', { set: currentSet }))) return;
    await fetch('/api/trainer/set?set=' + enc(currentSet), { method: 'DELETE' });
    currentSet = null;
    await loadSets();
  }

  async function trBuildSet() {
    const folder = $('tr_folder') ? $('tr_folder').value : '';
    const all = !!($('tr_all') && $('tr_all').checked);
    const n = parseInt($('tr_n').value, 10) || 0;
    if (!all && n < 1) { alert(T('count_needed')); return; }
    const name = ($('tr_new_name') ? $('tr_new_name').value : '').trim();
    trStatus(T('building')); alStatus(T('copying'));
    const d = await jpost('/api/trainer/select', {
      strategy: $('tr_strategy').value, n: all ? 0 : n, all, folder, name,
      exclude_all_sets: $('tr_exclude_sets').checked,
      media: $('tr_media').value,
      gallery_safe: $('tr_build_gsafe') ? $('tr_build_gsafe').checked : false,
    });
    if (!d.success) { trStatus(T('error', { error: d.error || '?' })); alStatus(T('error', { error: d.error || '?' })); return; }
    trStatus(d.folder ? T('built_folder', { set: d.set, count: d.count, folder: d.folder })
                      : T('built_strategy', { set: d.set, count: d.count, strategy: d.strategy }));
    alStatus(T('built_next', { set: d.set, count: d.count }));
    if ($('tr_new_name')) $('tr_new_name').value = '';
    await loadSets(d.set);
    trLoadFolders();
    const pr = $('tr_al_prompt'); if (pr) pr.focus();
  }

  // -- folder source ----------------------------------------------------------
  async function trLoadFolders() {
    const sel = $('tr_folder');
    if (!sel) return;
    const keep = sel.value;
    let d;
    try { d = await jget('/api/trainer/folders?media=' + enc($('tr_media') ? $('tr_media').value : 'image')); }
    catch (e) { return; }
    if (!d || !d.success) return;
    sel.innerHTML = `<option value="">${esc(T('whole_library'))}</option>` + (d.folders || []).map(f => {
      const depth = f.folder.split('/').length - 1;
      const v = esc(f.folder);
      return `<option value="${v}">${'\u00a0\u00a0'.repeat(depth)}${esc(f.folder.split('/').pop())} (${f.count})</option>`;
    }).join('');
    if ([...sel.options].some(o => o.value === keep)) sel.value = keep;
    trFolderChange();
  }

  function trFolderChange() {
    const all = $('tr_all'), n = $('tr_n'), folder = $('tr_folder');
    if (!all || !n) return;
    if (folder && !folder.value && all.checked) all.checked = false;   // "all" means all of a folder
    all.disabled = !(folder && folder.value);
    n.disabled = all.checked;
    const nm = $('tr_new_name');
    if (nm) nm.placeholder = (folder && folder.value) ? folder.value.split('/').pop() : T('auto_name');
  }

  async function trRenameSet() {
    if (!currentSet) return;
    const name = (prompt(T('rename_prompt'), currentSet) || '').trim();
    if (!name || name === currentSet) return;
    const d = await jpost('/api/trainer/rename', { set: currentSet, name });
    if (!d.success) { alert(d.error || T('rename_failed')); return; }
    currentSet = d.set;
    await loadSets(d.set);
  }

  // -- auto-label (ad-hoc VLM prompt over the whole set) -----------------------
  let alTimer = null, alJob = null;
  const esc = t => String(t).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  function alStatus(t) { const el = $('tr_al_text'), pr = $('tr_al_progress');
    if (el) el.innerText = t; if (pr && t) pr.classList.remove('hidden'); }

  function labelFromPrompt(p) {
    return p.replace(/^\s*(please\s+)?(find|locate|detect|box|mark|identify|show)\s+(me\s+)?((the|all|every|each|any)\s+(of\s+the\s+)?)?/i, '')
            .replace(/[.?!]+$/, '').trim();
  }
  function trAlPromptInput() {
    const lbl = $('tr_al_label'), p = $('tr_al_prompt');
    if (lbl && p) lbl.placeholder = labelFromPrompt(p.value) || T('from_prompt');
  }

  async function trAutoLabel() {
    if (!currentSet) { alert(T('pick_set_first')); return; }
    const prompt = ($('tr_al_prompt').value || '').trim();
    if (!prompt) { $('tr_al_prompt').focus(); return; }
    const d = await jpost('/api/trainer/autolabel', {
      set: currentSet, prompt,
      label: ($('tr_al_label').value || '').trim(),
      mode: $('tr_al_mode').value,
      confirm: $('tr_al_confirm').checked,
    });
    if (!d.success) { alStatus(T('error', { error: d.error || '?' })); return; }
    $('tr_al_prompt').value = ''; $('tr_al_label').value = ''; trAlPromptInput();
    watchJob(d.job);
  }

  async function trAutoLabelCancel() {
    if (!alJob) return;
    await jpost('/api/trainer/autolabel/cancel', { job: alJob.id });
    alStatus(T('stopping'));
  }

  function renderJob(j) {
    const pct = j.total ? Math.round(100 * j.done / j.total) : 0;
    const bar = $('tr_al_bar'); if (bar) bar.style.width = pct + '%';
    let t = T('job', { label: j.label, done: j.done, total: j.total, boxes: j.boxes, boxed: j.boxed });
    if (j.none) t += T('job_none', { n: j.none });
    if (j.skipped) t += T('job_skipped', { n: j.skipped });
    if (j.errors) t += T('job_errors', { n: j.errors });
    if (!j.running) t = T(j.cancel ? 'job_stopped' : 'job_done', { text: t });
    alStatus(t);
    const el = $('tr_al_text');
    if (el && j.error_list && j.error_list.length) el.title = j.error_list.join('\n');
    const go = $('tr_al_go'), stop = $('tr_al_stop');
    if (go) go.disabled = !!j.running;
    if (stop) stop.classList.toggle('hidden', !j.running);
  }

  function watchJob(job) {
    alJob = job; renderJob(job);
    if (alTimer) clearInterval(alTimer);
    let lastDone = job.done;
    alTimer = setInterval(async () => {
      let d;
      try { d = await jget('/api/trainer/autolabel?job=' + enc(alJob.id)); } catch (e) { return; }
      const j = d && d.job; if (!j) { clearInterval(alTimer); alTimer = null; return; }
      alJob = j; renderJob(j);
      // refresh grid colours every ~20 images so progress is visible
      if (j.done - lastDone >= 20 && j.set === currentSet) { lastDone = j.done; loadMembers(); }
      if (!j.running) {
        clearInterval(alTimer); alTimer = null;
        if (j.set === currentSet) {
          await loadMembers(); loadClasses();
          // the open image may have just been boxed - reload it in the editor
          if (window.currentFile && items.some(i => i.rel_path === window.currentFile) &&
              typeof selectFile === 'function') selectFile(window.currentFile);
        }
      }
    }, 1500);
  }

  async function resumeJob() {
    if (!currentSet) return;
    try {
      const d = await jget('/api/trainer/autolabel?set=' + enc(currentSet));
      if (d && d.job && d.job.running) watchJob(d.job);
      else if (!alTimer) {
        const go = $('tr_al_go'), stop = $('tr_al_stop');
        if (go) go.disabled = false; if (stop) stop.classList.add('hidden');
      }
    } catch (e) { /* ignore */ }
  }

  async function loadLabelSummary() {
    const box = $('tr_al_summary'), dl = $('tr_al_labels');
    if (!box) return;
    if (!currentSet) { box.innerHTML = ''; return; }
    let d;
    try { d = await jget('/api/trainer/label_summary?set=' + enc(currentSet)); } catch (e) { return; }
    const labels = (d && d.labels) || [];
    if (dl) dl.innerHTML = labels.map(l => `<option value="${esc(l.label)}">`).join('');
    if (!labels.length) { box.innerHTML = `<p class="text-xs text-gray-600">${esc(T('no_boxes_in_set'))}</p>`; return; }
    box.innerHTML = labels.map(l => `
      <div class="flex items-center gap-1 text-xs bg-gray-900 border border-gray-700 rounded px-2 py-1">
        <span class="flex-1 truncate text-gray-200" title="${esc(l.label)}">${esc(l.label)}</span>
        <span class="text-gray-500 whitespace-nowrap" title="${esc(T('boxes_images_tip'))}">${esc(T('label_count', { boxes: l.boxes, images: l.images }))}</span>
        ${l.unconfirmed ? `<button class="text-amber-300 hover:text-amber-200 px-1" title="${esc(T('confirm_label_tip', { n: l.unconfirmed }))}" data-al-act="confirm" data-al-label="${esc(l.label)}">&#10003;${l.unconfirmed}</button>` : ''}
        <button class="text-indigo-300 hover:text-indigo-200 px-1" title="${esc(T('rename_label_tip'))}" data-al-act="rename" data-al-label="${esc(l.label)}">&#9998;</button>
        <button class="text-red-400 hover:text-red-300 px-1" title="${esc(T('delete_label_tip'))}" data-al-act="delete" data-al-label="${esc(l.label)}">&#10005;</button>
      </div>`).join('');
    box.querySelectorAll('[data-al-act]').forEach(b => b.onclick = () => labelEdit(b.dataset.alAct, b.dataset.alLabel));
  }

  async function labelEdit(action, label) {
    const body = { set: currentSet, label, action };
    if (action === 'rename') {
      const to = (prompt(T('rename_label_prompt', { label }), label) || '').trim();
      if (!to || to === label) return;
      body.to = to;
    } else if (action === 'delete') {
      if (!confirm(T('delete_label_confirm', { label, set: currentSet }))) return;
    }
    const d = await jpost('/api/trainer/label_edit', body);
    if (!d.success) { alert(d.error || _t('errors.failed')); return; }
    await loadMembers(); loadClasses();
    if (window.currentFile && items.some(i => i.rel_path === window.currentFile) &&
        typeof selectFile === 'function') selectFile(window.currentFile);
  }

  async function trClearSet() {
    if (!currentSet) return;
    if (!confirm(T('clear_confirm', { set: currentSet }))) return;
    await jpost('/api/trainer/clear', { set: currentSet });
    await loadSets(currentSet);
  }

  function trOnSetChange() { currentSet = $('tr_set_select').value || null; trPage = 0; curIdx = -1; loadMembers(); trLoadRuns(); }

  function renderCounts() {
    $('tr_set_count').innerText = items.length;
    const wd = $('tr_withdata'); if (wd) wd.innerText = items.filter(i => i.with_data).length;
    const ck = $('tr_checked'); if (ck) ck.innerText = items.filter(i => i.checked).length;
    // Collapse "Build a new set" once a set is active so a short screen isn't
    // stuck showing one grid row; keep it open when there's nothing selected.
    const build = $('tr_build');
    if (build) build.open = !currentSet;
  }

  // -- grid (same masonry/.gallery-item as the gallery; click -> real editor) --
  let curIdx = -1;
  let trPage = 0;
  /** @brief Follow the gallery's page size so both tabs paginate consistently. */
  const trPageSize = () => (typeof PAGE !== 'undefined' && PAGE > 0) ? PAGE : 200;

  function trPageCount() { return Math.max(1, Math.ceil(items.length / trPageSize())); }

  function renderGrid() {
    const grid = $('tr_grid');
    if (!grid) return;
    $('tr_grid_title').innerText = currentSet ? T('grid_title', { set: currentSet, n: items.length }) : T('no_set');
    if (!items.length) {
      grid.innerHTML = `<p class="text-gray-600 text-sm p-3">`
        + esc(currentSet ? T('set_empty') : T('get_started')) + `</p>`;
      curIdx = -1; updatePager();
      return;
    }
    const sz = trPageSize();
    if (trPage >= trPageCount()) trPage = trPageCount() - 1;
    const start = trPage * sz, end = Math.min(start + sz, items.length);
    // Tile ids/onclick use the GLOBAL index i, so trPick / arrow-nav / curIdx all
    // keep working across pages; we just render the current slice.
    let html = '';
    for (let i = start; i < end; i++) {
      const it = items[i];
      html += `<div class="gallery-item st-${it.color || 'none'}${i === curIdx ? ' tr-current' : ''}"
         id="tr_tile_${i}" title="${it.src_path || it.rel_path}" onclick="trPick(${i})">
         <img loading="lazy" src="${it.thumb}" onload="this.classList.add('loaded')" onerror="this.style.opacity=.2">
       </div>`;
    }
    grid.innerHTML = html;
    updatePager();
  }

  function updatePager() {
    const pager = $('tr_pager');
    const pages = trPageCount();
    if (pager) pager.classList.toggle('hidden', items.length <= trPageSize());
    const info = $('tr_page_info');
    if (info) info.innerText = items.length ? T('page_info', { page: trPage + 1, pages }) : '';
    const showing = $('tr_showing');
    if (showing && items.length) {
      const start = trPage * trPageSize() + 1, end = Math.min((trPage + 1) * trPageSize(), items.length);
      showing.innerText = T('showing', { start, end, total: items.length });
    }
    const prev = $('tr_prev'), next = $('tr_next');
    if (prev) prev.disabled = trPage === 0;
    if (next) next.disabled = (trPage + 1) >= pages;
  }

  function trChangePage(dir) {
    const pages = trPageCount();
    trPage = Math.max(0, Math.min(pages - 1, trPage + dir));
    const sc = $('tr_grid_scroll'); if (sc) sc.scrollTop = 0;
    renderGrid();
  }

  /** @brief Select tile i: mark it current, scroll it into view, and open it in the
   *  shared editor (the SAME path the gallery uses - box drawing/naming/saving
   *  all happen there, not here).
   */
  function trPick(i) {
    if (i < 0 || i >= items.length) return;
    // If the target tile is on another page, flip to it first so the tile exists.
    const wantPage = Math.floor(i / trPageSize());
    if (wantPage !== trPage) { trPage = wantPage; curIdx = i; renderGrid(); }
    const prev = document.querySelector('#tr_grid .tr-current'); if (prev) prev.classList.remove('tr-current');
    curIdx = i;
    const it = items[i];
    const el = $('tr_tile_' + i);
    if (el) { el.classList.add('tr-current'); el.scrollIntoView({ block: 'nearest' }); }
    if (typeof selectFile === 'function') selectFile(it.rel_path);   // rel_path = work copy
    // Mark checked (green) the first time it's opened.
    if (!it.checked) {
      it.checked = true;
      if (el) { el.classList.remove('st-none', 'st-yellow', 'st-blue'); el.classList.add('st-green'); }
      renderCounts();
      jpost('/api/trainer/checked', { set: currentSet, rel_path: it.rel_path, checked: true }).catch(() => {});
    }
  }

  function trOpen(rel) {  // kept for any external callers
    const i = items.findIndex(x => x.rel_path === rel);
    if (i >= 0) trPick(i); else if (typeof selectFile === 'function') selectFile(rel);
  }

  /** @brief Arrow keys page through the set grid when the Trainer pane is active and the
   *  user isn't typing in a field. Left/Right (and Up/Down) move one tile.
   */
  function trKeyNav(e) {
    const pane = document.getElementById('trainer_pane');
    if (!pane || pane.classList.contains('hidden')) return;
    if (!items.length) return;
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
    let d = 0;
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') d = 1;
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') d = -1;
    else return;
    e.preventDefault();
    let ni = curIdx < 0 ? 0 : curIdx + d;
    ni = Math.max(0, Math.min(items.length - 1, ni));
    trPick(ni);
  }

  async function onBoxesSaved(fn) {
    if (!currentSet) return;
    const idx = items.findIndex(i => i.rel_path === fn);
    if (idx < 0) return;   // not one of ours
    const cls = selectedClasses();
    const qs = '/api/trainer/member?set=' + enc(currentSet) +
      '&rel_path=' + enc(fn) +
      cls.map(c => '&class=' + enc(c)).join('');
    let d;
    try { d = await jget(qs); } catch { return; }
    if (!d || !d.success || !d.file) return;
    const nf = d.file;
    const colorChanged = items[idx].color !== nf.color;
    items[idx].checked = nf.checked;
    items[idx].with_data = nf.with_data;
    items[idx].color = nf.color;
    if (colorChanged) {
      const el = $('tr_tile_' + idx);
      if (el) {
        el.classList.remove('st-none', 'st-yellow', 'st-blue', 'st-green');
        el.classList.add('st-' + (nf.color || 'none'));
      }
    }
    renderCounts();
  }

  // -- training ----------------------------------------------------------------
  const num = id => { const el = $(id); if (!el) return null; const v = el.value; return v === '' ? null : Number(v); };

  function trBackend() { const el = $('tr_backend'); return el ? el.value : 'yolo'; }

  /** @brief Swap the Base-model option group to match the selected backend, and pick a
   *  sensible default model so the two never mismatch (e.g. a YOLO .pt name left
   *  selected while Mayaku is chosen).
   */
  function trBackendChange() {
    const backend = trBackend();
    const yg = $('tr_base_yolo'), mg = $('tr_base_mayaku'), sel = $('tr_base_model');
    if (!yg || !mg || !sel) return;
    const mayaku = backend === 'mayaku';
    yg.hidden = mayaku; mg.hidden = !mayaku;
    // If the current selection belongs to the hidden group, jump to the first
    // option of the visible one.
    const inMayaku = sel.value.startsWith('mayaku-');
    if (mayaku && !inMayaku) sel.value = 'mayaku-n-det';
    if (!mayaku && inMayaku) sel.value = 'yolo11n.pt';
  }

  function collectCfg() {
    const cropEl = $('tr_crop_to_boxes');
    const cfg = { epochs: num('tr_epochs'), batch: num('tr_batch'), imgsz: num('tr_imgsz'),
      device: $('tr_device').value, val_split: num('tr_val_split'),
      crop_to_boxes: !!(cropEl && cropEl.checked) };
    const adv = $('tr_advanced_wrap');
    if (adv && adv.open) {
      Object.assign(cfg, {
        patience: num('tr_patience'), optimizer: $('tr_optimizer').value,
        lr0: num('tr_lr0'), lrf: num('tr_lrf'), momentum: num('tr_momentum'),
        weight_decay: num('tr_weight_decay'), warmup_epochs: num('tr_warmup_epochs'),
        freeze: num('tr_freeze'), dropout: num('tr_dropout'), seed: num('tr_seed'),
        workers: num('tr_workers'), close_mosaic: num('tr_close_mosaic'),
        cos_lr: $('tr_cos_lr').checked, rect: $('tr_rect').checked, single_cls: $('tr_single_cls').checked,
        n_aug: num('tr_n_aug'),
        aug_rotate_p: num('tr_aug_rotate_p'), aug_rotate: num('tr_aug_rotate'),
        aug_scale_p: num('tr_aug_scale_p'), aug_scale: num('tr_aug_scale'),
        aug_translate_p: num('tr_aug_translate_p'), aug_translate: num('tr_aug_translate'),
        aug_shear_p: num('tr_aug_shear_p'), aug_shear: num('tr_aug_shear'),
        aug_fliplr_p: num('tr_aug_fliplr_p'), aug_flipud_p: num('tr_aug_flipud_p'),
        aug_hsv_h_p: num('tr_aug_hsv_h_p'), aug_hsv_h: num('tr_aug_hsv_h'),
        aug_hsv_s_p: num('tr_aug_hsv_s_p'), aug_hsv_s: num('tr_aug_hsv_s'),
        aug_hsv_v_p: num('tr_aug_hsv_v_p'), aug_hsv_v: num('tr_aug_hsv_v'),
      });
    }
    return cfg;
  }

  async function trStartTraining() {
    if (!currentSet) { alert(T('select_set_first')); return; }
    const labelled = items.filter(i => i.with_data).length;
    if (!labelled) { alert(T('no_labelled')); return; }
    if (!confirm(T('train_confirm', { n: labelled, set: currentSet }))) return;
    const classes = selectedClasses();
    const d = await jpost('/api/train', {
      set: currentSet, backend: trBackend(),
      base_model: $('tr_base_model').value, cfg: collectCfg(),
      classes,
    });
    if (!d.success) { trStatus(T('train_failed', { error: d.error || '?' })); return; }
    trStatus(T('train_started', { run: d.run || '', train: d.train, val: d.val,
      dups: d.dup_skipped ? T('dups_skipped', { n: d.dup_skipped }) : '' }));
    trLoadRuns(d.run);
    startLogPoll();
  }

  // -- box-class filter -------------------------------------------------------
  /** @brief Checked classes scope training/validation to ONLY those box types; none
   *  checked = all classes. This never edits stored regions - it just filters
   *  what the generated dataset/diff includes.
   */
  async function loadClasses() {
    const box = $('tr_classes');
    if (!box) return;
    let labels = [];
    try { const d = await jget('/api/box_labels'); if (d.success) labels = d.labels || []; }
    catch (e) { /* leave empty */ }
    if (!labels.length) { box.innerHTML = `<span class="text-xs text-gray-600">${esc(T('no_labels'))}</span>`; return; }
    const prev = new Set(selectedClasses());
    box.innerHTML = labels.map(l =>
      `<label class="trck"><input type="checkbox" class="tr-cls accent-indigo-500" value="${l.replace(/"/g, '&quot;')}"
        ${prev.has(l) ? 'checked' : ''} onchange="trClassChanged()"> ${l}</label>`).join('');
  }
  function selectedClasses() {
    return [...document.querySelectorAll('#tr_classes .tr-cls:checked')].map(c => c.value);
  }
  /** @brief Re-scope the grid colours (yellow/blue depend on which classes are checked). */
  function trClassChanged() { if (currentSet) loadMembers(); }

  function trStatus(t) { const el = $('tr_status'); if (el) el.innerText = t; }

  function startLogPoll() {
    if (logTimer) return;
    logTimer = setInterval(async () => {
      try {
        const s = await jget('/api/state'); if (s.status_text) trStatus(s.status_text);
        const le = $('tr_log'); if (le) le.innerText = (await jget('/api/training_log')).log || '';
      } catch (e) { /* transient */ }
    }, 2000);
  }

  // -- validation --------------------------------------------------------------
  // vres[rel_path] = the server's diff for that image; used for confirm/deny.
  let vres = {};
  const VERDICT_COLOR = {
    correct: '#22c55e', tightened: '#f59e0b', loosened: '#f59e0b',
    shifted: '#f59e0b', dropped: '#ef4444', added: '#a855f7',
    dup_gt: '#38bdf8', dup_pred: '#e879f9',
  };
  const VERDICT_LABEL = k => (k in VERDICT_COLOR ? T('verdict.' + k) : k);

  // -- runs (progression) ------------------------------------------------------
  /** @brief Each Train makes set_<set>_train_<n>; nothing is overwritten. The dropdown
   *  picks which run Validate uses; the table compares their last scores.
   */
  async function trLoadRuns(prefer) {
    const sel = $('tr_val_run'), tbl = $('tr_runs');
    if (!sel || !currentSet) { if (sel) sel.innerHTML = ''; if (tbl) tbl.innerHTML = ''; return; }
    let d;
    try { d = await jget('/api/trainer/runs?set=' + enc(currentSet)); } catch (e) { return; }
    const runs = (d && d.runs) || [];
    const prev = prefer || sel.value;
    sel.innerHTML = runs.length
      ? runs.slice().reverse().map(r => `<option value="${r.run}">${r.exists ? r.run : esc(T('run_training', { run: r.run }))}</option>`).join('')
      : `<option value="">${esc(T('no_runs'))}</option>`;
    if (runs.some(r => r.run === prev)) sel.value = prev;
    if (!tbl) return;
    if (!runs.length) { tbl.innerHTML = ''; return; }
    const when = t => t ? new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '-';
    tbl.innerHTML = `<table class="w-full text-[11px]"><thead class="text-gray-500"><tr>
        <th class="text-left">${esc(T('col_run'))}</th><th>${esc(T('col_trained'))}</th><th>${esc(T('col_imgs'))}</th><th>F1</th><th>P</th><th>R</th><th>IoU</th><th title="${esc(T('col_counts_tip'))}">+ / != / dup</th></tr></thead><tbody>` +
      runs.slice().reverse().map(r => {
        const v = (r.validation || {}).summary || {}, c = v.counts || {}, info = r.info || {};
        return `<tr class="text-center ${r.run === sel.value ? 'text-amber-300' : 'text-gray-300'}">
          <td class="text-left truncate" title="${r.run}">${r.n ? '#' + r.n : esc(T('legacy'))}</td>
          <td>${when(info.created)}</td><td>${info.train ?? '-'}</td>
          <td>${fmt(v.f1)}</td><td>${fmt(v.precision)}</td><td>${fmt(v.recall)}</td><td>${fmt(v.mean_iou)}</td>
          <td>${v.counts ? `${c.added || 0} / ${v.added_wrong_class || 0} / ${c.dup_pred || 0} / ${c.dup_gt || 0}` : '-'}</td></tr>`;
      }).join('') + '</tbody></table>';
  }

  async function trValidate() {
    if (!currentSet) { alert(T('select_set_first')); return; }
    const body = {
      set: currentSet,
      source: $('tr_val_source').value,
      add_new: num('tr_val_addnew'),
      iou_ok: num('tr_val_iouok'),
      conf: num('tr_val_conf'),
      classes: selectedClasses(),
      run: $('tr_val_run') ? $('tr_val_run').value : '',
      store_debug: !!($('tr_val_debug') && $('tr_val_debug').checked),
    };
    $('tr_val_summary').innerHTML = `<span class="text-gray-400">${esc(T('running_model'))}</span>`;
    $('tr_val_list').innerHTML = '';
    const d = await jpost('/api/trainer/validate', body);
    if (!d.success) { $('tr_val_summary').innerHTML = `<span class="text-red-400">${d.error || esc(T('validation_failed'))}</span>`; return; }
    if (body.source === 'new' && (d.added_new || []).length) await loadMembers();

    const s = d.summary, c = s.counts;
    const bound = num('tr_val_bound');
    const scored = s.scored !== false && s.f1 != null;
    const below = (scored && bound != null && s.f1 < bound);
    if (!scored) {
      // New-only run: predictions were stored for review, nothing was scored.
      $('tr_val_summary').innerHTML =
        `<div class="text-gray-300">${esc(T('proposed', { n: (d.added_new || []).length }))}</div>` +
        `<div class="text-gray-400 mt-0.5">` + chip('added', c.added) + `</div>`;
    } else {
    $('tr_val_summary').innerHTML =
      `<div class="text-gray-500">${d.run || ''}</div>` +
      `<div>${esc(T('accuracy'))} <b class="${below ? 'text-red-400' : 'text-green-400'}">F1 ${fmt(s.f1)}</b>` +
      ` | ${esc(T('mean_iou'))} ${fmt(s.mean_iou)} | P ${fmt(s.precision)} / R ${fmt(s.recall)}</div>` +
      `<div class="text-gray-400 mt-0.5">` +
      chip('correct', c.correct) + chip('tightened', c.tightened) + chip('loosened', c.loosened) +
      chip('shifted', c.shifted) + chip('dropped', c.dropped) + chip('added', c.added) +
      chip('dup_pred', c.dup_pred) + chip('dup_gt', c.dup_gt) +
      (s.added_wrong_class ? `<span class="tr-chip" style="background:#ec489922;color:#ec4899">${esc(T('wrong_class', { n: s.added_wrong_class }))}</span>` : '') +
      `</div>`;
    }

    vres = {};
    $('tr_val_list').innerHTML = (d.images || []).map((im, i) => {
      vres[im.rel_path] = im;
      const cc = im.counts;
      const wc = (im.boxes || []).filter(b => b.confused_with).length;
      const tags = ['dropped', 'added', 'dup_pred', 'dup_gt', 'tightened', 'loosened', 'shifted']
        .filter(k => cc[k]).map(k => chip(k, cc[k])).join('') +
        (wc ? `<span class="tr-chip" style="background:#ec489922;color:#ec4899">${esc(T('wrong_class', { n: wc }))}</span>` : '');
      return `<div class="tr-vrow" id="tr_vrow_${i}" onclick="trPickByPath(${_jsArg(im.rel_path)})">
        <img class="tr-vthumb" src="${im.thumb}" loading="lazy">
        <div class="flex-1 min-w-0">
          <div class="truncate text-gray-300">${im.is_new ? '🆕 ' : ''}${im.rel_path}</div>
          <div>IoU ${fmt(im.mean_iou)} ${tags || `<span class="text-green-400 tr-chip">${esc(T('clean'))}</span>`}</div>
        </div>
        ${im.is_new ? '' : `<button class="text-xs bg-sky-700 hover:bg-sky-600 px-2 py-1 rounded"
          onclick="event.stopPropagation();trSnap(${_jsArg(im.rel_path)})"
          title="${esc(T('snap_tip'))}">${esc(T('snap'))}</button>`}
        <button class="text-xs bg-green-700 hover:bg-green-600 px-2 py-1 rounded"
          onclick="event.stopPropagation();trAccept(${_jsArg(im.rel_path)})"
          title="${esc(T('accept_tip'))}">${esc(T('accept'))}</button>
      </div>`;
    }).join('') || `<p class="text-gray-500 text-xs">${esc(T('no_validated'))}</p>`;
    trRedraw();
    trLoadRuns(d.run);

    const rt = $('tr_val_retrain');
    if (rt) rt.classList.toggle('hidden', !below);
    const accEl = $('tr_acc');
    if (accEl && scored) accEl.innerHTML = ` | <span class="${below ? 'text-red-400' : 'text-green-400'}">F1 ${fmt(s.f1)}</span>`;
    if (!scored) {
      trStatus(T('stored_proposals', { n: (d.added_new || []).length }));
    } else {
      trStatus(below
        ? T('below_bound', { f1: fmt(s.f1), bound: fmt(bound) })
        : T('meets_bound', { f1: fmt(s.f1), bound: fmt(bound) }));
    }
  }

  function chip(kind, n) {
    if (!n) return '';
    return `<span class="tr-chip" style="background:${VERDICT_COLOR[kind]}22;color:${VERDICT_COLOR[kind]}">${esc(VERDICT_LABEL(kind))} ${n}</span> `;
  }
  function fmt(x) { return x == null ? '-' : Number(x).toFixed(2); }

  // -- GT vs prediction overlay ------------------------------------------------
  /** @brief Draws the model's boxes from the last validation run on top of the editor's
   *  own (blue, = your GT) boxes for the open image. Prediction boxes are dashed
   *  in their verdict colour; a missed GT box gets a thick red outline.
   */
  function trRedraw() {
    if (typeof drawCanvas === 'function') drawCanvas();
    if (typeof popoutOpen !== 'undefined' && popoutOpen && typeof drawPopout === 'function') drawPopout();
  }
  function drawValOverlay(c, dw, dh, scale) {
    const t = $('tr_val_show');
    const im = vres[window.currentFile];
    if (!im || (t && !t.checked)) return;
    const s = scale || 1;
    c.save();
    c.font = `${12 / s}px sans-serif`;
    const rect = (b, col, dash, lw, label) => {
      const x = (b.cx - b.w / 2) * dw, y = (b.cy - b.h / 2) * dh;
      c.strokeStyle = col; c.lineWidth = lw / s; c.setLineDash(dash.map(v => v / s));
      c.strokeRect(x, y, b.w * dw, b.h * dh); c.setLineDash([]);
      if (!label) return;
      const lh = 14 / s, tw = c.measureText(label).width + 6 / s;
      const ly = y + b.h * dh;                       // label under the box: the editor labels the top
      c.fillStyle = col; c.fillRect(x, ly, tw, lh);
      c.fillStyle = '#000'; c.fillText(label, x + 3 / s, ly + lh - 3 / s);
    };
    im.boxes.forEach(b => {
      if (b.verdict === 'dropped') { rect(b.gt, VERDICT_COLOR.dropped, [], 4, T('overlay_missed', { cls: b.class_name })); return; }
      if (b.verdict === 'dup_gt') { rect(b.gt, VERDICT_COLOR.dup_gt, [3, 3], 3, T('overlay_your_dup', { cls: b.class_name })); return; }
      if (!b.pred) return;
      const conf = b.pred.conf != null ? ` ${Number(b.pred.conf).toFixed(2)}` : '';
      let col = VERDICT_COLOR[b.verdict] || '#fff', label;
      if (b.verdict === 'dup_pred') {
        label = T('overlay_dup', { cls: b.class_name, conf });
      } else if (b.verdict === 'added' && b.confused_with) {
        col = '#ec4899'; label = `${b.class_name}${conf} != ${b.confused_with}`;
      } else if (b.verdict === 'added') {
        label = `+ ${b.class_name}${conf}`;
      } else {
        label = `${b.class_name}${conf} IoU ${fmt(b.iou)}`;
      }
      rect(b.pred, col, [6, 4], 2, label);
    });
    c.restore();
  }
  if (window.registerCanvasOverlay) registerCanvasOverlay(drawValOverlay);

  /** @brief Clicking a validation row opens that image in the editor for hand-correction. */
  function trPickByPath(rel) {
    const i = items.findIndex(x => x.rel_path === rel);
    if (i >= 0) trPick(i); else if (typeof selectFile === 'function') selectFile(rel);
    document.querySelectorAll('.tr-vrow').forEach(r => r.classList.remove('tr-current'));
    const row = [...document.querySelectorAll('.tr-vrow')]
      .find(r => r.getAttribute('onclick')?.includes(rel));
    if (row) row.classList.add('tr-current');
  }

  /** @brief Accept = write the model's PREDICTED boxes as this image's new ground truth.
   *  Predicted boxes are the matched pred + any 'added'; we keep GT for 'dropped'
   *  (the model missed them, so the truth stays).
   */
  async function trAccept(rel) {
    const im = vres[rel];
    if (!im) return;
    const regions = [];
    im.boxes.forEach(b => {
      if (b.pred) { const { conf, ...p } = b.pred; regions.push({ ...p, confirmed: true }); }
      else if (b.verdict === 'dropped' && b.gt) regions.push({ ...b.gt, confirmed: true });
    });
    const d = await jpost('/api/trainer/apply_prediction',
      { filename: rel, regions, classes: selectedClasses() });
    if (!d.success) { alert(T('accept_failed', { error: d.error || '?' })); return; }
    const it = items.find(x => x.rel_path === rel);
    if (it) it.with_data = regions.some(r => (r.class_name || '').trim());
    // Reload so the tile colour (blue/yellow) reflects the written boxes.
    loadMembers();
    markRowDone(rel, T('accepted'));
  }

  function markRowDone(rel, text) {
    const row = [...document.querySelectorAll('.tr-vrow')].find(r => r.getAttribute('onclick')?.includes(rel));
    if (!row) return;
    row.style.opacity = .5;
    row.querySelectorAll('button').forEach(b => { b.disabled = true; });
    const last = row.querySelector('button:last-of-type'); if (last) last.textContent = text;
  }

  /** @brief Snap = keep the user's boxes (class, uuid, tags) but take the model's
   *  geometry where they agree (IoU >= snap), and drop double-tagged duplicates.
   *  The model's box is the average of every label it learned from, so snapping
   *  pulls lazy one-off boxes toward the consensus. Model-only boxes are ignored.
   */
  function snappedRegions(im, thr) {
    const out = [];
    let changed = false;
    im.boxes.forEach(b => {
      if (!b.gt) return;                                   // added / model dup
      if (b.verdict === 'dup_gt') { changed = true; return; }
      const { conf, debug, ...g } = b.gt;
      if (b.pred && b.iou >= thr && b.iou < 1) {
        out.push({ ...g, cx: b.pred.cx, cy: b.pred.cy, w: b.pred.w, h: b.pred.h, confirmed: true });
        changed = true;
      } else out.push(g);
    });
    return changed ? out : null;
  }
  const snapThr = () => { const v = num('tr_val_snap'); return v == null ? 0.5 : v; };

  async function trSnap(rel, quiet) {
    const im = vres[rel];
    if (!im || im.is_new) return false;
    const regions = snappedRegions(im, snapThr());
    if (!regions) { if (!quiet) markRowDone(rel, T('no_change')); return false; }
    const d = await jpost('/api/trainer/apply_prediction',
      { filename: rel, regions, classes: selectedClasses() });
    if (!d.success) { if (!quiet) alert(T('snap_failed', { error: d.error || '?' })); return false; }
    markRowDone(rel, T('snapped'));
    if (!quiet) loadMembers();
    return true;
  }

  async function trSnapAll() {
    const rels = Object.keys(vres).filter(r => !vres[r].is_new && snappedRegions(vres[r], snapThr()));
    if (!rels.length) { alert(T('nothing_to_snap')); return; }
    if (!confirm(T('snap_all_confirm', { n: rels.length, iou: snapThr() }))) return;
    let n = 0;
    for (const r of rels) { if (await trSnap(r, true)) n++; trStatus(T('snap_progress', { n, total: rels.length })); }
    trStatus(T('snap_done', { n }));
    loadMembers();
  }

  /** @brief Populate the Device dropdown from the devices torch actually reports, so we
   *  never offer a GPU index or MPS that doesn't exist on this machine.
   */
  async function loadDevices() {
    const sel = $('tr_device');
    if (!sel) return;
    let devs = [{ value: '-1', label: 'CPU' }];
    try {
      const d = await jget('/api/trainer/devices');
      if (d && d.success && Array.isArray(d.devices) && d.devices.length) devs = d.devices;
    } catch (e) { /* fall back to CPU-only */ }
    const prev = sel.value;
    sel.innerHTML = devs.map(x => `<option value="${x.value}">${x.label}</option>`).join('');
    if (devs.some(x => x.value === prev)) sel.value = prev;
  }

  // -- presets ---------------------------------------------------------------
  // A preset is a named snapshot of the training-settings fields below. It maps
  // field id -> value. Presets are stored SERVER-SIDE (library.db) via
  // /api/trainer/presets, so they survive restarts and are shared across
  // browsers. Selecting one applies its values; editing fields never mutates the
  // stored preset - the user must Overwrite to save or Reload to discard edits.
  // Only the last-selected preset NAME is cached in localStorage as a UI
  // convenience (not data we care about losing).
  const PRESET_SEL_KEY = 'trainer_preset_selected_v1';

  // In-memory cache of the server's presets: { name: settingsObj }. Populated by
  // refreshPresets() on init and after each mutation.
  let _presets = {};
  let _presetOrder = [];

  // Every field a preset captures. Checkboxes and selects included.
  const PRESET_FIELDS = [
    'tr_backend',
    'tr_base_model', 'tr_epochs', 'tr_batch', 'tr_imgsz', 'tr_val_split', 'tr_crop_to_boxes',
    'tr_patience', 'tr_optimizer', 'tr_lr0', 'tr_lrf', 'tr_momentum', 'tr_weight_decay',
    'tr_warmup_epochs', 'tr_freeze', 'tr_dropout', 'tr_seed', 'tr_workers', 'tr_close_mosaic',
    'tr_cos_lr', 'tr_rect', 'tr_single_cls',
    'tr_n_aug',
    'tr_aug_rotate_p', 'tr_aug_rotate', 'tr_aug_scale_p', 'tr_aug_scale',
    'tr_aug_translate_p', 'tr_aug_translate', 'tr_aug_shear_p', 'tr_aug_shear',
    'tr_aug_fliplr_p', 'tr_aug_flipud_p',
    'tr_aug_hsv_h_p', 'tr_aug_hsv_h', 'tr_aug_hsv_s_p', 'tr_aug_hsv_s',
    'tr_aug_hsv_v_p', 'tr_aug_hsv_v',
  ];

  /** @brief Read the current value of a settings field (checkbox -> bool, else string). */
  function readField(id) {
    const el = $(id); if (!el) return null;
    return el.type === 'checkbox' ? !!el.checked : el.value;
  }
  function writeField(id, v) {
    const el = $(id); if (el == null || v == null) return;
    if (el.type === 'checkbox') el.checked = !!v; else el.value = v;
  }

  /** @brief The current on-screen settings, as a preset object. */
  function snapshotSettings() {
    const o = {};
    PRESET_FIELDS.forEach(id => { const v = readField(id); if (v !== null) o[id] = v; });
    return o;
  }
  /** @brief Apply a preset: start from the markup defaults (so a partial preset is
   *  complete) then overlay the preset's stored values.
   */
  function applyPreset(preset) {
    const base = defaultFieldValues();
    const merged = Object.assign({}, base, preset || {});
    PRESET_FIELDS.forEach(id => { if (id in merged) writeField(id, merged[id]); });
    // Backend drives which base-model optgroup is visible; re-sync after writing
    // fields so a restored Mayaku preset shows Mayaku models (and keeps the
    // stored base_model if it belongs to that backend).
    const wantBase = merged['tr_base_model'];
    trBackendChange();
    if (wantBase != null) writeField('tr_base_model', wantBase);
    // Reveal Advanced if the preset touches anything in it, so edits are visible.
    const adv = $('tr_advanced_wrap');
    const basicIds = ['tr_backend', 'tr_base_model', 'tr_epochs', 'tr_batch', 'tr_imgsz', 'tr_val_split', 'tr_crop_to_boxes'];
    if (adv && preset && Object.keys(preset).some(k => !basicIds.includes(k))) {
      adv.open = true;
    }
  }

  // The HTML-shipped default for each field, captured once from the markup.
  let _fieldDefaults = null;
  function defaultFieldValues() {
    if (_fieldDefaults) return _fieldDefaults;
    _fieldDefaults = {};
    PRESET_FIELDS.forEach(id => {
      const el = $(id); if (!el) return;
      _fieldDefaults[id] = el.type === 'checkbox' ? el.defaultChecked : (el.defaultValue !== undefined ? el.defaultValue : el.value);
    });
    return _fieldDefaults;
  }

  function currentPresetName() {
    const sel = $('tr_preset_select');
    return sel ? sel.value : null;
  }

  function renderPresetSelect(selectName) {
    const sel = $('tr_preset_select');
    if (!sel) return;
    const names = _presetOrder;
    sel.innerHTML = names.map(n => `<option value="${n.replace(/"/g, '&quot;')}">${n}</option>`).join('');
    let want = selectName;
    if (!want || !names.includes(want)) {
      try { want = localStorage.getItem(PRESET_SEL_KEY); } catch (e) { want = null; }
    }
    if (!want || !names.includes(want)) want = names[0];
    if (want != null) sel.value = want;
    return want;
  }

  /** @brief Fetch presets from the server into the local cache. */
  async function refreshPresets() {
    let d;
    try { d = await jget('/api/trainer/presets'); }
    catch (e) { trStatus(T('load_presets_failed', { error: e })); return false; }
    if (!d || !d.success) { trStatus(d && d.error ? T('load_presets_failed', { error: d.error }) : T('load_presets_failed_plain')); return false; }
    _presets = {};
    _presetOrder = [];
    (d.presets || []).forEach(p => { _presets[p.name] = p.settings || {}; _presetOrder.push(p.name); });
    return true;
  }

  /** @brief Called once on init: load defaults, fetch presets, apply last-selected. */
  async function initPresets() {
    defaultFieldValues();               // capture markup defaults first
    const ok = await refreshPresets();
    if (!ok) return;
    const name = renderPresetSelect();
    if (name && _presets[name]) applyPreset(_presets[name]);
  }

  function trPresetSelect() {
    const name = currentPresetName();
    if (!name || !(name in _presets)) return;
    applyPreset(_presets[name]);
    try { localStorage.setItem(PRESET_SEL_KEY, name); } catch (e) { /* ignore */ }
    trStatus(T('preset_loaded', { name }));
  }

  /** @brief Reload = re-apply the selected preset, discarding any unsaved field edits. */
  function trPresetReload() {
    const name = currentPresetName();
    if (!name || !(name in _presets)) return;
    applyPreset(_presets[name]);
    trStatus(T('preset_reloaded', { name }));
  }

  /** @brief Overwrite = save the current field values back into the selected preset. */
  async function trPresetOverwrite() {
    const name = currentPresetName();
    if (!name) return;
    if (!confirm(T('preset_overwrite_confirm', { name }))) return;
    const settings = snapshotSettings();
    const d = await jpost('/api/trainer/presets', { name, settings });
    if (!d || !d.success) { trStatus(T('save_failed', { error: (d && d.error) || '?' })); return; }
    _presets[name] = settings;
    trStatus(T('preset_saved', { name }));
  }

  /** @brief New = capture current settings under a new name. */
  async function trPresetNew() {
    const name = (prompt(T('preset_new_prompt')) || '').trim();
    if (!name) return;
    if ((name in _presets) && !confirm(T('preset_exists_confirm', { name }))) return;
    const settings = snapshotSettings();
    const d = await jpost('/api/trainer/presets', { name, settings });
    if (!d || !d.success) { trStatus(T('save_failed', { error: (d && d.error) || '?' })); return; }
    await refreshPresets();
    renderPresetSelect(name);
    try { localStorage.setItem(PRESET_SEL_KEY, name); } catch (e) { /* ignore */ }
    trStatus(T('preset_created', { name }));
  }

  async function trPresetDelete() {
    const name = currentPresetName();
    if (!name) return;
    if (_presetOrder.length <= 1) { alert(T('preset_keep_one')); return; }
    if (!confirm(T('preset_delete_confirm', { name }))) return;
    const d = await fetch('/api/trainer/presets?name=' + enc(name), { method: 'DELETE' }).then(r => r.json());
    if (!d || !d.success) { trStatus(T('delete_failed', { error: (d && d.error) || '?' })); return; }
    await refreshPresets();
    const next = renderPresetSelect();
    if (next && _presets[next]) applyPreset(_presets[next]);
    trStatus(T('preset_deleted', { name }));
  }

  // -- init (called by setPane whenever the pane opens) ------------------------
  let _inited = false;
  function trInit() {
    if (!_inited) initPresets();   // seed defaults + apply last-selected, once
    _inited = true;
    trBackendChange();             // ensure Base options match the chosen backend
    loadSets();      // always refresh on open (sets/boxes may have changed elsewhere)
    loadClasses();   // refresh the box-class filter list
    loadDevices();   // query torch for real devices, replacing the CPU placeholder
    trLoadFolders(); // folders for "copy a folder into a new set"
    trSubtab(_trSub);              // re-show the active sub-tab (refreshes module sub-tabs)
  }

  // -- sub-tabs ------------------------------------------------------------
  // Box is built in (#tr_sub_box). Other modules call
  // registerTrainerSubtab({id, label, feature, paneId, onShow, title}): their
  // pane element is adopted into #trainer_pane and a button added to the bar.
  window._trainerSubtabs = window._trainerSubtabs || {};
  let _trSub = 'box';
  function registerTrainerSubtab(spec) {
    const bar = $('tr_subtabs'), pane = $(spec.paneId), host = $('trainer_pane');
    if (!bar || !pane || !host || !spec.id) return false;
    window._trainerSubtabs[spec.id] = spec;
    host.appendChild(pane);
    pane.classList.add('hidden');
    const btn = document.createElement('button');
    btn.dataset.trsub = spec.id; btn.textContent = spec.label || spec.id;
    btn.className = 'tr-subtab';
    if (spec.title) btn.title = spec.title;
    if (spec.feature) btn.setAttribute('data-feature', spec.feature);
    btn.addEventListener('click', () => trSubtab(spec.id));
    bar.appendChild(btn);
    bar.classList.remove('hidden');
    if (window.applyFeatureVisibility) applyFeatureVisibility(bar);
    trSubtab(_trSub);
    return true;
  }
  function trSubtab(id) {
    if (id !== 'box' && !window._trainerSubtabs[id]) id = 'box';
    _trSub = id;
    document.querySelectorAll('#tr_subtabs [data-trsub]').forEach(b =>
      b.classList.toggle('active', b.dataset.trsub === id));
    $('tr_sub_box')?.classList.toggle('hidden', id !== 'box');
    for (const k in window._trainerSubtabs) {
      const s = window._trainerSubtabs[k];
      $(s.paneId)?.classList.toggle('hidden', k !== id);
      if (k === id && s.onShow) { try { s.onShow(); } catch (e) { console.error('subtab ' + k, e); } }
    }
  }
  window.registerTrainerSubtab = registerTrainerSubtab;
  // declared panels placed "in:trainer|..." (host.add_panel) become sub-tabs here; the
  // desktop app and a page without this module take the panel's fallback place
  if (window.CIMPanels) CIMPanels.registerHost('trainer', (spec, el, p) => registerTrainerSubtab({
    id: spec.id, label: spec.title, feature: spec.feature || undefined, paneId: el.id,
    onShow: () => p.refresh() }));

  document.addEventListener('keydown', trKeyNav);

  // expose the handlers the pane markup calls
  Object.assign(window, {
    trInit, trOnSetChange, trBuildSet, trClearSet, trDeleteSet,
    trLoadFolders, trFolderChange, trRenameSet,
    trAutoLabel, trAutoLabelCancel, trAlPromptInput,
    trOpen, trPick, trPickByPath, trStartTraining, trChangePage, trRedraw,
    trSnap, trSnapAll, trLoadRuns,
    trValidate, trAccept, onBoxesSaved,
    trSetGallerySafe, trClassChanged,
    trPresetSelect, trPresetReload, trPresetOverwrite, trPresetNew, trPresetDelete,
    trBackendChange, trSubtab,
  });
})();

// -- registration with the core UI -------------------------------------------
(function () {
  function init() {
    if (window.registerLeftTab) registerLeftTab({ id: "trainer", onShow: trInit });   // the tabs themselves: module.py
    if (window.registerControlButton) {
      registerControlButton("ai_tooling_links", {label: _t("trainer.ui.tab"), onclick: "setPane('trainer')",
        feature: "tab.trainer", variant: "neutral"});
    }
  }
  if (document.readyState === "loading") window.addEventListener("DOMContentLoaded", init);
  else init();
})();