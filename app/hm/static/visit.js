/* Einsatz-Seite: 4 Pflicht-Reiter, Fotos über die Outbox, lokaler Snapshot für Offline-Betrieb.
 * Ohne Netz: Start (property.html), Abschluss und Ende laufen ebenfalls über die Outbox. In der
 * Offline-Hülle (/offline/einsatz, vom Service Worker für /e/<id> geliefert) ist HM_STATE null
 * und der Zustand kommt komplett aus IndexedDB. */
(function () {
  'use strict';
  const SERVER = window.HM_STATE;   // null = Offline-Hülle
  const VID = SERVER ? SERVER.visit_id : (location.pathname.match(/\/e\/([0-9a-f-]{36})/) || [])[1];
  const BASE = window.HM_BASE || '';
  const API = `${BASE}/api/e/${VID}`;
  const t = window.t, tv = window.tv, LOC = window.HM_LOCALE;   // Texte aus i18n/<sprache>.xml
  const TAB_LABELS = { 1: t('tab1'), 2: t('tab2'), 3: t('tab3'), 4: t('tab4') };
  const OTHER = 'Sonstiges';   // gespeicherter Wert (bleibt deutsch), Anzeige über tv()
  let S = SERVER;            // aktueller Zustand
  let current = 1;           // aktiver Reiter
  const objectUrls = {};     // photoId -> lokale Vorschau

  // ------------------------------------------------------------ Hilfen
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v === null || v === undefined) continue;
      if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k === 'class') el.className = v;
      else if (k === 'html') el.innerHTML = v;
      else if (k === 'value') el.value = v;
      else if (k === 'checked') el.checked = !!v;
      else el.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false)
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    return el;
  }
  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    const b = crypto.getRandomValues(new Uint8Array(16));
    b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
    const x = [...b].map((v) => v.toString(16).padStart(2, '0')).join('');
    return `${x.slice(0, 8)}-${x.slice(8, 12)}-${x.slice(12, 16)}-${x.slice(16, 20)}-${x.slice(20)}`;
  }
  async function sha256hex(buf) {
    if (!(window.crypto && crypto.subtle)) return '';
    const d = await crypto.subtle.digest('SHA-256', buf);
    return [...new Uint8Array(d)].map((v) => v.toString(16).padStart(2, '0')).join('');
  }
  const now = () => String(Date.now());
  const changesText = (p) => (p.photos ? t('changes_photos', { n: p.total, p: p.photos }) : t('changes', { n: p.total }));
  let snapTimer = null;
  function saveSnapshot(immediate) {
    clearTimeout(snapTimer);
    if (immediate) return Outbox.saveSnapshot(VID, S).catch(() => {});
    snapTimer = setTimeout(() => Outbox.saveSnapshot(VID, S).catch(() => {}), 150);
  }
  // beim Verlassen/Wegwischen der App sofort sichern (sonst ginge die letzte Änderung verloren)
  addEventListener('pagehide', () => saveSnapshot(true));
  document.addEventListener('visibilitychange', () => { if (document.hidden) saveSnapshot(true); });
  function send(method, path, data, kind) {
    saveSnapshot(true);
    return Outbox.enqueue({ visit: VID, kind: kind || 'data', method, url: API + path,
      json: data === undefined ? undefined : JSON.stringify(data),
      headers: { 'Content-Type': 'application/json', 'X-Client-Time': now() } });
  }

  // ------------------------------------------------------------ Fotos
  async function shrink(file) {
    try {
      const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
      const scale = Math.min(1, 2000 / Math.max(bmp.width, bmp.height));
      const c = document.createElement('canvas');
      c.width = Math.round(bmp.width * scale); c.height = Math.round(bmp.height * scale);
      c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
      const blob = await new Promise((r) => c.toBlob(r, 'image/jpeg', 0.85));
      return blob || file;
    } catch (e) { return file; }
  }

  async function addPhotos(files, tab, ref, list, rerender) {
    for (const file of files) {
      const id = uuid();
      const blob = await shrink(file);
      const buf = await blob.arrayBuffer();
      const sha = await sha256hex(buf);
      await Outbox.putBlob('photo:' + id, buf);
      objectUrls[id] = URL.createObjectURL(new Blob([buf], { type: 'image/jpeg' }));
      list.push({ id, url: null, pending: true });
      saveSnapshot();
      await Outbox.enqueue({ visit: VID, kind: 'photo', photoId: id, method: 'PUT', blobKey: 'photo:' + id,
        url: `${API}/photo/${id}?tab=${tab}&ref=${encodeURIComponent(ref)}`,
        headers: Object.assign({ 'Content-Type': 'image/jpeg', 'X-Client-Time': now() }, sha ? { 'X-Sha256': sha } : {}) });
      rerender();
    }
  }

  async function removePhoto(list, idx, rerender) {
    const p = list[idx];
    if (!confirm(t('photo_remove_q'))) return;
    list.splice(idx, 1);
    const wasPending = await Outbox.removePendingPhoto(p.id);
    if (!wasPending) send('DELETE', `/photo/${p.id}`);
    else saveSnapshot();
    rerender();
  }

  function photoRow(list, tab, ref, rerender) {
    const row = h('div', { class: 'photos' });
    list.forEach((p, i) => {
      const src = objectUrls[p.id] || p.url || '';
      const img = h('img', { src, alt: t('photo') });
      if (!src) Outbox.getBlob('photo:' + p.id).then((b) => {
        if (b) { objectUrls[p.id] = URL.createObjectURL(new Blob([b], { type: 'image/jpeg' })); img.src = objectUrls[p.id]; }
      });
      row.append(h('div', { class: 'ph', 'data-photo': p.id }, img,
        h('span', { class: 'st' }, p.pending ? '⏳' : '✓'),
        h('button', { class: 'del', type: 'button', title: t('photo_remove'), onclick: () => removePhoto(list, i, rerender) }, '×')));
    });
    const input = h('input', { type: 'file', accept: 'image/*', capture: 'environment',
      onchange: (e) => { const f = [...e.target.files]; e.target.value = ''; addPhotos(f, tab, ref, list, rerender); } });
    row.append(h('label', { class: 'add', title: t('photo_take') }, '+', input));
    return row;
  }

  // ------------------------------------------------------------ Reiter 1: Aufgaben
  function allTasks() { return S.groups.flatMap((g) => g.items); }

  function setTaskStatus(it, status) {
    it.status = it.status === status ? null : status;
    if (it.status === 'done') { it.reason = ''; send('PUT', `/task/${it.task_id}`, { status: 'done' }); }
    else if (it.status === null) send('PUT', `/task/${it.task_id}`, { status: null });
    else if (it.reason) send('PUT', `/task/${it.task_id}`, { status: 'not_done', reason: it.reason });
    else saveSnapshot();
    renderTab(1);
    if (it.status === 'not_done') {
      const ta = document.querySelector(`[data-reason="${it.task_id}"]`);
      if (ta) ta.focus();
    }
  }

  function renderTasks(pane) {
    if (!allTasks().length) pane.append(h('div', { class: 'notice' }, t('no_tasks')));
    for (const g of S.groups) {
      pane.append(h('h3', {}, g.carried ? t('carried_group') : tv(g.segment)));
      for (const it of g.items) {
        const cls = ['task', it.carried_over ? 'carried' : '', it.status || ''].join(' ');
        const card = h('div', { class: cls, 'data-task': it.task_id },
          h('div', { class: 'title' }, it.title),
          it.description ? h('div', { class: 'small' }, it.description) : null,
          h('div', { class: 'meta' },
            it.carried_over ? h('span', { class: 'badge carry' }, t('from_last_week')) : null, ' ',
            it.photo_required ? h('span', { class: 'badge warn' }, t('photo_required')) : null, ' ',
            t('due', { date: new Date(it.occurrence).toLocaleDateString(LOC) })),
          h('div', { class: 'seg-actions' },
            h('button', { type: 'button', class: 'btn small' + (it.status === 'done' ? ' on' : ''), onclick: () => setTaskStatus(it, 'done') }, t('done')),
            h('button', { type: 'button', class: 'btn small warn' + (it.status === 'not_done' ? ' on' : ''), onclick: () => setTaskStatus(it, 'not_done') }, t('not_done'))));
        if (it.status === 'not_done') {
          card.append(h('label', {}, t('reason_required')),
            h('textarea', { 'data-reason': it.task_id, value: it.reason || '', placeholder: t('reason_ph'),
              onchange: (e) => { it.reason = e.target.value.trim(); if (it.reason) send('PUT', `/task/${it.task_id}`, { status: 'not_done', reason: it.reason }); else saveSnapshot(); } }));
        }
        card.append(photoRow(it.photos, 1, `task:${it.task_id}`, () => renderTab(1)));
        pane.append(card);
      }
    }
    // Kommunikationsbox
    const ta = h('textarea', { id: 'msgText', placeholder: t('msg_ph') });
    pane.append(h('div', { class: 'card' },
      h('h2', {}, t('msg_box')),
      ...S.messages.map((m) => h('div', { class: 'small' }, (m.pending ? '⏳ ' : '✓ ') + (m.at || '') + ' – ' + m.text)),
      ta,
      h('p', {}, h('button', { type: 'button', class: 'btn', onclick: () => {
        const text = ta.value.trim();
        if (!text) return;
        const id = uuid();
        S.messages.push({ id, text, at: new Date().toLocaleString(LOC), pending: true });
        send('PUT', `/message/${id}`, { text });
        renderTab(1);
      } }, t('send')))));
  }

  // ------------------------------------------------------------ Reiter 2: Winterdienst
  function renderWinter(pane) {
    pane.append(h('p', { class: 'muted' }, t('winter_hint')));
    S.winter.forEach((w, idx) => {
      const save = () => send('PUT', `/winter/${w.id}`, { activities: w.activities, note: w.note });
      pane.append(h('div', { class: 'entry' },
        h('div', { class: 'head' }, h('strong', {}, t('winter_entry', { n: idx + 1 })),
          h('button', { type: 'button', class: 'btn small danger', onclick: () => { if (!confirm(t('delete_entry_q'))) return; S.winter.splice(idx, 1); send('DELETE', `/winter/${w.id}`); renderTab(2); } }, t('delete'))),
        ...S.winter_activities.map((a) => h('label', { class: 'check' },
          h('input', { type: 'checkbox', checked: w.activities.includes(a), onchange: (e) => {
            w.activities = e.target.checked ? [...w.activities, a] : w.activities.filter((x) => x !== a); save(); } }), tv(a))),
        h('label', {}, t('note_optional')),
        h('textarea', { value: w.note, onchange: (e) => { w.note = e.target.value; save(); } }),
        photoRow(w.photos, 2, w.id, () => renderTab(2))));
    });
    pane.append(h('button', { type: 'button', class: 'btn block', onclick: () => {
      const w = { id: uuid(), activities: [], note: '', photos: [] };
      S.winter.push(w); send('PUT', `/winter/${w.id}`, { activities: [], note: '' }); renderTab(2);
    } }, t('winter_add')));
    pane.append(h('p', { class: 'small muted' }, t('winter_info')));
  }

  // ------------------------------------------------------------ Reiter 3: Zähler
  function renderMeters(pane) {
    if (!S.meters.length) pane.append(h('div', { class: 'notice warn' }, t('no_meters')));
    S.readings.forEach((r, idx) => {
      const save = () => send('PUT', `/reading/${r.id}`, { meter_id: r.meter_id, value: r.value });
      pane.append(h('div', { class: 'entry' },
        h('div', { class: 'head' }, h('strong', {}, t('reading', { n: idx + 1 })),
          h('button', { type: 'button', class: 'btn small danger', onclick: () => { if (!confirm(t('delete_reading_q'))) return; S.readings.splice(idx, 1); send('DELETE', `/reading/${r.id}`); renderTab(3); } }, t('delete'))),
        h('label', {}, t('meter')),
        h('select', { onchange: (e) => { r.meter_id = Number(e.target.value); save(); } },
          ...S.meters.map((m) => h('option', { value: m.id, selected: m.id === r.meter_id ? 'selected' : null }, t('meter_option', { name: m.name, number: m.number || '–' })))),
        h('label', {}, t('reading_value')),
        h('input', { type: 'text', inputmode: 'decimal', value: r.value, placeholder: t('reading_ph'),
          onchange: (e) => { r.value = e.target.value.trim(); save(); } }),
        photoRow(r.photos, 3, r.id, () => renderTab(3))));
    });
    if (S.meters.length) pane.append(h('button', { type: 'button', class: 'btn block', onclick: () => {
      const read = new Set(S.readings.map((x) => x.meter_id));
      const m = S.meters.find((x) => !read.has(x.id)) || S.meters[0];
      const r = { id: uuid(), meter_id: m.id, value: '', photos: [] };
      S.readings.push(r); send('PUT', `/reading/${r.id}`, { meter_id: r.meter_id, value: '' }); renderTab(3);
    } }, t('reading_add')));
    pane.append(h('label', {}, t('meter_comment')),
      h('textarea', { value: S.meter_comment || '', onchange: (e) => { S.meter_comment = e.target.value; send('PUT', '/meter-comment', { text: S.meter_comment }); } }));
  }

  // ------------------------------------------------------------ Reiter 4: Material & Kleinreparaturen
  function renderMaterial(pane) {
    pane.append(h('div', { class: 'notice' }, h('strong', {}, t('contract')), S.free_text));
    S.materials.forEach((m, idx) => {
      const save = () => send('PUT', `/material/${m.id}`, { material: m.material, quantity: m.quantity, repair_minutes: m.repair_minutes, repair_description: m.repair_description });
      const choice = S.material_choices.includes(m.material) ? m.material : (m.material ? OTHER : '');
      const other = choice === OTHER && m.material !== OTHER ? m.material.replace(/^Sonstiges: /, '') : '';
      const otherInput = h('input', { type: 'text', value: other, placeholder: t('other_ph'), style: choice === OTHER ? '' : 'display:none',
        onchange: (e) => { m.material = e.target.value.trim() ? `${OTHER}: ${e.target.value.trim()}` : OTHER; save(); } });
      const minutes = h('input', { type: 'number', min: 0, step: 5, inputmode: 'numeric', value: m.repair_minutes || '',
        onchange: (e) => { m.repair_minutes = Math.max(0, parseInt(e.target.value || '0', 10) || 0); save(); updateTotal(); } });
      pane.append(h('div', { class: 'entry' },
        h('div', { class: 'head' }, h('strong', {}, t('position', { n: idx + 1 })),
          h('button', { type: 'button', class: 'btn small danger', onclick: () => { if (!confirm(t('delete_position_q'))) return; S.materials.splice(idx, 1); send('DELETE', `/material/${m.id}`); renderTab(4); } }, t('delete'))),
        h('div', { class: 'row' },
          h('div', {}, h('label', {}, t('material_used')),
            h('select', { onchange: (e) => { const v = e.target.value; otherInput.style.display = v === OTHER ? '' : 'none'; m.material = v; save(); } },
              h('option', { value: '' }, t('no_material')),
              ...S.material_choices.map((c) => h('option', { value: c, selected: c === choice ? 'selected' : null }, tv(c)))),
            otherInput),
          h('div', {}, h('label', {}, t('quantity')),
            h('input', { type: 'text', value: m.quantity, placeholder: t('quantity_ph'), onchange: (e) => { m.quantity = e.target.value; save(); } }))),
        h('div', { class: 'row' },
          h('div', {}, h('label', {}, t('repair_minutes')), minutes,
            h('div', { class: 'quick' }, ...[15, 30, 45].map((n) => h('button', { type: 'button', class: 'btn small',
              onclick: () => { m.repair_minutes = n; minutes.value = n; save(); updateTotal(); } }, `${n}′`)))),
          h('div', {}, h('label', {}, t('activity')),
            h('textarea', { value: m.repair_description, placeholder: t('activity_ph'), onchange: (e) => { m.repair_description = e.target.value; save(); } }))),
        photoRow(m.photos, 4, m.id, () => renderTab(4))));
    });
    pane.append(h('div', { class: 'small', id: 'repairTotal' }));
    pane.append(h('button', { type: 'button', class: 'btn block', onclick: () => {
      const m = { id: uuid(), material: '', quantity: '', repair_minutes: 0, repair_description: '', photos: [] };
      S.materials.push(m); send('PUT', `/material/${m.id}`, { material: '', quantity: '', repair_minutes: 0, repair_description: '' }); renderTab(4);
    } }, t('material_add')));
    pane.append(h('p', { class: 'small muted' }, t('material_hint')));
    updateTotal();
  }
  function updateTotal() {
    const el = document.getElementById('repairTotal');
    if (!el) return;
    const sum = S.materials.reduce((a, m) => a + (m.repair_minutes || 0), 0);
    el.textContent = sum ? t('repair_total', { n: sum }) : '';
  }

  // ------------------------------------------------------------ Navigation & Bestätigung
  const RENDER = { 1: renderTasks, 2: renderWinter, 3: renderMeters, 4: renderMaterial };
  function renderTab(n) {
    const pane = document.getElementById(`tab${n}`);
    pane.replaceChildren();
    pane.append(h('h2', {}, `${n}. ${TAB_LABELS[n]}`));
    RENDER[n](pane);
    renderChrome();
  }
  function confirmedCount() { return [1, 2, 3, 4].filter((i) => S.confirmed[i]).length; }
  function renderChrome() {
    document.querySelectorAll('.tabs button').forEach((b) => {
      const n = Number(b.dataset.tab);
      b.classList.toggle('active', n === current);
      b.classList.toggle('ok', !!S.confirmed[n]);
    });
    document.querySelectorAll('.tabpane').forEach((p) => p.classList.toggle('active', p.id === `tab${current}`));
    const btn = document.getElementById('confirmBtn');
    const done = confirmedCount();
    btn.textContent = S.confirmed[current] ? t('confirmed_next', { n: done }) : t('confirm_next_n', { n: current });
    document.getElementById('finishBtn').hidden = done < 4;
    document.getElementById('progress').textContent = t('progress', { n: done });
  }
  function show(n) { current = n; renderTab(n); window.scrollTo({ top: 0, behavior: 'smooth' }); }

  function validate(n) {
    if (n === 1) {
      const missingReason = allTasks().filter((t) => t.status === 'not_done' && !t.reason);
      if (missingReason.length) { alert(t('need_reason', { list: missingReason.map((x) => x.title).join(', ') })); return false; }
      const missingPhoto = allTasks().filter((t) => t.status === 'done' && t.photo_required && !t.photos.length);
      if (missingPhoto.length) { alert(t('need_photo', { list: missingPhoto.map((x) => x.title).join(', ') })); return false; }
      const open = allTasks().filter((t) => !t.status);
      if (open.length) { askReason(open); return false; }
    }
    if (n === 2 && S.winter.some((w) => !w.activities.length)) { alert(t('need_winter')); return false; }
    if (n === 3 && S.readings.some((r) => !r.value && !r.photos.length)) { alert(t('need_reading')); return false; }
    if (n === 4 && S.materials.some((m) => !m.material && !m.repair_minutes)) { alert(t('need_material')); return false; }
    return true;
  }
  function askReason(open) {
    const dlg = document.getElementById('reasonDlg');
    dlg.querySelector('.list').replaceChildren(...open.map((t) => h('li', {}, t.title)));
    const ta = dlg.querySelector('textarea'); ta.value = '';
    dlg.querySelector('.ok').onclick = () => {
      const reason = ta.value.trim();
      if (!reason) { ta.focus(); return; }
      open.forEach((t) => { t.status = 'not_done'; t.reason = reason; send('PUT', `/task/${t.task_id}`, { status: 'not_done', reason }); });
      dlg.close(); confirmTab();
    };
    dlg.querySelector('.cancel').onclick = () => dlg.close();
    dlg.showModal(); ta.focus();
  }
  function confirmTab() {
    if (!S.confirmed[current]) {
      if (!validate(current)) return;
      S.confirmed[current] = true;
      send('PUT', `/confirm/${current}`);
    }
    const next = [1, 2, 3, 4].find((i) => i > current && !S.confirmed[i]) || [1, 2, 3, 4].find((i) => !S.confirmed[i]);
    if (next) show(next); else { renderChrome(); document.getElementById('finishBtn').scrollIntoView({ behavior: 'smooth' }); }
  }

  async function goFinish() {
    const btn = document.getElementById('finishBtn');
    btn.disabled = true; btn.textContent = t('transferring');
    await Outbox.flush();
    const p = await Outbox.pending(VID);
    btn.disabled = false; btn.textContent = t('to_finish');
    if (!p.total && SERVER) { location.href = `${BASE}/e/${VID}/abschluss`; return; }  // online: Zusammenfassung vom Server
    if (![1, 2, 3, 4].every(validate)) return;
    openOfflineFinish(p);
  }

  // ------------------------------------------------------------ Abschluss & Ende ohne Verbindung
  const fmtTime = (ms) => new Date(ms).toLocaleTimeString(LOC, { hour: '2-digit', minute: '2-digit' });

  function openOfflineFinish(p) {
    const dlg = document.getElementById('offlineDlg');
    const tasks = allTasks();
    const photos = [...tasks.map((t) => t.photos), ...S.winter.map((w) => w.photos), ...S.readings.map((r) => r.photos), ...S.materials.map((m) => m.photos)]
      .reduce((a, l) => a + l.length, 0);
    const minutes = S.materials.reduce((a, m) => a + (m.repair_minutes || 0), 0);
    dlg.querySelector('#offlineWhy').textContent = p.total
      ? t('offline_why', { changes: changesText(p), state: t(Outbox.isOnline() ? 'state_sending' : 'state_offline') })
      : t('offline_why_none');
    dlg.querySelector('#offlineSum').replaceChildren(...[
      t('sum_tasks', { done: tasks.filter((x) => x.status === 'done').length, not_done: tasks.filter((x) => x.status === 'not_done').length }),
      S.winter.length ? t('sum_winter', { n: S.winter.length }) : t('sum_winter_none'),
      S.readings.length ? t('sum_readings', { n: S.readings.length }) : t('sum_readings_none'),
      S.materials.length ? t('sum_material', { n: S.materials.length, min: minutes }) : t('sum_material_none'),
      t('sum_photos', { n: photos }),
    ].map((t) => h('li', {}, t)));
    const truth = dlg.querySelector('.truth'), ok = dlg.querySelector('.ok');
    truth.checked = false; ok.disabled = true;
    truth.onchange = () => { ok.disabled = !truth.checked; };
    dlg.querySelector('.cancel').onclick = () => dlg.close();
    ok.onclick = async () => {
      ok.disabled = true;
      S.finalize_at = Date.now();
      await saveSnapshot(true);
      await send('POST', '/finalize', { truth: true, offline: true }, 'finalize');
      dlg.close();
      renderLocked();
    };
    dlg.showModal();
  }

  async function endOffline() {
    if (!confirm(t('end_q'))) return;
    S.ended_at = Date.now();
    await saveSnapshot(true);
    await send('POST', '/end', {}, 'end');
    renderLocked();
  }

  let lockedRendering = false;
  async function renderLocked() {
    if (lockedRendering) return;
    lockedRendering = true;
    try {
      document.getElementById('work').hidden = true;
      const box = document.getElementById('lockedView');
      box.hidden = false;
      const p = await Outbox.pending(VID);
      const card = h('div', { class: 'card', style: 'text-align:center' },
        h('div', { class: 'big-ok' }, p.total ? '⏳' : '✅'),
        h('h1', {}, t('finalize_marked')),
        h('p', { class: 'muted' }, t('truth_at', { time: fmtTime(S.finalize_at) })),
        p.total
          ? h('div', { class: 'notice warn small' }, '⏳ ' + (p.photos ? t('transfers_photos', { n: p.total, p: p.photos }) : t('transfers', { n: p.total }))
              + ' ' + t(Outbox.isOnline() ? 'locked_sending' : 'locked_waiting')
              + ' ' + t('SyncManager' in window ? 'locked_then' : 'locked_then_nosync'))
          : h('div', { class: 'notice small' }, t('all_sent_protocol')));
      if (!S.ended_at) {
        card.append(h('button', { type: 'button', class: 'btn primary block', onclick: endOffline }, t('end_btn')),
          h('p', { class: 'small muted' }, t('end_hint_offline')));
      } else {
        const mins = Math.round((S.ended_at - (S.started_at || S.ended_at)) / 6e4);
        card.append(h('p', { class: 'notice' }, S.started_at ? t('ended_at_dur', { time: fmtTime(S.ended_at), min: mins }) : t('ended_at', { time: fmtTime(S.ended_at) })));
      }
      card.append(h('a', { class: 'btn block', href: `${BASE}/`, style: 'margin-top:8px' }, t('overview')));
      box.replaceChildren(card);
    } finally { lockedRendering = false; }
  }

  // ------------------------------------------------------------ Sync-Anzeige
  async function renderSync() {
    if (S.finalize_at) return renderLocked();
    const el = document.getElementById('sync');
    const p = await Outbox.pending(VID);
    const errs = Outbox.errors.filter((e) => e.it.visit === VID);
    el.className = 'sync' + (errs.length ? ' err' : p.total ? ' pending' : '');
    if (authLost && p.total) {   // Sitzung abgelaufen: Daten bleiben in der Outbox, nach dem Anmelden geht es weiter
      el.className = 'sync err';
      el.replaceChildren(t('auth_lost') + ' ', h('a', { href: `${BASE}/login?next=${encodeURIComponent(location.pathname.slice(BASE.length))}` }, t('login_again')));
      return;
    }
    if (errs.length) el.textContent = t('sync_rejected', { n: errs.length, msg: errs[errs.length - 1].msg });
    else if (p.total) el.textContent = t(Outbox.isOnline() ? 'sync_pending' : 'sync_pending_offline', { changes: changesText(p) });
    else el.textContent = t('all_sent');
  }
  function markSent(item) {
    if (item.kind === 'photo') {
      const lists = [...allTasks().map((t) => t.photos), ...S.winter.map((w) => w.photos), ...S.readings.map((r) => r.photos), ...S.materials.map((m) => m.photos)];
      for (const l of lists) for (const ph of l) if (ph.id === item.photoId) { ph.pending = false; ph.url = `${BASE}/photo/${VID}/${ph.id}`; }
      const st = document.querySelector(`[data-photo="${item.photoId}"] .st`);
      if (st) st.textContent = '✓';
      saveSnapshot();
    } else if (item.url.includes('/message/')) {
      const id = item.url.split('/message/')[1];
      const m = S.messages.find((x) => x.id === id); if (m) { m.pending = false; saveSnapshot(); if (current === 1) renderTab(1); }
    }
  }
  let authLost = false;
  Outbox.on((type, detail) => {
    const it = (detail && (detail.it || detail)) || {};
    if (type === 'retry') authLost = detail && detail.status === 401;
    else if (type === 'sent') authLost = false;
    if (it.visit && it.visit !== VID) return renderSync();
    if (type === 'sent') {
      markSent(it);
      // Protokoll erstellt bzw. Ende angekommen → Server-Seite zeigt den endgültigen Stand
      if ((it.kind === 'finalize' && !S.ended_at) || it.kind === 'end') { location.href = `${BASE}/e/${VID}/fertig`; return; }
    }
    if (type === 'error' && it.kind === 'start') alert(t('start_rejected', { msg: detail.msg }));
    if (type === 'error' && it.kind === 'finalize') {
      S.finalize_at = null; S.ended_at = null; saveSnapshot(true);
      alert(t('finalize_rejected', { msg: detail.msg }));
      document.getElementById('lockedView').hidden = true; document.getElementById('work').hidden = false;
      show(current);
    } else if (type === 'error' && detail.status === 409 && it.kind !== 'end') {
      alert(t('already_done')); location.href = `${BASE}/e/${VID}/fertig`; return;
    }
    renderSync();
  });

  // ------------------------------------------------------------ Start
  function renderHero() {
    const hero = document.getElementById('hero');
    const p = S.property || {};
    hero.querySelector('.pname').textContent = p.name || t('visit');
    if (S.started_at) hero.querySelector('.pmeta').textContent = t('since', { time: fmtTime(S.started_at), name: S.staff_name || '' });
    if (p.title_url && !hero.querySelector('img')) hero.prepend(h('img', { src: p.title_url, alt: '', style: 'max-height:140px' }));
    if (S.offline_start && !SERVER) hero.querySelector('.cap').append(' ', h('span', { class: 'offline-badge' }, t('offline_started')));
  }

  async function init() {
    const snap = VID ? await Outbox.loadSnapshot(VID).catch(() => null) : null;
    const pend = await Outbox.pending(VID);
    let rejected = false;
    if (!SERVER && !snap) {
      document.getElementById('work').hidden = true;
      document.getElementById('missing').hidden = false;
      return;
    }
    if (!SERVER || (snap && (pend.total > 0 || snap.saved_at > SERVER.server_time))) {
      S = snap.state;            // lokale (neuere) Daten haben Vorrang
      const ids = new Set(pend.photoIds);
      const lists = [...S.groups.flatMap((g) => g.items.map((t) => t.photos)), ...S.winter.map((w) => w.photos), ...S.readings.map((r) => r.photos), ...S.materials.map((m) => m.photos)];
      for (const l of lists) for (const ph of l) if (!ids.has(ph.id)) { ph.pending = false; ph.url = ph.url || `${BASE}/photo/${VID}/${ph.id}`; }
    } else if (snap && snap.state.finalize_at) {
      rejected = true;           // Server kennt den Einsatz noch als offen, obwohl nichts mehr wartet
    }
    if (SERVER) S.server_time = SERVER.server_time;
    if (snap && snap.state.offline_start) S.offline_start = true;
    renderHero();
    document.querySelectorAll('.tabs button').forEach((b) => b.addEventListener('click', () => show(Number(b.dataset.tab))));
    document.getElementById('confirmBtn').addEventListener('click', confirmTab);
    document.getElementById('finishBtn').addEventListener('click', goFinish);
    current = [1, 2, 3, 4].find((i) => !S.confirmed[i]) || 4;
    [1, 2, 3, 4].forEach((n) => { if (n !== current) { const p = document.getElementById(`tab${n}`); p.replaceChildren(); } });
    if (rejected) {
      document.getElementById('sync').insertAdjacentElement('beforebegin', h('div', { class: 'notice warn' },
        t('finalize_not_accepted')));
    }
    if (S.finalize_at) renderLocked(); else show(current);
    saveSnapshot();
    Outbox.persist();
    renderSync();
    Outbox.flush();
    const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone;
    if (!standalone) document.getElementById('installHint').hidden = false;
  }
  init();
})();
