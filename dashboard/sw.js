const CACHE_NAME = "ps5stockwatcher-shell-v1";
const SHELL = ["./", "./index.html", "./styles.css", "./app.js", "./manifest.webmanifest", "./icon.svg", "./icon-192.png", "./icon-512.png"];
const SHELL_PATHS = new Set(SHELL.map(path => new URL(path, self.location.href).pathname));
self.addEventListener("install", event => {
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith("ps5stockwatcher-shell-") && key !== CACHE_NAME).map(key => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", event => {
  const request = event.request;
  if (request.method !== "GET" || new URL(request.url).origin !== self.location.origin) return;
  const url = new URL(request.url);
  if (url.pathname.endsWith("/dashboard.json") || url.pathname.includes("/evidence/")) {
    // Never put live state or evidence in an offline cache.
    event.respondWith(fetch(request, {cache:"no-store"}));
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(fetch(request).then(response => response).catch(() => caches.match("./index.html")));
    return;
  }
  if (SHELL_PATHS.has(url.pathname)) {
    event.respondWith(caches.match(request).then(cached => {
      const update = fetch(request).then(response => {
        if (response.ok) caches.open(CACHE_NAME).then(cache => cache.put(request, response.clone()));
        return response;
      });
      return cached || update;
    }));
  }
});
