/* Outbox: alle Schreibvorgänge (inkl. Fotos) landen zuerst in IndexedDB und werden der Reihe
 * nach an den Server geschickt. Ohne Netz bleibt alles liegen und wird bei Verbindung
 * automatisch nachgeliefert. Alle Server-Endpunkte sind idempotent (Client-UUIDs). */
(function () {
  'use strict';
  const DB_NAME = 'hm-outbox' + (window.HM_BASE || '');
  let dbPromise = null;
  let memory = null; // Fallback ohne IndexedDB (z. B. privater Modus)

  function openDb() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {
      if (!('indexedDB' in window)) return reject(new Error('kein IndexedDB'));
      const r = indexedDB.open(DB_NAME, 1);
      r.onupgradeneeded = () => {
        const d = r.result;
        d.createObjectStore('queue', { keyPath: 'seq', autoIncrement: true });
        d.createObjectStore('blobs');
        d.createObjectStore('snapshots', { keyPath: 'visit_id' });
      };
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    }).catch((e) => {
      console.warn('Outbox: IndexedDB nicht verfügbar, nur Arbeitsspeicher', e);
      memory = { queue: [], blobs: new Map(), snapshots: new Map(), seq: 1 };
      return null;
    });
    return dbPromise;
  }
  const req = (r) => new Promise((res, rej) => { r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
  const txDone = (t) => new Promise((res, rej) => { t.oncomplete = () => res(); t.onerror = () => rej(t.error); t.onabort = () => rej(t.error); });

  async function put(store, value, key) {
    const d = await openDb();
    if (!d) {
      if (store === 'queue') { value.seq = value.seq || memory.seq++; memory.queue.push(value); return value.seq; }
      if (store === 'blobs') { memory.blobs.set(key, value); return key; }
      memory.snapshots.set(value.visit_id, value); return value.visit_id;
    }
    const t = d.transaction(store, 'readwrite');
    const done = txDone(t);
    const k = await req(key === undefined ? t.objectStore(store).put(value) : t.objectStore(store).put(value, key));
    await done;
    return k;
  }
  async function get(store, key) {
    const d = await openDb();
    if (!d) return store === 'blobs' ? memory.blobs.get(key) : memory.snapshots.get(key);
    return req(d.transaction(store).objectStore(store).get(key));
  }
  async function del(store, key) {
    const d = await openDb();
    if (!d) {
      if (store === 'queue') memory.queue = memory.queue.filter((q) => q.seq !== key);
      else if (store === 'blobs') memory.blobs.delete(key);
      else memory.snapshots.delete(key);
      return;
    }
    const t = d.transaction(store, 'readwrite');
    const done = txDone(t);
    t.objectStore(store).delete(key);
    await done;
  }
  async function all(store) {
    const d = await openDb();
    if (!d) return store === 'queue' ? memory.queue.slice().sort((a, b) => a.seq - b.seq) : [];
    return req(d.transaction(store).objectStore(store).getAll());
  }

  const listeners = new Set();
  const errors = [];
  let flushing = false, retryTimer = null, backoff = 2000, lastOnline = navigator.onLine;

  function emit(type, detail) { listeners.forEach((fn) => { try { fn(type, detail); } catch (e) { console.error(e); } }); }
  function scheduleRetry() {
    clearTimeout(retryTimer);
    retryTimer = setTimeout(flush, backoff);
    backoff = Math.min(backoff * 2, 60000);
  }

  async function enqueue(item) {
    item.created = Date.now();
    await put('queue', item);
    emit('queued', item);
    setTimeout(flush, 0);
  }

  async function flush() {
    if (flushing) return;
    flushing = true;
    try {
      for (;;) {
        const items = await all('queue');
        if (!items.length) { backoff = 2000; break; }
        const it = items[0];
        let body = it.json;
        if (it.blobKey) {
          body = await get('blobs', it.blobKey);
          if (!body) { await del('queue', it.seq); continue; }
        }
        let res;
        try {
          res = await fetch(it.url, { method: it.method, headers: it.headers || {}, body, credentials: 'same-origin', cache: 'no-store' });
        } catch (e) {
          lastOnline = false; emit('offline'); scheduleRetry(); break;
        }
        lastOnline = true;
        if (res.ok || (res.status === 404 && it.method === 'DELETE')) {
          await del('queue', it.seq);
          if (it.blobKey) await del('blobs', it.blobKey);
          emit('sent', it);
          continue;
        }
        if (res.status >= 500 || [401, 403, 408, 425, 429].includes(res.status)) { emit('retry', { it, status: res.status }); scheduleRetry(); break; }
        // dauerhafter Fehler (4xx): Eintrag verwerfen, aber sichtbar melden
        let msg = '';
        try { const j = await res.json(); msg = j.detail || JSON.stringify(j); } catch (e) { msg = res.statusText; }
        errors.push({ it, status: res.status, msg });
        await del('queue', it.seq);
        if (it.blobKey) await del('blobs', it.blobKey);
        emit('error', { it, status: res.status, msg });
      }
    } finally {
      flushing = false;
      emit('idle');
    }
  }

  async function pending(visitId) {
    const items = (await all('queue')).filter((q) => !visitId || q.visit === visitId);
    return { total: items.length, photos: items.filter((q) => q.kind === 'photo').length,
             photoIds: items.filter((q) => q.kind === 'photo').map((q) => q.photoId) };
  }

  async function removePendingPhoto(photoId) {
    const items = await all('queue');
    const hit = items.find((q) => q.kind === 'photo' && q.photoId === photoId);
    if (!hit) return false;
    await del('queue', hit.seq);
    if (hit.blobKey) await del('blobs', hit.blobKey);
    emit('removed', hit);
    return true;
  }

  window.addEventListener('online', () => { backoff = 2000; flush(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) flush(); });
  setInterval(flush, 20000);

  async function persist() {
    try { if (navigator.storage && navigator.storage.persist) return await navigator.storage.persist(); } catch (e) { /* egal */ }
    return false;
  }

  window.Outbox = {
    enqueue, flush, pending, removePendingPhoto, persist, errors,
    on: (fn) => listeners.add(fn),
    isOnline: () => lastOnline,
    putBlob: (key, blob) => put('blobs', blob, key),
    getBlob: (key) => get('blobs', key),
    saveSnapshot: (visitId, state) => put('snapshots', { visit_id: visitId, saved_at: Date.now(), state }),
    loadSnapshot: (visitId) => get('snapshots', visitId),
    dropSnapshot: (visitId) => del('snapshots', visitId),
  };
})();
