# GRIB Alto Adriatico

Un "OpenSkiron fatto in casa": ogni giorno scarica dal server Open Data del DWD
i modelli **ICON-EU** (atmosfera, ~7 km) ed **EWAM** (onde), ritaglia l'Alto
Adriatico e pubblica file GRIB2 pronti per XyGrib, qtVlm e OpenCPN.

## File prodotti

| File | Contenuto |
|---|---|
| `AltoAdriatico_ICON_EU.grb2(.bz2)` | vento 10 m, raffiche, pressione, pioggia, nuvole, temperatura, umidità, CAPE — fino a +120 h |
| `AltoAdriatico_EWAM.grb2(.bz2)` | onda significativa, mare da vento, swell (altezza, direzione, periodo) — fino a +78 h |
| `AltoAdriatico_ICON_EU_EWAM.grb2(.bz2)` | i due insieme in un unico file |

La pagina `index.html` elenca i file con data della corsa: aprila dal telefono.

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
pip install eccodes numpy
python3 grib_adriatico.py
```
I file finiscono nella cartella `output`.

## Fonte

Dati: Deutscher Wetterdienst (DWD) Open Data, licenza CC BY 4.0. Solo ritagliati,
valori non modificati. Uso informativo: non sostituisce i bollettini ufficiali.
