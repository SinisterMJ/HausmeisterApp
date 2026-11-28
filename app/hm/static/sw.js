/* Service Worker: App-Shell offline verfügbar machen. Schreibzugriffe laufen NICHT hierüber,
 * sondern über die Outbox (IndexedDB) der Seite – das funktioniert auch auf iOS.
 * BASE ergibt sich aus dem eigenen Pfad, z. B. /hausmeister/sw.js → /hausmeister */
const BASE = self.location.pathname.replace(/\/sw\.js$/, '');
const CACHE = 'hm-v2' + BASE;
const ASSETS = ['/static/app.css', '/static/outbox.js', '/static/visit.js', '/static/icon.svg', '/manifest.webmanifest']
  .map((p) => BASE + p);

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k.startsWith('hm-') && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== location.origin || !url.pathname.startsWith(BASE + '/')) return;
  const path = url.pathname.slice(BASE.length);  // Pfad relativ zur App
  if (path.startsWith('/api/') || path.startsWith('/admin')) return;

  if (path.startsWith('/static/') || path.startsWith('/title/')) {
    // stale-while-revalidate
    e.respondWith(caches.open(CACHE).then(async (c) => {
      const hit = await c.match(req);
      const net = fetch(req).then((r) => { if (r.ok) c.put(req, r.clone()); return r; }).catch(() => hit);
      return hit || net;
    }));
    return;
  }
  if (req.mode === 'navigate' && (path === '/' || path.startsWith('/e/') || path.startsWith('/l/'))) {
    // network-first, offline: letzte Version aus dem Cache
    e.respondWith(fetch(req).then((r) => {
      if (r.ok) { const copy = r.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
      return r;
    }).catch(async () => (await caches.match(req)) || new Response(
      '<meta charset="utf-8"><h1>Offline</h1><p>Diese Seite war noch nicht offline gespeichert. Bitte mit Netz einmal öffnen.</p>',
      { headers: { 'Content-Type': 'text/html; charset=utf-8' } })));
  }
});
