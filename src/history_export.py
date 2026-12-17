"""Historique des offres (dates de collecte, prix, retraits) pour l'envoi au site.

Source : data/raw_listings.json (first_seen, last_seen, price_history, gone_at, gone_log, back_log),
data/catalog_matches.json et data/resolution_log.json (modèle et variante, y compris pour les offres disparues).
Les dates sont celles de COLLECTE par l'outil, pas des dates de mise en ligne par le vendeur.
"""
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import paths

RETIRED_DAYS = 365   # durée pendant laquelle une offre retirée reste publiée
_ORDER = {"first_collection": 0, "retirement": 1, "return": 2, "price_change": 3}


def offer_id(key: str) -> str:
  """Identifiant public stable (12 caractères) : ne révèle pas l'adresse de l'annonce."""
  return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def fmt(ts: Optional[str]) -> Optional[str]:
  """'2026-12-15T06:41:36.123' -> '2026-12-15 06:41:36'."""
  return ts.replace("T", " ")[:19] if ts else None


def _records(path: Path) -> Dict[str, Any]:
  if not Path(path).exists():
    return {}
  data = json.loads(Path(path).read_text(encoding="utf-8"))
  return data.get("records", data) if isinstance(data, dict) else {}


def _num(price: Any) -> Any:
  """20499.0 -> 20499 (les prix sont des entiers ; None reste None)."""
  return int(price) if isinstance(price, float) and price.is_integer() else price


def _price_at(history: List[List[Any]], at: str) -> Optional[float]:
  """Dernier prix connu à la date `at` (les dates ISO se comparent comme du texte)."""
  price = None
  for ts, p in history:
    if ts <= at:
      price = p
  return price


def events(rec: Dict[str, Any]) -> List[Dict[str, Any]]:
  """Chronologie d'une offre : première collecte, changements de prix, retraits, réapparitions."""
  history = [list(h) for h in rec.get("price_history") or []]
  out: List[Tuple[str, Optional[float], str]] = []
  for i, (ts, price) in enumerate(history):
    out.append((ts, price, "first_collection" if i == 0 else "price_change"))
  gone = [list(g) for g in rec.get("gone_log") or []]
  gone_at = rec.get("gone_at")
  if gone_at and not rec.get("active", True) and all(g[0] != gone_at for g in gone):
    gone.append([gone_at, _price_at(history, gone_at)])   # offre disparue avant l'existence du journal
  out += [(ts, price, "retirement") for ts, price in gone]
  out += [(ts, price, "return") for ts, price in rec.get("back_log") or []]
  out.sort(key=lambda e: (e[0], _ORDER[e[2]]))
  return [{"at": fmt(ts), "price": _num(price), "event": ev} for ts, price, ev in out]


def _summary(rec: Dict[str, Any], evs: List[Dict[str, Any]]) -> Dict[str, Any]:
  changes = [e["at"] for e in evs if e["event"] == "price_change"]
  initial = next((e["price"] for e in evs if e["event"] == "first_collection"), None)
  return {"first_seen_at": fmt(rec.get("first_seen")), "last_seen_at": fmt(rec.get("last_seen")),
          "initial": initial, "last_change_at": changes[-1] if changes else None, "history": evs}


def _catalog_index(catalog_path: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
  """{modele_id: (marque, modèle)}, {variante_id: (marque, modèle, variante)}."""
  data = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
  models, variants = {}, {}
  for brand in data["catalogue_filtrage"]:
    for model in brand["modeles"]:
      models[model["id"]] = (brand, model)
      for var in model["variantes"]:
        variants[var["variante_id"]] = (brand, model, var)
  return models, variants


class History:
  """Chargé une fois par export : historique des offres actives (par clé d'annonce) et liste des retirées."""

  def __init__(self, data_dir: Path = paths.DATA_DIR, catalog: Path = paths.CATALOG,
               retired_days: int = RETIRED_DAYS, now: Optional[datetime] = None):
    self.raw = _records(Path(data_dir) / "raw_listings.json")
    self.matches = _records(Path(data_dir) / "catalog_matches.json")
    self.resolutions = _records(Path(data_dir) / "resolution_log.json")
    self.models, self.variants = _catalog_index(catalog)
    self.retired_days = retired_days
    self.now = now or datetime.now()

  def active(self, key: str) -> Optional[Dict[str, Any]]:
    rec = self.raw.get(key)
    if not rec:
      return None
    return {"id": offer_id(key), **_summary(rec, events(rec))}

  def retired(self) -> List[Dict[str, Any]]:
    limit = (self.now - timedelta(days=self.retired_days)).isoformat()
    out = []
    for key, rec in self.raw.items():
      if rec.get("active", True) or (rec.get("gone_at") or "") < limit:
        continue
      match = self.matches.get(key) or {}
      if not match.get("matched") or match.get("modele_id") not in self.models:
        continue
      brand, model = self.models[match["modele_id"]]
      var_id = (self.resolutions.get(key) or {}).get("variante_id")
      var = self.variants.get(var_id)
      tech = var[2]["donnees_techniques"] if var else {}
      listing = rec.get("listing") or {}
      evs = events(rec)
      summary = _summary(rec, evs)
      retired_at = next((e["at"] for e in reversed(evs) if e["event"] == "retirement"), fmt(rec.get("gone_at")))
      last_price = next((e["price"] for e in reversed(evs)), _num(listing.get("price")))
      out.append({
        "id": offer_id(key), "status": "retired",
        "brand": brand["marque_nom"], "model": model["nom_canonique"],
        "variant": {"id": var_id if var else None,
                    "name": var[2]["nom_variante"] if var else f"{model['nom_canonique']} (variante non déterminée)"},
        "segment": model["segment"], "year": listing.get("year"), "mileage_km": listing.get("mileage_km"),
        "soh_percent": listing.get("soh_percent"),
        "battery_kwh": tech.get("batterie_utile_kwh"), "wltp_km": tech.get("autonomie_wltp_km"),
        "dc_charge_kw": tech.get("puissance_dc_max_kw"),
        "price": {"initial": summary["initial"], "last_known": last_price, "last_change_at": summary["last_change_at"]},
        "first_seen_at": summary["first_seen_at"], "last_seen_at": summary["last_seen_at"],
        "retired_at": retired_at, "history": evs, "source": listing.get("source") or "?",
      })
    out.sort(key=lambda o: o["retired_at"] or "", reverse=True)
    return out
