/* Outbox: alle Schreibvorgänge (inkl. Fotos, Start, Abschluss, Ende) landen zuerst in IndexedDB
 * und werden der Reihe nach an den Server geschickt. Ohne Netz bleibt alles liegen und wird bei
 * Verbindung automatisch nachgeliefert. Alle Server-Endpunkte sind idempotent (Client-UUIDs).
 *
 * Läuft in der Seite UND im Service Worker (importScripts): Dort übernimmt Background Sync
 * (Android/Chrome) die Übertragung auch dann, wenn die App geschlossen ist. Eine Web Lock sorgt
 * dafür, dass immer nur ein Kontext gleichzeitig sendet. */
(function () {
  'use strict';
  const G = self;                                   // window bzw. ServiceWorkerGlobalScope
  const IN_PAGE = typeof document !== 'undefined';
  const DB_NAME = 'hm-outbox' + (G.HM_BASE || '');
  const LOCK = 'hm-outbox-flush' + (G.HM_BASE || '');
  const SYNC_TAG = 'hm-outbox';
  let dbPromise = null;
  let memory = null; // Fallback ohne IndexedDB (z. B. privater Modus)

  function openDb() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {
      if (!('indexedDB' in G)) return reject(new Error('kein IndexedDB'));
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

  function emit(type, detail, fromWorker) {
    listeners.forEach((fn) => { try { fn(type, detail); } catch (e) { console.error(e); } });
    if (!IN_PAGE && !fromWorker && G.clients) {    // im Service Worker: offene Seiten informieren
      G.clients.matchAll({ includeUncontrolled: true }).then((cs) => cs.forEach((c) =>
        c.postMessage({ type: 'hm-outbox', event: type, detail: strip(detail) }))).catch(() => {});
    }
  }
  function strip(d) {  // keine Blobs/Riesen-JSONs über postMessage
    if (!d || typeof d !== 'object') return d;
    const it = d.it || d;
    const small = { seq: it.seq, visit: it.visit, kind: it.kind, photoId: it.photoId, url: it.url, method: it.method };
    return d.it ? { it: small, status: d.status, msg: d.msg } : small;
  }
  function requestSync() {
    if (!IN_PAGE || !('serviceWorker' in navigator)) return;
    navigator.serviceWorker.ready.then((r) => r.sync && r.sync.register(SYNC_TAG)).catch(() => {});
  }
  function scheduleRetry() {
    clearTimeout(retryTimer);
    retryTimer = setTimeout(flush, backoff);
    backoff = Math.min(backoff * 2, 60000);
  }

  async function enqueue(item) {
    item.created = Date.now();
    await put('queue', item);
    emit('queued', item);
    requestSync();
    setTimeout(flush, 0);
  }

  /* Ergebnis: 'done' (leer), 'offline', 'retry' (Server später erneut), 'busy' (anderer Kontext sendet) */
  async function flush() {
    if (flushing) return 'busy';
    if (G.navigator && navigator.locks && navigator.locks.request) {
      return navigator.locks.request(LOCK, { ifAvailable: true }, (lock) => (lock ? flushLocked() : 'busy'));
    }
    return flushLocked();
  }

  async function flushLocked() {
    if (flushing) return 'busy';
    flushing = true;
    let result = 'done';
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
          lastOnline = false; emit('offline'); scheduleRetry(); requestSync(); result = 'offline'; break;
        }
        lastOnline = true;
        if (res.ok || (res.status === 404 && it.method === 'DELETE')) {
          await del('queue', it.seq);
          if (it.blobKey) await del('blobs', it.blobKey);
          emit('sent', it);
          continue;
        }
        if (res.status >= 500 || [401, 403, 408, 425, 429].includes(res.status)) { emit('retry', { it, status: res.status }); scheduleRetry(); result = 'retry'; break; }
        // dauerhafter Fehler (4xx): Eintrag verwerfen, aber sichtbar melden
        let msg = '';
        try { const j = await res.json(); msg = j.detail || (j.problems && j.problems.join('; ')) || JSON.stringify(j); } catch (e) { msg = res.statusText; }
        errors.push({ it, status: res.status, msg });
        await del('queue', it.seq);
        if (it.blobKey) await del('blobs', it.blobKey);
        emit('error', { it, status: res.status, msg });
      }
    } finally {
      flushing = false;
      emit('idle');
    }
    return result;
  }

  async function pending(visitId) {
    const items = (await all('queue')).filter((q) => !visitId || q.visit === visitId);
    return { total: items.length, photos: items.filter((q) => q.kind === 'photo').length,
             photoIds: items.filter((q) => q.kind === 'photo').map((q) => q.photoId),
             kinds: items.map((q) => q.kind) };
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

  if (IN_PAGE) {
    G.addEventListener('online', () => { backoff = 2000; flush(); });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) flush(); });
    setInterval(flush, 20000);
    if ('serviceWorker' in navigator) {   // Meldungen der Hintergrund-Übertragung im Service Worker
      navigator.serviceWorker.addEventListener('message', (e) => {
        const m = e.data || {};
        if (m.type !== 'hm-outbox') return;
        if (m.event === 'sent' || m.event === 'error') lastOnline = true;
        if (m.event === 'error') errors.push(m.detail);
        emit(m.event, m.detail, true);
      });
    }
  }

  function uuid() {
    if (G.crypto && crypto.randomUUID) return crypto.randomUUID();
    const b = crypto.getRandomValues(new Uint8Array(16));
    b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
    const x = [...b].map((v) => v.toString(16).padStart(2, '0')).join('');
    return `${x.slice(0, 8)}-${x.slice(8, 12)}-${x.slice(12, 16)}-${x.slice(16, 20)}-${x.slice(20)}`;
  }

  async function persist() {
    try { if (navigator.storage && navigator.storage.persist) return await navigator.storage.persist(); } catch (e) { /* egal */ }
    return false;
  }

  G.Outbox = {
    enqueue, flush, pending, removePendingPhoto, persist, errors, uuid, SYNC_TAG,
    on: (fn) => listeners.add(fn),
    isOnline: () => lastOnline,
    putBlob: (key, blob) => put('blobs', blob, key),
    getBlob: (key) => get('blobs', key),
    saveSnapshot: (visitId, state) => put('snapshots', { visit_id: visitId, saved_at: Date.now(), state }),
    loadSnapshot: (visitId) => get('snapshots', visitId),
    dropSnapshot: (visitId) => del('snapshots', visitId),
    allSnapshots: () => all('snapshots'),
  };
})();
