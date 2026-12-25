"""Classe les modèles encore absents du catalogue pour décider lesquels ajouter en premier.

Trois critères :
  1. Volume : nombre d'annonces actives du modèle dans data/raw_listings.json (plus il y en a, plus c'est utile).
  2. Présence sur La Chaîne EV : le modèle figure dans essais_detail.csv (la chaîne s'intéresse aux modèles porteurs).
  3. Fraîcheur : un modèle dont l'essentiel des annonces sont des quasi-neuves (millésime >= 2025, très peu de km, démo)
     intéresse moins : ce sont surtout des neuves déguisées. On compte ces annonces pour 30 % seulement.

  score = (annonces non quasi-neuves + 0,3 x annonces quasi-neuves) x (1,5 si testé par La Chaîne EV, sinon 1)
  Priorité A : score >= 8 ; B : 4 à 8 ; C : en dessous.

Usage : python src/priorites_modeles.py [--min 3] [--exclure data/prio_exclus.txt]
  Le fichier d'exclusions contient une famille par ligne (ex. « mercedes-benz cla », « kia ev6 ») : modèles hors périmètre
  (segment D ou plus) à ne plus proposer. Sortie : output/priorites_modeles.md
"""
import argparse
import csv
import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple

import paths
from brandfilter import BrandFilter
from model_catalog_matcher import ModelCatalogMatcher
from cardata import CarListing
import dataclasses

NEUVE_KM = 2000          # en dessous : quasi neuve
NEUVE_ANNEE = 2025       # à partir de ce millésime
POIDS_NEUVE = 0.3
BONUS_CHAINE = 1.5
SEUILS = (8.0, 4.0)


def norm(s: str) -> str:
  s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
  return re.sub(r"[^a-z0-9]+", " ", s).strip()


def famille(brand: str, model: str) -> str:
  toks = norm(model).split()
  if not toks:
    return norm(brand)
  fam = [toks[0]]
  if len(toks) > 1 and (len(toks[0]) <= 2 or toks[1] in ("sportback", "coupe", "etron", "e", "gt", "cross", "aircross", "ev")
                        or re.fullmatch(r"\d{1,2}[a-z]?|[a-z]", toks[1])):   # « ioniq 5 », « model y », « ix 3 »
    fam.append(toks[1])
  return f"{norm(brand)} {' '.join(fam)}"


def quasi_neuve(listing: Dict) -> bool:
  km, year = listing.get("mileage_km"), listing.get("year")
  titre = norm(f"{listing.get('title','')} {listing.get('model','')}")
  demo = bool(re.search(r"\b(demo|demonstration|nieuw|neuf|neuve|km 0|km0)\b", titre))
  return demo or bool(year and year >= NEUVE_ANNEE and km is not None and km < NEUVE_KM)


def testes_la_chaine() -> Set[str]:
  f = paths.ROOT / "essais_detail.csv"
  if not f.exists():
    return set()
  rows = csv.DictReader(open(f, encoding="utf-8-sig"), delimiter=";")
  return {norm(r["voiture"]) for r in rows}


def teste(fam: str, essais: Set[str]) -> bool:
  brand, _, rest = fam.partition(" ")
  tokens = rest.split()
  return any(brand in e and all(t in e for t in tokens) for e in essais)


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--min", type=int, default=3, help="nombre minimal d'annonces pour figurer dans la liste")
  ap.add_argument("--exclure", default=str(paths.DATA_DIR / "prio_exclus.txt"))
  ap.add_argument("--raw", default=str(paths.DATA_DIR / "raw_listings.json"))
  args = ap.parse_args(argv)
  records = json.loads(Path(args.raw).read_text(encoding="utf-8"))["records"]
  records = records.values() if isinstance(records, dict) else records
  exclus = {norm(l) for l in Path(args.exclure).read_text(encoding="utf-8").splitlines() if l.strip()} if Path(args.exclure).exists() else set()
  bf, matcher, essais = BrandFilter(), ModelCatalogMatcher(str(paths.CATALOG)), testes_la_chaine()
  champs = {f.name for f in dataclasses.fields(CarListing)}
  fam: Dict[str, Dict] = defaultdict(lambda: {"n": 0, "neuves": 0, "marques": set(), "prix": [], "annees": []})
  for r in records:
    if not r.get("active", True):
      continue
    data = r["listing"]
    listing = CarListing(**{k: v for k, v in data.items() if k in champs})
    if bf.is_brand_allowed(listing.brand) and matcher.match_listing(listing):
      continue   # déjà au catalogue
    key = famille(str(listing.brand), str(listing.model))
    f = fam[key]
    f["n"] += 1
    f["neuves"] += quasi_neuve(data)
    f["marques"].add(bf.is_brand_allowed(listing.brand))
    if data.get("price"):
      f["prix"].append(data["price"])
    if data.get("year"):
      f["annees"].append(data["year"])
  lignes: List[Tuple[float, str, Dict]] = []
  for key, f in fam.items():
    if f["n"] < args.min or key in exclus:
      continue
    t = teste(key, essais)
    score = ((f["n"] - f["neuves"]) + POIDS_NEUVE * f["neuves"]) * (BONUS_CHAINE if t else 1.0)
    lignes.append((score, key, dict(f, teste=t)))
  lignes.sort(key=lambda x: -x[0])
  out = ["# Modèles à ajouter au catalogue : priorités", "",
         f"Annonces actives hors catalogue. Quasi-neuve : millésime ≥ {NEUVE_ANNEE} et moins de {NEUVE_KM} km, ou démo (comptée {POIDS_NEUVE}). "
         f"Bonus ×{BONUS_CHAINE} si le modèle est testé par La Chaîne EV.", "",
         "| Prio | Famille | Annonces | Quasi-neuves | La Chaîne EV | Prix médian | Marque dans le catalogue | Score |", "|---|---|---|---|---|---|---|---|"]
  for score, key, f in lignes:
    prio = "A" if score >= SEUILS[0] else ("B" if score >= SEUILS[1] else "C")
    prix = sorted(f["prix"])[len(f["prix"]) // 2] if f["prix"] else ""
    marque = "oui" if all(f["marques"]) else "NON (à noter)"
    out.append(f"| {prio} | {key} | {f['n']} | {f['neuves']} ({100 * f['neuves'] // max(1, f['n'])} %) | {'oui' if f['teste'] else ''} | {prix:.0f} € | {marque} | {score:.1f} |"
               if prix != "" else f"| {prio} | {key} | {f['n']} | {f['neuves']} | {'oui' if f['teste'] else ''} |  | {marque} | {score:.1f} |")
  dest = paths.OUTPUT_DIR / "priorites_modeles.md"
  dest.parent.mkdir(parents=True, exist_ok=True)
  dest.write_text("\n".join(out) + "\n", encoding="utf-8")
  print("\n".join(out[:34]))
  print(f"\n{len(lignes)} familles. Rapport : {dest}")
  return 0


if __name__ == "__main__":
  sys.exit(main())
