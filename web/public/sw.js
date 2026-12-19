/* Anonymous V1.5 service worker.
 *
 * The shell is cached so the console opens offline and survives a flaky
 * link.  API traffic and the event socket are always live: a stale
 * transcript is worse than no transcript.
 */

const CACHE = 'anon15-v1.5.0';
const SHELL = ['/', '/manifest.webmanifest', '/icons/icon-192.png', '/icons/icon-512.png'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting())
      .catch(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  const isApi = url.pathname.startsWith('/api/') || url.pathname.startsWith('/download/');
  const isSocket = url.pathname === '/api/events';

  if (isApi || isSocket) {
    event.respondWith(fetch(request).catch(() => new Response('{}', { status: 503 })));
    return;
  }

  event.respondWith(
    caches.match(request).then((cached) => {
      const network = fetch(request)
        .then((response) => {
          if (response && response.status === 200) {
            const copy = response.clone();
            caches.open(CACHE).then((cache) => cache.put(request, copy));
          }
          return response;
        })
        .catch(() => cached || caches.match('/'));
      return cached || network;
    }),
  );
});
