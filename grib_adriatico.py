#!/usr/bin/env python3
"""
GRIB Alto Adriatico - un "OpenSkiron fatto in casa".

Scarica dal server Open Data del DWD (Deutscher Wetterdienst):
  - ICON-EU (atmosfera, 0.0625 gradi ~7 km)
  - EWAM    (onde, 0.05 x 0.10 gradi)
ritaglia l'area scelta e unisce tutto in file GRIB2 pronti per XyGrib, qtVlm, OpenCPN.

Uso:  python3 grib_adriatico.py [cartella_output]
Requisiti:  pip install eccodes numpy
"""

import bz2
import concurrent.futures as cf
import datetime as dt
import os
import re
import sys
import time
import urllib.request

import numpy as np
import eccodes as ec

# ---------------------------------------------------------------- CONFIGURAZIONE

AREA = {                      # Alto Adriatico (gradi decimali)
    "nome": "AltoAdriatico",
    "lat_min": 43.3, "lat_max": 46.0,
    "lon_min": 11.8, "lon_max": 15.2,
}

BASE = "https://opendata.dwd.de/weather"

# ICON-EU: corse 00/06/12/18 UTC, fino a +120 h (orario fino a +78, poi ogni 3 h)
ICON = {
    "nome": "ICON_EU",
    "url": BASE + "/nwp/icon-eu/grib/{run:02d}/{var}/",
    "corse": [0, 6, 12, 18],
    "variabili": [
        "u_10m", "v_10m",     # vento a 10 m
        "vmax_10m",           # raffiche
        "pmsl",               # pressione al livello del mare
        "tot_prec",           # precipitazione cumulata
        "clct",               # copertura nuvolosa totale
        "t_2m",               # temperatura a 2 m
        "relhum_2m",          # umidita' relativa a 2 m
        "cape_ml",            # CAPE (instabilita', temporali)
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
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except Exception as e:
            if n == tentativi - 1:
                raise
            time.sleep(2 * (n + 1))


def elenca(url):
    """Restituisce i nomi dei file .grib2.bz2 presenti in una cartella del server."""
    html = scarica(url).decode("utf-8", "replace")
    return sorted(set(re.findall(r'href="([^"]+\.grib2\.bz2)"', html)))


def ultima_corsa_completa(modello):
    """
    Cerca la corsa piu' recente per cui sono gia' pubblicati TUTTI i passi di
    previsione, guardando la prima variabile del modello.
    Restituisce (data_corsa 'YYYYMMDDHH', ora_corsa, elenco_passi).
    """
    var0 = modello["variabili"][0]
    candidati = []
    for run in modello["corse"]:
        url = modello["url"].format(run=run, var=var0)
        try:
            nomi = elenca(url)
        except Exception as e:
            print(f"  ! impossibile leggere {url}: {e}")
            continue
        per_data = {}
        for n in nomi:
            m = re.search(r"_(\d{10})_(\d{3})", n)
            if m:
                per_data.setdefault(m.group(1), set()).add(int(m.group(2)))
        for data, passi in per_data.items():
            candidati.append((data, run, sorted(passi)))

    # dalla piu' recente: e' completa se arriva fino al passo massimo visto per quel modello
    candidati.sort(reverse=True)
    passo_max = max((max(p) for _, _, p in candidati), default=0)
    for data, run, passi in candidati:
        if max(passi) == passo_max:
            return data, run, passi
    raise RuntimeError(f"Nessuna corsa completa trovata per {modello['nome']}")


# ---------------------------------------------------------------- RITAGLIO


def ritaglia(msg_bytes, area):
    """
    Ritaglia un messaggio GRIB2 su griglia regolare lat/lon e restituisce i byte
    del nuovo messaggio. La compressione viene portata a 'grid_simple', la piu'
    compatibile con tutti i visualizzatori.
    """
    h = ec.codes_new_from_message(msg_bytes)
    try:
        if ec.codes_get(h, "gridType") != "regular_ll":
            raise ValueError("griglia non regolare: " + ec.codes_get(h, "gridType"))

        ni = ec.codes_get(h, "Ni")
        nj = ec.codes_get(h, "Nj")
        lat1 = ec.codes_get(h, "latitudeOfFirstGridPointInDegrees")
        lon1 = ec.codes_get(h, "longitudeOfFirstGridPointInDegrees")
        dlat = ec.codes_get(h, "jDirectionIncrementInDegrees")
        dlon = ec.codes_get(h, "iDirectionIncrementInDegrees")
        j_pos = ec.codes_get(h, "jScansPositively")       # 1 = da sud a nord
        i_neg = ec.codes_get(h, "iScansNegatively")       # 1 = da est a ovest
        if i_neg:
            raise ValueError("scansione est->ovest non gestita")

        bitmap = ec.codes_get(h, "bitmapPresent")
        if bitmap:
            ec.codes_set(h, "missingValue", 9999.0)
        vals = ec.codes_get_values(h).reshape(nj, ni)

        # coordinate di ogni riga/colonna
        lats = lat1 + (np.arange(nj) * dlat if j_pos else -np.arange(nj) * dlat)
        lon1n = ((lon1 + 180.0) % 360.0) - 180.0           # porta in -180..180
        lons = lon1n + np.arange(ni) * dlon

        eps = 1e-6
        rj = np.where((lats >= area["lat_min"] - eps) & (lats <= area["lat_max"] + eps))[0]
        ri = np.where((lons >= area["lon_min"] - eps) & (lons <= area["lon_max"] + eps))[0]
        if len(rj) < 2 or len(ri) < 2:
            raise ValueError("l'area richiesta e' fuori dalla griglia del modello")

        sub = vals[rj[0]:rj[-1] + 1, ri[0]:ri[-1] + 1]
        new_lat1, new_lat2 = lats[rj[0]], lats[rj[-1]]
        new_lon1, new_lon2 = lons[ri[0]], lons[ri[-1]]

        n = ec.codes_clone(h)
        try:
            ec.codes_set(n, "packingType", "grid_simple")
            ec.codes_set(n, "Ni", sub.shape[1])
            ec.codes_set(n, "Nj", sub.shape[0])
            ec.codes_set(n, "latitudeOfFirstGridPointInDegrees", float(new_lat1))
            ec.codes_set(n, "longitudeOfFirstGridPointInDegrees", float(new_lon1 % 360.0))
            ec.codes_set(n, "latitudeOfLastGridPointInDegrees", float(new_lat2))
            ec.codes_set(n, "longitudeOfLastGridPointInDegrees", float(new_lon2 % 360.0))
            if bitmap:
                ec.codes_set(n, "missingValue", 9999.0)
                ec.codes_set(n, "bitmapPresent", 1)
            ec.codes_set_values(n, sub.ravel().astype(float))
            return ec.codes_get_message(n)
        finally:
            ec.codes_release(n)
    finally:
        ec.codes_release(h)


def messaggi(grib_bytes):
    """Divide un file GRIB in messaggi singoli (byte)."""
    out, pos = [], 0
    while True:
        k = grib_bytes.find(b"GRIB", pos)
        if k < 0:
            break
        lung = int.from_bytes(grib_bytes[k + 8:k + 16], "big")   # lunghezza totale (GRIB2)
        out.append(grib_bytes[k:k + lung])
        pos = k + lung
    return out


# ---------------------------------------------------------------- MODELLO


def elabora_modello(modello, area):
    print(f"\n== {modello['nome']} ==")
    data, run, passi = ultima_corsa_completa(modello)
    print(f"  corsa {data} UTC, {len(passi)} passi (0..+{max(passi)} h)")

    lavori = []
    for var in modello["variabili"]:
        base = modello["url"].format(run=run, var=var)
        try:
            nomi = [x for x in elenca(base) if f"_{data}_" in x]
        except Exception as e:
            print(f"  ! variabile {var} non disponibile ({e}), salto")
            continue
        if not nomi:
            print(f"  ! variabile {var}: nessun file per la corsa {data}, salto")
            continue
        for nome in nomi:
            passo = int(re.search(r"_(\d{10})_(\d{3})", nome).group(2))
            lavori.append((var, passo, base + nome))

    def lavora(item):
        var, passo, url = item
        grezzo = bz2.decompress(scarica(url))
        return var, passo, [ritaglia(m, area) for m in messaggi(grezzo)]

    risultati, errori = [], 0
    with cf.ThreadPoolExecutor(DOWNLOAD_PARALLELI) as ex:
        for fut in cf.as_completed([ex.submit(lavora, l) for l in lavori]):
            try:
                risultati.append(fut.result())
            except Exception as e:
                errori += 1
                print(f"  ! errore: {e}")

    # ordine: per passo temporale, poi per variabile (come i GRIB classici)
    ordine_var = {v: i for i, v in enumerate(modello["variabili"])}
    risultati.sort(key=lambda r: (r[1], ordine_var[r[0]]))
    dati = b"".join(m for _, _, msgs in risultati for m in msgs)
    print(f"  {len(risultati)} campi ritagliati, {errori} errori, {len(dati)/1e6:.1f} MB")
    return data, dati


# ---------------------------------------------------------------- MAIN


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "output"
    os.makedirs(out_dir, exist_ok=True)
    a = AREA["nome"]

    prodotti = []
    for modello in (ICON, EWAM):
        try:
            data, dati = elabora_modello(modello, AREA)
        except Exception as e:
            print(f"  !! {modello['nome']} non elaborato: {e}")
            continue
        if not dati:
            continue
        nome = f"{a}_{modello['nome']}.grb2"
        with open(os.path.join(out_dir, nome), "wb") as f:
            f.write(dati)
        prodotti.append((modello["nome"], data, nome, dati))

    if not prodotti:
        print("Nessun dato prodotto.")
        sys.exit(1)

    # file unico atmosfera + onde, come gli ICON_EU_EWAM di OpenSkiron
    if len(prodotti) == 2:
        nome = f"{a}_ICON_EU_EWAM.grb2"
        with open(os.path.join(out_dir, nome), "wb") as f:
            f.write(prodotti[0][3] + prodotti[1][3])
        prodotti.append(("ICON_EU+EWAM", f"{prodotti[0][1]} / {prodotti[1][1]}", nome,
                         prodotti[0][3] + prodotti[1][3]))

    # versioni compresse .bz2 (XyGrib e qtVlm le aprono direttamente)
    for _, _, nome, dati in prodotti:
        with open(os.path.join(out_dir, nome + ".bz2"), "wb") as f:
            f.write(bz2.compress(dati, 9))

    scrivi_indice(out_dir, prodotti)
    print("\nFatto.")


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
<h1>GRIB {a['nome']}</h1>
<p>Area: {a['lat_min']}&ndash;{a['lat_max']}&deg;N, {a['lon_min']}&ndash;{a['lon_max']}&deg;E<br>
Aggiornato: {ora}</p>
<table><tr><th>Modello</th><th>Corsa (UTC)</th><th>File</th><th></th></tr>
{''.join(righe)}
</table>
<p><small>Dati: Deutscher Wetterdienst (DWD) Open Data, CC BY 4.0 &mdash; ritagliati, non modificati.
Solo uso informativo: non sostituisce i bollettini ufficiali.</small></p>
</body></html>
"""
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)


if __name__ == "__main__":
    main()
