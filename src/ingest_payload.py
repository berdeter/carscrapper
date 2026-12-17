"""Charge utile JSON (schema_version 2) envoyée au site : voir docs/ingest-v2/.

Construite par LISTE BLANCHE : seuls les champs ci-dessous partent, quoi qu'il y ait d'autre dans le tableau d'export
(prix estimé, indice, coefficients et prix de référence ne sont jamais copiés).
"""
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

import paths
from history_export import History, fmt, offer_id

SCHEMA = paths.ROOT / "docs" / "ingest-v2" / "ingest_v2.schema.json"
SCHEMA_VERSION = 2

# champ JSON <- colonne du tableau d'export ; (type) : "int" ou "num" ou "str"
_FIELDS = [
  ("brand", "Marque", "str"), ("model", "Modèle", "str"), ("segment", "Seg.", "str"),
  ("year", "Année", "int"), ("mileage_km", "Kilométrage", "int"), ("soh_percent", "SoH (%)", "num"),
  ("battery_kwh", "Batterie (kWh)", "num"), ("wltp_km", "WLTP (km)", "num"), ("dc_charge_kw", "Charge DC (kW)", "num"),
  ("time_1000km_min", "Temps 1000km (min)", "num"), ("time_lost_min", "Temps perdu (min)", "num"),
  ("highway_range_km", "Autonomie autoroute (km)", "num"), ("road_trip", "Road trip", "str"),
  ("brand_score", "Confiance Marque", "num"), ("platform", "Plateforme", "str"),
  ("winter_equipment", "Équipement hiver", "str"), ("data_reliability", "Fiabilité", "any"),
  ("source", "Source", "str"), ("url", "Lien Annonce", "str"),
]


def _clean(value: Any, kind: str) -> Any:
  """NaN/None/vide -> None ; numpy -> types Python ; entiers sans décimale."""
  if value is None or (isinstance(value, float) and math.isnan(value)) or (not isinstance(value, str) and pd.isna(value)):
    return None
  if isinstance(value, str):
    value = value.strip()
    return value or None
  if hasattr(value, "item"):
    value = value.item()
  if kind == "int":
    return int(round(value))
  if kind == "num":
    return int(value) if float(value).is_integer() else round(float(value), 2)
  if kind == "any":
    return int(value) if isinstance(value, float) and value.is_integer() else value
  return str(value)


def _review(row: pd.Series, public_reviews: Path) -> Optional[Dict[str, Any]]:
  get = lambda col, kind="str": _clean(row.get(col), kind)
  report = None
  name = get("Rapport revue")
  if name:
    f = Path(public_reviews) / Path(name.replace("\\", "/")).name
    if f.exists():
      report = f.read_text(encoding="utf-8")
  review = {"confidence": get("Confiance revue IA", "num"), "summary": get("Revue IA"),
            "key_points": get("Revue IA : points clés"), "report_md": report}
  return review if any(v is not None for v in review.values()) else None


def build_payload(public_df: pd.DataFrame, variante_ids: pd.Series, history: History, docs: List[Dict[str, str]],
                  public_reviews: Path, data_date: Optional[str] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
  now = now or datetime.now()
  offers = []
  for idx, row in public_df.iterrows():
    url = _clean(row.get("Lien Annonce"), "str")
    key = url or f"{row.get('Source')}|{row.get('Variante')}"
    hist = history.active(key) or {"id": offer_id(key), "first_seen_at": fmt(now.isoformat()), "last_seen_at": fmt(now.isoformat()),
                                   "initial": _clean(row.get("Prix Demandé (€)"), "num"), "last_change_at": None,
                                   "history": [{"at": fmt(now.isoformat()), "price": _clean(row.get("Prix Demandé (€)"), "num"),
                                                "event": "first_collection"}]}
    offer: Dict[str, Any] = {"id": hist["id"], "status": "active"}
    for field, col, kind in _FIELDS:
      offer[field] = _clean(row.get(col), kind)
    offer["variant"] = {"id": _clean(variante_ids.get(idx), "str"), "name": _clean(row.get("Variante"), "str") or ""}
    offer["price"] = {"asking": _clean(row.get("Prix Demandé (€)"), "num"), "initial": hist["initial"],
                      "last_change_at": hist["last_change_at"]}
    offer["first_seen_at"], offer["last_seen_at"], offer["history"] = hist["first_seen_at"], hist["last_seen_at"], hist["history"]
    offer["ranking"] = {"stars": _clean(row.get("Étoiles"), "int"), "rank": _clean(row.get("Rang"), "int")}
    offer["review"] = _review(row, public_reviews)
    offers.append(offer)
  active_ids = {o["id"] for o in offers}
  retired = [r for r in history.retired() if r["id"] not in active_ids]
  if len(retired) != len(history.retired()):
    print("⚠️ Des offres retirées figurent encore dans le cache d'estimation (relancer le pipeline avec --prune) : "
          "elles sont publiées comme actives.")
  data_date = data_date or max((o["last_seen_at"] for o in offers), default=fmt(now.isoformat()))[:10]
  return {"schema_version": SCHEMA_VERSION, "generated_at": fmt(now.isoformat()), "data_date": data_date,
          "offers": offers, "retired_offers": retired, "docs": docs}


def validate(payload: Dict[str, Any]) -> List[str]:
  """Erreurs de structure (schéma JSON) et de cohérence ; liste vide = charge utile valide."""
  errors: List[str] = []
  try:
    import jsonschema
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    for e in sorted(jsonschema.Draft202012Validator(schema).iter_errors(payload), key=lambda e: list(e.path)):
      errors.append("/".join(str(p) for p in e.path) + " : " + e.message[:160])
  except ImportError:
    errors.append("module jsonschema absent : pip install jsonschema (validation de structure sautée)")
  ids = [o["id"] for o in payload.get("offers", [])] + [o["id"] for o in payload.get("retired_offers", [])]
  dup = sorted({i for i in ids if ids.count(i) > 1})
  if dup:
    errors.append(f"identifiants en double : {', '.join(dup[:5])}")
  return errors


def write_ingest_json(estimator, df: pd.DataFrame, export_df: pd.DataFrame, verbose: bool = True,
                      out_path: Path = paths.INGEST_JSON) -> Optional[Path]:
  """Écrit output/ingest/ingest.json (hors de output/public, qui part dans l'archive zip de l'ancien format)."""
  import excel_doc
  from public_export import private_headers
  public_df = export_df.drop(columns=private_headers(export_df.columns))
  variante_ids = df["variante_id"] if "variante_id" in df.columns else pd.Series(dtype=object)
  payload = build_payload(public_df, variante_ids.reindex(public_df.index), History(),
                          excel_doc.public_docs_markdown(estimator, public_df), paths.PUBLIC_DIR / "reviews")
  errors = validate(payload)
  out_path = Path(out_path)
  out_path.parent.mkdir(parents=True, exist_ok=True)
  out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
  if verbose:
    print(f"🧾 Envoi JSON : {out_path} ({len(payload['offers'])} actives, {len(payload['retired_offers'])} retirées)"
          + (f" ⚠️ {len(errors)} erreur(s) de validation : {errors[0]}" if errors else " ✅ valide"))
  return out_path
