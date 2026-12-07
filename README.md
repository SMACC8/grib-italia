# GRIB Alto Adriatico

Un "OpenSkiron fatto in casa": ogni giorno scarica dal server Open Data del DWD
i modelli **ICON-EU** (atmosfera) ed **EWAM** (onde) e pubblica file GRIB2 dell'Alto
Adriatico pronti per XyGrib, qtVlm e OpenCPN.

Dal 1° dicembre 2026 il DWD pubblica ICON-EU solo sulla griglia nativa triangolare:
lo script lo interpola su griglia regolare 0,0625° (~7 km). EWAM è solo ritagliato.

## File prodotti

| File | Contenuto |
|---|---|
| `AltoAdriatico_ICON_EU.grb2(.bz2)` | vento 10 m, raffiche, pressione, pioggia, nuvole, temperatura, umidità, CAPE — fino a +120 h |
| `AltoAdriatico_EWAM.grb2(.bz2)` | onda significativa, mare da vento, swell (altezza, direzione, periodo) — fino a +78 h |
| `AltoAdriatico_ICON_EU_EWAM.grb2(.bz2)` | i due insieme in un unico file |

## Viewer

La pagina principale del sito è una mappa (cartella `web/`): vento con barbe, raffiche,
pressione con isobare, pioggia oraria, onde / mare vento / onda lunga con frecce,
nuvole, temperatura. Cursore delle ore in ora italiana, tocco sulla mappa per tutti i valori
del punto. Si installa come app (PWA) e resta consultabile offline con l'ultima previsione
scaricata. Legge i GRIB direttamente nel browser (`dati.grb2.gz` + `dati.json`).

L'elenco dei file da scaricare è in `file.html`.

## Come funziona

- `grib_adriatico.py` — lo script: trova l'ultima corsa completa, scarica, ritaglia, unisce.
- `.github/workflows/grib.yml` — lo fa girare su GitHub 3 volte al giorno
  (06:20, 11:20, 18:20 UTC) e pubblica il risultato su GitHub Pages.
  Si può lanciare anche a mano dalla scheda **Actions → Run workflow**.

## Cambiare l'area o le variabili

In cima a `grib_adriatico.py`, sezione `CONFIGURAZIONE`:
- `AREA` — limiti in gradi decimali;
- `ICON["variabili"]` / `EWAM["variabili"]` — i nomi sono quelli delle cartelle DWD.

## Uso sul computer

```
pip install eccodes numpy scipy
python3 grib_adriatico.py
```
I file finiscono nella cartella `output`.

## Fonte

Dati: Deutscher Wetterdienst (DWD) Open Data, licenza CC BY 4.0. Solo ritagliati,
valori non modificati. Uso informativo: non sostituisce i bollettini ufficiali.
