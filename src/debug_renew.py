#!/usr/bin/env python3
"""Diagnostic Renew : ou se perdent le kilometrage et le SoH ?

Usage (depuis la racine du projet) :
    .venv\\Scripts\\python.exe src\\debug_renew.py
    .venv\\Scripts\\python.exe src\\debug_renew.py VEH_879106477
Quatre controles, chacun affiche OK / PROBLEME :
  1. quel fichier renewscraper.py est reellement charge (version corrigee ou non)
  2. le HTML recu par requests contient-il les blocs km / SoH ?
  3. le parsing de la fiche et de la carte donne-t-il km / SoH ?
  4. que contient deja data\\*.json pour cette annonce (etape de stockage / fusion) ?
Le HTML recu est sauvegarde dans data\\debug_renew_detail.html.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

VID = sys.argv[1] if len(sys.argv) > 1 else "VEH_879106477"
DETAIL_URL = f"https://fr-be.renew.auto/achat-vehicules-occasions/details.html?productId={VID}"


def title(t):
    print(f"\n=== {t}")


import renewscraper  # noqa: E402
from carhelper import CarHelper  # noqa: E402

# 1. version chargee -------------------------------------------------------
title("1. Fichier charge")
print("fichier :", renewscraper.__file__)
fixed = hasattr(renewscraper, "_km_from_icons")
print("version corrigee (_km_from_icons) :", "OK" if fixed else "PROBLEME : ancienne version chargee")

S = renewscraper.RenewScraper(CarHelper(enrich_details=False, headless=True))

# 2. HTML recu -------------------------------------------------------------
title("2. HTML recu par requests (fiche de detail)")
soup = S._get(DETAIL_URL)
print("statut HTTP :", S._last_status)
if soup is None:
    print("PROBLEME : fiche inaccessible (voir statut). Rien a parser.")
else:
    html = str(soup)
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "debug_renew_detail.html").write_text(html, encoding="utf-8")
    print("taille HTML :", len(html), "caracteres")
    for marker in ("UCIVehicleDetailsIcons__iconText", "UCIVehicleDetailsElectricInfo__soh",
                   "CircleProgress__label", "kilométrage", "application/ld+json"):
        print(f"  {marker:42s}", "present" if marker in html else "ABSENT")

    # 3a. parsing fiche ----------------------------------------------------
    title("3a. Parsing de la fiche")
    d = S._parse_detail_page(soup)
    print({k: v for k, v in d.items() if k != "text"})
    print("km   :", "OK" if d.get("km") else "PROBLEME : km non lu")
    print("SoH  :", "OK" if d.get("soh") else "PROBLEME : SoH non lu")

# 3b. parsing carte (1ere page du catalogue) -------------------------------
title("3b. Parsing de la carte (catalogue)")
listings = S.scrape_base_data(max_pages=3)
found = [l for l in listings if VID in (l.url or "")]
if found:
    l = found[0]
    print("carte trouvee :", l.title)
    print("  mileage_km =", l.mileage_km, "| year =", l.year, "| soh =", l.soh_percent)
    print("km carte :", "OK" if l.mileage_km else "PROBLEME : km non lu sur la carte")
else:
    print("annonce absente des 3 premieres pages (ou retiree par un filtre). Kilometrages lus :")
    print("  ", [l.mileage_km for l in listings][:12])

# 4. donnees deja stockees ---------------------------------------------------
title("4. Donnees stockees dans data\\")
KEYS = ("km", "mileage", "soh", "year", "annee", "url", "price")


def walk(obj, path=""):
    if isinstance(obj, dict):
        if any(VID in str(v) for v in obj.values() if isinstance(v, str)):
            yield path, obj
        for k, v in obj.items():
            yield from walk(v, f"{path}/{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk(v, f"{path}[{i}]")


any_found = False
for f in sorted((ROOT / "data").glob("*.json")):
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"{f.name}: illisible ({exc})")
        continue
    for path, obj in walk(data):
        any_found = True
        sel = {k: v for k, v in obj.items() if any(t in k.lower() for t in KEYS)}
        print(f"{f.name} {path}\n   {sel}")
        break
if not any_found:
    print("annonce introuvable dans data\\*.json")
