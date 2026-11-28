/* PWA: Service Worker registrieren, „App installieren“ anbieten, Seiten für offline vorhalten. */
(function () {
  'use strict';
  const BASE = window.HM_BASE || '';
  const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  window.HM_STANDALONE = standalone;

  if ('serviceWorker' in navigator && window.isSecureContext) {
    navigator.serviceWorker.register(BASE + '/sw.js').catch(() => {});
  }

  // Liegenschafts-Seiten (inkl. Aufgabenliste für den Offline-Start) vorab speichern.
  // Links mit data-precache werden geladen, sobald der Service Worker bereit ist.
  window.HM_precache = function (urls) {
    if (!('serviceWorker' in navigator) || !navigator.onLine) return;
    navigator.serviceWorker.ready.then((r) => r.active && r.active.postMessage({ type: 'precache', urls })).catch(() => {});
  };
  document.addEventListener('DOMContentLoaded', () => {
    const urls = [...document.querySelectorAll('a[data-precache]')].map((a) => new URL(a.href).pathname);
    if (urls.length) window.HM_precache(urls);
  });

  // Sprache umschalten (Flagge oben rechts): Cookie setzen, offline gespeicherte Seiten in der neuen
  // Sprache neu laden lassen (sonst zeigte die App ohne Netz weiter die alte Sprache), dann neu laden.
  async function setLang(code) {
    const sw = 'serviceWorker' in navigator && navigator.serviceWorker.controller;
    if (!navigator.onLine) { alert(window.t ? window.t('lang_offline') : 'offline'); return; }
    const old = (document.cookie.match(/(?:^|; )hm_lang=([^;]*)/) || [])[1];
    document.cookie = `hm_lang=${code}; path=${BASE || '/'}; max-age=31536000; samesite=lax`;
    if (sw) {
      const ok = await new Promise((resolve) => {
        const ch = new MessageChannel();
        const timer = setTimeout(() => resolve(true), 8000);   // alter Service Worker antwortet nicht → trotzdem umschalten
        ch.port1.onmessage = (e) => { clearTimeout(timer); resolve(!!(e.data && e.data.ok)); };
        sw.postMessage({ type: 'relang' }, [ch.port2]);
      });
      if (!ok) {   // Server nicht erreichbar → alte Sprache behalten, damit Cache und Anzeige zusammenpassen
        document.cookie = old ? `hm_lang=${old}; path=${BASE || '/'}; max-age=31536000; samesite=lax`
          : `hm_lang=; path=${BASE || '/'}; max-age=0`;
        alert(window.t ? window.t('lang_offline') : 'offline');
        return;
      }
    }
    location.reload();
  }
  document.addEventListener('click', (e) => {
    // Abmelden braucht Netz (Sitzung beenden, wartende Daten prüfen) → ohne Netz gleich Bescheid geben
    const out = e.target.closest && e.target.closest('a[href$="/logout"]');
    if (out && !navigator.onLine) { e.preventDefault(); alert(window.t ? window.t('logout_offline') : 'offline'); return; }
    const b = e.target.closest && e.target.closest('[data-lang]');
    if (b) { e.preventDefault(); const m = document.getElementById('langMenu'); if (m) m.open = false; setLang(b.dataset.lang); return; }
    const m = document.getElementById('langMenu');   // Klick daneben schließt das Menü
    if (m && m.open && !m.contains(e.target)) m.open = false;
  });

  // Installieren: Android/Chrome liefert beforeinstallprompt, iOS braucht „Teilen → Zum Home-Bildschirm“
  let deferred = null;
  function installButton() { return document.getElementById('installBtn'); }
  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    deferred = e;
    const b = installButton();
    if (b) b.hidden = false;
  });
  window.addEventListener('appinstalled', () => { const b = installButton(); if (b) b.hidden = true; deferred = null; });
  document.addEventListener('DOMContentLoaded', () => {
    const b = installButton();
    if (b) b.addEventListener('click', async () => {
      if (!deferred) return;
      deferred.prompt();
      await deferred.userChoice.catch(() => null);
      deferred = null; b.hidden = true;
    });
    const ios = /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    const hint = document.getElementById('iosInstallHint');
    if (hint && ios && !standalone) hint.hidden = false;
    const insecure = document.getElementById('insecureHint');
    if (insecure && !window.isSecureContext) insecure.hidden = false;
  });
})();
