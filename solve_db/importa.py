"""Costruisce il GeoPackage della nuova SOLVe a partire dai file originali.

Uso:
    python importa.py <cartella venezia2021> <file .gpkg di uscita>

Esempio (Windows):
    python importa.py G:\\venezia2021 G:\\venezia2021\\solve_db\\solve_dati.gpkg

Le tabelle descrittive (risorse, parametri, stazioni, collegamenti) stanno nei CSV
della cartella config/ e si modificano a mano. Lo script aggiunge le misure e gli
eventi letti dai file originali. Ogni esecuzione ricrea il GeoPackage da zero.

Regole di qualità (dichiarate anche nella tabella risorse):
- torbidità: valore > 500 FNU -> flag "sospetto"; giorno con mediana > 500 FNU ->
  tutti i valori del giorno "anomalo". Nessun valore viene cancellato.
- "---" nei file originali = dato mancante: la riga non viene scritta.
"""
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import docx
import geopandas as gpd
import pandas as pd
import pyogrio
from shapely.geometry import Point

CONFIG = Path(__file__).parent / "config"
SOGLIA_SOSPETTO = 500.0  # FNU
FLAG = {"valido": 0, "sospetto": 1, "anomalo": 2}


# ---------------------------------------------------------------- lettori

def leggi_torbidita(radice: Path) -> pd.DataFrame:
    """Torbidimetri di Lido: txt "gg/mm/aaaa;hh:mm:ss;valore", passo 10 min."""
    cartella = radice / "DATI" / "Linea 1.1" / "Torbidimetri Lido"
    stazioni = {"SN": "TORB-SN", "TRP": "TORB-TRP"}
    parti = []
    for f in sorted(cartella.glob("Torbidit* *.txt")):
        sigla = f.stem.split()[1]
        d = pd.read_csv(f, sep=";", header=None, names=["d", "t", "valore"],
                        na_values=["---"], encoding="latin-1")
        d["data_ora"] = pd.to_datetime(d["d"] + " " + d["t"], format="%d/%m/%Y %H:%M:%S")
        d = d.dropna(subset=["valore"])
        d["id_stazione"] = stazioni[sigla]
        parti.append(d[["id_stazione", "data_ora", "valore"]])
    m = pd.concat(parti).drop_duplicates(["id_stazione", "data_ora"])
    m["flag"] = "valido"
    m.loc[m["valore"] > SOGLIA_SOSPETTO, "flag"] = "sospetto"
    giorno = m["data_ora"].dt.floor("D")
    mediana = m.groupby(["id_stazione", giorno])["valore"].transform("median")
    m.loc[mediana > SOGLIA_SOSPETTO, "flag"] = "anomalo"
    m["id_risorsa"] = "VE2021-DS1.1-A-TORB"
    m["id_parametro"] = "TORB"
    return m


def leggi_portate(radice: Path) -> pd.DataFrame:
    """Portate alle 4 sezioni: xlsx con 4 blocchi affiancati (data GMT, velocità, portata)."""
    f = radice / "DATI" / "Linea 1.1" / "Portate bocche di porto_201811_202112.xlsx"
    x = pd.read_excel(f, header=None, skiprows=3)
    blocchi = ["ADCP-TRP", "ADCP-SN", "ADCP-MAL", "ADCP-CH"]
    parti = []
    for i, staz in enumerate(blocchi):
        c = i * 4
        b = pd.DataFrame({
            "data_ora": pd.to_datetime(x[c], errors="coerce").dt.round("min"),
            "VEL_ASSE": pd.to_numeric(x[c + 1], errors="coerce"),
            "PORTATA": pd.to_numeric(x[c + 2], errors="coerce"),
        }).dropna(subset=["data_ora"])
        b = b.melt(id_vars="data_ora", var_name="id_parametro", value_name="valore").dropna()
        b["id_stazione"] = staz
        parti.append(b)
    m = pd.concat(parti).drop_duplicates(["id_stazione", "id_parametro", "data_ora"])
    m["flag"] = "valido"
    m["id_risorsa"] = "VE2021-DS1.1-A-PORT"
    return m


def leggi_livelli_ispra(radice: Path) -> pd.DataFrame:
    """Mareografi ISPRA: "Data;Ora (UTC +1);Livelli (cm)" -> UTC, metri."""
    cartella = radice / "DATI" / "ISPRA"
    file = {"ISPRA-TRP": "Treporti livelli 10.2020-12.2021.txt",
            "ISPRA-SN": "San Nicolò livelli 10.2020-12.2021.txt"}
    parti = []
    for staz, nome in file.items():
        d = pd.read_csv(cartella / nome, sep=";", encoding="latin-1")
        d.columns = ["d", "t", "cm"]
        d["data_ora"] = pd.to_datetime(d["d"] + " " + d["t"], format="%d/%m/%Y %H:%M") - pd.Timedelta(hours=1)
        d["valore"] = pd.to_numeric(d["cm"], errors="coerce") / 100.0
        d = d.dropna(subset=["valore"])
        d["id_stazione"] = staz
        parti.append(d[["id_stazione", "data_ora", "valore"]])
    m = pd.concat(parti).drop_duplicates(["id_stazione", "data_ora"])
    m["flag"] = "valido"
    m["id_risorsa"] = "ISPRA-LIV-LIDO"
    m["id_parametro"] = "LIV"
    return m


RX_DATA = re.compile(r"(\d{1,2})[./](\d{1,2})[./](\d{4})")
RX_ORA = re.compile(r"(\d{1,2})[:.](\d{2})")


def _orari(testo: str, giorno_evento: datetime):
    """Restituisce gli orari citati in un testo, con la data esplicita se c'è."""
    data = giorno_evento
    m = RX_DATA.search(testo)
    if m:
        data = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    senza_date = RX_DATA.sub(" ", testo)
    return [data.replace(hour=int(h), minute=int(mi)) for h, mi in RX_ORA.findall(senza_date)
            if int(h) < 24 and int(mi) < 60], bool(m)


def leggi_chiusure_mose(radice: Path) -> pd.DataFrame:
    """Tabella Word delle chiusure: un evento per numero progressivo.

    Inizio = primo orario di sollevamento; fine = ultimo orario di abbattimento.
    Se la fine cade prima dell'inizio e non c'è una data esplicita, passa al giorno dopo.
    """
    f = radice / "DATI" / "da CVN" / "PortateTemp_misurate_BacinoSc" / "DATI" / "Chiusure MOSE.docx"
    tab = docx.Document(f).tables[0]
    eventi = {}
    for riga in tab.rows[3:]:
        celle = [c.text.strip() for c in riga.cells]
        n = re.sub(r"\s+", "-", celle[0].strip(". \xa0"))
        if not re.fullmatch(r"\d+(-\d+)?", n):
            continue
        ev = eventi.setdefault(n, {"data": celle[1], "soll": [], "abb": []})
        for t in celle[2].split("\n"):
            if t.strip() and t not in ev["soll"]:
                ev["soll"].append(t)
        for t in celle[3].split("\n"):
            if t.strip() and t not in ev["abb"]:
                ev["abb"].append(t)
    righe = []
    giorno_prec = None
    for n, ev in eventi.items():
        md = RX_DATA.search(ev["data"])
        data_mancante = md is None
        if md:
            giorno = datetime(int(md.group(3)), int(md.group(2)), int(md.group(1)))
        else:
            # cella della data vuota: si usa la data dell'evento precedente e si segnala
            giorno = giorno_prec
        giorno_prec = giorno
        inizi, fini = [], []
        for t in ev["soll"]:
            o, _ = _orari(t, giorno)
            inizi += o[:1]
        inizio = min(inizi) if inizi else None
        for t in ev["abb"]:
            o, esplicita = _orari(t, giorno)
            for f in o[-1:]:
                # un orario di fine senza data esplicita che cade prima dell'inizio è del giorno dopo
                while inizio and not esplicita and f <= inizio:
                    f += timedelta(days=1)
                fini.append(f)
        fine = max(fini) if fini else None
        qualita = "lettura automatica"
        if data_mancante or "-" in n or not inizio or not fine or (fine - inizio) > timedelta(hours=48):
            qualita = "da verificare"
        testo = ("Data: " + ev["data"] + " || Sollevamento: " + " | ".join(ev["soll"])
                 + " || Abbattimento: " + " | ".join(ev["abb"]))
        righe.append({"id_evento": "MOSE-" + "-".join(f"{int(x):03d}" for x in n.split("-")),
                      "id_risorsa": "CVN-MOSE-CHIUSURE",
                      "id_parametro": "MOSE", "luogo": "bocche di porto",
                      "inizio": inizio, "fine": fine,
                      "durata_ore": round((fine - inizio).total_seconds() / 3600, 2) if inizio and fine else None,
                      "qualita_lettura": qualita, "testo_originale": testo})
    return pd.DataFrame(righe)


# ---------------------------------------------------------------- scrittura

def scrivi(gpkg: Path, radice: Path):
    gpkg.parent.mkdir(parents=True, exist_ok=True)
    if gpkg.exists():
        gpkg.unlink()

    staz = pd.read_csv(CONFIG / "stazioni.csv", dtype=str).fillna("")
    geom = [Point(float(r.lon), float(r.lat)) if r.lat and r.lon else None for r in staz.itertuples()]
    staz["quota_m"] = pd.to_numeric(staz["quota_m"], errors="coerce")
    g = gpd.GeoDataFrame(staz.drop(columns=["lat", "lon"]), geometry=geom, crs="EPSG:4326")
    pyogrio.write_dataframe(g, gpkg, layer="stazioni", driver="GPKG")

    for nome in ["risorse", "parametri", "collegamenti"]:
        t = pd.read_csv(CONFIG / f"{nome}.csv", dtype=str).fillna("")
        pyogrio.write_dataframe(t, gpkg, layer=nome, driver="GPKG", append=False)

    misure = pd.concat([leggi_torbidita(radice), leggi_portate(radice), leggi_livelli_ispra(radice)])

    # Struttura compatta: ogni combinazione risorsa + stazione + parametro è una "serie"
    # con un numero; il tempo è un intero (minuti dal 1970-01-01, nel fuso della risorsa);
    # il flag è un codice numerico (tabella codici_flag).
    serie = (misure[["id_risorsa", "id_stazione", "id_parametro"]].drop_duplicates()
             .sort_values(["id_risorsa", "id_stazione", "id_parametro"]).reset_index(drop=True))
    serie.insert(0, "id_serie", serie.index + 1)
    pyogrio.write_dataframe(serie, gpkg, layer="serie", driver="GPKG")
    pyogrio.write_dataframe(pd.DataFrame({"flag": list(FLAG.values()), "significato": list(FLAG.keys())}),
                            gpkg, layer="codici_flag", driver="GPKG")

    misure = misure.merge(serie, on=["id_risorsa", "id_stazione", "id_parametro"])
    misure["t_min"] = (misure["data_ora"].astype("datetime64[s]").astype("int64") // 60).astype("int64")
    misure["flag"] = misure["flag"].map(FLAG).astype("int64")
    misure = misure[["id_serie", "t_min", "valore", "flag"]].sort_values(["id_serie", "t_min"])
    pyogrio.write_dataframe(misure, gpkg, layer="misure", driver="GPKG")

    eventi = leggi_chiusure_mose(radice)
    for c in ["inizio", "fine"]:
        eventi[c] = pd.to_datetime(eventi[c]).dt.strftime("%Y-%m-%dT%H:%M:%S")
    pyogrio.write_dataframe(eventi, gpkg, layer="eventi", driver="GPKG")

    con = sqlite3.connect(gpkg)
    con.execute("CREATE UNIQUE INDEX idx_misure ON misure (id_serie, t_min)")
    # vista con nomi e date in chiaro, registrata nel GeoPackage perché QGIS la elenchi
    con.execute("""CREATE VIEW misure_leggibili AS
        SELECT m.fid, s.id_risorsa, s.id_stazione, s.id_parametro,
               strftime('%Y-%m-%dT%H:%M:%S', m.t_min * 60, 'unixepoch') AS data_ora,
               m.valore, f.significato AS flag
        FROM misure m JOIN serie s USING (id_serie) JOIN codici_flag f USING (flag)""")
    con.execute("""INSERT INTO gpkg_contents (table_name, data_type, identifier, description)
                   VALUES ('misure_leggibili', 'attributes', 'misure_leggibili',
                           'Misure con nomi e date in chiaro (vista)')""")
    con.commit()
    con.execute("VACUUM")
    con.close()
    return misure, serie, eventi


if __name__ == "__main__":
    radice, uscita = Path(sys.argv[1]), Path(sys.argv[2])
    misure, serie, eventi = scrivi(uscita, radice)
    riepilogo = misure.merge(serie, on="id_serie").groupby(["id_risorsa", "id_stazione", "id_parametro"])
    print(riepilogo.agg(n=("valore", "size")).to_string())
    print(misure.groupby(["id_serie", "flag"]).size().unstack(fill_value=0).to_string())
    print(eventi["qualita_lettura"].value_counts().to_string())
    print(f"{uscita}: {uscita.stat().st_size / 1e6:.1f} MB")
