const CACHE_NAME = "ps5stockwatcher-shell-v4";
const SHELL = ["./", "./index.html", "./styles.css?v=20261130-3", "./app.js?v=20261130-3", "./manifest.webmanifest", "./icon.svg", "./icon-192.png", "./icon-512.png"];
const SHELL_PATHS = new Set(SHELL.map(path => new URL(path, self.location.href).pathname));

self.addEventListener("install", event => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE_NAME);
    for (const path of SHELL) {
      const request = new Request(new URL(path, self.location.href), {cache:"reload"});
      const response = await fetch(request, {cache:"no-store"});
      if (!response.ok) throw new Error(`Shell resource failed: ${response.status}`);
      await cache.put(request, response);
    }
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", event => {
  event.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(key => key.startsWith("ps5stockwatcher-shell-") && key !== CACHE_NAME).map(key => caches.delete(key))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", event => {
  const request = event.request;
  if (request.method !== "GET" || new URL(request.url).origin !== self.location.origin) return;
  const url = new URL(request.url);
  if (url.pathname.endsWith("/dashboard.json") || url.pathname.includes("/evidence/")) {
    // State and evidence are never cached; an offline shell must not imply live data.
    event.respondWith(fetch(request, {cache:"no-store"}));
    return;
  }
  if (request.mode === "navigate") {
    event.respondWith(fetch(request,{cache:"no-store"}).catch(() => caches.match("./index.html")));
    return;
  }
  if (SHELL_PATHS.has(url.pathname)) {
    event.respondWith(fetch(request,{cache:"no-store"}).then(response => {
      if (!response.ok) return response;
      return caches.open(CACHE_NAME).then(cache => cache.put(request, response.clone())).then(() => response);
    }).catch(() => caches.match(request,{ignoreSearch:true})));
  }
});
