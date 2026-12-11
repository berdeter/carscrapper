"""Revues d'offres par IA (offer_review.py) mémorisées par annonce, et leur résumé pour l'export Excel.

Magasin : data/offer_reviews.json (StageStore), clé = URL normalisée (hôte + chemin, sans paramètres).
Écrit par offer_review.py ; lu par MarketEstimator pour les colonnes « Revue IA » et pour la note de confiance
(`confidence`, de -1 à +1) qui ajuste légèrement le prix estimé (Coef. Revue IA). Une revue n'est pas refaite
tant qu'elle existe (sauf --force) : elle reste valable si le prix change, mais pas si l'annonce est modifiée.
"""
import math
import re
import unicodedata
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

import paths
from stagestore import StageStore

IMPACT_ORDER = {"fort": 0, "moyen": 1, "faible": 2}
SENS_SYMBOL = {"negatif": "➖", "positif": "➕", "a_verifier": "❓"}


# Paramètres d'URL qui IDENTIFIENT l'annonce (les autres : suivi, tri... sont ignorés). Renew :
# « details.html?productId=VEH_... » : sans ce paramètre, TOUTES les annonces Renew auraient la même clé
# (même hôte, même chemin) et partageraient une seule revue. N'ajouter ici que des sites dont l'identifiant
# n'est pas déjà dans le chemin : modifier la clé d'un site existant rendrait ses revues mémorisées introuvables.
_ID_PARAMS = ("productid",)


def _id_query(url: str) -> str:
    q = {k.lower(): v for k, v in parse_qs(urlparse((url or "").strip()).query).items()}
    return "&".join(f"{k}={q[k][0]}" for k in _ID_PARAMS if q.get(k))


def url_key(url: str) -> str:
    """Hôte + chemin (+ paramètre identifiant, ex. productId), sans schéma, « www. », autres paramètres ni
    « / » final : même annonce, URL écrite différemment."""
    p = urlparse((url or "").strip())
    host = p.netloc.lower().removeprefix("www.")
    key = f"{host}{p.path.rstrip('/')}".lower()
    ident = _id_query(url)
    return f"{key}?{ident.lower()}" if ident else key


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


# ----------------------------------------------------------------------------------------------------
# Note de confiance de l'annonce, de -1 (très mauvaise : accident réparé on ne sait comment...) à +1 (très bonne :
# garanties, équipements très valorisants), 0 = annonce neutre ou sans rien de notable.
# Calculée SANS IA à partir des seuls points RETENUS (citation vérifiée dans la page) : un point inventé par le
# modèle et écarté par check_points ne peut pas influencer le prix. Note = tanh(somme des poids des points).
# Poids d'un point = sens × impact × certitude. Repères (une seule mention) :
#   négatif fort, certitude haute      -> -0,91   (≈ -4,5 % sur le prix avec un ajustement max de 5 %)
#   positif fort, certitude haute      -> +0,76
#   positif moyen, certitude haute     -> +0,38
#   5 détails de confort (faible)      -> +0,24
# Un risque pèse plus qu'un atout équivalent (×1,5) ; un doute (« à vérifier ») coûte un peu.
# Atouts ignorés : catégorie administratif_fiscal (« TVA déductible » ne vaut que pour un professionnel, le modèle
# le classe pourtant souvent « fort ») ; les points NÉGATIFS de cette catégorie (« prix hors TVA »...) comptent.
# ----------------------------------------------------------------------------------------------------
CONF_SENS = {"positif": 1.0, "negatif": -1.5, "a_verifier": -0.3}
CONF_IMPACT = {"fort": 1.0, "moyen": 0.4, "faible": 0.05}
CONF_CERTITUDE = {"haute": 1.0, "moyenne": 0.6, "faible": 0.3}
CONF_IGNORED_POSITIVE = {"administratif_fiscal"}
CONF_VERSION = 1  # à incrémenter si les poids changent (affiché dans la doc du classeur)


def confidence(rec: Optional[Dict[str, Any]]) -> Optional[float]:
    """Note de confiance de l'annonce (-1 à +1, arrondie à 0,01) ; None si l'offre n'a pas de revue."""
    if not rec:
        return None
    total = 0.0
    for p in rec.get("points_retenus") or []:
        if p.get("sens") == "positif" and p.get("categorie") in CONF_IGNORED_POSITIVE:
            continue
        total += (CONF_SENS.get(p.get("sens"), 0.0) * CONF_IMPACT.get(p.get("impact"), 0.0)
                  * CONF_CERTITUDE.get(p.get("certitude"), 0.0))
    return round(math.tanh(total), 2) + 0.0  # + 0.0 : pas de « -0.0 »


def summary(rec: Optional[Dict[str, Any]], max_chars: int = 300) -> Dict[str, Any]:
    """Colonnes de l'export pour une offre : compte des points, points clés, niveau, rapport, date."""
    if not rec:
        return {"revue_ia": None, "revue_points": None, "revue_niveau": None, "revue_rapport": None,
                "revue_confiance": None}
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
        "revue_confiance": confidence(rec),
    }


def report_basename(url: str, fallback: str = "offre") -> str:
    """Nom stable du rapport d'une annonce (sans date : une nouvelle revue remplace l'ancienne)."""
    p = urlparse(url)
    labels = p.netloc.removeprefix("www.").split(".")
    host = (labels[-2] if len(labels) >= 2 else labels[0]) or "offre"  # fr-be.renew.auto -> renew
    ident = _id_query(url).split("=", 1)[-1]  # productId=VEH_... -> VEH_... (sinon : dernier segment du chemin)
    last = ident or p.path.rstrip("/").rsplit("/", 1)[-1] or fallback
    s = unicodedata.normalize("NFKD", f"{host}_{last}").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9_]+", "-", s).strip("-")[:80] or "offre"
