"""Marque comme « vérifiées » les variantes du catalogue qui ont été testées par La Chaîne EV.

Une variante est marquée quand l'essai (essais_lachaineev_A_B_C.csv) porte sur le même modèle ET une batterie utile
proche (±1,5 kWh) ET un WLTP proche (±3 %). Sinon elle est listée « à arbitrer » et reste inchangée.
Le programme n'écrase aucune valeur : il ajoute `verification_donnees` (adresse de l'essai, date, champs recoupés).
Les variantes qui ont déjà `verification_donnees` ne sont jamais retouchées.

Usage : python src/marquer_lachaineev.py [--apply]     (sans --apply : rapport seul)
"""
import argparse
import csv
import json
import re
import sys
import unicodedata
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import paths

TOL_BATT, TOL_WLTP = 1.5, 0.03


def norm(s: str) -> str:
  s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
  return re.sub(r"[^a-z0-9]", "", s)


def to_f(x: Any) -> Optional[float]:
  try:
    return float(str(x).replace(",", "."))
  except (TypeError, ValueError):
    return None


def model_match(row: Dict[str, str], brand: Dict[str, Any], model: Dict[str, Any]) -> bool:
  """Même marque et même nom de modèle (égalité, pas « contient » : « ID.3 Neo » n'est pas « ID.3 »)."""
  b = norm(row["marque"])
  if b not in (norm(brand["marque_nom"]), norm(brand["marque_id"])) and not norm(brand["marque_nom"]).startswith(b):
    return False
  m = norm(row["modele"])
  names = {norm(n) for n in re.split(r"/", model["nom_canonique"])} | {norm(a) for a in model.get("alias_scraping", [])}
  return m in {n for n in names if len(n) >= 2}


def annee_essai(row: Dict[str, str]) -> Optional[int]:
  m = re.search(r"\b(20[12]\d)\b", row.get("version", ""))
  return int(m.group(1)) if m else None


def annees_variante(v: Dict[str, Any]) -> Optional[Tuple[int, int]]:
  g = v.get("generation", "")
  m = re.search(r"(\d{4})\s*[-–]\s*(\d{4})", g)
  if m:
    return int(m.group(1)), int(m.group(2))
  m = re.search(r"(\d{4})\s*\+", g)
  return (int(m.group(1)), 2030) if m else None


def candidats(row: Dict[str, str], model: Dict[str, Any]) -> List[Dict[str, Any]]:
  """Variantes du modèle compatibles avec l'essai : batterie, millésime, puis mots-clés de la version testée."""
  rb, ya = to_f(row.get("batterie_kwh")), annee_essai(row)
  out = []
  for v in model["variantes"]:
    if rb is None or abs(v["donnees_techniques"]["batterie_utile_kwh"] - rb) > TOL_BATT:
      continue
    ay = annees_variante(v)
    if ya and ay and not (ay[0] - 1 <= ya <= ay[1] + 1):
      continue
    out.append(v)
  if len(out) > 1:
    version = norm(row.get("version", ""))
    avec = [v for v in out if any(norm(k) and norm(k) in version for k in v.get("mots_cles") or [])]
    if avec:
      out = avec
    else:
      sans = [v for v in out if not v.get("mots_cles")]
      out = sans or out
  return out


def rapprocher(catalog: Dict[str, Any], essais: List[Dict[str, str]]) -> Tuple[List[Dict], List[Dict]]:
  marques, arbitrer = [], []
  for brand in catalog["catalogue_filtrage"]:
    for model in brand["modeles"]:
      for row in essais:
        if not model_match(row, brand, model):
          continue
        rw = to_f(row.get("wltp_km"))
        cands = candidats(row, model)
        for v in cands:
          tech = v["donnees_techniques"]
          ecart = abs(tech["autonomie_wltp_km"] - rw) / rw if rw else None
          item = {"variante_id": v["variante_id"], "essai": f"{row['marque']} {row['modele']} {row['version']}", "url": row["url"],
                  "batterie_essai": to_f(row.get("batterie_kwh")), "batterie_catalogue": tech["batterie_utile_kwh"], "wltp_essai": rw,
                  "wltp_catalogue": tech["autonomie_wltp_km"], "autoroute_kwh100": to_f(row.get("autoroute_kwh100")),
                  "raison": ("plusieurs variantes possibles" if len(cands) > 1 else
                             f"WLTP {tech['autonomie_wltp_km']} / {rw:.0f}" if ecart is not None and ecart > TOL_WLTP else "")}
          (marques if len(cands) == 1 and ecart is not None and ecart <= TOL_WLTP else arbitrer).append(item)
  return marques, arbitrer


def appliquer(catalog: Dict[str, Any], marques: List[Dict]) -> int:
  par_id = {m["variante_id"]: m for m in marques}
  n = 0
  for brand in catalog["catalogue_filtrage"]:
    for model in brand["modeles"]:
      for v in model["variantes"]:
        m = par_id.get(v["variante_id"])
        if not m or v.get("verification_donnees"):
          continue
        v["verification_donnees"] = {
          "source": m["url"], "date": f"{date.today():%d/%m/%Y}", "source_type": "La Chaîne EV (essai)",
          "champs_verifies": (f"batterie utile {m['batterie_essai']} kWh et WLTP {m['wltp_essai']:.0f} km recoupés avec l'essai « {m['essai']} »"
                              + (f" ; consommation autoroute mesurée {m['autoroute_kwh100']} kWh/100 km" if m["autoroute_kwh100"] else ""))}
        n += 1
  return n


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--apply", action="store_true", help="écrire dans models.json")
  ap.add_argument("--essais", default=str(paths.ROOT / "essais_lachaineev_A_B_C.csv"))
  args = ap.parse_args(argv)
  catalog = json.loads(paths.CATALOG.read_text(encoding="utf-8"))
  essais = list(csv.DictReader(open(args.essais, encoding="utf-8-sig"), delimiter=";"))
  deja = {v["variante_id"] for b in catalog["catalogue_filtrage"] for m in b["modeles"] for v in m["variantes"] if v.get("verification_donnees")}
  marques, arbitrer = rapprocher(catalog, essais)
  marques = [m for m in marques if m["variante_id"] not in deja]
  print(f"{len(marques)} variante(s) à marquer, {len(arbitrer)} à arbitrer (WLTP écart > {TOL_WLTP:.0%}), {len(deja)} déjà sourcées")
  for m in marques:
    print(f"  ✅ {m['variante_id']:34s} batterie {m['batterie_catalogue']}≈{m['batterie_essai']}  WLTP {m['wltp_catalogue']}≈{m['wltp_essai']:.0f}  ({m['essai']})")
  for m in arbitrer:
    print(f"  ❓ {m['variante_id']:34s} {m['raison']}  ({m['essai']})")
  if args.apply:
    n = appliquer(catalog, marques)
    paths.CATALOG.write_bytes(json.dumps(catalog, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode("utf-8"))
    print(f"{n} variante(s) marquée(s) dans {paths.CATALOG.name}")
  return 0


if __name__ == "__main__":
  sys.exit(main())
