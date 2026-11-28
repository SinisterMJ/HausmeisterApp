/* Service Worker: App-Shell offline verfügbar machen und die Outbox im Hintergrund übertragen.
 * Schreibzugriffe laufen über die Outbox (IndexedDB). Die Seite sendet selbst (geht überall, auch
 * auf iOS). Wo Background Sync existiert (Android/Chrome), sendet zusätzlich dieser Worker, sobald
 * wieder Netz da ist, auch wenn die App geschlossen ist.
 * BASE ergibt sich aus dem eigenen Pfad, z. B. /hausmeister/sw.js → /hausmeister */
const BASE = self.location.pathname.replace(/\/sw\.js$/, '');
self.HM_BASE = BASE;
importScripts(BASE + '/static/outbox.js');

const CACHE = 'hm-v4' + BASE;
const ASSETS = ['/static/app.css', '/static/outbox.js', '/static/visit.js', '/static/pwa.js', '/static/icon.svg',
  '/static/icon-192.png', '/static/flags/de.svg', '/static/flags/gb.svg', '/static/flags/ro.svg',
  '/manifest.webmanifest'].map((p) => BASE + p);
// Seiten: Fehler hier dürfen die Installation nicht verhindern (z. B. Login nötig)
const PAGES = ['/', '/offline/einsatz'].map((p) => BASE + p);
const SHELL = BASE + '/offline/einsatz';
const VISIT_RE = /^\/e\/[0-9a-f-]{36}\/?$/;

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE)
    .then((c) => c.addAll(ASSETS).then(() => Promise.allSettled(PAGES.map((u) => c.add(u)))))
    .then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k.startsWith('hm-') && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

// Background Sync: Outbox übertragen. Wirft bei fehlendem Netz → der Browser versucht es später erneut.
self.addEventListener('sync', (e) => {
  if (e.tag !== Outbox.SYNC_TAG) return;
  e.waitUntil(Outbox.flush().then((r) => { if (r === 'offline' || r === 'retry') throw new Error('später erneut'); }));
});

// Seiten bitten den Worker, Liegenschafts-Seiten u. Ä. vorab für offline zu speichern
self.addEventListener('message', (e) => {
  const m = e.data || {};
  if (m.type === 'precache' && Array.isArray(m.urls)) {
    e.waitUntil(caches.open(CACHE).then((c) => Promise.allSettled(m.urls
      .filter((u) => typeof u === 'string' && u.startsWith(BASE + '/'))
      .map((u) => fetch(u, { credentials: 'same-origin' }).then((r) => { if (r.ok && !r.redirected) return c.put(u, r); })))));
  } else if (m.type === 'relang') {
    // Sprache gewechselt (Cookie ist schon gesetzt): alle gespeicherten Seiten in der neuen Sprache neu holen.
    // Nur wenn der Server erreichbar ist – sonst bleibt alles, wie es ist (Antwort ok:false).
    const reply = (ok) => { if (e.ports && e.ports[0]) e.ports[0].postMessage({ ok }); };
    e.waitUntil(relang().then(reply, () => reply(false)));
  } else if (m.type === 'flush') {
    e.waitUntil(Outbox.flush());
  }
});

async function relang() {
  const probe = await fetch(BASE + '/healthz', { cache: 'no-store' }).catch(() => null);
  if (!probe || !probe.ok) return false;
  const c = await caches.open(CACHE);
  const pages = (await c.keys()).map((r) => new URL(r.url)).filter((u) => {
    const p = u.pathname.slice(BASE.length);
    return u.pathname.startsWith(BASE + '/') && !p.startsWith('/static/') && !p.startsWith('/title/') && p !== '/manifest.webmanifest';
  }).map((u) => u.origin + u.pathname);
  for (const p of PAGES) if (!pages.includes(location.origin + p)) pages.push(location.origin + p);
  await Promise.allSettled(pages.map(async (u) => {
    const r = await fetch(u, { credentials: 'same-origin', cache: 'no-store' });
    if (r.ok && !r.redirected) await c.put(u, r);
    else if (r.status === 404 || r.redirected) await c.delete(u);   // z. B. Einsatz inzwischen abgeschlossen
  }));
  return true;
}

function offlinePage() {
  return new Response('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
    + '<h1>Offline</h1>'
    + '<p lang="de">Diese Seite war noch nicht offline gespeichert. Bitte einmal mit Netz öffnen.</p>'
    + '<p lang="en">This page has not been saved for offline use yet. Please open it once while online.</p>'
    + '<p lang="ro">Această pagină nu a fost încă salvată pentru utilizare offline. Te rugăm să o deschizi o dată cu internet.</p>'
    + `<p><a href="${BASE}/">Übersicht · Overview · Prezentare generală</a></p>`, { headers: { 'Content-Type': 'text/html; charset=utf-8' } });
}

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== location.origin || !url.pathname.startsWith(BASE + '/')) return;
  const path = url.pathname.slice(BASE.length);  // Pfad relativ zur App
  if (path.startsWith('/api/') || path.startsWith('/admin')) return;

  if (path.startsWith('/static/') || path.startsWith('/title/') || path === '/manifest.webmanifest') {
    // stale-while-revalidate
    e.respondWith(caches.open(CACHE).then(async (c) => {
      const hit = await c.match(req, { ignoreSearch: true });
      const net = fetch(req).then((r) => { if (r.ok) c.put(req, r.clone()); return r; }).catch(() => hit);
      return hit || net;
    }));
    return;
  }
  if (req.mode === 'navigate' && (path === '/' || path.startsWith('/e/') || path.startsWith('/l/') || path === '/offline/einsatz')) {
    // network-first, offline: letzte Version aus dem Cache
    const key = url.origin + url.pathname;  // ohne ?query, damit QR-Links mit Parametern auch treffen
    e.respondWith((async () => {
      const c = await caches.open(CACHE);
      try {
        const r = await fetch(req);
        if (r.ok && !r.redirected) { c.put(key, r.clone()); return r; }
        // Offline gestarteter Einsatz, den der Server (noch) nicht kennt → Hülle aus dem Cache
        if (r.status === 404 && VISIT_RE.test(path)) return (await c.match(SHELL)) || r;
        return r;
      } catch (err) {
        const hit = await c.match(key);
        if (hit) return hit;
        if (VISIT_RE.test(path)) { const shell = await c.match(SHELL); if (shell) return shell; }
        return offlinePage();
      }
    })());
  }
});
