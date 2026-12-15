const CACHE_NAME = 'cc-shell-v2';

// Public files only. Even the landing page and remote contain session or device data.
const SHELL_ASSETS = [
  '/static/style.css',
  '/static/reform.css',
  '/static/field.css',
  '/static/reform.js',
  '/static/views/navigation.js',
  '/static/views/settings.js',
  '/static/vendor/socket.io.min.js',
  '/manifest.webmanifest',
  '/static/favicon.svg',
  '/static/icons/ace-192.png',
  '/static/icons/ace-512.png',
];

const PUBLIC_FETCH = {credentials: 'omit', redirect: 'error', cache: 'no-cache'};

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_ASSETS.map((path) => new Request(path, PUBLIC_FETCH))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys
        .filter((key) => /^cc-shell-v\d+$/.test(key) && key !== CACHE_NAME)
        .map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

function isShellAsset(request) {
  if (request.method !== 'GET') return false;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || url.search) return false;
  if (url.pathname.startsWith('/api/')) return false;
  if (url.pathname.startsWith('/socket.io/')) return false;
  return SHELL_ASSETS.includes(url.pathname);
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (!isShellAsset(request)) {
    return;
  }
  // Keep the original request headers out of both the public fetch and the cache.
  const asset = new Request(request.url, PUBLIC_FETCH);
  event.respondWith(fetch(asset).then(async (response) => {
    if (response.status === 200 && response.type === 'basic') {
      try {
        const cache = await caches.open(CACHE_NAME);
        await cache.put(asset, response.clone());
      } catch {
        // Storage may be full. The live response still works.
      }
    }
    return response;
  }, async () => {
    const cache = await caches.open(CACHE_NAME);
    return (await cache.match(asset)) || Response.error();
  }));
});
