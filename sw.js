/* Rate Explorer service worker.
   Caches the page shell, the CDN libraries, fonts and the US map so the explorer opens offline after one visit,
   and the ENCRYPTED data file (data_<v>.enc) so it can be unlocked offline with the password.
   It never caches decrypted or unencrypted data: decryption happens in the page, in memory, and the only
   decrypted copy ever stored is the page's own "Remember on this device" entry in IndexedDB. */
const CACHE = "rate-explorer-shell-v03";
const DATA_CACHE = "rate-explorer-data-v03";          // encrypted file only
const SHELL = ["./", "./index.html", "./rate_explorer_v03.html", "./manifest.webmanifest", "./icon.svg", "./icon-192.png", "./icon-512.png"];
const CDN = /^https:\/\/(cdn\.jsdelivr\.net|fonts\.googleapis\.com|fonts\.gstatic\.com)\//;
const ENC = /\/data_[^/]*\.enc$/;
const PLAIN_DATA = /\/data_[^/]*\.json(\.gz)?$/;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => Promise.all(SHELL.map((u) => c.add(u).catch(() => {})))).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k.startsWith("rate-explorer-") && k !== CACHE && k !== DATA_CACHE)
    .map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (PLAIN_DATA.test(url.pathname)) return;                              // never cache unencrypted data
  if (url.origin === self.location.origin && ENC.test(url.pathname)) {    // encrypted data: network first, cached copy offline
    e.respondWith(fetch(req).then((res) => {
      if (res.ok) { const copy = res.clone(); caches.open(DATA_CACHE).then((c) => c.put(url.pathname, copy)); }
      return res;
    }).catch(() => caches.open(DATA_CACHE).then((c) => c.match(url.pathname)).then((hit) => hit || Response.error())));
    return;
  }
  if (CDN.test(req.url)) {                                                // libraries, fonts, map: cache first
    e.respondWith(caches.open(CACHE).then(async (c) => {
      const hit = await c.match(req);
      if (hit) return hit;
      const res = await fetch(req);
      if (res && (res.ok || res.type === "opaque")) c.put(req, res.clone());
      return res;
    }));
    return;
  }
  if (url.origin === self.location.origin) {                              // page shell: network first, cache fallback
    e.respondWith(fetch(req).then((res) => {
      if (res.ok && /\.(html|webmanifest|svg|png)$|\/$/.test(url.pathname)) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
      return res;
    }).catch(() => caches.match(req, { ignoreSearch: true })));
  }
});
