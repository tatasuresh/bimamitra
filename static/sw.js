// App shell only. API, photos and the console are never cached.
const V = 'bm-1', SHELL = ['/', '/app.css', '/app.js', '/worklet.js', '/icon.svg', '/icon-192.png', '/manifest.webmanifest'];
addEventListener('install', e => e.waitUntil(caches.open(V).then(c => c.addAll(SHELL)).then(() => skipWaiting())));
addEventListener('activate', e => e.waitUntil(caches.keys().then(k => Promise.all(k.filter(x => x !== V).map(x => caches.delete(x)))).then(() => clients.claim())));
addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin || !SHELL.includes(u.pathname)) return;
  e.respondWith(fetch(e.request).then(r => { if (r.ok) { const copy = r.clone(); caches.open(V).then(c => c.put(u.pathname, copy)); } return r; }).catch(() => caches.match(u.pathname)));
});
