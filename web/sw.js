// Service worker.
// - L'app e l'ultima previsione di ogni zona aperta restano disponibili anche senza rete.
// - I dati si mostrano subito dalla copia salvata; intanto si controlla se c'e' una corsa
//   piu' recente e, se si', si scarica e si avvisa la pagina, che si aggiorna da sola.
const VERSIONE = "grib-adriatico-v8";
const DATI = "grib-adriatico-dati";
const TESSERE = "grib-adriatico-tessere";
const GUSCIO = ["./", "index.html", "manifest.webmanifest", "icon.svg",
  "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js",
  "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css"];
const MAX_TESSERE = 1500;

self.addEventListener("install", e => {
  e.waitUntil(caches.open(VERSIONE).then(c => c.addAll(GUSCIO)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(k => Promise.all(k.filter(n => n.startsWith("grib-adriatico") && ![VERSIONE, DATI, TESSERE].includes(n))
    .map(n => caches.delete(n)))).then(() => self.clients.claim()));
});

async function avvisa(msg) {
  for (const c of await self.clients.matchAll()) c.postMessage(msg);
}

// in sottofondo: se il catalogo della zona e' cambiato, scarica il GRIB nuovo e poi avvisa
const inCorso = new Set();
async function aggiornaZona(zona, base) {
  if (inCorso.has(zona)) return;
  inCorso.add(zona);
  try {
    const cache = await caches.open(DATI);
    const urlJ = new URL(`dati_${zona}.json`, base).href, urlG = new URL(`dati_${zona}.grb2.gz`, base).href;
    const vecchio = await cache.match(urlJ);
    const rj = await fetch(urlJ, { cache: "no-store" });
    if (!rj.ok) return;
    const nuovo = await rj.clone().text();
    if (vecchio && (await vecchio.text()) === nuovo) { avvisa({ tipo: "nessuna-novita", zona }); return; }
    avvisa({ tipo: "scarico", zona });
    const rg = await fetch(urlG, { cache: "no-store" });
    if (!rg.ok) return;
    await cache.put(urlG, rg);           // prima il GRIB, poi il catalogo: restano sempre in coppia
    await cache.put(urlJ, rj);           // (se lo spazio finisce, si esce dal try e resta la copia vecchia)
    avvisa({ tipo: "nuovi-dati", zona });
  } catch (e) {
    /* senza rete: si resta sulla copia salvata */
  } finally {
    inCorso.delete(zona);
  }
}

self.addEventListener("fetch", e => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== "GET") return;
  const m = url.pathname.match(/\/dati_([^/]+)\.(json|grb2\.gz)$/);

  if (m) {
    const [, zona, tipo] = m;
    const base = new URL("./", url).href;
    e.respondWith((async () => {
      const cache = await caches.open(DATI);
      const salvato = req.cache !== "reload" && await cache.match(url.href);
      if (salvato) {
        if (tipo === "json") e.waitUntil(aggiornaZona(zona, base));
        return salvato;
      }
      const r = await fetch(req);
      // salvare la copia non deve mai bloccare la risposta (es. spazio esaurito)
      if (r.ok) e.waitUntil(cache.put(url.href, r.clone()).catch(() => {}));
      return r;
    })().catch(async () => (await caches.match(url.href)) || fetch(req)));
    return;
  }
  // indice delle zone e pagina dei file: prima la rete, se manca la copia
  if (/\/(zone\.json|file\.html)$/.test(url.pathname)) {
    e.respondWith(fetch(req).then(r => {
      if (r.ok) { const copia = r.clone(); caches.open(DATI).then(c => c.put(url.href, copia)); }
      return r;
    }).catch(() => caches.match(url.href)));
    return;
  }
  // tessere della mappa: dalla cache se ci sono, altrimenti rete e salvo
  if (url.hostname === "tile.openstreetmap.org") {
    e.respondWith(caches.open(TESSERE).then(async c => {
      const hit = await c.match(req);
      if (hit) return hit;
      const r = await fetch(req);
      if (r.ok) { c.put(req, r.clone()); c.keys().then(k => { if (k.length > MAX_TESSERE) k.slice(0, k.length - MAX_TESSERE).forEach(x => c.delete(x)); }); }
      return r;
    }).catch(() => caches.match(req)));
    return;
  }
  // resto dell'app: cache subito, aggiornamento in sottofondo
  e.respondWith(caches.match(req).then(hit => {
    const rete = fetch(req).then(r => {
      if (r.ok && (url.origin === location.origin || url.hostname === "cdnjs.cloudflare.com")) {
        const copia = r.clone(); caches.open(VERSIONE).then(c => c.put(req, copia));
      }
      return r;
    }).catch(() => hit);
    return hit || rete;
  }));
});
