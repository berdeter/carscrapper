"""Valorisation d'une offre (calcul seul). Utilisé par market_estimator.py."""
import dataclasses
import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

import paths
from catalog import iter_variants, load_catalog
from references import resolve_references
from text import compact


def parse_year(raw_year: Any) -> Optional[int]:
  """Extrait proprement l'année en int (gère '06-2021', '2021', etc.)."""
  if raw_year is None:
    return None
  if isinstance(raw_year, (int, float)):
    return int(raw_year)
  if isinstance(raw_year, str):
    match = re.search(r"\b(20\d{2}|19\d{2})\b", raw_year)
    if match:
      return int(match.group(1))
    try:
      return int(float(raw_year))
    except ValueError:
      return None
  return None


def parse_loose_number(raw: Any) -> Optional[float]:
  """Convertit '71.712 km', '71712.0', '91,5 %', 91.2 ... en nombre (séparateurs de milliers gérés)."""
  if raw is None:
    return None
  if isinstance(raw, bool):
    return None
  if isinstance(raw, (int, float)):
    return None if raw != raw else float(raw)
  s = re.sub(r"[^\d.,]", "", str(raw).replace("\xa0", " ").replace("\u202f", " "))
  if not s:
    return None
  if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", s):  # séparateurs de milliers
    s = re.sub(r"[.,]", "", s)
  else:
    s = s.replace(",", ".")
  try:
    return float(s)
  except ValueError:
    return None


def parse_mileage(raw_mileage: Any) -> Optional[int]:
  """Nettoie et convertit le kilométrage en int."""
  val = parse_loose_number(raw_mileage)
  return int(val) if val is not None and 0 <= val <= 1_000_000 else None


def parse_soh(raw_soh: Any) -> Optional[int]:
  """Nettoie et convertit le SoH en int (0.92 -> 92, '91,5 %' -> 91 ; hors 20-100 -> None)."""
  val = parse_loose_number(raw_soh)
  if val is None:
    return None
  if 0 < val <= 1.0:
    val *= 100.0
  return int(val) if 20 <= val <= 100 else None


def age_depreciation(age: float) -> float:
  """Décote liée à l'âge, CONTINUE en fonction de l'âge (en années fractionnaires) :
    * 10 % dès l'immatriculation, puis +5 %/an jusqu'à 15 % à 1 an ;
    * +8 %/an de 1 à 5 ans (47 % à 5 ans) ;
    * +5 %/an au-delà.
  Aux âges entiers 1..n on retrouve exactement l'ancien barème (15 %, 23 %, 31 %...) ; seule la 1re année
  change : avant, 0 an et 1 an donnaient tous deux 15 %."""
  a = max(0.0, age)
  if a <= 1.0:
    return 0.10 + 0.05 * a
  if a <= 5.0:
    return 0.15 + 0.08 * (a - 1.0)
  return 0.47 + 0.05 * (a - 5.0)


def sim_cost(variant: Dict[str, Any]) -> float:
  """Temps 1000 km d'une variante (infini si irréalisable ou inconnu) : sert à trouver le pire / meilleur cas."""
  sim = variant.get("simulation_humaine_1000km") or {}
  t = sim.get("temps_minutes")
  return float("inf") if not sim.get("realisable") or t is None else float(t)


def usage_factor(age: float, km: float) -> float:
  """Décote d'âge + écart au kilométrage normal (15 000 km/an), plafonnée à 90 %."""
  km_diff = km - age * 15000.0
  if km_diff > 0:
    km_depreciation = (km_diff / 10000.0) * 0.01
  else:
    km_depreciation = max(-0.05, (km_diff / 10000.0) * 0.005)
  total = max(0.0, min(0.90, age_depreciation(age) + km_depreciation))
  return round(1.0 - total, 3)


class Valuation:
  """Calcul d'une offre : coefficients, prix estimé, indice, road trip. Aucune écriture de fichier.

  Les réglages sont les attributs de classe ci-dessous (modifiables sur une instance) ; excel_doc.py les relit
  pour la documentation du classeur.
  """

  # Barrière road trip (1000 km) : ne retire que l'impraticable. Temps perdu vs thermique, en minutes :
  # < ok -> « OK » ; < long -> « Long » ; <= max -> « Très long » ; au-delà -> « Rédhibitoire ».
  roadtrip_ok_lost_min = 30.0
  roadtrip_long_lost_min = 60.0
  roadtrip_max_lost_min = 90.0
  roadtrip_min_range_km = 120.0          # autonomie autoroute minimale, sinon « Impossible »
  roadtrip_gate_segments = ("B", "C")    # segments où « Rédhibitoire » / « Impossible » exclut la voiture
  ev_exponent = 0.65                     # poids du temps de trajet : (référence / voiture) ** exposant
  impossible_sim_min = 1200.0            # temps retenu si trajet irréalisable (pire que toute voiture réalisable)
  soh_loss_per_year = 2.0                # perte « normale », déjà contenue dans la décote d'âge
  soh_expected_floor = 70.0
  soh_factor_max = 1.10                  # un SoH 100 % sur une vieille voiture est souvent une valeur par défaut
  # Qualité selon `plateforme` (models.json), relative à celle de la référence du segment ; inconnue -> 1,0.
  platform_factors = {"dediee": 1.00, "multi_energie": 0.95, "convertie": 0.90}
  passive_cooling_factor = 0.95          # batterie refroidie par air passif
  winter_max_bonus = 0.04                # Coef. Hiver = 1 + bonus × score (0 à 1) : jamais un malus
  ai_max_adjust = 0.05                   # Coef. Revue IA = 1 + ajustement × note de confiance (-1 à +1)

  # Poids des éléments du champ `hiver` (somme 1) : la technique (autonomie et recharge par temps froid) pèse
  # plus que le confort.
  WINTER_WEIGHTS = {
      "pompe_a_chaleur": 0.35,
      "preconditionnement_batterie": 0.25,
      "chimie_batterie": 0.15,
      "sieges_chauffants": 0.08,
      "volant_chauffant": 0.07,
      "pare_brise_chauffant": 0.05,
      "preclimatisation_distance": 0.05,
  }

  WINTER_LABELS = {
      "pompe_a_chaleur": "PAC", "preconditionnement_batterie": "précond.", "chimie_batterie": "NMC",
      "sieges_chauffants": "sièges", "volant_chauffant": "volant", "pare_brise_chauffant": "pare-brise",
      "preclimatisation_distance": "préclim.",
  }

  WINTER_TRUSTED = ("haute", "moyenne")

  PLATFORM_LABELS = {"dediee": "Dédiée EV", "multi_energie": "Multi-énergie", "convertie": "Thermique convertie"}

  ROADTRIP_EXCLUDED = ("Rédhibitoire", "Impossible")

  def __init__(
      self,
      current_year: Optional[int] = None,
      brands_json_path: str | Path = paths.BRANDS,
      catalog_path: str | Path = paths.CATALOG,
      references_path: str | Path = paths.REFERENCES,
  ):
    today = date.today()
    self.current_year = current_year or today.year
    # Date de référence en années fractionnaires (ex. 23/11/2026 -> 2026.89) ; si `current_year` est imposé,
    # on se place au milieu de cette année-là.
    self.reference_year_frac = (
        today.year + (today.timetuple().tm_yday - 0.5) / 365.25
        if current_year is None or current_year == today.year else current_year + 0.5
    )
    self.winter_weights = dict(self.WINTER_WEIGHTS)
    self.brands_json_path = Path(brands_json_path)
    self.brand_feelings: Dict[str, float] = self._load_brand_feelings()
    # Lève MissingReferenceError tant qu'une référence de segment n'est pas choisie : pas d'estimation sans elle.
    self.REFERENCE_BENCHMARKS = self._load_benchmarks(Path(catalog_path), Path(references_path))
    # Équipement hiver relu dans le catalogue à chaque estimation (comme les références) : une correction de
    # models.json se voit avec estimate.bat, sans rejouer resolve.
    self.winter_by_variant: Dict[str, Dict[str, Any]] = {
        v["variante_id"]: v.get("hiver") or {}
        for _, _, v in iter_variants(load_catalog(Path(catalog_path))) if v.get("variante_id")
    }

  def _load_brand_feelings(self) -> Dict[str, float]:
    """Charge le score feeling_global.score depuis le JSON des marques (indexé par id et nom normalisé)."""
    mapping: Dict[str, float] = {}
    if not self.brands_json_path.exists():
      print(
          f"⚠️ Fichier marques introuvable : {self.brands_json_path}."
          " Utilisation des valeurs par défaut."
      )
      return mapping

    with self.brands_json_path.open("r", encoding="utf-8") as f:
      data = json.load(f)

    for marque in data.get("marques", []):
      score = marque.get("feeling_global", {}).get("score")
      if score is not None:
        val = float(score)
        for key in (marque.get("id"), marque.get("nom")):
          norm_k = compact(key)
          if norm_k:
            mapping[norm_k] = val
    return mapping

  def _load_benchmarks(self, catalog_path: Path, references_path: Path) -> Dict[str, Dict[str, Any]]:
    """Construit les références par segment : prix neuf choisi + données relues dans le catalogue."""
    benchmarks = {}
    for seg, ref in resolve_references(load_catalog(catalog_path), references_path).items():
      b, m, v = ref["marque"], ref["modele"], ref["variante"]
      tech, sim = v.get("donnees_techniques", {}), v.get("simulation_humaine_1000km", {})
      benchmarks[seg] = {
          "ref_name": f"{b['marque_nom']} {m['nom_canonique']} — {v['nom_variante']}",
          "real_new_price": ref["prix_neuf"],
          "wltp_km": tech.get("autonomie_wltp_km"),
          "dc_kw": tech.get("puissance_dc_max_kw"),
          "ref_feeling": self._get_brand_feeling(b.get("marque_id"), b.get("marque_nom"), default_fallback=80.0),
          "ref_sim_min": float(sim["temps_minutes"]),
          "ref_plateforme": v.get("plateforme") or {},
      }
    return benchmarks

  def _get_brand_feeling(
      self, marque_id: Any, marque_nom: Any, default_fallback: float = 80.0
  ) -> float:
    """Récupère le score de feeling à jour depuis le JSON en ignorant la valeur obsolète du cache/scraping."""
    for candidate in (marque_id, marque_nom):
      norm_c = compact(candidate)
      if norm_c and norm_c in self.brand_feelings:
        return self.brand_feelings[norm_c]
    return default_fallback

  def _flatten_record(self, item: Any) -> dict:
    """Aplatit un enregistrement qu'il s'agisse d'un objet dataclass ou d'un dictionnaire imbriqué (cache JSON)."""
    if hasattr(item, "asdict"):
      d = item.asdict()
    elif hasattr(item, "__dataclass_fields__"):
      d = dataclasses.asdict(item)
    elif isinstance(item, dict):
      d = item
    else:
      return {}

    marque_id = d.get("marque_id")
    marque_nom = d.get("marque_nom")
    segment = str(d.get("segment", "B")).upper().strip()
    bench = self.REFERENCE_BENCHMARKS[segment]

    # Ignore d.get("feeling_marque") issu du cache/scraping et lit directement depuis le JSON recalibré
    feeling_marque = self._get_brand_feeling(
        marque_id=marque_id,
        marque_nom=marque_nom,
        default_fallback=bench["ref_feeling"],
    )

    flat = {
        "marque_id": marque_id,
        "marque_nom": marque_nom,
        "modele_id": d.get("modele_id"),
        "norm_model": d.get("nom_canonique") or d.get("modele_id"),
        "norm_brand": marque_nom,
        "segment": segment,
        "feeling_marque": feeling_marque,
    }

    # Annonce imbriquée sous "listing" (dict ou objet) ; sinon enregistrement plat : les champs sont dans d.
    listing = d.get("listing")
    if listing is None:
      listing = d

    def lget(key: str, *alt: str) -> Any:
      for k in (key, *alt):
        v = listing.get(k) if isinstance(listing, dict) else getattr(listing, k, None)
        if v is not None:
          return v
      return None

    raw_price = lget("price", "prix")
    flat["source"] = lget("source")
    flat["url"] = lget("url")
    flat["listing_wltp"] = lget("range_wltp_km")
    flat["listing_batt"] = lget("battery_kwh")

    price = parse_loose_number(raw_price)
    flat["price"] = price if price and price > 0 else None
    flat["mileage_km"] = parse_mileage(lget("mileage_km"))
    flat["year"] = parse_year(lget("year"))
    flat["soh_percent"] = parse_soh(lget("soh_percent"))

    var_obj, best_obj, resolved, possibles = self._pick_variant(d)
    flat["variante_resolue_flag"] = resolved
    flat["nb_variantes_possibles"] = possibles

    sim = {}
    if isinstance(var_obj, dict):
      tech = var_obj.get("donnees_techniques", {})
      flat["norm_battery_kwh"] = (
          tech.get("batterie_utile_kwh") or flat["listing_batt"]
      )
      flat["wltp_km"] = tech.get("autonomie_wltp_km") or flat["listing_wltp"]
      flat["dc_kw"] = tech.get("puissance_dc_max_kw")
      flat["variante_nom"] = var_obj.get("nom_variante")
      plat = var_obj.get("plateforme") or {}
      flat["plateforme_type"] = plat.get("type")
      flat["plateforme_label"] = self._platform_label(plat)
      flat["platform_quality"] = self._platform_quality(plat)
      hiver = self.winter_by_variant.get(var_obj.get("variante_id")) or var_obj.get("hiver") or {}
      flat["winter_score"] = self._winter_score(hiver)
      flat["hiver_label"] = self._winter_label(hiver)
      if not flat["variante_resolue_flag"] and flat["nb_variantes_possibles"] > 1:
        flat["variante_nom"] = (
            f"? {flat['nb_variantes_possibles']} possibles, pire cas : {var_obj.get('nom_variante')}"
        )
      sim = var_obj.get("simulation_humaine_1000km") or {}
    else:
      flat["norm_battery_kwh"] = flat["listing_batt"]
      flat["wltp_km"] = flat["listing_wltp"]
      flat["dc_kw"] = None
      flat["variante_nom"] = None

    # Simulation humaine 1000 km (temps total, temps perdu vs thermique, autonomie autoroute)
    flat["sim_humaine_1000km_min"] = sim.get("temps_minutes")
    flat["temps_perdu_min"] = sim.get("temps_perdu_min")
    flat["autonomie_autoroute_km"] = sim.get("autonomie_autoroute_km")
    flat["roadtrip_realisable"] = sim.get("realisable")
    best_sim = (best_obj or {}).get("simulation_humaine_1000km") or sim
    flat["best_sim_min"] = best_sim.get("temps_minutes")
    flat["best_temps_perdu_min"] = best_sim.get("temps_perdu_min")
    flat["best_autonomie_autoroute_km"] = best_sim.get("autonomie_autoroute_km")
    flat["best_roadtrip_realisable"] = best_sim.get("realisable")

    return flat

  @staticmethod
  def _pick_variant(d: Dict[str, Any]) -> Tuple[Any, Any, bool, int]:
    """(variante valorisée, meilleure variante possible, résolue ?, nombre de variantes possibles).
    Variante non résolue : au lieu de prendre arbitrairement candidates[0], on valorise la voiture avec la
    variante la PLUS DÉFAVORABLE encore possible (temps 1000 km le plus long) et on garde la plus favorable
    pour indiquer le potentiel (« Indice si meilleure variante »)."""
    var_obj = d.get("variante_resolue")
    if isinstance(var_obj, dict):
      return var_obj, var_obj, True, 1
    candidates = [c for c in (d.get("variantes_candidates") or []) if isinstance(c, dict)]
    possible_ids = set(d.get("variantes_possibles") or [])
    possibles = [c for c in candidates if c.get("variante_id") in possible_ids] or candidates
    if not possibles:
      return var_obj, None, False, 0
    return max(possibles, key=sim_cost), min(possibles, key=sim_cost), False, len(possibles)

  def _platform_quality(self, plat: Dict[str, Any]) -> Optional[float]:
    """Qualité absolue d'une plateforme (None si type inconnu)."""
    q = self.platform_factors.get((plat or {}).get("type"))
    if q is None:
      return None
    if (plat.get("refroidissement_batterie") or "").lower() == "air passif":
      q *= self.passive_cooling_factor
    return q

  def _platform_label(self, plat: Dict[str, Any]) -> Optional[str]:
    if not plat or not plat.get("type"):
      return None
    label = self.PLATFORM_LABELS.get(plat["type"], plat["type"])
    if (plat.get("refroidissement_batterie") or "").lower() == "air passif":
      label += ", air passif"
    if plat.get("confiance") == "faible":
      label += " (?)"
    return label

  def _winter_items(self, hiver: Dict[str, Any]) -> List[str]:
    """Éléments du champ `hiver` qui comptent : « serie » (ou chimie NMC), de confiance haute ou moyenne."""
    found = []
    for item in self.winter_weights:
      e = (hiver or {}).get(item)
      if not isinstance(e, dict) or e.get("confiance") not in self.WINTER_TRUSTED:
        continue
      wanted = "nmc" if item == "chimie_batterie" else "serie"
      if str(e.get("valeur", "")).lower() == wanted:
        found.append(item)
    return found

  def _winter_score(self, hiver: Dict[str, Any]) -> float:
    """Score hiver de 0 à 1 (somme des poids des éléments qui comptent)."""
    return round(min(1.0, sum(self.winter_weights[i] for i in self._winter_items(hiver))), 3)

  def _winter_label(self, hiver: Dict[str, Any]) -> Optional[str]:
    if not hiver:
      return None
    items = self._winter_items(hiver)
    return ", ".join(self.WINTER_LABELS.get(i, i) for i in items) if items else "—"

  def _ev_factor(self, sim_min: Any, ref_sim_min: float, realisable: Any = None) -> Optional[float]:
    """(temps référence / temps voiture) ** exposant.
    Simulation irréalisable -> pénalité (impossible_sim_min) ; simulation absente -> None (pas d'estimation),
    au lieu de l'ancien 1,0 qui valait autant que la référence."""
    if realisable is not None and not pd.isna(realisable) and not bool(realisable):
      return round((ref_sim_min / self.impossible_sim_min) ** self.ev_exponent, 3)
    car_sim_min = pd.to_numeric(sim_min, errors="coerce")
    if pd.notnull(car_sim_min) and car_sim_min > 0:
      return round((ref_sim_min / car_sim_min) ** self.ev_exponent, 3)
    return None

  def _soh_factor(self, soh: Any, age: float) -> float:
    """SoH mesuré rapporté au SoH attendu pour l'âge (l'usure normale est déjà dans la décote d'âge)."""
    soh = pd.to_numeric(soh, errors="coerce")
    if pd.isnull(soh):
      return 1.0
    expected = max(self.soh_expected_floor, 100.0 - self.soh_loss_per_year * age)
    return round(min(self.soh_factor_max, float(soh) / expected), 3)

  def _roadtrip_status(self, realisable: Any, lost: Any, rng: Any) -> str:
    lost = pd.to_numeric(lost, errors="coerce")
    rng = pd.to_numeric(rng, errors="coerce")
    if realisable is not None and not pd.isna(realisable) and not bool(realisable):
      return "Impossible"
    if pd.isnull(lost):
      return "Inconnu"
    if pd.notnull(rng) and rng < self.roadtrip_min_range_km:
      return "Impossible"
    if lost < self.roadtrip_ok_lost_min:
      return "OK"
    if lost < self.roadtrip_long_lost_min:
      return "Long"
    if lost <= self.roadtrip_max_lost_min:
      return "Très long"
    return "Rédhibitoire"

  def _compute_valuation(self, row: pd.Series) -> pd.Series:
    seg = row.get("segment", "B")
    bench = self.REFERENCE_BENCHMARKS[seg]

    ref_price = bench["real_new_price"]
    ref_feeling = bench["ref_feeling"]
    ref_sim_min = bench["ref_sim_min"]

    # Coefficient électrique basé sur la simulation humaine 1000 km (pire cas si la variante est incertaine)
    ev_factor = self._ev_factor(
        row.get("sim_humaine_1000km_min"), ref_sim_min, row.get("roadtrip_realisable"))
    ev_factor_best = self._ev_factor(
        row.get("best_sim_min"), ref_sim_min, row.get("best_roadtrip_realisable"))

    year = pd.to_numeric(row.get("year"), errors="coerce")
    mileage = pd.to_numeric(row.get("mileage_km"), errors="coerce")

    # Âge en années fractionnaires : immatriculation supposée au milieu de l'année (seule l'année est connue).
    age = max(0.0, self.reference_year_frac - (int(year) + 0.5)) if pd.notnull(year) else 1.0
    km = float(mileage) if pd.notnull(mileage) else (age * 15000.0)

    usage = usage_factor(age, km)

    # Facteur de marque recalculé depuis le JSON mis à jour, relatif au modèle de référence du segment
    feeling = pd.to_numeric(row.get("feeling_marque"), errors="coerce")
    feeling_val = float(feeling) if pd.notnull(feeling) else ref_feeling
    brand_factor = round(1.0 + (feeling_val - ref_feeling) / 100.0, 3)

    # Facteur SoH : écart à l'usure normale pour l'âge (voir _soh_factor)
    soh = pd.to_numeric(row.get("soh_percent"), errors="coerce")
    soh_factor = self._soh_factor(soh, age)

    # Facteur plateforme, relatif à la plateforme de la référence du segment (voir __init__)
    car_q = pd.to_numeric(row.get("platform_quality"), errors="coerce")
    ref_q = self._platform_quality(bench.get("ref_plateforme") or {})
    platform_factor = round(float(car_q) / ref_q, 3) if pd.notnull(car_q) and ref_q else 1.0

    # Facteur hiver : bonus seul, non relatif à la référence (voir __init__)
    w_score = pd.to_numeric(row.get("winter_score"), errors="coerce")
    winter_factor = round(1.0 + self.winter_max_bonus * float(w_score), 3) if pd.notnull(w_score) else 1.0

    # Facteur revue IA : note de confiance de l'annonce (-1 à +1) -> ± ai_max_adjust ; pas de revue -> 1,0
    conf = pd.to_numeric(row.get("revue_confiance"), errors="coerce")
    ai_factor = round(1.0 + self.ai_max_adjust * max(-1.0, min(1.0, float(conf))), 3) if pd.notnull(conf) else 1.0

    def estimate(ev: Optional[float]) -> Optional[float]:
      return None if ev is None else round(
          ref_price * ev * usage * brand_factor * platform_factor * soh_factor * winter_factor * ai_factor, 0)

    estimated_price = estimate(ev_factor)
    estimated_price_best = estimate(ev_factor_best)

    asked_price = pd.to_numeric(row.get("price"), errors="coerce")
    has_price = pd.notnull(asked_price) and asked_price > 0
    opp_ratio = round(estimated_price / asked_price, 3) if has_price and estimated_price is not None else None
    opp_ratio_best = (round(estimated_price_best / asked_price, 3)
                      if has_price and estimated_price_best is not None else None)
    uncertain = not bool(row.get("variante_resolue_flag")) and (row.get("nb_variantes_possibles") or 0) > 1

    # --- Aptitude au road trip (barrière absolue, pas une comparaison à la référence) ---
    # Variante incertaine : statut du pire cas, mais la barrière n'exclut la voiture que si même la
    # meilleure variante possible est exclue (statut affiché avec « ? » sinon, ex. « Rédhibitoire ? »).
    roadtrip = self._roadtrip_status(
        row.get("roadtrip_realisable"), row.get("temps_perdu_min"), row.get("autonomie_autoroute_km"))
    roadtrip_best = self._roadtrip_status(
        row.get("best_roadtrip_realisable"), row.get("best_temps_perdu_min"),
        row.get("best_autonomie_autoroute_km"))
    if roadtrip in self.ROADTRIP_EXCLUDED and roadtrip_best not in self.ROADTRIP_EXCLUDED:
      roadtrip = f"{roadtrip} ?"

    # --- Fiabilité de l'estimation : variante résolue, SoH et kilométrage réellement connus ---
    flag = row.get("variante_resolue_flag")
    known = int(bool(flag) and not pd.isna(flag)) + int(pd.notnull(soh)) + int(pd.notnull(mileage))
    reliability = {3: "Haute", 2: "Moyenne"}.get(known, "Faible") if ev_factor is not None else "Aucune"

    return pd.Series({
        "roadtrip_status": roadtrip,
        "fiabilite": reliability,
        "ref_model_name": bench["ref_name"],
        "ref_new_price": ref_price,
        "ev_factor": ev_factor,
        "usage_factor": usage,
        "brand_factor": brand_factor,
        "platform_factor": platform_factor,
        "soh_factor": soh_factor,
        "winter_factor": winter_factor,
        "ai_factor": ai_factor,
        "estimated_price": estimated_price,
        "opportunity_ratio": opp_ratio,
        "opportunity_ratio_best": opp_ratio_best if uncertain else None,
    })
