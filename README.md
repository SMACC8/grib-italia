# GRIB Italia

Un "OpenSkiron fatto in casa": più volte al giorno scarica i modelli meteo e d'onda,
li ritaglia sui mari italiani e pubblica file GRIB pronti per XyGrib, qtVlm e OpenCPN,
più una mappa consultabile dal telefono: **https://smacc8.github.io/grib-italia/**

## Modelli

| Modello | Fonte | Risoluzione | Scadenze | Contenuto |
|---|---|---|---|---|
| ICON-2I | ItaliaMeteo-ARPAE (MeteoHub) | ~2 km, pubblicato a 0,05° × 0,04° | +72 h orarie, corse 00/12 | vento, raffiche, pressione, pioggia, nuvole, temperatura |
| ICON-EU | DWD Open Data | ~7 km, interpolato a 0,0625° | +120 h (orarie fino a +78) | come sopra + umidità, CAPE |
| EWAM | DWD Open Data | 0,05° × 0,10° | +78 h orarie, corse 00/12 | onda significativa, mare da vento, onda lunga |

Note:
- ICON-2I è su griglia regolare: viene solo ritagliato, tenendo un punto ogni due
  (la risoluzione effettiva di un modello è comunque di 4–7 maglie).
- Dal 1° dicembre 2026 il DWD pubblica ICON-EU solo sulla griglia nativa triangolare:
  lo script lo interpola su griglia regolare.

## Zone

Alto, Medio e Basso Adriatico, Ionio, Sicilia e Malta, Tirreno Sud, Tirreno Centro,
Sardegna, Mar Ligure. I limiti sono in cima a `grib_adriatico.py` (`ZONE`) e si cambiano lì.

Per ogni zona: un file `.grb2` per modello e un file `_tutti` con tutto insieme
(niente `.bz2`: qtVlm non lo apre, e il GRIB2 è già compresso al suo interno). Precisione:
0,1 m/s per il vento, 10 Pa per la pressione, 1 cm per le onde. Elenco in `file.html`.

## Viewer

La pagina principale (cartella `web/`) è una mappa: scelta della zona e del modello,
vento con barbe, raffiche, pressione con isobare, pioggia oraria, onde / mare vento /
onda lunga con frecce, nuvole, temperatura. Cursore delle ore in ora italiana, tocco
sulla mappa per tutti i valori del punto. Si installa come app (PWA) e resta consultabile
offline con l'ultima previsione scaricata per ogni zona aperta.

## Come funziona

- `grib_adriatico.py` — scarica, ritaglia/interpola, scrive i file.
- `.github/workflows/grib.yml` — su GitHub, ogni ora, un controllo di pochi secondi
  (`grib_adriatico.py --controlla`) guarda se il DWD o ItaliaMeteo hanno pubblicato una corsa
  più recente di quelle sul sito; solo in quel caso rifà i file e li pubblica su GitHub Pages.
  Si può lanciare a mano (rigenera sempre) da **Actions → GRIB Italia → Run workflow**.

Uso sul computer: `pip install eccodes numpy scipy` e poi `python3 grib_adriatico.py`.

## Fonti

ItaliaMeteo-ARPAE (ICON-2I, via MeteoHub); Deutscher Wetterdienst Open Data, CC BY 4.0
(ICON-EU, EWAM). Uso informativo: non sostituisce i bollettini ufficiali.
