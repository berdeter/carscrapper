#!/usr/bin/env python3
"""Oublie les annonces d'une source dans data\\ pour qu'elles soient re-scrapees comme NOUVELLES.

Pourquoi : le scraping ne met a jour que le prix des annonces deja stockees. Apres une
correction d'un scraper (ex. Renew : km, SoH), les anciennes fiches gardent leurs anciennes
valeurs. Les supprimer de data\\raw_listings.json et data\\resolved_cars.json les fait
reprendre depuis zero au prochain passage (update.bat ou full.bat).

Usage (racine du projet) :
    .venv\\Scripts\\python.exe src\\reset_source.py renew              # simulation (rien n'est ecrit)
    .venv\\Scripts\\python.exe src\\reset_source.py renew --apply      # applique, avec sauvegardes .bak-AAAAMMJJ-HHMMSS
    .venv\\Scripts\\python.exe src\\reset_source.py renew --apply --reviews   # + efface leurs revues IA memorisees
Le motif est cherche dans l'URL (renew -> "renew.auto", myway -> "myway.be", etc.).
"""
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

from stagestore import StageStore

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PATTERNS = {"renew": "renew.auto", "myway": "myway.be", "cardoen": "cardoen.be",
            "spoticar": "spoticar.be", "autoscout24": "autoscout24",
            "2ememain": "2ememain.be", "2dehands": "2dehands.be"}


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, data, stamp: str):
    shutil.copy2(path, path.with_name(f"{path.name}.bak-{stamp}"))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def purge_dict_keys(container: dict, pat: str) -> int:
    keys = [k for k in container if pat in str(k)]
    for k in keys:
        del container[k]
    return len(keys)


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    apply, reviews = "--apply" in sys.argv, "--reviews" in sys.argv
    if not args or args[0].lower() not in PATTERNS and "." not in args[0]:
        print("Usage : reset_source.py <renew|myway|cardoen|spoticar|autoscout24|2ememain|motif> [--apply] [--reviews]")
        return 1
    pat = PATTERNS.get(args[0].lower(), args[0])
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"Source : {args[0]} (motif d'URL « {pat} ») - {'APPLICATION' if apply else 'SIMULATION'}")

    # raw_listings.json : {"records": {<url>: {"listing": {...}, ...}}}
    f = DATA / "raw_listings.json"
    raw = load(f)
    n = purge_dict_keys(raw.get("records", {}), pat)
    print(f"raw_listings.json   : {n} annonce(s) a oublier")
    if apply and n:
        save(f, raw, stamp)

    # resolved_cars.json : format TinyDB {"_default": {"<id>": {"url": ..., ...}}}
    f2 = DATA / "resolved_cars.json"
    res = load(f2)
    table = res.get("_default", {})
    ids = [i for i, e in table.items() if isinstance(e, dict) and pat in str(e.get("url", ""))]
    for i in ids:
        del table[i]
    print(f"resolved_cars.json  : {len(ids)} fiche(s) a oublier")
    if apply and ids:
        save(f2, res, stamp)

    if reviews:
        f3 = DATA / "offer_reviews.json"
        if f3.exists():
            store = StageStore(f3)
            keys = [k for k in store.keys() if pat in k]
            print(f"offer_reviews.json  : {len(keys)} revue(s) a oublier")
            if apply and keys:
                shutil.copy2(f3, f3.with_name(f"{f3.name}.bak-{stamp}"))
                for k in keys:
                    store.delete(k)
                store.save()
        else:
            print("offer_reviews.json  : absent")

    if not apply:
        print("\nSimulation seulement. Relancer avec --apply pour ecrire (sauvegardes .bak-... automatiques).")
    else:
        print(f"\nFait. Sauvegardes : *.bak-{stamp}. Lancer maintenant : batch\\update.bat")
    return 0


if __name__ == "__main__":
    sys.exit(main())
