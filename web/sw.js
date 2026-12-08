// Service worker.
// - L'app e l'ultima previsione di ogni zona aperta restano disponibili anche senza rete.
// - I dati si mostrano subito dalla copia salvata; intanto si controlla se c'e' una corsa
//   piu' recente e, se si', si scarica e si avvisa la pagina, che si aggiorna da sola.
const VERSIONE = "grib-adriatico-v10";
const DATI = "grib-adriatico-dati2";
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

// in sottofondo: se il catalogo della zona e' cambiato, scarica i GRIB nuovi e poi avvisa.
// I GRIB hanno un'impronta nel nome: un catalogo punta sempre ai suoi file, mai a quelli di un'altra corsa.
const inCorso = new Set();
async function aggiornaZona(zona, base) {
  if (inCorso.has(zona)) return;
  inCorso.add(zona);
  try {
    const cache = await caches.open(DATI);
    const urlJ = new URL(`dati_${zona}.json`, base).href;
    const vecchio = await cache.match(urlJ);
    const rj = await fetch(urlJ, { cache: "no-store" });
    if (!rj.ok) return;
    const testo = await rj.clone().text();
    if (vecchio && (await vecchio.text()) === testo) { avvisa({ tipo: "nessuna-novita", zona }); return; }
    avvisa({ tipo: "scarico", zona });
    const nuovi = Object.values(JSON.parse(testo).modelli || {}).map(m => new URL(m.file, base).href);
    for (const u of nuovi) {
      if (await cache.match(u)) continue;
      const r = await fetch(u);
      if (!r.ok) return;
      await cache.put(u, r);
    }
    await cache.put(urlJ, rj);
    // via i GRIB vecchi di questa zona
    for (const k of await cache.keys())
      if (k.url.includes(`/dati_${zona}_`) && !nuovi.includes(k.url)) await cache.delete(k);
    avvisa({ tipo: "nuovi-dati", zona });
  } catch (e) {
    /* senza rete o spazio esaurito: si resta sulla copia salvata */
  } finally {
    inCorso.delete(zona);
  }
}

self.addEventListener("fetch", e => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== "GET") return;
  const base = new URL("./", url).href;

  // catalogo della zona: subito la copia salvata, e intanto si controlla se c'e' di nuovo
  const mj = url.pathname.match(/\/dati_([^/_]+)\.json$/);
  if (mj) {
    e.respondWith((async () => {
      const cache = await caches.open(DATI);
      const salvato = req.cache !== "reload" && await cache.match(url.href);
      if (salvato) { e.waitUntil(aggiornaZona(mj[1], base)); return salvato; }
      const r = await fetch(req);
      if (r.ok) e.waitUntil(cache.put(url.href, r.clone()).catch(() => {}));
      return r;
    })().catch(async () => (await caches.match(url.href)) || fetch(req)));
    return;
  }
  // GRIB del viewer: non cambiano mai (l'impronta e' nel nome), quindi dalla cache se ci sono
  if (/\/dati_[^/]+\.grb2\.gz$/.test(url.pathname)) {
    e.respondWith((async () => {
      const cache = await caches.open(DATI);
      const salvato = await cache.match(url.href);
      if (salvato) return salvato;
      const r = await fetch(req);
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
