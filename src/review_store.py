"""Revues d'offres par IA (offer_review.py) mémorisées par annonce, et leur résumé pour l'export Excel.

Magasin : data/offer_reviews.json (StageStore), clé = URL normalisée (hôte + chemin, sans paramètres).
Écrit par offer_review.py ; lu par MarketEstimator pour les colonnes « Revue IA ». Une revue n'est pas refaite
tant qu'elle existe (sauf --force) : elle reste valable si le prix change, mais pas si l'annonce est modifiée.
"""
import re
import unicodedata
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import paths
from stagestore import StageStore

IMPACT_ORDER = {"fort": 0, "moyen": 1, "faible": 2}
SENS_SYMBOL = {"negatif": "➖", "positif": "➕", "a_verifier": "❓"}


def url_key(url: str) -> str:
    """Hôte + chemin, sans schéma, « www. », paramètres ni « / » final : même annonce, URL écrite différemment."""
    p = urlparse((url or "").strip())
    host = p.netloc.lower().removeprefix("www.")
    return f"{host}{p.path.rstrip('/')}".lower()


def open_store() -> StageStore:
    return StageStore(paths.OFFER_REVIEWS)


def load_reviews() -> Dict[str, Dict[str, Any]]:
    """Revues par clé d'URL, en lecture seule ({} si aucune revue n'a encore été faite)."""
    if not paths.OFFER_REVIEWS.exists():
        return {}
    return dict(StageStore(paths.OFFER_REVIEWS).items())


def _sorted_points(rec: Dict[str, Any], sens: str) -> List[Dict[str, Any]]:
    pts = [p for p in rec.get("points_retenus") or [] if p.get("sens") == sens]
    return sorted(pts, key=lambda p: IMPACT_ORDER.get(p.get("impact"), 3))


def level(rec: Dict[str, Any]) -> str:
    """« alerte » : un point négatif d'impact fort ; « favorable » : un positif fort ou moyen et aucun négatif
    fort ou moyen ; sinon « neutre »."""
    neg = _sorted_points(rec, "negatif")
    pos = _sorted_points(rec, "positif")
    if any(p.get("impact") == "fort" for p in neg):
        return "alerte"
    if any(p.get("impact") in ("fort", "moyen") for p in pos) and not any(
            p.get("impact") in ("fort", "moyen") for p in neg):
        return "favorable"
    return "neutre"


def summary(rec: Optional[Dict[str, Any]], max_chars: int = 300) -> Dict[str, Any]:
    """Colonnes de l'export pour une offre : compte des points, points clés, niveau, rapport, date."""
    if not rec:
        return {"revue_ia": None, "revue_points": None, "revue_niveau": None, "revue_rapport": None}
    counts = " · ".join(f"{SENS_SYMBOL[s]} {len(_sorted_points(rec, s))}" for s in ("negatif", "positif", "a_verifier"))
    date = str(rec.get("revue_le", ""))[:10]
    parts = []
    for sens in ("negatif", "positif", "a_verifier"):
        for p in _sorted_points(rec, sens):
            if sens != "negatif" and p.get("impact") == "faible":
                continue  # détails de confort et doutes mineurs : seulement dans le rapport
            parts.append(f"{SENS_SYMBOL[sens]} {str(p.get('constat', '')).strip()}")
    text = " | ".join(parts) or "rien de notable"
    if len(text) > max_chars:
        text = text[:max_chars - 1].rstrip() + "…"
    return {
        "revue_ia": f"{counts} ({date})" if date else counts,
        "revue_points": text,
        "revue_niveau": level(rec),
        "revue_rapport": rec.get("rapport"),
    }


def report_basename(url: str, fallback: str = "offre") -> str:
    """Nom stable du rapport d'une annonce (sans date : une nouvelle revue remplace l'ancienne)."""
    p = urlparse(url)
    host = p.netloc.removeprefix("www.").split(".")[0] or "offre"
    last = p.path.rstrip("/").rsplit("/", 1)[-1] or fallback
    s = unicodedata.normalize("NFKD", f"{host}_{last}").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9_]+", "-", s).strip("-")[:80] or "offre"
