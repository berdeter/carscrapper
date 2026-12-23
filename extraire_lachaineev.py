#!/usr/bin/env python3
"""Extrait les fiches voiture de lachaineev.fr vers un CSV.
Usage : python extraire_lachaineev.py SOURCE... [-o essais.csv]
SOURCE = page .html enregistrée, .zip, dossier, ou CSV avec une colonne "url".
Dépendances : beautifulsoup4 (et requests pour télécharger)."""
import argparse, csv, io, pathlib, re, time, zipfile
from bs4 import BeautifulSoup

ICONES = {"ok": "oui", "no": "non", "okorange": "partiel"}

def decoder(b):
    try: return b.decode("utf-8")
    except UnicodeDecodeError: return b.decode("cp1252", "replace")

def propre(s): return re.sub(r"\s+", " ", s).strip()

def extraire(octets, source):
    brut = decoder(octets)
    s = BeautifulSoup(brut, "html.parser")
    for x in s(["script", "style"]): x.decompose()
    t = propre(s.get_text(" "))
    if "Informations générales" not in t: return None
    def v(motif):
        m = re.search(motif, t)
        return m.group(1).strip() if m else ""
    n = r"([\d.]+)"
    d = {
        "voiture": propre(s.title.get_text().split(" : ")[0]) if s.title else "",
        "type_site": v(r"Type : (.+?) Batterie"),
        "batterie_utile_kwh": v(rf"Batterie : {n}\s*kWh utiles"),
        "batterie_affichee_kwh": v(rf"Batterie : {n}\s*kWh"),
        "ac_kw": v(rf"Recharge AC : {n}"), "dc_kw": v(rf"Recharge DC : {n}"),
        "wltp_km": v(rf"Autonomie WLTP : {n}"),
        "regen_80_0_m": v(rf"en régénération : {n}"),
        "date_essai": v(r"Date de l'essai : (.+?) Date de publication"),
        "date_publication": v(r"Date de publication : (.+?) (?:à \d|Météo)"),
        "meteo": v(r"Météo : (.+?) Commentaire"),
        "commentaire": v(r"Commentaire : (.+?) Voir sur"),
    }
    if not d["batterie_affichee_kwh"]: return None   # fiche vide sur le site
    conso = t.split("Les consommations", 1)[-1].split("Ecart à la recharge", 1)[0]
    for cle, nom in [("ville", "Ville"), ("route", "Route"), ("autoroute", "Autoroute"), ("mixte", "Mixte")]:
        m = re.search(rf"{nom} {n} kWh", conso); d[f"{cle}_kwh100"] = m[1] if m else ""
    d["ecart_recharge_pct"] = v(rf"Ecart recharge \+?{n}%")
    auto = t.split("Les autonomies", 1)[-1].split("Recharge :", 1)[0]
    for cle, motif in [("ville", "Ville"), ("route", "Route"), ("autoroute_100_0", "100->0%"),
                       ("autoroute_80_10", "80->10%"), ("mixte", "Mixte")]:
        m = re.search(rf"{motif} {n} km", auto); d[f"{cle}_km"] = m[1] if m else ""
    charge = t.split("Recharge :", 1)[-1].split("Les vitesses de charge", 1)[0]
    temps = re.findall(r"\d+h\d\d", charge)
    noms = ["prise_10_100", "wallbox_7kw_10_100", "borne_22kw_10_100", "borne_dc_10_80"]
    for i, nom in enumerate(noms): d[nom] = temps[i] if len(temps) == len(noms) else ""
    for nom in noms:
        if d[nom] == "0h00": d[nom] = ""
    d["courbe_dc_soc_kw"] = " ".join(f"{a}:{b}" for a, b in
        re.findall(r"soc:'(\d+)%',\s*puissance1:\s*([\d.]+)", brut))
    ref = re.search(rf"Hyundai Ioniq 28 Electric .*?WLTP {n} kWh/100 {n} kWh/100 {n} kWh", t)
    for i, nom in enumerate(["ville", "route", "autoroute"]):
        d[f"ioniq28_meme_jour_{nom}"] = ref[i + 1] if ref else ""
    for tr in s.find_all("tr"):
        td = tr.find_all("td", recursive=False)
        if len(td) != 3: continue
        img = td[1].find("img")
        if not img: continue
        icone = pathlib.PurePosixPath(img.get("src", "")).stem
        if icone not in ICONES: continue
        note = propre(td[2].get_text(" "))
        d["critere " + propre(td[0].get_text(" "))] = ICONES[icone] + ("" if note in ("", "-") else f" ({note})")
    d["source"] = source
    return d

def sources(chemin):
    p = pathlib.Path(chemin)
    if p.is_dir():
        for f in sorted(p.rglob("*.htm*")): yield f.read_bytes(), f.name
    elif p.suffix == ".zip":
        with zipfile.ZipFile(p) as z:
            for nom in z.namelist():
                if nom.lower().endswith((".html", ".htm")): yield z.read(nom), nom
    elif p.suffix == ".csv":
        import requests
        with open(p, encoding="utf-8-sig", newline="") as f:
            urls = [r["url"] for r in csv.DictReader(f, delimiter=";")]
        for url in urls:
            try:
                r = requests.get(url, timeout=30); r.raise_for_status()
                yield r.content, url
            except requests.RequestException as e:
                print("ÉCHEC", url, e)
            time.sleep(3)
    else:
        yield p.read_bytes(), p.name

if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("sources", nargs="+"); a.add_argument("-o", default="essais_detail.csv")
    args = a.parse_args()
    fiches = [d for src in args.sources for b, nom in sources(src) if (d := extraire(b, nom))]
    colonnes = list(dict.fromkeys(k for d in fiches for k in d))
    with open(args.o, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, colonnes, delimiter=";"); w.writeheader(); w.writerows(fiches)
    print(len(fiches), "fiche(s) écrite(s) dans", args.o)
