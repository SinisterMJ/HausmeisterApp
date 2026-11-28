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
