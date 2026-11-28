/* Service Worker: App-Shell offline verfügbar machen und die Outbox im Hintergrund übertragen.
 * Schreibzugriffe laufen über die Outbox (IndexedDB). Die Seite sendet selbst (geht überall, auch
 * auf iOS). Wo Background Sync existiert (Android/Chrome), sendet zusätzlich dieser Worker, sobald
 * wieder Netz da ist, auch wenn die App geschlossen ist.
 * BASE ergibt sich aus dem eigenen Pfad, z. B. /hausmeister/sw.js → /hausmeister */
const BASE = self.location.pathname.replace(/\/sw\.js$/, '');
self.HM_BASE = BASE;
const V = '__ASSET_V__';                    // vom Server eingesetzt: Hash über alle statischen Dateien
const VSTATIC = BASE + '/static/v/' + V;    // versionierte Adressen → nach Updates nie alte Skripte
importScripts(VSTATIC + '/outbox.js');

const CACHE = 'hm-' + V + BASE;
const ASSETS = [...['/app.css', '/outbox.js', '/visit.js', '/pwa.js', '/icon.svg', '/icon-192.png',
  '/flags/de.svg', '/flags/gb.svg', '/flags/ro.svg'].map((p) => VSTATIC + p), BASE + '/manifest.webmanifest'];
const VERSIONED_RE = /^\/static\/v\/[^/]+\//;
// Seiten: Fehler hier dürfen die Installation nicht verhindern (z. B. Login nötig)
const PAGES = ['/', '/offline/einsatz'].map((p) => BASE + p);
const SHELL = BASE + '/offline/einsatz';
const VISIT_RE = /^\/e\/[0-9a-f-]{36}\/?$/;

self.addEventListener('install', (e) => {
  // cache: 'reload' → am Browser-Cache vorbei direkt vom Server
  e.waitUntil(caches.open(CACHE)
    .then((c) => c.addAll(ASSETS.map((u) => new Request(u, { cache: 'reload' })))
      .then(() => Promise.allSettled(PAGES.map(async (u) => {
        // nicht angemeldet → Server leitet zum Login um; das darf nicht als „/“ gespeichert werden
        const r = await fetch(u, { cache: 'reload', credentials: 'same-origin' });
        if (r.ok && !r.redirected) await c.put(u, r);
      }))))
    .then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    // Seiten aus dem alten Cache (vorab gespeicherte Liegenschaften, offene Einsätze) merken, bevor er
    // gelöscht wird – sonst wären sie nach jedem Update weg, bis die Startseite wieder mit Netz geöffnet wird
    const old = (await caches.keys()).filter((k) => k.startsWith('hm-') && k !== CACHE);
    const carry = [];
    for (const k of old) carry.push(...(await (await caches.open(k)).keys()).map((r) => r.url));
    await Promise.all(old.map((k) => caches.delete(k)));
    await self.clients.claim();
    refreshPages(carry).catch(() => {});   // gespeicherte Seiten auf die neue Version heben (im Hintergrund)
  })());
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
    // Einsatz-Hülle immer mitnehmen: Abmelden löscht sie (sie zeigt den Namen im Kopf). Ohne sie
    // landete ein offline gestarteter Einsatz des nächsten Kontos auf „noch nicht offline gespeichert“.
    const urls = [...new Set([...m.urls, SHELL])];
    e.waitUntil(caches.open(CACHE).then((c) => Promise.allSettled(urls
      .filter((u) => typeof u === 'string' && u.startsWith(BASE + '/'))
      .map((u) => fetch(u, { credentials: 'same-origin' }).then((r) => { if (r.ok && !r.redirected) return c.put(u, r); })))));
  } else if (m.type === 'relang') {
    // Sprache gewechselt (Cookie ist schon gesetzt): alle gespeicherten Seiten in der neuen Sprache neu holen.
    // Nur wenn der Server erreichbar ist – sonst bleibt alles, wie es ist (Antwort ok:false).
    const reply = (ok) => { if (e.ports && e.ports[0]) e.ports[0].postMessage({ ok }); };
    e.waitUntil(relang().then(reply, () => reply(false)));
  } else if (m.type === 'logout') {
    // Abmelden: gespeicherte Seiten (mit Namen, Aufgaben …) vom Gerät löschen, Dateien behalten
    const reply = () => { if (e.ports && e.ports[0]) e.ports[0].postMessage({ ok: true }); };
    e.waitUntil(dropPages().then(reply, reply));
  } else if (m.type === 'flush') {
    e.waitUntil(Outbox.flush());
  }
});

async function relang() {
  const probe = await fetch(BASE + '/healthz', { cache: 'no-store' }).catch(() => null);
  if (!probe || !probe.ok) return false;
  await refreshPages();
  return true;
}

function isPage(u) {
  const p = u.pathname.slice(BASE.length);
  return u.pathname.startsWith(BASE + '/') && !p.startsWith('/static/') && !p.startsWith('/title/')
    && !p.startsWith('/staff-photo/') && p !== '/manifest.webmanifest';
}

async function dropPages() {
  const c = await caches.open(CACHE);
  await Promise.all((await c.keys()).filter((r) => isPage(new URL(r.url)) || new URL(r.url).pathname.startsWith(BASE + '/staff-photo/'))
    .map((r) => c.delete(r)));
}

// Alle offline gespeicherten Seiten neu vom Server holen (neue Sprache bzw. neue App-Version)
async function refreshPages(extra = []) {
  const c = await caches.open(CACHE);
  const pages = [...new Set([...(await c.keys()).map((r) => r.url), ...extra])]
    .map((u) => new URL(u)).filter(isPage).map((u) => u.origin + u.pathname).filter((u, i, a) => a.indexOf(u) === i);
  for (const p of PAGES) if (!pages.includes(location.origin + p)) pages.push(location.origin + p);
  await Promise.allSettled(pages.map(async (u) => {
    const r = await fetch(u, { credentials: 'same-origin', cache: 'no-store' });
    if (r.ok && !r.redirected) await c.put(u, r);
    else if (r.status === 404 || r.redirected) await c.delete(u);   // z. B. Einsatz inzwischen abgeschlossen
  }));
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

  if (VERSIONED_RE.test(path)) {
    // versionierte Datei: ändert sich nie → Cache zuerst. Offline und unbekannte (ältere) Version:
    // dieselbe Datei der aktuellen Version nehmen (z. B. aus einer noch nicht aufgefrischten Seite).
    e.respondWith(caches.open(CACHE).then(async (c) => {
      const hit = await c.match(req, { ignoreSearch: true });
      if (hit) return hit;
      try {
        const r = await fetch(req);
        if (r.ok) c.put(req, r.clone());
        return r;
      } catch (err) {
        const cur = await c.match(VSTATIC + '/' + path.replace(VERSIONED_RE, ''), { ignoreSearch: true });
        if (cur) return cur;
        throw err;
      }
    }));
    return;
  }
  if (path.startsWith('/static/') || path.startsWith('/title/') || path.startsWith('/staff-photo/') || path === '/manifest.webmanifest') {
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
