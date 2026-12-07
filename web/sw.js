// Service worker: l'app e l'ultima previsione scaricata restano disponibili anche senza rete.
const VERSIONE = "grib-adriatico-v1";
const GUSCIO = ["./", "index.html", "manifest.webmanifest", "icon.svg",
  "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js",
  "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css"];
const MAX_TESSERE = 1500;

self.addEventListener("install", e => {
  e.waitUntil(caches.open(VERSIONE).then(c => c.addAll(GUSCIO)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(k => Promise.all(k.filter(n => n.startsWith("grib-adriatico") && n !== VERSIONE && n !== "grib-adriatico-tessere").map(n => caches.delete(n))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET") return;
  // dati: prima la rete, se manca si usa l'ultima copia
  if (/\/dati\.(grb2(\.gz)?|json)$/.test(url.pathname) || url.pathname.endsWith("file.html")) {
    e.respondWith(fetch(e.request).then(r => {
      if (r.ok) { const copia = r.clone(); caches.open(VERSIONE).then(c => c.put(url.pathname, copia)); }
      return r;
    }).catch(() => caches.match(url.pathname)));
    return;
  }
  // tessere della mappa: dalla cache se ci sono, altrimenti rete e salvo
  if (url.hostname.endsWith("basemaps.cartocdn.com")) {
    e.respondWith(caches.open("grib-adriatico-tessere").then(async c => {
      const hit = await c.match(e.request);
      if (hit) return hit;
      const r = await fetch(e.request);
      if (r.ok) { c.put(e.request, r.clone()); c.keys().then(k => { if (k.length > MAX_TESSERE) k.slice(0, k.length - MAX_TESSERE).forEach(x => c.delete(x)); }); }
      return r;
    }).catch(() => caches.match(e.request)));
    return;
  }
  // resto dell'app: cache subito, aggiornamento in sottofondo
  e.respondWith(caches.match(e.request).then(hit => {
    const rete = fetch(e.request).then(r => {
      if (r.ok && (url.origin === location.origin || url.hostname === "cdnjs.cloudflare.com")) {
        const copia = r.clone(); caches.open(VERSIONE).then(c => c.put(e.request, copia));
      }
      return r;
    }).catch(() => hit);
    return hit || rete;
  }));
});
