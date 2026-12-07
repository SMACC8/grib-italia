#!/usr/bin/env python3
"""
GRIB Alto Adriatico - un "OpenSkiron fatto in casa".

Scarica dal server Open Data del DWD (Deutscher Wetterdienst):
  - ICON-EU (atmosfera). Dal dicembre 2026 il DWD lo pubblica solo sulla griglia
    nativa triangolare: qui viene interpolato su una griglia regolare lat/lon.
  - EWAM    (onde, griglia regolare 0.05 x 0.10 gradi): solo ritagliato.
e produce file GRIB2 pronti per XyGrib, qtVlm, OpenCPN.

Uso:  python3 grib_adriatico.py [cartella_output]
Requisiti:  pip install eccodes numpy scipy
"""

import bz2
import concurrent.futures as cf
import datetime as dt
import gzip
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

AREA = {                      # Alto Adriatico (gradi decimali)
    "nome": "AltoAdriatico",
    "lat_min": 43.3, "lat_max": 46.0,
    "lon_min": 11.8, "lon_max": 15.2,
}

BASE = "https://opendata.dwd.de/weather"

# ICON-EU (nuovo schema DWD "v1", griglia nativa). Corse ogni 3 h; quelle delle
# 00/06/12/18 arrivano a +120 h. Teniamo orario fino a +78 h, poi ogni 3 h.
ICON = {
    "nome": "ICON_EU",
    "url": BASE + "/nwp/v1/m/icon-eu/p/{par}/r/{run}/s/",
    "elenco_corse": BASE + "/nwp/v1/m/icon-eu/p/{par}/r/",
    "ore_max": 120,
    "passo_griglia": 0.0625,          # gradi, circa 7 km come il vecchio ICON-EU
    "variabili": [
        "U_10M", "V_10M",     # vento a 10 m
        "VMAX_10M",           # raffiche
        "PMSL",               # pressione al livello del mare
        "TOT_PREC",           # precipitazione cumulata
        "CLCT",               # copertura nuvolosa totale
        "T_2M",               # temperatura a 2 m
        "RELHUM_2M",          # umidita' relativa a 2 m
        "CAPE_ML",            # CAPE (instabilita', temporali)
    ],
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
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except Exception:
            if n == tentativi - 1:
                raise
            time.sleep(2 * (n + 1))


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
            ec.codes_set(n, "iDirectionIncrementInDegrees", float(lon[1] - lon[0]))
        if len(lat) > 1:
            ec.codes_set(n, "jDirectionIncrementInDegrees", float(lat[1] - lat[0]))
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


# ---------------------------------------------------------------- EWAM (griglia regolare: solo ritaglio)


def ritaglia(msg_bytes, area):
    """Ritaglia un messaggio GRIB2 su griglia regolare lat/lon."""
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

        if ec.codes_get(h, "bitmapPresent"):
            ec.codes_set(h, "missingValue", 9999.0)
        vals = ec.codes_get_values(h).reshape(nj, ni)
        vals = np.where(vals == 9999.0, np.nan, vals) if ec.codes_get(h, "bitmapPresent") else vals

        lats = lat1 + (np.arange(nj) * dlat if j_pos else -np.arange(nj) * dlat)
        lons = ((lon1 + 180.0) % 360.0) - 180.0 + np.arange(ni) * dlon

        eps = 1e-6
        rj = np.where((lats >= area["lat_min"] - eps) & (lats <= area["lat_max"] + eps))[0]
        ri = np.where((lons >= area["lon_min"] - eps) & (lons <= area["lon_max"] + eps))[0]
        if len(rj) < 2 or len(ri) < 2:
            raise ValueError("l'area richiesta e' fuori dalla griglia del modello")

        sub = vals[rj[0]:rj[-1] + 1, ri[0]:ri[-1] + 1]
        sub_lat = lats[rj[0]:rj[-1] + 1]
        if not j_pos:                       # porta tutto da sud a nord
            sub, sub_lat = sub[::-1], sub_lat[::-1]
        return messaggio_regolare(h, np.round(sub_lat, 6),
                                  np.round(lons[ri[0]:ri[-1] + 1], 6), sub)
    finally:
        ec.codes_release(h)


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


def elabora_ewam(area):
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
        grezzo = bz2.decompress(scarica(url))
        return var, passo, [ritaglia(m, area) for m in messaggi(grezzo)]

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


def elabora_icon(area):
    print("\n== ICON-EU ==")
    run, passi = icon_ultima_corsa()
    passi = [p for p in passi if p <= 78 or p % 3 == 0]
    data = run[0:4] + run[5:7] + run[8:10] + run[11:13]
    print(f"  corsa {data} UTC, {len(passi)} passi (0..+{max(passi)} h)")

    clat = valori_campo(scarica(icon_url("CLAT", run, 0)))
    clon = valori_campo(scarica(icon_url("CLON", run, 0)))
    interp = Interpolatore(clat, clon, area, ICON["passo_griglia"])
    print(f"  {len(interp.sel)} triangoli nell'area -> griglia {interp.forma[1]}x{interp.forma[0]}")

    lavori = [(par, p, icon_url(par, run, p)) for par in ICON["variabili"] for p in passi]

    def lavora(item):
        par, passo, url = item
        out = []
        for m in messaggi(scarica(url)):
            h = ec.codes_new_from_message(m)
            try:
                campo = interp(ec.codes_get_values(h))
                out.append(messaggio_regolare(h, interp.lat, interp.lon, campo))
            finally:
                ec.codes_release(h)
        return par, passo, out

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
    ordine = {v: i for i, v in enumerate(ordine_variabili)}
    risultati.sort(key=lambda r: (r[1], ordine[r[0]]))       # per scadenza, poi variabile
    dati = b"".join(m for _, _, msgs in risultati for m in msgs)
    print(f"  {len(risultati)} campi elaborati, {errori} errori, {len(dati)/1e6:.1f} MB")
    riepilogo(dati)
    return dati


def riepilogo(dati):
    """Stampa minimo e massimo di ogni variabile: un controllo a occhio nel registro."""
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


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "output"
    os.makedirs(out_dir, exist_ok=True)
    a = AREA["nome"]

    prodotti = []
    for nome_mod, funzione in (("ICON_EU", elabora_icon), ("EWAM", elabora_ewam)):
        try:
            data, dati = funzione(AREA)
        except Exception as e:
            print(f"  !! {nome_mod} non elaborato: {e}")
            continue
        if not dati:
            continue
        nome = f"{a}_{nome_mod}.grb2"
        with open(os.path.join(out_dir, nome), "wb") as f:
            f.write(dati)
        prodotti.append((nome_mod, data, nome, dati))

    if not prodotti:
        print("Nessun dato prodotto.")
        sys.exit(1)

    # file unico atmosfera + onde, come gli ICON_EU_EWAM di OpenSkiron
    if len(prodotti) == 2:
        nome = f"{a}_ICON_EU_EWAM.grb2"
        tutto = prodotti[0][3] + prodotti[1][3]
        with open(os.path.join(out_dir, nome), "wb") as f:
            f.write(tutto)
        prodotti.append(("ICON_EU+EWAM", f"{prodotti[0][1]} / {prodotti[1][1]}", nome, tutto))

    # versioni compresse .bz2 (XyGrib e qtVlm le aprono direttamente)
    for _, _, nome, dati in prodotti:
        with open(os.path.join(out_dir, nome + ".bz2"), "wb") as f:
            f.write(bz2.compress(dati, 9))

    scrivi_dati_viewer(out_dir, prodotti)
    scrivi_indice(out_dir, prodotti)
    print("\nFatto.")


def scrivi_dati_viewer(out_dir, prodotti):
    """
    Per il viewer web: tutti i campi in un GRIB compresso gzip (il browser lo
    scompatta da solo) e un piccolo catalogo con il nome di ogni messaggio.
    """
    singoli = [p for p in prodotti if "+" not in p[0]]
    dati = b"".join(p[3] for p in singoli)
    nomi = []
    for m in messaggi(dati):
        h = ec.codes_new_from_message(m)
        try:
            nomi.append(ec.codes_get(h, "shortName"))
        finally:
            ec.codes_release(h)
    with open(os.path.join(out_dir, "dati.grb2.gz"), "wb") as f:
        f.write(gzip.compress(dati, 9))
    with open(os.path.join(out_dir, "dati.grb2"), "wb") as f:
        f.write(dati)
    catalogo = {
        "area": AREA,
        "aggiornato": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "corse": {p[0]: p[1] for p in singoli},
        "parametri": nomi,
    }
    with open(os.path.join(out_dir, "dati.json"), "w", encoding="utf-8") as f:
        json.dump(catalogo, f, ensure_ascii=False)


def scrivi_indice(out_dir, prodotti):
    """Pagina web semplice con i link ai file, comoda da telefono."""
    ora = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    righe = []
    for modello, data, nome, dati in prodotti:
        dim = os.path.getsize(os.path.join(out_dir, nome + ".bz2")) / 1e6
        righe.append(
            f"<tr><td>{modello}</td><td>{data}</td>"
            f'<td><a href="{nome}.bz2">{nome}.bz2</a> ({dim:.1f} MB)</td>'
            f'<td><a href="{nome}">.grb2</a></td></tr>'
        )
    a = AREA
    html = f"""<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GRIB {a['nome']}</title>
<style>
 body{{font-family:-apple-system,system-ui,sans-serif;margin:1.2em;max-width:46em;color:#1b2a3a}}
 table{{border-collapse:collapse;width:100%}} td,th{{padding:.5em;border-bottom:1px solid #ddd;text-align:left}}
 a{{color:#0b5cad}} small{{color:#666}}
</style></head><body>
<p><a href="./">&larr; Mappa</a></p>
<h1>GRIB {a['nome']}</h1>
<p>Area: {a['lat_min']}&ndash;{a['lat_max']}&deg;N, {a['lon_min']}&ndash;{a['lon_max']}&deg;E<br>
Aggiornato: {ora}</p>
<table><tr><th>Modello</th><th>Corsa (UTC)</th><th>File</th><th></th></tr>
{''.join(righe)}
</table>
<p><small>Dati: Deutscher Wetterdienst (DWD) Open Data, CC BY 4.0. ICON-EU interpolato
dalla griglia nativa a griglia regolare {ICON['passo_griglia']}&deg;; EWAM solo ritagliato.
Solo uso informativo: non sostituisce i bollettini ufficiali.</small></p>
</body></html>
"""
    with open(os.path.join(out_dir, "file.html"), "w", encoding="utf-8") as f:
        f.write(html)


if __name__ == "__main__":
    main()
