#!/usr/bin/env python3
"""
GRIB Italia - un "OpenSkiron fatto in casa".

Scarica, ritaglia per zone e pubblica file GRIB2 pronti per XyGrib, qtVlm, OpenCPN:
  - ICON-2I (ItaliaMeteo-ARPAE, ~2 km, fino a +72 h): griglia regolare, solo ritagliato
    (un punto ogni due, ~4 km: la risoluzione effettiva del modello resta).
  - ICON-EU (DWD, ~7 km, fino a +120 h): dal dicembre 2026 solo su griglia nativa
    triangolare, qui interpolato su griglia regolare 0.0625 gradi.
  - EWAM    (DWD, onde, 0.05 x 0.10 gradi, fino a +78 h): solo ritagliato.

Uso:  python3 grib_adriatico.py [cartella_output]
Requisiti:  pip install eccodes numpy scipy
"""

import bz2
import concurrent.futures as cf
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

import numpy as np
import eccodes as ec
from scipy.spatial import Delaunay, cKDTree

# ---------------------------------------------------------------- CONFIGURAZIONE

# Zone (gradi decimali). Si sovrappongono un po', cosi' nessun tratto di costa resta sul bordo.
ZONE = [
    {"id": "AltoAdriatico",   "nome": "Alto Adriatico",   "lat_min": 43.3, "lat_max": 46.0, "lon_min": 11.8, "lon_max": 15.2},
    {"id": "MedioAdriatico",  "nome": "Medio Adriatico",  "lat_min": 41.6, "lat_max": 44.0, "lon_min": 13.0, "lon_max": 17.6},
    {"id": "BassoAdriatico",  "nome": "Basso Adriatico",  "lat_min": 39.6, "lat_max": 42.4, "lon_min": 15.0, "lon_max": 20.0},
    {"id": "Ionio",           "nome": "Ionio",            "lat_min": 37.4, "lat_max": 40.6, "lon_min": 15.4, "lon_max": 19.6},
    {"id": "Sicilia",         "nome": "Sicilia e Malta",  "lat_min": 35.2, "lat_max": 38.9, "lon_min": 11.2, "lon_max": 16.0},
    {"id": "TirrenoSud",      "nome": "Tirreno Sud",      "lat_min": 37.8, "lat_max": 41.4, "lon_min": 12.2, "lon_max": 16.4},
    {"id": "TirrenoCentro",   "nome": "Tirreno Centro",   "lat_min": 40.6, "lat_max": 43.9, "lon_min": 9.3,  "lon_max": 13.2},
    {"id": "Sardegna",        "nome": "Sardegna",         "lat_min": 38.5, "lat_max": 42.5, "lon_min": 7.6,  "lon_max": 10.2},
    {"id": "Ligure",          "nome": "Mar Ligure",       "lat_min": 42.4, "lat_max": 44.6, "lon_min": 7.0,  "lon_max": 10.6},
]

BASE = "https://opendata.dwd.de/weather"

# ICON-2I (ItaliaMeteo-ARPAE): un file per variabile con tutte le scadenze, corse 00/12 UTC
ICON2I = {
    "nome": "ICON_2I",
    "url": "https://meteohub.agenziaitaliameteo.it/nwp/ICON-2I_SURFACE_PRESSURE_LEVELS/",
    "variabili": ["U_10M", "V_10M", "VMAX_10M", "PMSL", "TOT_PREC", "CLCT", "T_2M", "CAPE_ML", "CIN_ML", "LPI"],
    "ore_min": 72,
    "diradamento": 2,                 # un punto ogni 2: 0.05 x 0.04 gradi
}

# ICON-EU (nuovo schema DWD "v1", griglia nativa). Corse ogni 3 h; quelle delle
# 00/06/12/18 arrivano a +120 h. Teniamo orario fino a +78 h, poi ogni 3 h.
ICON = {
    "nome": "ICON_EU",
    "url": BASE + "/nwp/v1/m/icon-eu/p/{par}/r/{run}/s/",
    "elenco_corse": BASE + "/nwp/v1/m/icon-eu/p/{par}/r/",
    "ore_max": 120,
    "passo_griglia": 0.0625,          # gradi, circa 7 km come il vecchio ICON-EU
    "variabili": ["U_10M", "V_10M", "VMAX_10M", "PMSL", "TOT_PREC", "CLCT", "T_2M", "RELHUM_2M", "CAPE_ML"],
}

# EWAM: corse 00/12 UTC, fino a +78 h orario
EWAM = {
    "nome": "EWAM",
    "url": BASE + "/maritime/wave_models/ewam/grib/{run:02d}/{var}/",
    "corse": [0, 12],
    "variabili": [
        "swh", "mwd", "tm10",     # onda significativa totale: altezza, direzione, periodo medio
        "shww", "mdww", "mpww",   # mare da vento: altezza, direzione, periodo
        "shts", "mdts", "mpts",   # onda lunga (swell): altezza, direzione, periodo
    ],
}

DOWNLOAD_PARALLELI = 8
TENTATIVI = 3

# ---------------------------------------------------------------- RETE


def scarica(url, tentativi=TENTATIVI):
    """Scarica un URL e restituisce i byte (con qualche tentativo in caso di errore)."""
    for n in range(tentativi):
        try:
            with urllib.request.urlopen(url, timeout=300) as r:
                return r.read()
        except Exception:
            if n == tentativi - 1:
                raise
            time.sleep(3 * (n + 1))


def voci(url):
    """Nomi delle voci di un indice web del server (file e cartelle, senza '/')."""
    html = scarica(url).decode("utf-8", "replace")
    out = set()
    for h in re.findall(r'href="([^"]+)"', html):
        nome = urllib.parse.unquote(h.rstrip("/").split("/")[-1])
        if nome and nome != ".." and not h.startswith("?"):
            out.add(nome)
    return sorted(out)


def messaggi(grib_bytes):
    """Divide un file GRIB2 in messaggi singoli (byte)."""
    out, pos = [], 0
    while True:
        k = grib_bytes.find(b"GRIB", pos)
        if k < 0:
            break
        lung = int.from_bytes(grib_bytes[k + 8:k + 16], "big")
        out.append(grib_bytes[k:k + lung])
        pos = k + lung
    return out


# ---------------------------------------------------------------- GRIGLIA REGOLARE


def griglia_regolare(area, d):
    """Latitudini e longitudini della griglia di arrivo, allineate a multipli di d."""
    lat = np.arange(np.ceil(area["lat_min"] / d) * d, area["lat_max"] + 1e-9, d)
    lon = np.arange(np.ceil(area["lon_min"] / d) * d, area["lon_max"] + 1e-9, d)
    return np.round(lat, 6), np.round(lon, 6)


def messaggio_regolare(h_modello, lat, lon, valori):
    """
    Crea un messaggio GRIB2 su griglia regolare lat/lon (da sud a nord) partendo da
    un messaggio esistente, di cui conserva parametro, livello, date e scadenza.
    """
    n = ec.codes_clone(h_modello)
    try:
        if ec.codes_get(n, "gridType") != "regular_ll":
            ec.codes_set(n, "gridDefinitionTemplateNumber", 0)
        ec.codes_set(n, "packingType", "grid_simple")
        ec.codes_set(n, "Ni", len(lon))
        ec.codes_set(n, "Nj", len(lat))
        ec.codes_set(n, "iScansNegatively", 0)
        ec.codes_set(n, "jScansPositively", 1)
        ec.codes_set(n, "latitudeOfFirstGridPointInDegrees", float(lat[0]))
        ec.codes_set(n, "longitudeOfFirstGridPointInDegrees", float(lon[0] % 360.0))
        ec.codes_set(n, "latitudeOfLastGridPointInDegrees", float(lat[-1]))
        ec.codes_set(n, "longitudeOfLastGridPointInDegrees", float(lon[-1] % 360.0))
        if len(lon) > 1:
            ec.codes_set(n, "iDirectionIncrementInDegrees", float(round(lon[1] - lon[0], 6)))
        if len(lat) > 1:
            ec.codes_set(n, "jDirectionIncrementInDegrees", float(round(lat[1] - lat[0], 6)))
        ec.codes_set(n, "resolutionAndComponentFlags", 48)   # vento rispetto a nord/est
        v = np.asarray(valori, dtype=float).ravel()
        if np.isnan(v).any():
            ec.codes_set(n, "missingValue", 9999.0)
            ec.codes_set(n, "bitmapPresent", 1)
            v = np.where(np.isnan(v), 9999.0, v)
        ec.codes_set_values(n, v)
        return ec.codes_get_message(n)
    finally:
        ec.codes_release(n)


def ritaglia(msg_bytes, zone, passo=1):
    """
    Ritaglia un messaggio GRIB2 su griglia regolare lat/lon per ogni zona.
    passo=2 tiene un punto ogni due. Restituisce {id_zona: byte del messaggio}.
    """
    h = ec.codes_new_from_message(msg_bytes)
    try:
        if ec.codes_get(h, "gridType") != "regular_ll":
            raise ValueError("griglia non regolare: " + ec.codes_get(h, "gridType"))
        ni, nj = ec.codes_get(h, "Ni"), ec.codes_get(h, "Nj")
        lat1 = ec.codes_get(h, "latitudeOfFirstGridPointInDegrees")
        lon1 = ec.codes_get(h, "longitudeOfFirstGridPointInDegrees")
        dlat = ec.codes_get(h, "jDirectionIncrementInDegrees")
        dlon = ec.codes_get(h, "iDirectionIncrementInDegrees")
        j_pos = ec.codes_get(h, "jScansPositively")
        if ec.codes_get(h, "iScansNegatively"):
            raise ValueError("scansione est->ovest non gestita")
        bitmap = ec.codes_get(h, "bitmapPresent")
        if bitmap:
            ec.codes_set(h, "missingValue", 9999.0)
        vals = ec.codes_get_values(h).reshape(nj, ni)
        if bitmap:
            vals = np.where(vals == 9999.0, np.nan, vals)

        lats = lat1 + (np.arange(nj) * dlat if j_pos else -np.arange(nj) * dlat)
        lons = ((lon1 + 180.0) % 360.0) - 180.0 + np.arange(ni) * dlon
        if not j_pos:                              # tutto da sud a nord
            vals, lats = vals[::-1], lats[::-1]

        out, eps = {}, 1e-6
        for z in zone:
            rj = np.where((lats >= z["lat_min"] - eps) & (lats <= z["lat_max"] + eps))[0]
            ri = np.where((lons >= z["lon_min"] - eps) & (lons <= z["lon_max"] + eps))[0]
            if len(rj) < 2 or len(ri) < 2:
                continue                           # zona fuori dal dominio del modello
            sj = slice(rj[0], rj[-1] + 1, passo)
            si = slice(ri[0], ri[-1] + 1, passo)
            out[z["id"]] = messaggio_regolare(h, np.round(lats[sj], 6), np.round(lons[si], 6), vals[sj, si])
        return out
    finally:
        ec.codes_release(h)


# ---------------------------------------------------------------- ICON-2I (ItaliaMeteo)


def icon2i_ultima_corsa():
    """Corsa ICON-2I piu' recente con tutte le variabili. Restituisce ('2026120800', {var: url})."""
    base = ICON2I["url"]
    corse = sorted([c for c in voci(base) if re.match(r"\d{10}$", c)], reverse=True)
    scelta = None
    for run in corse[:4]:
        try:
            file = {}
            for var in ICON2I["variabili"]:
                nomi = [n for n in voci(f"{base}{run}/{var}/") if n.endswith((".grib", ".grib2"))]
                if not nomi:
                    raise RuntimeError(f"{var} mancante")
                file[var] = f"{base}{run}/{var}/{nomi[0]}"
            scelta = (run, file)
            break
        except Exception as e:
            print(f"  corsa {run} incompleta ({e}), provo la precedente")
    if not scelta:
        raise RuntimeError("nessuna corsa ICON-2I completa")
    return scelta


def elabora_icon2i(zone):
    print("\n== ICON-2I ==")
    run, file = icon2i_ultima_corsa()
    print(f"  corsa {run} UTC, {len(file)} variabili (file con tutte le scadenze)")

    def lavora(var):
        risultati = []
        for m in messaggi(scarica(file[var])):
            h = ec.codes_new_from_message(m)
            try:
                ec.codes_set(h, "stepUnits", 1)          # ore (la scadenza 0 arriva in minuti)
                passo = ec.codes_get_long(h, "endStep")
            finally:
                ec.codes_release(h)
            risultati.append((var, passo, {k: [v] for k, v in ritaglia(m, zone, ICON2I["diradamento"]).items()}))
        return risultati

    tutti, errori = [], 0
    with cf.ThreadPoolExecutor(3) as ex:                 # file da ~85 MB: pochi alla volta
        for fut in cf.as_completed([ex.submit(lavora, v) for v in ICON2I["variabili"]]):
            try:
                tutti += fut.result()
            except Exception as e:
                errori += 1
                print(f"  ! errore: {e}")
    passi = sorted({p for _, p, _ in tutti})
    if passi and max(passi) < ICON2I["ore_min"]:
        print(f"  ! attenzione: arriva solo a +{max(passi)} h")
    return run, raccogli(tutti, ICON2I["variabili"], errori)


# ---------------------------------------------------------------- EWAM (onde, griglia regolare)


def ewam_ultima_corsa():
    var0 = EWAM["variabili"][0]
    candidati = []
    for run in EWAM["corse"]:
        url = EWAM["url"].format(run=run, var=var0)
        try:
            nomi = [n for n in voci(url) if n.endswith(".grib2.bz2")]
        except Exception as e:
            print(f"  ! impossibile leggere {url}: {e}")
            continue
        per_data = {}
        for n in nomi:
            m = re.search(r"_(\d{10})_(\d{3})", n)
            if m:
                per_data.setdefault(m.group(1), set()).add(int(m.group(2)))
        candidati += [(d, run, sorted(p)) for d, p in per_data.items()]
    candidati.sort(reverse=True)
    passo_max = max((max(p) for _, _, p in candidati), default=0)
    for d, run, p in candidati:
        if max(p) == passo_max:
            return d, run
    raise RuntimeError("nessuna corsa EWAM completa")


def elabora_ewam(zone):
    print("\n== EWAM ==")
    data, run = ewam_ultima_corsa()
    lavori = []
    for var in EWAM["variabili"]:
        base = EWAM["url"].format(run=run, var=var)
        try:
            nomi = [x for x in voci(base) if f"_{data}_" in x and x.endswith(".grib2.bz2")]
        except Exception as e:
            print(f"  ! {var} non disponibile ({e})")
            continue
        for nome in nomi:
            passo = int(re.search(r"_(\d{10})_(\d{3})", nome).group(2))
            lavori.append((var, passo, base + nome))
    print(f"  corsa {data} UTC, {len(lavori)} file da scaricare")

    def lavora(item):
        var, passo, url = item
        per_zona = {}
        for m in messaggi(bz2.decompress(scarica(url))):
            for k, v in ritaglia(m, zone).items():
                per_zona.setdefault(k, []).append(v)
        return var, passo, per_zona

    return data, esegui(lavori, lavora, EWAM["variabili"])


# ---------------------------------------------------------------- ICON-EU (griglia nativa: interpolazione)


def icon_ultima_corsa():
    """Corsa piu' recente gia' completa fino a ore_max. Restituisce '2026-12-07T12:00' e i passi."""
    par0 = ICON["variabili"][0]
    corse = sorted([c for c in voci(ICON["elenco_corse"].format(par=par0))
                    if re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d$", c)], reverse=True)
    for run in corse[:6]:
        url = ICON["url"].format(par=par0, run=urllib.parse.quote(run))
        try:
            passi = sorted(int(m.group(1)) for n in voci(url)
                           if (m := re.match(r"PT(\d{3})H00M\.grib2$", n)))
        except Exception:
            continue
        if passi and max(passi) >= ICON["ore_max"]:
            return run, passi
    raise RuntimeError("nessuna corsa ICON-EU completa")


def icon_url(par, run, passo):
    return ICON["url"].format(par=par, run=urllib.parse.quote(run)) + f"PT{passo:03d}H00M.grib2"


def valori_campo(grib_bytes):
    h = ec.codes_new_from_message(messaggi(grib_bytes)[0])
    try:
        return ec.codes_get_values(h)
    finally:
        ec.codes_release(h)


class Interpolatore:
    """
    Interpolazione lineare dai centri dei triangoli ICON ai nodi della griglia
    regolare. I pesi (coordinate baricentriche) si calcolano una volta sola e poi
    valgono per tutti i campi della stessa corsa.
    """

    def __init__(self, clat, clon, area, passo):
        if np.nanmax(np.abs(clat)) < 3.2:            # coordinate in radianti
            clat, clon = np.degrees(clat), np.degrees(clon)
        clon = ((clon + 180.0) % 360.0) - 180.0
        m = 0.3                                        # margine attorno all'area
        self.sel = np.where((clat >= area["lat_min"] - m) & (clat <= area["lat_max"] + m) &
                            (clon >= area["lon_min"] - m) & (clon <= area["lon_max"] + m))[0]
        if len(self.sel) < 10:
            raise ValueError("l'area e' fuori dal dominio ICON-EU")
        self.lat, self.lon = griglia_regolare(area, passo)
        LA, LO = np.meshgrid(self.lat, self.lon, indexing="ij")

        k = np.cos(np.radians(np.mean(self.lat)))      # distanze ~ isotrope
        sorg = np.c_[clon[self.sel] * k, clat[self.sel]]
        dest = np.c_[LO.ravel() * k, LA.ravel()]
        tri = Delaunay(sorg)
        s = tri.find_simplex(dest)
        fuori = s < 0
        s[fuori] = 0
        T = tri.transform[s]
        b = np.einsum("ijk,ik->ij", T[:, :2], dest - T[:, 2])
        self.pesi = np.c_[b, 1.0 - b.sum(axis=1)]
        self.vertici = tri.simplices[s]
        if fuori.any():                                # (non dovrebbe succedere) punto piu' vicino
            vicino = cKDTree(sorg).query(dest[fuori])[1]
            self.vertici[fuori] = vicino[:, None]
            self.pesi[fuori] = [1.0, 0.0, 0.0]
        self.n_sorgente = len(clat)
        self.forma = LA.shape

    def __call__(self, valori):
        if len(valori) != self.n_sorgente:
            raise ValueError("campo con griglia diversa da CLAT/CLON")
        v = valori[self.sel]
        return np.sum(v[self.vertici] * self.pesi, axis=1).reshape(self.forma)


def elabora_icon(zone):
    print("\n== ICON-EU ==")
    run, passi = icon_ultima_corsa()
    passi = [p for p in passi if p <= 78 or p % 3 == 0]
    data = run[0:4] + run[5:7] + run[8:10] + run[11:13]
    print(f"  corsa {data} UTC, {len(passi)} passi (0..+{max(passi)} h)")

    clat = valori_campo(scarica(icon_url("CLAT", run, 0)))
    clon = valori_campo(scarica(icon_url("CLON", run, 0)))
    interp = {}
    for z in zone:
        try:
            interp[z["id"]] = Interpolatore(clat, clon, z, ICON["passo_griglia"])
        except ValueError as e:
            print(f"  ! zona {z['id']} saltata: {e}")

    lavori = [(par, p, icon_url(par, run, p)) for par in ICON["variabili"] for p in passi]

    def lavora(item):
        par, passo, url = item
        per_zona = {}
        for m in messaggi(scarica(url)):
            h = ec.codes_new_from_message(m)
            try:
                valori = ec.codes_get_values(h)
                for zid, f in interp.items():
                    per_zona.setdefault(zid, []).append(messaggio_regolare(h, f.lat, f.lon, f(valori)))
            finally:
                ec.codes_release(h)
        return par, passo, per_zona

    return data, esegui(lavori, lavora, ICON["variabili"])


# ---------------------------------------------------------------- COMUNE


def esegui(lavori, funzione, ordine_variabili):
    risultati, errori = [], 0
    with cf.ThreadPoolExecutor(DOWNLOAD_PARALLELI) as ex:
        for fut in cf.as_completed([ex.submit(funzione, l) for l in lavori]):
            try:
                risultati.append(fut.result())
            except Exception as e:
                errori += 1
                if errori <= 5:
                    print(f"  ! errore: {e}")
    return raccogli(risultati, ordine_variabili, errori)


def raccogli(risultati, ordine_variabili, errori):
    """Da [(variabile, passo, {zona: [messaggi]})] a {zona: byte}, ordinati per scadenza e variabile."""
    ordine = {v: i for i, v in enumerate(ordine_variabili)}
    risultati.sort(key=lambda r: (r[1], ordine[r[0]]))
    per_zona = {}
    for _, _, d in risultati:
        for zid, msgs in d.items():
            per_zona.setdefault(zid, []).extend(msgs)
    out = {zid: b"".join(m) for zid, m in per_zona.items()}
    tot = sum(len(b) for b in out.values())
    print(f"  {len(risultati)} campi elaborati, {errori} errori, {len(out)} zone, {tot/1e6:.1f} MB in tutto")
    if out:
        riepilogo(next(iter(out.values())))
    return out


def riepilogo(dati):
    """Stampa minimo e massimo di ogni variabile (prima zona): un controllo a occhio nel registro."""
    st = {}
    for m in messaggi(dati):
        h = ec.codes_new_from_message(m)
        try:
            ec.codes_set(h, "missingValue", 9999.0)
            v = ec.codes_get_values(h)
            v = v[v != 9999.0]
            k = ec.codes_get(h, "shortName") + " [" + ec.codes_get(h, "units") + "]"
            s = st.setdefault(k, [0, np.inf, -np.inf])
            s[0] += 1
            if v.size:
                s[1], s[2] = min(s[1], v.min()), max(s[2], v.max())
        finally:
            ec.codes_release(h)
    for k, (n, a, b) in st.items():
        print(f"    {k:22s} {n:4d} campi  min {a:10.2f}  max {b:10.2f}")


def nomi_corti(dati):
    out = []
    for m in messaggi(dati):
        h = ec.codes_new_from_message(m)
        try:
            out.append(ec.codes_get(h, "shortName"))
        finally:
            ec.codes_release(h)
    return out


SITO = os.environ.get("SITO", "https://smacc8.github.io/grib-italia/")


def controlla():
    """
    Controllo veloce (pochi secondi): c'e' una corsa piu' recente di quelle pubblicate sul sito?
    Scrive novita=true/false per GitHub Actions. In caso di dubbio risponde true.
    """
    try:
        pubblicate = json.loads(scarica(SITO + "zone.json")).get("corse", {})
    except Exception as e:
        print(f"sito non leggibile ({e}): rigenero")
        pubblicate = {}
    disponibili = {}
    for nome, f in (("ICON_2I", lambda: icon2i_ultima_corsa()[0]),
                    ("ICON_EU", lambda: (lambda r: r[0:4] + r[5:7] + r[8:10] + r[11:13])(icon_ultima_corsa()[0])),
                    ("EWAM", lambda: ewam_ultima_corsa()[0])):
        try:
            disponibili[nome] = f()
        except Exception as e:
            print(f"  {nome}: non verificabile ({e})")
    nuove = [n for n, c in disponibili.items() if c > pubblicate.get(n, "")]
    for n in ("ICON_2I", "ICON_EU", "EWAM"):
        print(f"  {n:8s} pubblicata {pubblicate.get(n, '-'):>10}   disponibile {disponibili.get(n, '?'):>10}")
    novita = bool(nuove) or not pubblicate
    print("Novita':", ", ".join(nuove) if nuove else ("sito vuoto" if not pubblicate else "nessuna"))
    uscita = os.environ.get("GITHUB_OUTPUT")
    if uscita:
        with open(uscita, "a") as f:
            f.write(f"novita={'true' if novita else 'false'}\n")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--controlla":
        return controlla()
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "output"
    os.makedirs(out_dir, exist_ok=True)

    modelli = {}                       # nome -> (corsa, {zona: byte})
    for nome, funzione in (("ICON_2I", elabora_icon2i), ("ICON_EU", elabora_icon), ("EWAM", elabora_ewam)):
        try:
            data, per_zona = funzione(ZONE)
            if per_zona:
                modelli[nome] = (data, per_zona)
        except Exception as e:
            print(f"  !! {nome} non elaborato: {e}")
    if not modelli:
        print("Nessun dato prodotto.")
        sys.exit(1)

    elenco = []
    for z in ZONE:
        zid = z["id"]
        presenti = [(n, d, pz[zid]) for n, (d, pz) in modelli.items() if zid in pz]
        if not presenti:
            continue
        # stessa precisione per i file da scaricare e per il viewer: piu' leggeri, stessa sostanza
        leggeri = [(n, d, *alleggerisci(b)) for n, d, b in presenti]
        file = []
        for nome, data, dati, _ in leggeri:
            file.append(scrivi_grib(out_dir, f"{zid}_{nome}.grb2", dati, nome, data))
        if len(leggeri) > 1:             # tutto in un file, come gli ICON_EU_EWAM di OpenSkiron
            tutto = b"".join(d for _, _, d, _ in leggeri)
            file.append(scrivi_grib(out_dir, f"{zid}_tutti.grb2", tutto,
                                    " + ".join(n for n, _, _, _ in leggeri), ""))

        scrivi_dati_viewer(out_dir, z, leggeri)
        elenco.append((z, file))

    with open(os.path.join(out_dir, "zone.json"), "w", encoding="utf-8") as f:
        json.dump({"zone": [z for z, _ in elenco],
                   "corse": {n: d for n, (d, _) in modelli.items()}}, f, ensure_ascii=False)
    scrivi_indice(out_dir, elenco, modelli)
    print("\nFatto.")


# Precisione dei dati per il viewer (cifre decimali; -1 = decine). Basta per leggere la mappa
# e dimezza circa il peso da scaricare sul telefono. I file GRIB da scaricare restano completi.
PRECISIONE = {
    "10u": 1, "10v": 1, "max_i10fg": 1, "i10fg": 1, "10fg": 1,
    "prmsl": -1, "pmsl": -1, "msl": -1, "tp": 1, "CLCT": 0, "clct": 0, "tcc": 0,
    "2t": 1, "2r": 0, "CAPE_ML": -1, "cape_ml": -1, "cin_ml": 0, "CIN_ML": 0,
    "swh": 2, "shww": 2, "shts": 2, "mwd": 0, "wvdir": 0, "swdir": 0, "mwp": 1, "mpww": 1, "mpts": 1,
}


def alleggerisci(dati):
    """Ricodifica ogni messaggio con la precisione utile al viewer. Restituisce (byte, nomi)."""
    out, nomi = [], []
    for m in messaggi(dati):
        h = ec.codes_new_from_message(m)
        try:
            nome = ec.codes_get(h, "shortName")
            if nome == "unknown":                      # parametro locale (es. LPI): nome dai codici
                nome = "p{}_{}_{}".format(*(ec.codes_get(h, k) for k in ("discipline", "parameterCategory", "parameterNumber")))
            try:
                ec.codes_set(h, "changeDecimalPrecision", PRECISIONE.get(nome, 2))
            except Exception:
                pass                                  # se non si puo', resta com'e'
            out.append(ec.codes_get_message(h))
            nomi.append(nome)
        finally:
            ec.codes_release(h)
    return b"".join(out), nomi


def scrivi_dati_viewer(out_dir, z, presenti):
    """
    Per il viewer: un GRIB gzip per ogni modello, con un'impronta nel nome (cambia solo se
    cambiano i dati, cosi' il telefono non mescola mai file di corse diverse), piu' un
    catalogo che dice quale file leggere e il nome di ogni messaggio.
    """
    zid = z["id"]
    catalogo = {
        "zona": z,
        "aggiornato": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "corse": {n: d for n, d, _, _ in presenti},
        "modelli": {},
    }
    for nome, _, leggero, nomi in presenti:
        impronta = hashlib.sha1(leggero).hexdigest()[:10]
        file = f"dati_{zid}_{nome}_{impronta}.grb2.gz"
        with open(os.path.join(out_dir, file), "wb") as f:
            f.write(gzip.compress(leggero, 9))
        catalogo["modelli"][nome] = {"file": file, "byte": os.path.getsize(os.path.join(out_dir, file)),
                                     "parametri": nomi}
    with open(os.path.join(out_dir, f"dati_{zid}.json"), "w", encoding="utf-8") as f:
        json.dump(catalogo, f, ensure_ascii=False)


def scrivi_grib(out_dir, nome, dati, modello, data):
    """
    Scrive il GRIB2 cosi' com'e', senza .bz2: qtVlm non apre i GRIB compressi in bz2,
    e il GRIB2 e' gia' compresso al suo interno.
    """
    with open(os.path.join(out_dir, nome), "wb") as f:
        f.write(dati)
    return (modello, data, nome, len(dati))


def scrivi_indice(out_dir, elenco, modelli):
    """Pagina con i link ai file, divisa per zona."""
    ora = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    corse = " &middot; ".join(f"{n.replace('_', '-')} {d}" for n, (d, _) in modelli.items())
    blocchi = []
    for z, file in elenco:
        righe = "".join(
            f'<tr><td>{m.replace("_", "-")}</td><td><a href="{n}" download>{n}</a></td>'
            f'<td>{s/1e6:.1f} MB</td></tr>' for m, _, n, s in file)
        blocchi.append(f"<h2>{z['nome']}</h2><p class=a>{z['lat_min']}&ndash;{z['lat_max']}&deg;N, "
                       f"{z['lon_min']}&ndash;{z['lon_max']}&deg;E</p><table>{righe}</table>")
    html = f"""<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GRIB Italia - file</title>
<style>
 body{{font-family:-apple-system,system-ui,sans-serif;margin:1.2em;max-width:46em;color:#1b2a3a}}
 table{{border-collapse:collapse;width:100%}} td{{padding:.4em;border-bottom:1px solid #ddd;text-align:left}}
 h2{{margin:1.4em 0 .1em;font-size:1.15em}} .a{{margin:0 0 .4em;color:#666;font-size:.85em}}
 a{{color:#0b5cad}} small{{color:#666}}
</style></head><body>
<p><a href="./">&larr; Mappa</a></p>
<h1>GRIB Italia</h1>
<p>Corse (UTC): {corse}<br>Aggiornato: {ora}</p>
{''.join(blocchi)}
<p><small>Fonti: ItaliaMeteo-ARPAE via MeteoHub (ICON-2I, un punto ogni due della griglia originale);
Deutscher Wetterdienst Open Data, CC BY 4.0 (ICON-EU interpolato dalla griglia nativa a {ICON['passo_griglia']}&deg;,
EWAM ritagliato). Solo uso informativo: non sostituisce i bollettini ufficiali.</small></p>
</body></html>
"""
    with open(os.path.join(out_dir, "file.html"), "w", encoding="utf-8") as f:
        f.write(html)


if __name__ == "__main__":
    main()
