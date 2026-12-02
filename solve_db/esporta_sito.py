"""Esporta dal GeoPackage i file che il sito statico legge.

Uso:
    python esporta_sito.py <solve_dati.gpkg> <cartella sito/data> [--da AAAA-MM-GG --a AAAA-MM-GG]

Per ogni risorsa di tipo "serie" con visibilita = "pubblica" scrive:
- dati/<id_risorsa>.json  scheda, stazioni, parametro, misure dell'estratto, statistiche,
                          eventi collegati, dati collegati e copertura temporale
- dati/<id_risorsa>_estratto.csv  le misure dell'estratto (tutte, con il flag)
e dati/indice.json con l'elenco delle risorse esportate.

Le risorse "interne" non vengono mai esportate: della loro esistenza la pagina mostra
solo titolo, ente, periodo e il motivo per cui non sono pubbliche.
"""
import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pyogrio

PASSO_MIN = {"5 min": 5, "10 min": 10, "30 min": 30}


def leggi(gpkg):
    tab = {n: pyogrio.read_dataframe(gpkg, layer=n).fillna("")
           for n in ["risorse", "parametri", "collegamenti", "serie", "codici_flag"]}
    st = pyogrio.read_dataframe(gpkg, layer="stazioni")
    st["lat"] = st.geometry.y
    st["lon"] = st.geometry.x
    tab["stazioni"] = pd.DataFrame(st.drop(columns="geometry"))
    tab["eventi"] = pyogrio.read_dataframe(gpkg, layer="eventi").fillna("")
    return tab


def misure(gpkg, id_risorsa, da, a):
    con = sqlite3.connect(gpkg)
    q = """SELECT s.id_stazione, s.id_parametro, m.t_min, m.valore, m.flag
           FROM misure m JOIN serie s USING (id_serie) WHERE s.id_risorsa = ?"""
    par = [id_risorsa]
    if da:
        q += " AND m.t_min >= ?"
        par.append(int(pd.Timestamp(da).timestamp() // 60))
    if a:
        q += " AND m.t_min < ?"
        par.append(int(pd.Timestamp(a).timestamp() // 60))
    df = pd.read_sql(q + " ORDER BY s.id_stazione, m.t_min", con, params=par)
    con.close()
    return df


def descrivi(r):
    """La parte della scheda di una risorsa che la pagina mostra."""
    campi = ["id_risorsa", "titolo", "domanda", "tipo", "id_par", "sottotema", "progetto", "linea", "dataset",
             "ente", "referente", "visibilita", "licenza", "condizioni_uso", "periodo_inizio", "periodo_fine",
             "passo", "fuso_orario", "scheda_solve", "in_breve", "come_leggere", "metodo", "note"]
    return {c: r[c] for c in campi if c in r}


def esporta(gpkg, uscita, da, a):
    t = leggi(gpkg)
    ris = t["risorse"].set_index("id_risorsa", drop=False)
    flag = dict(zip(t["codici_flag"]["flag"].astype(int), t["codici_flag"]["significato"]))
    cartella = Path(uscita) / "dati"
    cartella.mkdir(parents=True, exist_ok=True)
    indice = []

    for _, r in ris[(ris.tipo == "serie") & (ris.visibilita == "pubblica")].iterrows():
        rid = r.id_risorsa
        m = misure(gpkg, rid, da, a)
        m["data_ora"] = pd.to_datetime(m.t_min * 60, unit="s")
        m["flag_testo"] = m.flag.map(flag)
        passo = PASSO_MIN.get(r.passo, None)

        # eventi delle risorse collegate (pubbliche) che cadono nel periodo dell'estratto
        coll = t["collegamenti"][t["collegamenti"].id_risorsa == rid]
        eventi, collegati, copertura = [], [], []
        copertura.append({"titolo": r.titolo, "ente": r.ente, "da": r.periodo_inizio, "a": r.periodo_fine,
                          "visibilita": r.visibilita, "questa": True})
        for _, c in coll.iterrows():
            if c.collegata_a in ris.index:
                cr = ris.loc[c.collegata_a]
                collegati.append({"id_risorsa": cr.id_risorsa, "titolo": cr.titolo, "ente": cr.ente,
                                  "tipo": cr.tipo, "da": cr.periodo_inizio, "a": cr.periodo_fine,
                                  "visibilita": cr.visibilita, "licenza": cr.licenza, "motivo": c.motivo})
                copertura.append({"titolo": cr.titolo, "ente": cr.ente, "da": cr.periodo_inizio,
                                  "a": cr.periodo_fine, "visibilita": cr.visibilita, "questa": False})
                if cr.tipo == "eventi" and cr.visibilita == "pubblica":
                    ev = t["eventi"][t["eventi"].id_risorsa == cr.id_risorsa].copy()
                    ev["i"] = pd.to_datetime(ev.inizio)
                    ev["f"] = pd.to_datetime(ev.fine)
                    if len(m):
                        ev = ev[(ev.f >= m.data_ora.min()) & (ev.i <= m.data_ora.max())]
                    for _, e in ev.iterrows():
                        eventi.append({"id": e.id_evento, "titolo": cr.titolo, "inizio": e.inizio, "fine": e.fine,
                                       "durata_ore": e.durata_ore, "qualita": e.qualita_lettura})
            else:
                collegati.append({"url": c.collegata_a, "motivo": c.motivo})
        # "dati collegati" automatici: altre risorse con lo stesso parametro
        for _, cr in ris[(ris.id_par == r.id_par) & (ris.id_risorsa != rid)].iterrows():
            if cr.id_risorsa not in [x.get("id_risorsa") for x in collegati]:
                collegati.append({"id_risorsa": cr.id_risorsa, "titolo": cr.titolo, "ente": cr.ente,
                                  "tipo": cr.tipo, "da": cr.periodo_inizio, "a": cr.periodo_fine,
                                  "visibilita": cr.visibilita, "licenza": cr.licenza,
                                  "motivo": "stesso parametro"})

        # stazioni e statistiche dell'estratto (solo valori validi)
        stazioni, serie = [], {}
        for _, s in t["stazioni"][t["stazioni"].id_risorsa == rid].iterrows():
            ms = m[m.id_stazione == s.id_stazione]
            v = ms[ms.flag == 0]
            stat = None
            if len(ms):
                chiuso = np.zeros(len(v), dtype=bool)
                for e in eventi:
                    chiuso |= ((v.data_ora >= pd.Timestamp(e["inizio"])) & (v.data_ora <= pd.Timestamp(e["fine"]))).to_numpy()
                attese = None
                if passo and da and a:
                    attese = int((pd.Timestamp(a) - pd.Timestamp(da)).total_seconds() // 60 // passo)
                stat = {"n": int(len(ms)), "n_validi": int(len(v)),
                        "perc_validi": round(100 * len(v) / attese, 1) if attese else None,
                        "n_sospetti": int((ms.flag == 1).sum()), "n_anomali": int((ms.flag == 2).sum()),
                        "mediana": round(float(v.valore.median()), 2),
                        "p95": round(float(v.valore.quantile(.95)), 2),
                        "massimo": round(float(v.valore.max()), 2),
                        "data_massimo": v.loc[v.valore.idxmax(), "data_ora"].strftime("%Y-%m-%dT%H:%M"),
                        "mediana_mose_chiuso": round(float(v.valore[chiuso].median()), 2) if chiuso.any() else None,
                        "mediana_mose_aperto": round(float(v.valore[~chiuso].median()), 2) if chiuso.any() else None,
                        "n_mose_chiuso": int(chiuso.sum())}
                serie[s.id_stazione] = {
                    "t": (ms.t_min - int(ms.t_min.min())).tolist(), "t0": int(ms.t_min.min()),
                    "v": ms.valore.round(3).tolist(), "f": ms.flag.astype(int).tolist(),
                    "parametro": ms.id_parametro.iloc[0]}
            stazioni.append({"id": s.id_stazione, "nome": s.nome, "luogo": s.luogo, "tipo": s.tipo,
                             "lat": None if pd.isna(s.lat) else round(float(s.lat), 6),
                             "lon": None if pd.isna(s.lon) else round(float(s.lon), 6),
                             "quota_m": None if s.quota_m in ("", None) or pd.isna(s.quota_m) else float(s.quota_m),
                             "strumento": s.strumento, "attiva_dal": s.attiva_dal, "note": s.note,
                             "ha_dati": bool(len(ms)), "statistiche": stat})

        par_ids = sorted(m.id_parametro.unique()) if len(m) else []
        parametri = t["parametri"][t["parametri"].id_parametro.isin(par_ids)].to_dict("records")
        link = [x for x in collegati if "url" in x]
        out = {
            "risorsa": descrivi(r), "parametri": parametri, "stazioni": stazioni,
            "estratto": {"da": da, "a": a, "n_misure": int(len(m)),
                         "csv": f"dati/{rid}_estratto.csv",
                         "nota": "Estratto per la bozza della pagina: le misure complete sono nell'archivio solve_db."},
            "serie": serie, "eventi": eventi,
            "collegati": [x for x in collegati if "url" not in x], "link": link, "copertura": copertura,
            "codici_flag": flag,
        }
        (cartella / f"{rid}.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")),
                                              encoding="utf-8")
        csv = m.assign(data_ora=m.data_ora.dt.strftime("%Y-%m-%dT%H:%M:%S"))[
            ["id_stazione", "id_parametro", "data_ora", "valore", "flag_testo"]].rename(columns={"flag_testo": "flag"})
        csv.to_csv(cartella / f"{rid}_estratto.csv", index=False)
        indice.append({"id_risorsa": rid, "titolo": r.titolo, "tipo": r.tipo, "sottotema": r.sottotema,
                       "id_par": r.id_par, "ente": r.ente, "da": r.periodo_inizio, "a": r.periodo_fine})
        print(rid, len(m), "misure;", len(eventi), "eventi;", len(collegati), "collegati")

    (cartella / "indice.json").write_text(json.dumps(indice, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("gpkg")
    p.add_argument("uscita")
    p.add_argument("--da")
    p.add_argument("--a")
    x = p.parse_args()
    esporta(x.gpkg, x.uscita, x.da, x.a)
