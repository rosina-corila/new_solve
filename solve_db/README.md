# solve_db – archivio dati della nuova SOLVe

Prima versione (02/12/2026) dell'archivio comune per i dati di SOLVe. Un unico schema per tutti i dataset: serie, campagne, strati, eventi e schede di riferimento.
Oggi il formato è un GeoPackage (`solve_dati.gpkg`): si apre in QGIS e GeoServer lo legge. Con lo stesso schema si passa a PostgreSQL/PostGIS con un comando (`ogr2ogr`) quando i volumi o il servizio via GeoServer lo richiederanno.

## Contenuto della cartella

| File | Cosa contiene |
|---|---|
| `solve_dati.gpkg` | Il GeoPackage generato dallo script (non si modifica a mano: si rigenera) |
| `importa.py` | Script che legge i file originali e costruisce il GeoPackage |
| `esporta_sito.py` | Script che dal GeoPackage scrive i file letti dal sito (`sito/data/dati/`) |
| `config/risorse.csv` | Una riga per risorsa (dataset): titolo, domanda, tipo, parametro, ente, licenza, testi della pagina |
| `config/parametri.csv` | Parametri con unità, codice PAR del foglio "Parametri VE2021" e codice P02 |
| `config/stazioni.csv` | Stazioni con coordinate WGS84, quota, strumento, periodo di attività |
| `config/collegamenti.csv` | Legami espliciti tra risorse e link esterni (SOLVe, CKAN, pubblicazioni) |

## Schema

**risorse** – una riga per dataset. Campi principali: `id_risorsa`, `titolo`, `domanda`, `tipo` (serie, campagne, strato, eventi, riferimento), `id_par`, `sottotema`, `progetto`, `linea`, `dataset`, `ente`, `referente`, `visibilita` (pubblica / interna), `licenza`, `condizioni_uso`, `periodo_inizio`, `periodo_fine`, `passo`, `fuso_orario`, `fonte`, `scheda_solve`, `in_breve`, `come_leggere`, `metodo`, `note`. I testi della pagina stanno qui: si scrivono una volta per dataset.

**parametri** – `id_parametro`, `nome`, `unita`, `id_par`, `codice_p02`, `note`.

**stazioni** (punti, EPSG:4326) – `id_stazione`, `nome`, `id_risorsa`, `tipo`, `luogo`, `quota_m`, `strumento`, `attiva_dal`, `attiva_al`, `fonte_coordinate`, `note`. La geometria può mancare (coordinate da completare).

**serie** – `id_serie`, `id_risorsa`, `id_stazione`, `id_parametro`: un numero per ogni combinazione, così le misure non ripetono i testi.

**misure** (struttura compatta) – `id_serie`, `t_min`, `valore`, `flag`.
- `t_min` = minuti dal 1970-01-01, nel fuso indicato in `risorse.fuso_orario` (UTC dove noto; "non dichiarato" per la torbidità).
- `flag` è un codice: 0 valido, 1 sospetto, 2 anomalo (tabella `codici_flag`). I dati mancanti nei file originali non vengono scritti.
- Per leggere le misure in QGIS con nomi e date in chiaro c'è la vista **misure_leggibili** (`id_risorsa`, `id_stazione`, `id_parametro`, `data_ora`, `valore`, `flag`).
- Con la struttura compatta il GeoPackage passa da 127 a 34 MB a parità di contenuto.

**eventi** – intervalli di tempo: `id_evento`, `id_risorsa`, `id_parametro`, `luogo`, `inizio`, `fine`, `durata_ore`, `qualita_lettura`, `testo_originale`.

**collegamenti** – `id_risorsa`, `collegata_a` (un'altra risorsa o un URL), `motivo`. I "dati collegati" per parametro e area si calcolano dallo schema; qui vanno solo i legami che non si possono dedurre.

## Contenuto attuale

| Risorsa | Tipo | Stazioni | Periodo | Visibilità |
|---|---|---|---|---|
| VE2021-DS1.1-A-TORB – Torbidità alla bocca di Lido | serie | TORB-SN, TORB-TRP (MA e CH senza dati) | 2020-01-17 – 2021-12-30, 10 min | pubblica (licenza da definire) |
| VE2021-DS1.1-A-PORT – Portate alle 4 sezioni | serie | ADCP-TRP, ADCP-SN, ADCP-MAL, ADCP-CH | 2018-11-01 – 2021-12-31, 30 min | interna: serve il nulla osta del Provveditorato |
| ISPRA-LIV-LIDO – Livello del mare a Lido | serie | ISPRA-TRP, ISPRA-SN | 2020-10-01 – 2021-12-31, 5 min | interna (licenza ISPRA da verificare) |
| CVN-MOSE-CHIUSURE – Chiusure del MOSE | eventi | – | 03/10/2020 – 27/03/2024, 83 eventi | pubblica |

## Regole applicate

- **Torbidità:** valore > 500 FNU → `sospetto`; giorno con mediana > 500 FNU → tutti i valori del giorno `anomalo` (es. Treporti 12–21/06/2021, sensore fuori uso). Nessun valore viene cancellato.
- **Portate:** orari arrotondati al minuto (i file hanno millisecondi spuri); segno positivo = verso mare.
- **Livelli ISPRA:** convertiti da UTC+1 a UTC e da cm a m.
- **Chiusure MOSE:** un evento per numero progressivo, dall'inizio del primo sollevamento alla fine dell'ultimo abbattimento. Gli orari di fine senza data che cadono prima dell'inizio sono del giorno dopo. Il testo originale è conservato in `testo_originale`. Gli eventi 23 e 24, accorpati nella tabella Word, sono segnati "da verificare".

## Come si rigenera

Serve Python 3 con `pandas`, `openpyxl`, `geopandas`, `pyogrio`, `python-docx`:

    pip install pandas openpyxl geopandas pyogrio python-docx
    python importa.py G:\venezia2021 G:\venezia2021\solve_db\solve_dati.gpkg

## Come si aggiunge un dataset

1. Una riga in `config/risorse.csv` (e, se serve, nuovi parametri in `config/parametri.csv`).
2. Le stazioni in `config/stazioni.csv`.
3. Una funzione di lettura in `importa.py` per il formato del file originale, che restituisca le colonne di `misure` (o di `eventi`), e la sua chiamata in `scrivi()`.

## Esportazione per il sito

    python esporta_sito.py G:\venezia2021\solve_db\solve_dati.gpkg sito\data --da 2021-11-25 --a 2021-12-25

Per ogni risorsa di tipo "serie" con `visibilita = pubblica` scrive `sito/data/dati/<id_risorsa>.json` (scheda, stazioni, misure del periodo, statistiche, eventi collegati, dati collegati, copertura) e `<id_risorsa>_estratto.csv`. Le risorse interne non vengono mai esportate: la pagina ne mostra solo titolo, ente, periodo e stato.

La pagina è una sola, `sito/dato.html?id=<id_risorsa>`, e si costruisce da quel file. Per la bozza l'estratto è 25/11–25/12/2021 (entrambe le stazioni al 99,9%, 8 chiusure del MOSE).
