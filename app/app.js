/* FLP Tool — интерфейс (WebView2 / Electron). Вся логика рендера живёт в Python-бэкенде (flp_bridge.py). */
(function () {
  'use strict';

  const I18N = window.AppI18n;
  const t = I18N.t;

  const $ = (id) => document.getElementById(id);

  const S = {
    cfg: null,
    keywords: [],
    defaults: { tag_keywords: [], bitrates: [], depths: [] },
    fl: null,
    autoFl: null,
    items: [],
    running: false,
    logs: [],
    status: { mode: 'ready', progress: 0 },
    dialog: null,
    settings: { open: false, hint: null },
    tagsDlg: { open: false, keywords: [], hint: null },
    bridgeDown: false,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  // ------------------------------------------------------------------ RPC
  async function call(cmd, payload) {
    let res;
    try {
      res = await window.api.rpc(cmd, payload || {});
    } catch (e) {
      res = { ok: false, code: 'bridge_down', error: String(e) };
    }
    if (!res) res = { ok: false, code: 'bridge_down', error: 'no response' };
    if (!res.ok) {
      if (res.code === 'bridge_down' || res.code === 'timeout') {
        onBridgeDown(res.code || '?');
      }
      return { ok: false, code: res.code, error: res.error };
    }
    return Object.assign({ ok: true }, res.result || {});
  }

  function onBridgeDown(code) {
    if (S.bridgeDown) return;
    S.bridgeDown = true;
    S.running = false;
    appendLog(t('log.bridgeDown', { code: code }), 'err');
    applyRunningState();
  }

  // ------------------------------------------------------------------ log
  const LOG_COLORS = {
    info: 'text-on-surface-variant',
    ok: 'text-on-surface',
    accent: 'text-on-surface',
    warn: 'text-warning',
    err: 'text-error',
  };

  function appendLog(msg, level, ts) {
    if (!msg) return;
    const list = $('log-list');
    const row = el('div', 'flex gap-md');
    row.appendChild(el('span', 'text-on-surface-variant/70 shrink-0', ts || nowTs()));
    row.appendChild(el('span', LOG_COLORS[level] || LOG_COLORS.info, msg));
    list.appendChild(row);
    while (list.children.length > 1500) list.removeChild(list.firstChild);
    list.scrollTop = list.scrollHeight;
  }

  function nowTs() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function clearLog() {
    S.logs = [];
    $('log-list').textContent = '';
  }

  // ------------------------------------------------------------------ controls
  function applyFormatButtons() {
    document.querySelectorAll('.format-btn').forEach((btn) => {
      const on = (S.cfg.formats || []).includes(btn.dataset.format);
      btn.setAttribute('aria-pressed', String(on));
      btn.disabled = S.running;
      btn.classList.remove('border-outline', 'bg-surface-container-high', 'text-on-surface',
        'border-outline-variant', 'bg-surface-container-low', 'text-on-surface-variant',
        'hover:border-outline', 'hover:text-on-surface');
      if (on) {
        btn.classList.add('border-outline', 'bg-surface-container-high', 'text-on-surface');
      } else {
        btn.classList.add('border-outline-variant', 'bg-surface-container-low', 'text-on-surface-variant',
          'hover:border-outline', 'hover:text-on-surface');
      }
    });
  }

  function applyBitrateButtons() {
    const current = String(S.cfg.mp3_bitrate);
    document.querySelectorAll('.bitrate-btn').forEach((btn) => {
      const on = btn.dataset.bitrate === current;
      btn.setAttribute('aria-pressed', String(on));
      btn.classList.remove('bg-primary', 'text-on-primary', 'bg-transparent', 'text-on-surface-variant', 'hover:text-on-surface');
      if (on) {
        btn.classList.add('bg-primary', 'text-on-primary');
      } else {
        btn.classList.add('bg-transparent', 'text-on-surface-variant', 'hover:text-on-surface');
      }
    });
  }

  function applyDepthButtons() {
    const current = String(S.cfg.wav_depth);
    document.querySelectorAll('.depth-btn').forEach((btn) => {
      const on = btn.dataset.depth === current;
      btn.setAttribute('aria-pressed', String(on));
      btn.classList.remove('bg-primary', 'text-on-primary', 'bg-transparent', 'text-on-surface-variant', 'hover:text-on-surface');
      if (on) {
        btn.classList.add('bg-primary', 'text-on-primary');
      } else {
        btn.classList.add('bg-transparent', 'text-on-surface-variant', 'hover:text-on-surface');
      }
    });
  }

  function applyToggle(btn, on, disabled) {
    btn.setAttribute('aria-checked', String(on));
    btn.disabled = !!disabled;
    const thumb = btn.querySelector('.opt-thumb');
    btn.classList.toggle('border-primary', on);
    btn.classList.toggle('bg-primary', on);
    btn.classList.toggle('border-outline', !on);
    btn.classList.toggle('bg-surface-container', !on);
    if (thumb) {
      thumb.classList.toggle('translate-x-4', on);
      thumb.classList.toggle('bg-on-primary', on);
      thumb.classList.toggle('translate-x-0.5', !on);
      thumb.classList.toggle('bg-on-surface-variant', !on);
    }
  }

  function applyToggles() {
    document.querySelectorAll('.opt-toggle').forEach((btn) => {
      const key = btn.dataset.optKey;
      applyToggle(btn, !!S.cfg[key], S.running);
    });
    applyTagsSubmenu();
  }

  function applyTagsSubmenu() {
    const sub = $('tags-submenu');
    if (!sub) return;
    const open = !!(S.cfg && S.cfg.remove_tags);
    sub.setAttribute('data-open', String(open));
    sub.setAttribute('aria-hidden', String(!open));
  }

  function applyTagFormatChecks() {
    const sel = S.cfg && Array.isArray(S.cfg.tag_formats) ? S.cfg.tag_formats : ['mp3', 'wav', 'stems'];
    const dis = S.running || S.bridgeDown;
    document.querySelectorAll('.tag-format-chk').forEach((chk) => {
      const fmt = String(chk.value || '').toLowerCase();
      const on = sel.includes(fmt);
      chk.checked = on;
      chk.disabled = dis;
      const label = chk.closest('label');
      if (!label) return;
      const box = label.querySelector('.chk-box');
      const text = label.querySelector('[data-tag-format-label]');
      if (box) {
        box.classList.remove('border-primary', 'bg-primary', 'text-on-primary',
          'border-outline', 'bg-surface-container', 'text-transparent',
          'group-hover/chk:border-on-surface-variant');
        if (on) {
          box.classList.add('border-primary', 'bg-primary', 'text-on-primary');
        } else {
          box.classList.add('border-outline', 'bg-surface-container', 'text-transparent',
            'group-hover/chk:border-on-surface-variant');
        }
      }
      if (text) {
        text.classList.remove('text-on-surface', 'text-on-surface-variant', 'group-hover/chk:text-on-surface');
        if (on) {
          text.classList.add('text-on-surface');
        } else {
          text.classList.add('text-on-surface-variant', 'group-hover/chk:text-on-surface');
        }
      }
    });
  }

  function updateQualityState() {
    const sel = S.cfg.formats || [];
    const editable = !S.running;
    const mp3On = editable && sel.includes('mp3');
    const wavOn = editable && (sel.includes('wav') || sel.includes('stems'));
    document.querySelectorAll('.bitrate-btn').forEach((b) => { b.disabled = !mp3On; });
    document.querySelectorAll('.depth-btn').forEach((b) => { b.disabled = !wavOn; });
    $('label-bitrate').classList.toggle('text-on-surface-variant', mp3On);
    $('label-bitrate').classList.toggle('text-[#5A5A5A]', !mp3On);
    $('label-depth').classList.toggle('text-on-surface-variant', wavOn);
    $('label-depth').classList.toggle('text-[#5A5A5A]', !wavOn);
  }

  function updateAdvSummary() {
    const parts = [];
    const n = S.keywords.length;
    if (S.cfg.remove_tags) {
      parts.push(t('adv.tagsOn', { n: n, word: I18N.words(n) }));
    } else {
      parts.push(t('adv.tagsOff'));
    }
    if (S.cfg.skip_existing) parts.push(t('adv.skip'));
    if (S.cfg.per_project_folder) parts.push(t('adv.folder'));
    if (S.cfg.beep) parts.push(t('adv.sound'));
    $('advanced-summary').textContent = parts.length ? parts.join(' · ') : t('adv.summaryNone');
  }

  function updateDictRow() {
    const n = S.keywords.length;
    $('dict-subtitle').textContent = t('adv.dict.count', { n: n, word: I18N.words(n) });
    updateAdvSummary();
  }

  function syncControlsFromCfg() {
    $('output-path').value = S.cfg.out_dir || '';
    applyFormatButtons();
    applyBitrateButtons();
    applyDepthButtons();
    applyToggles();
    applyTagFormatChecks();
    updateQualityState();
    updateDictRow();
  }

  function applyRunningState() {
    const running = S.running;
    const dis = running || S.bridgeDown;
    ['btn-settings', 'btn-add-files', 'btn-add-folder', 'btn-clear-queue', 'btn-open-out', 'btn-browse-out', 'btn-edit-dict'].forEach((id) => {
      const b = $(id);
      if (b) b.disabled = dis;
    });
    $('output-path').disabled = running;
    document.querySelectorAll('.format-btn').forEach((b) => { b.disabled = dis; });
    document.querySelectorAll('.opt-toggle').forEach((b) => { b.disabled = dis; });
    applyTagFormatChecks();
    $('btn-render').disabled = dis;
    $('btn-render-label').textContent = running ? t('dock.renderingBtn') : t('dock.render');
    const stop = $('btn-stop');
    stop.disabled = !running;
    stop.classList.toggle('stop-active', running);
    updateQualityState();
    renderQueue();
  }

  // ------------------------------------------------------------------ queue
  const BADGE_BASE = 'px-sm py-xs rounded-full bg-surface-container-high font-label text-label-sm';

  function statusBadge(item) {
    const st = item.status || 'pending';
    if (st === 'done' && item.warning) {
      return { label: t('status.warning'), cls: BADGE_BASE + ' bg-warning/15 text-warning' };
    }
    switch (st) {
      case 'done': return { label: t('status.done'), cls: BADGE_BASE + ' text-on-surface' };
      case 'rendering': return { label: t('status.rendering'), cls: BADGE_BASE + ' text-on-surface' };
      case 'skipped': return { label: t('status.skipped'), cls: BADGE_BASE + ' text-on-surface-variant' };
      case 'error': return { label: t('status.error'), cls: BADGE_BASE + ' bg-error/15 text-error' };
      default: return { label: t('status.pending'), cls: BADGE_BASE + ' text-on-surface-variant' };
    }
  }

  function itemSubtitle(item) {
    const st = item.status || 'pending';
    if (st === 'error' && item.error) {
      return { text: t('queue.sub.error', { text: item.error }), cls: 'text-error' };
    }
    if (st === 'done' && item.warning) {
      return { text: t('queue.sub.warning', { text: item.warning }), cls: 'text-warning' };
    }
    if (st === 'done') {
      const outs = item.outputs || [];
      if (outs.length === 1) return { text: outs[0], cls: 'text-on-surface-variant' };
      if (outs.length > 1) {
        const names = outs.slice(0, 3).join(', ');
        const more = outs.length > 3 ? t('queue.sub.more', { n: outs.length - 3 }) : '';
        return { text: t('queue.sub.files', { n: outs.length, names: names, more: more }), cls: 'text-on-surface-variant' };
      }
      return { text: t('queue.sub.done'), cls: 'text-on-surface-variant' };
    }
    if (st === 'rendering') return { text: t('queue.sub.rendering'), cls: 'text-on-surface' };
    if (st === 'skipped') return { text: t('queue.sub.skipped'), cls: 'text-on-surface-variant' };
    if (item.source === 'zip') return { text: t('queue.sub.zip', { member: item.member }), cls: 'text-on-surface-variant' };
    if (item.source === 'folder') return { text: t('queue.sub.folder', { path: item.source_path }), cls: 'text-on-surface-variant' };
    return { text: t('queue.sub.flp', { path: item.source_path }), cls: 'text-on-surface-variant' };
  }

  function renderQueue() {
    if (!S.cfg) return;
    const items = S.items || [];
    $('project-count').textContent = String(items.length);
    const empty = $('queue-empty');
    const rows = $('queue-rows');
    rows.textContent = '';
    if (!items.length) {
      empty.hidden = false;
      rows.hidden = true;
      return;
    }
    empty.hidden = true;
    rows.hidden = false;

    items.forEach((item, idx) => {
      const row = el('div', 'flex items-center justify-between gap-lg px-lg py-md hover:bg-surface-container-high/50 transition-colors duration-state-change ease-state-change');

      const left = el('div', 'flex flex-col gap-xs min-w-0 flex-1');
      const nameEl = el('span', 'font-title text-title-sm text-on-surface truncate', item.name);
      nameEl.title = item.name;
      left.appendChild(nameEl);
      const sub = itemSubtitle(item);
      const subEl = el('p', 'font-body text-body-sm truncate ' + sub.cls, sub.text);
      subEl.title = sub.text;
      left.appendChild(subEl);
      row.appendChild(left);

      const right = el('div', 'flex items-center gap-sm shrink-0');

      if (item.tags && item.tags.length) {
        right.appendChild(el('span', 'px-sm py-xs rounded-full bg-surface-container-high text-on-surface-variant font-label text-label-sm tabular-nums',
          t('queue.tags', { n: item.tags.length })));
      }

      const badge = statusBadge(item);
      right.appendChild(el('span', badge.cls, badge.label));

      const actions = el('div', 'flex items-center gap-xs');

      const openBtn = el('button', 'inline-flex items-center justify-center w-7 h-7 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container-high focus-visible:outline focus-visible:outline-1 focus-visible:outline-primary transition-colors duration-state-change ease-state-change cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed disabled:pointer-events-none');
      openBtn.type = 'button';
      openBtn.disabled = S.bridgeDown;
      openBtn.title = t('queue.openLocation');
      openBtn.setAttribute('aria-label', t('queue.openLocationAria', { name: item.name }));
      openBtn.appendChild(el('span', 'material-symbols-outlined text-[16px]', 'folder_open'));
      openBtn.querySelector('span').setAttribute('aria-hidden', 'true');
      openBtn.addEventListener('click', async () => {
        const r = await call('open_item', { index: idx });
        if (!r.ok && r.code !== 'bridge_down') {
          await showDialog({
            title: t('dlg.openItem.title'),
            message: r.error || '',
            okText: t('common.ok'),
          });
        }
      });
      actions.appendChild(openBtn);

      const rm = el('button', 'inline-flex items-center justify-center w-7 h-7 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container-high focus-visible:outline focus-visible:outline-1 focus-visible:outline-primary transition-colors duration-state-change ease-state-change cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed disabled:pointer-events-none');
      rm.type = 'button';
      rm.disabled = S.running || S.bridgeDown;
      rm.setAttribute('aria-label', t('queue.removeAria', { name: item.name }));
      rm.appendChild(el('span', 'material-symbols-outlined text-[16px]', 'close'));
      rm.querySelector('span').setAttribute('aria-hidden', 'true');
      rm.addEventListener('click', async () => {
        if (S.running) return;
        await call('remove_item', { index: idx });
      });
      actions.appendChild(rm);
      right.appendChild(actions);
      row.appendChild(right);
      rows.appendChild(row);
    });
  }

  // ------------------------------------------------------------------ status
  function summarySub(st) {
    let s = t('dock.sub', { d: st.done || 0, s: st.skipped || 0, e: st.errors || 0 });
    if (st.warned) s += t('dock.subWarn', { n: st.warned });
    return s;
  }

  function renderStatus() {
    const st = S.status || { mode: 'ready', progress: 0 };
    let title = t('dock.ready');
    let titleCls = 'text-on-surface';
    let sub = t('dock.ready.sub');
    let frac = st.progress || 0;
    switch (st.mode) {
      case 'preparing':
        title = t('dock.rendering', { i: 0, n: st.total || 0 });
        sub = t('dock.preparing');
        frac = 0;
        break;
      case 'running':
        title = t('dock.rendering', { i: (st.idx || 0) + 1, n: st.total || 0 });
        sub = t('dock.rendering.sub', { name: st.name || '' });
        frac = (st.idx || 0) / Math.max(1, st.total || 1);
        break;
      case 'stopping':
        title = t('dock.stopping');
        titleCls = 'text-warning';
        sub = st.sub || '';
        break;
      case 'closing':
        title = t('dock.closing');
        titleCls = 'text-warning';
        sub = st.sub || '';
        break;
      case 'stopped':
        title = t('dock.stopped');
        titleCls = 'text-warning';
        sub = summarySub(st);
        frac = Math.min(1, (st.done + st.skipped) / Math.max(1, st.total || 1));
        break;
      case 'errors':
        title = t('dock.doneErrors', { n: st.errors || 0 });
        titleCls = 'text-error';
        sub = summarySub(st);
        frac = 1;
        break;
      case 'done':
        title = t('dock.done');
        titleCls = 'text-on-surface';
        sub = summarySub(st);
        frac = 1;
        break;
      default:
        break;
    }
    const titleEl = $('status-title');
    titleEl.textContent = title;
    titleEl.className = 'font-title text-title-sm ' + titleCls;
    $('status-sub').textContent = sub;
    $('progress-fill').style.width = Math.max(0, Math.min(100, frac * 100)).toFixed(1) + '%';
  }

  // ------------------------------------------------------------------ generic dialog
  function showDialog(opts) {
    return new Promise((resolve) => {
      if (S.dialog && S.dialog.resolve) S.dialog.resolve(false);
      S.dialog = { resolve: resolve };
      $('dialog-title').textContent = opts.title || '';
      $('dialog-message').textContent = opts.message || '';
      const det = $('dialog-details');
      if (opts.details) {
        det.textContent = opts.details;
        det.hidden = false;
      } else {
        det.textContent = '';
        det.hidden = true;
      }
      const cancelBtn = $('dialog-cancel');
      if (opts.cancelText) {
        cancelBtn.textContent = opts.cancelText;
        cancelBtn.hidden = false;
      } else {
        cancelBtn.hidden = true;
      }
      $('dialog-ok-label').textContent = opts.okText || t('common.ok');
      $('modal-dialog').hidden = false;
      $('dialog-ok').focus();
    });
  }

  function closeDialog(result) {
    $('modal-dialog').hidden = true;
    if (S.dialog && S.dialog.resolve) {
      const r = S.dialog.resolve;
      S.dialog = null;
      r(result);
    }
  }

  // ------------------------------------------------------------------ settings modal
  function setSettingsHint(key, kind, vars) {
    S.settings.hint = key ? { key: key, kind: kind || 'muted', vars: vars || null } : null;
    renderSettingsHint();
  }

  function renderSettingsHint() {
    const elHint = $('settings-hint');
    const h = S.settings.hint;
    if (!h) {
      elHint.hidden = true;
      elHint.textContent = '';
      return;
    }
    elHint.textContent = t(h.key, h.vars);
    elHint.className = 'font-body text-body-sm text-pretty ' + (h.kind === 'error' ? 'text-error' : 'text-on-surface-variant');
    elHint.hidden = false;
  }

  function renderSettingsTexts() {
    const autoEl = $('settings-auto');
    autoEl.textContent = '';
    if (S.autoFl) {
      const prefix = t('settings.autoFound', { version: S.autoFl.version_name, exe: '' });
      autoEl.appendChild(document.createTextNode(prefix));
      autoEl.appendChild(el('span', 'font-mono text-mono-sm text-on-surface', S.autoFl.exe));
    } else {
      autoEl.textContent = t('settings.autoNone');
    }
    renderSettingsHint();
  }

  function applyLangButtons() {
    const cur = I18N.getLang();
    document.querySelectorAll('.lang-btn').forEach((btn) => {
      const on = btn.dataset.lang === cur;
      btn.setAttribute('aria-pressed', String(on));
      btn.classList.remove('bg-primary', 'text-on-primary', 'bg-transparent', 'text-on-surface-variant', 'hover:text-on-surface');
      if (on) {
        btn.classList.add('bg-primary', 'text-on-primary');
      } else {
        btn.classList.add('bg-transparent', 'text-on-surface-variant', 'hover:text-on-surface');
      }
    });
  }

  function openSettings() {
    if (S.running || !S.cfg) return;
    S.settings.open = true;
    S.settings.hint = null;
    $('fl-path').value = S.cfg.fl_path || '';
    renderSettingsTexts();
    $('modal-settings').hidden = false;
    applyLangButtons();
    $('fl-path').focus();
  }

  function closeSettings() {
    S.settings.open = false;
    S.settings.hint = null;
    $('modal-settings').hidden = true;
  }

  async function settingsBrowse() {
    const cur = $('fl-path').value.trim().replace(/^"+|"+$/g, '');
    let init = '';
    if (cur) {
      const looksDir = !/\.[a-z0-9]{2,4}$/i.test(cur);
      init = looksDir ? cur : cur.replace(/[\\/][^\\/]*$/, '');
    }
    if (!init && S.autoFl && S.autoFl.folder) init = S.autoFl.folder;
    const res = await window.api.openExe({
      title: t('settings.dialogFilesTitle'),
      defaultPath: init || undefined,
      filterExe: t('settings.dialogExeFilter'),
      filterAll: t('settings.dialogAllFilter'),
    });
    if (res && !res.canceled && res.paths && res.paths.length) {
      $('fl-path').value = res.paths[0];
      setSettingsHint(null);
    }
  }

  async function settingsSave() {
    const raw = $('fl-path').value.trim().replace(/^"+|"+$/g, '');
    const v = await call('validate_fl', { path: raw });
    if (!v.ok) {
      if (v.code === 'invalid') {
        setSettingsHint('settings.invalidHint', 'error');
      } else {
        setSettingsHint('settings.invalidHint', 'error');
      }
      return;
    }
    const r = await call('set_fl_path', { path: v.resolved || '' });
    if (!r.ok) return;
    S.cfg = r.cfg || S.cfg;
    S.cfg.fl_path = v.resolved || '';
    S.fl = r.fl || null;
    closeSettings();
  }

  async function switchLanguage(lang) {
    const next = lang === 'en' ? 'en' : 'ru';
    if (next === I18N.getLang()) return;
    I18N.setLang(next);
    S.cfg.lang = next;
    await call('set_lang', { lang: next });
    applyLanguage();
  }

  // ------------------------------------------------------------------ tag dictionary modal
  function parseKeywords(text) {
    const parts = String(text || '').split(/[,;\n]+/);
    const out = [];
    const seen = new Set();
    parts.forEach((p) => {
      const k = p.split(/\s+/).filter(Boolean).join(' ');
      if (k && !seen.has(k.toLocaleLowerCase())) {
        seen.add(k.toLocaleLowerCase());
        out.push(k);
      }
    });
    return out;
  }

  function normalizeKeywords(list) {
    const out = [];
    const seen = new Set();
    (list || []).forEach((kw) => {
      if (typeof kw !== 'string') return;
      const k = kw.split(/\s+/).filter(Boolean).join(' ');
      if (k && !seen.has(k.toLocaleLowerCase())) {
        seen.add(k.toLocaleLowerCase());
        out.push(k);
      }
    });
    return out;
  }

  function setTagsHint(key, kind, vars) {
    S.tagsDlg.hint = key ? { key: key, kind: kind || 'warn', vars: vars || null } : null;
    renderTagsHint();
  }

  function renderTagsHint() {
    const hEl = $('tags-hint');
    const h = S.tagsDlg.hint;
    if (!h) {
      hEl.hidden = true;
      hEl.textContent = '';
      return;
    }
    hEl.textContent = t(h.key, h.vars);
    hEl.className = 'font-body text-body-sm min-h-[16px] ' + (h.kind === 'ok' ? 'text-[#7BD88F]' : (h.kind === 'muted' ? 'text-on-surface-variant' : 'text-warning'));
    hEl.hidden = false;
  }

  function renderTagsChips() {
    const kws = S.tagsDlg.keywords || [];
    $('tag-count').textContent = kws.length + ' ' + I18N.words(kws.length);
    const box = $('tags-container');
    box.textContent = '';
    kws.forEach((kw) => {
      const chip = el('span', 'tag-chip inline-flex items-center gap-xs pl-md pr-sm py-xs rounded-full bg-surface-container-high border border-outline-variant text-on-surface font-body text-body-md');
      chip.appendChild(el('span', '', kw));
      const btn = el('button', 'remove-tag inline-flex items-center justify-center w-5 h-5 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container transition-colors cursor-pointer');
      btn.type = 'button';
      btn.setAttribute('aria-label', t('tags.removeAria', { kw: kw }));
      const icon = el('span', 'material-symbols-outlined text-[14px]', 'close');
      icon.setAttribute('aria-hidden', 'true');
      btn.appendChild(icon);
      btn.addEventListener('click', () => {
        S.tagsDlg.keywords = S.tagsDlg.keywords.filter((k) => k !== kw);
        renderTagsChips();
        setTagsHint(null);
      });
      chip.appendChild(btn);
      box.appendChild(chip);
    });
  }

  function openTags() {
    if (S.running || !S.cfg) return;
    S.tagsDlg.open = true;
    S.tagsDlg.keywords = normalizeKeywords(S.keywords);
    S.tagsDlg.hint = null;
    $('new-tag-input').value = '';
    renderTagsChips();
    renderTagsHint();
    $('modal-tags').hidden = false;
    $('new-tag-input').focus();
  }

  function closeTags() {
    S.tagsDlg.open = false;
    S.tagsDlg.hint = null;
    $('modal-tags').hidden = true;
  }

  function tagsAdd() {
    const raw = $('new-tag-input').value;
    const parts = parseKeywords(raw);
    if (!parts.length) {
      setTagsHint('tags.hintEmpty', 'warn');
      $('new-tag-input').focus();
      return;
    }
    const existing = new Set(S.tagsDlg.keywords.map((k) => k.toLocaleLowerCase()));
    const added = [];
    const dup = [];
    parts.forEach((p) => {
      const low = p.toLocaleLowerCase();
      if (existing.has(low)) {
        dup.push(p);
      } else {
        existing.add(low);
        S.tagsDlg.keywords.push(p);
        added.push(p);
      }
    });
    $('new-tag-input').value = '';
    if (added.length) {
      renderTagsChips();
      const box = $('tags-container');
      box.parentElement.scrollTop = box.parentElement.scrollHeight;
    }
    if (dup.length && added.length) {
      setTagsHint('tags.hintAddedDup', 'ok', { added: added.join(', '), dup: dup.join(', ') });
    } else if (dup.length) {
      setTagsHint('tags.hintDup', 'warn', { list: dup.join(', ') });
    } else {
      setTagsHint('tags.hintAdded', 'ok', { list: added.join(', ') });
    }
    $('new-tag-input').focus();
  }

  async function tagsSave() {
    const r = await call('update_settings', { patch: { tag_keywords: S.tagsDlg.keywords } });
    if (!r.ok) return;
    S.cfg = r.cfg || S.cfg;
    S.keywords = r.keywords || normalizeKeywords(S.tagsDlg.keywords);
    closeTags();
    updateDictRow();
  }

  // ------------------------------------------------------------------ language
  function applyLanguage() {
    I18N.applyStatic();
    document.title = 'FLP Tool';
    $('output-path').value = S.cfg.out_dir || '';
    applyLangButtons();
    applyFormatButtons();
    applyBitrateButtons();
    applyDepthButtons();
    applyToggles();
    applyTagFormatChecks();
    updateQualityState();
    updateDictRow();
    renderQueue();
    renderStatus();
    applyRunningState();
    renderSettingsTexts();
    if (S.settings.open) $('fl-path').value = $('fl-path').value;
    if (S.tagsDlg.open) {
      renderTagsChips();
      renderTagsHint();
    }
  }

  // ------------------------------------------------------------------ queue actions
  async function addPaths(paths, lastDir, fromDrop) {
    if (S.running) {
      if (fromDrop) appendLog(t('log.dropDuringRender'), 'warn');
      return;
    }
    const r = await call('add_paths', { paths: paths, last_dir: lastDir || '' });
    if (!r.ok) return;
    if (!r.added) {
      if (fromDrop) {
        appendLog(t('log.dropNoProjects'), 'warn');
      } else {
        await showDialog({
          title: t('dlg.noProjects.title'),
          message: t('dlg.noProjects.msg'),
          okText: t('common.understood'),
        });
      }
    }
  }

  async function handleDroppedPaths(paths) {
    if (!paths || !paths.length) return;
    if (S.running) {
      appendLog(t('log.dropDuringRender'), 'warn');
      return;
    }
    const first = paths[0];
    const dir = first.replace(/[\\/][^\\/]*$/, '');
    await addPaths(paths, dir, true);
  }

  async function addFiles() {
    if (S.running) return;
    const res = await window.api.openFiles({
      title: t('dlgFiles.title'),
      defaultPath: S.cfg.last_dir || undefined,
      filterProjects: t('dlgFiles.projectsFilter'),
      filterFlp: t('dlgFiles.filterFlp'),
      filterZip: t('dlgFiles.filterZip'),
      filterAll: t('dlgFiles.allFiles'),
    });
    if (!res || res.canceled || !res.paths || !res.paths.length) return;
    const first = res.paths[0];
    const dir = first.replace(/[\\/][^\\/]*$/, '');
    await addPaths(res.paths, dir, false);
  }

  async function addFolder() {
    if (S.running) return;
    const res = await window.api.openFolder({
      title: t('dlgFolder.title'),
      defaultPath: S.cfg.last_dir || undefined,
    });
    if (!res || res.canceled || !res.paths || !res.paths.length) return;
    const folder = res.paths[0];
    await addPaths([folder], folder, false);
  }

  async function clearQueue() {
    if (S.running || !S.items.length) return;
    await call('clear_queue');
  }

  async function browseOut() {
    if (S.running) return;
    const cur = $('output-path').value.trim();
    const res = await window.api.openFolder({
      title: t('dlgOut.title'),
      defaultPath: /[\\/]/.test(cur) ? cur : undefined,
    });
    if (!res || res.canceled || !res.paths || !res.paths.length) return;
    const folder = res.paths[0];
    $('output-path').value = folder;
    const r = await call('update_settings', { patch: { out_dir: folder } });
    if (r.ok) S.cfg = r.cfg || S.cfg;
  }

  async function commitOutDir() {
    let val = $('output-path').value.trim();
    if (!val) val = S.cfg.out_dir || '';
    $('output-path').value = val;
    const r = await call('update_settings', { patch: { out_dir: val } });
    if (r.ok) {
      S.cfg = r.cfg || S.cfg;
      $('output-path').value = S.cfg.out_dir || val;
    }
  }

  async function openOutFolder() {
    const p = $('output-path').value.trim();
    const r = await call('open_out', { path: p });
    if (!r.ok) {
      await showDialog({
        title: t('dlg.openOut.title'),
        message: r.error || '',
        okText: t('common.ok'),
      });
    }
  }

  function handleStartError(r) {
    const code = r.code;
    if (code === 'no_items') {
      return showDialog({ title: t('dlg.noItems.title'), message: t('dlg.noItems.msg'), okText: t('common.understood') });
    }
    if (code === 'fl_not_found') {
      return showDialog({
        title: t('dlg.flNotFound.title'),
        message: r.custom ? t('dlg.flNotFoundCustom.msg') : t('dlg.flNotFound.msg'),
        okText: t('common.ok'),
      });
    }
    if (code === 'fl_running') {
      return showDialog({ title: t('dlg.flRunning.title'), message: t('dlg.flRunning.msg'), okText: t('common.understood') });
    }
    if (code === 'mkdir') {
      return showDialog({ title: t('dlg.mkdir.title'), message: (r.path || '') + '\n\n' + (r.detail || ''), okText: t('common.ok') });
    }
    if (code !== 'bridge_down' && code !== 'timeout') {
      return showDialog({ title: 'FLP Tool', message: r.error || '', okText: t('common.ok') });
    }
    return Promise.resolve();
  }

  async function startRender() {
    if (S.running || S.bridgeDown) return;
    let r = await call('start_render', {});
    if (!r.ok) {
      await handleStartError(r);
      return;
    }
    if (r.needs_tag_confirm) {
      const ok = await showDialog({
        title: t('dlg.tags.title'),
        message: t('dlg.tags.msg', { n: r.total || 0 }),
        details: r.details || '',
        okText: t('dlg.tags.ok'),
        cancelText: t('common.cancel'),
      });
      if (!ok) {
        await call('cancel_render_start');
        return;
      }
      r = await call('start_render', { confirm_tags: true });
      if (!r.ok) {
        await handleStartError(r);
        return;
      }
    }
  }

  async function stopRender() {
    if (!S.running) return;
    await call('stop_render', {});
  }

  async function handleCloseRequest() {
    if (S.running) {
      const ok = await showDialog({
        title: t('dlg.close.title'),
        message: t('dlg.close.msg'),
        okText: t('dlg.close.ok'),
        cancelText: t('dlg.close.cancel'),
      });
      if (!ok) return;
      S.status = Object.assign({}, S.status, { mode: 'closing', relative: 'closing' });
      renderStatus();
      $('status-title').textContent = t('dock.closing');
      $('status-title').className = 'font-title text-title-sm text-warning';
      await window.api.confirmClose();
      return;
    }
    await window.api.confirmClose();
  }

  // ------------------------------------------------------------------ backend events
  function handleEvent(msg) {
    if (!msg || !msg.event) return;
    switch (msg.event) {
      case 'log':
        appendLog(msg.msg, msg.level, msg.ts);
        break;
      case 'queue':
        S.items = msg.items || [];
        renderQueue();
        break;
      case 'running':
        S.running = !!msg.running;
        if (S.running) {
          S.status = { mode: 'preparing', idx: 0, total: (S.items || []).length, progress: 0 };
        }
        applyRunningState();
        renderStatus();
        break;
      case 'progress':
        S.status = {
          mode: 'running',
          idx: msg.idx || 0,
          total: msg.total || 0,
          name: msg.name || '',
          progress: (msg.idx || 0) / Math.max(1, msg.total || 1),
        };
        renderStatus();
        break;
      case 'stopping':
        S.status = Object.assign({}, S.status, { mode: 'stopping' });
        renderStatus();
        appendLog(t('log.stop'), 'warn');
        $('btn-stop').disabled = true;
        break;
      case 'done': {
        S.running = false;
        const st = {
          done: msg.done || 0,
          skipped: msg.skipped || 0,
          errors: msg.errors || 0,
          warned: msg.warned || 0,
          total: msg.total || 1,
        };
        if (msg.stopped) {
          st.mode = 'stopped';
          st.progress = Math.min(1, (st.done + st.skipped) / Math.max(1, st.total));
        } else if (st.errors) {
          st.mode = 'errors';
          st.progress = 1;
        } else {
          st.mode = 'done';
          st.progress = 1;
        }
        S.status = st;
        applyRunningState();
        renderStatus();
        break;
      }
      case 'fl':
        S.fl = msg.fl || null;
        break;
      case 'bridge_down':
        onBridgeDown(msg.code || '?');
        break;
      default:
        break;
    }
  }

  // ------------------------------------------------------------------ bindings
  function bindUI() {
    $('btn-settings').addEventListener('click', openSettings);
    $('btn-add-files').addEventListener('click', addFiles);
    $('btn-add-folder').addEventListener('click', addFolder);
    $('btn-clear-queue').addEventListener('click', clearQueue);
    $('btn-clear-log').addEventListener('click', clearLog);
    $('btn-browse-out').addEventListener('click', browseOut);
    $('btn-open-out').addEventListener('click', openOutFolder);
    $('btn-edit-dict').addEventListener('click', openTags);
    $('btn-render').addEventListener('click', startRender);
    $('btn-stop').addEventListener('click', stopRender);

    const outInput = $('output-path');
    outInput.addEventListener('change', commitOutDir);
    outInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        outInput.blur();
      }
    });

    const advTrigger = $('advanced-trigger');
    const advPanel = $('advanced-panel');
    const advChevron = $('advanced-chevron');
    if (advTrigger && advPanel) {
      advTrigger.addEventListener('click', () => {
        const open = advPanel.getAttribute('data-open') !== 'true';
        advPanel.setAttribute('data-open', String(open));
        advPanel.setAttribute('aria-hidden', String(!open));
        advTrigger.setAttribute('aria-expanded', String(open));
        if (advChevron) advChevron.classList.toggle('rotate-180', open);
      });
    }

    document.querySelectorAll('.tag-format-chk').forEach((chk) => {
      chk.addEventListener('change', async () => {
        if (S.running || S.bridgeDown) return;
        const chosen = [];
        document.querySelectorAll('.tag-format-chk').forEach((c) => {
          if (c.checked) chosen.push(String(c.value || '').toLowerCase());
        });
        const ordered = ['mp3', 'wav', 'stems'].filter((m) => chosen.includes(m));
        S.cfg.tag_formats = ordered;
        applyTagFormatChecks();
        const r = await call('update_settings', { patch: { tag_formats: ordered } });
        if (r.ok) {
          S.cfg = r.cfg || S.cfg;
          applyTagFormatChecks();
        }
      });
    });

    document.querySelectorAll('.format-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (S.running) return;
        const fmt = btn.dataset.format;
        const cur = (S.cfg.formats || []).slice();
        const i = cur.indexOf(fmt);
        if (i >= 0) {
          if (cur.length <= 1) return; // хотя бы один формат должен остаться
          cur.splice(i, 1);
        } else {
          cur.push(fmt);
        }
        const ordered = ['mp3', 'wav', 'stems'].filter((m) => cur.includes(m));
        S.cfg.formats = ordered;
        applyFormatButtons();
        updateQualityState();
        const r = await call('update_settings', { patch: { formats: ordered } });
        if (r.ok) {
          S.cfg = r.cfg || S.cfg;
          applyFormatButtons();
          updateQualityState();
        }
      });
    });

    document.querySelectorAll('.bitrate-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (btn.disabled || S.running) return;
        const val = parseInt(btn.dataset.bitrate, 10);
        S.cfg.mp3_bitrate = val;
        applyBitrateButtons();
        const r = await call('update_settings', { patch: { mp3_bitrate: val } });
        if (r.ok) {
          S.cfg = r.cfg || S.cfg;
          applyBitrateButtons();
        }
      });
    });

    document.querySelectorAll('.depth-btn').forEach((btn) => {
      btn.addEventListener('click', async () => {
        if (btn.disabled || S.running) return;
        const val = btn.dataset.depth;
        S.cfg.wav_depth = val;
        applyDepthButtons();
        const r = await call('update_settings', { patch: { wav_depth: val } });
        if (r.ok) {
          S.cfg = r.cfg || S.cfg;
          applyDepthButtons();
        }
      });
    });

    document.querySelectorAll('.opt-toggle').forEach((btn) => {
      btn.addEventListener('click', async (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (btn.disabled || S.running) return;
        const key = btn.dataset.optKey;
        const next = btn.getAttribute('aria-checked') !== 'true';
        S.cfg[key] = next;
        applyToggle(btn, next, S.running);
        updateDictRow();
        const r = await call('update_settings', { patch: { [key]: next } });
        if (r.ok) {
          S.cfg = r.cfg || S.cfg;
          if (r.keywords) S.keywords = r.keywords;
          applyToggles();
          applyTagFormatChecks();
          updateDictRow();
        }
      });
    });

    // settings modal
    $('btn-settings-close').addEventListener('click', closeSettings);
    $('btn-settings-cancel').addEventListener('click', closeSettings);
    $('btn-settings-save').addEventListener('click', settingsSave);
    $('btn-fl-browse').addEventListener('click', settingsBrowse);
    $('btn-settings-reset').addEventListener('click', () => {
      $('fl-path').value = '';
      setSettingsHint('settings.resetHint', 'muted');
      $('fl-path').focus();
    });
    $('fl-path').addEventListener('input', () => {
      if (S.settings.hint && S.settings.hint.kind === 'error') setSettingsHint(null);
    });
    $('modal-settings').addEventListener('mousedown', (e) => {
      if (e.target === $('modal-settings')) closeSettings();
    });

    // tags modal
    $('btn-tags-close').addEventListener('click', closeTags);
    $('btn-tags-cancel').addEventListener('click', closeTags);
    $('btn-tags-save').addEventListener('click', tagsSave);
    $('add-tag-btn').addEventListener('click', tagsAdd);
    $('btn-tags-reset').addEventListener('click', () => {
      S.tagsDlg.keywords = normalizeKeywords(S.defaults.tag_keywords || []);
      renderTagsChips();
      setTagsHint('tags.hintReset', 'ok');
    });
    $('new-tag-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        tagsAdd();
      }
    });
    $('modal-tags').addEventListener('mousedown', (e) => {
      if (e.target === $('modal-tags')) closeTags();
    });

    // language buttons (settings modal)
    document.querySelectorAll('.lang-btn').forEach((btn) => {
      btn.addEventListener('click', () => switchLanguage(btn.dataset.lang));
    });

    // generic dialog
    $('dialog-ok').addEventListener('click', () => closeDialog(true));
    $('dialog-cancel').addEventListener('click', () => closeDialog(false));

    // Esc
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if (!$('modal-dialog').hidden) {
        closeDialog(false);
      } else if ($('modal-settings').hidden === false) {
        closeSettings();
      } else if ($('modal-tags').hidden === false) {
        closeTags();
      }
    });

    // drag & drop
    const root = $('app-root');
    let dragDepth = 0;
    window.addEventListener('dragenter', (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes('Files')) return;
      e.preventDefault();
      dragDepth += 1;
      root.classList.add('drag-active');
    });
    window.addEventListener('dragover', (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes('Files')) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = S.running ? 'none' : 'copy';
    });
    window.addEventListener('dragleave', (e) => {
      e.preventDefault();
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) root.classList.remove('drag-active');
    });
    window.addEventListener('drop', async (e) => {
      e.preventDefault();
      dragDepth = 0;
      root.classList.remove('drag-active');
      const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
      const paths = files.map((f) => window.api.pathForFile(f)).filter(Boolean);
      if (!paths.length) return; // в WebView2 пути приходят через onDropped
      await handleDroppedPaths(paths);
    });

    // WebView2 (pywebview): полные пути перетащенных файлов из Python
    if (window.api.onDropped) {
      window.api.onDropped(async (paths) => {
        root.classList.remove('drag-active');
        await handleDroppedPaths(paths);
      });
    }
  }

  // ------------------------------------------------------------------ init
  async function init() {
    bindUI();
    window.api.onEvent(handleEvent);
    window.api.onCloseRequest(handleCloseRequest);

    const r = await call('init');
    if (!r.ok) {
      appendLog(t('log.bridgeDown', { code: r.code || '?' }), 'err');
      return;
    }
    S.cfg = r.cfg || {};
    S.keywords = r.keywords || [];
    S.defaults = r.defaults || S.defaults;
    S.fl = r.fl || null;
    S.autoFl = r.auto_fl || null;
    S.items = r.items || [];
    S.running = !!r.running;
    I18N.setLang(r.lang || S.cfg.lang || 'ru');
    applyLanguage();
    clearLog();
    (r.startup_logs || []).forEach((l) => appendLog(l.msg, l.level, l.ts));
    syncControlsFromCfg();
    renderQueue();
    renderStatus();
    applyRunningState();
  }

  document.addEventListener('DOMContentLoaded', () => {
    init().catch((e) => {
      try {
        appendLog(String(e && e.stack ? e.stack : e), 'err');
      } catch (_err) { /* ignore */ }
    });
  });
})();
