"""Estimation du marché : calcul (valuation.py), classement, puis export CSV et Excel (workbook.py)."""
import json
import os
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

import paths
import review_store
from columns import COLUMNS
from references import MissingReferenceError
from valuation import Valuation
from workbook import write_workbook


class MarketEstimator(Valuation):
  # Les voitures de référence ne sont plus figées ici : elles sont choisies par l'utilisateur
  # (data/references.json, batch\\set_reference_variant.bat) et complétées depuis models.json (voir references.py).
  stars = 5  # échelle publiée sur le site : intervalle des indices de chaque segment découpé en parts égales

  def __init__(self, output_filename: str = paths.EXPORT_BASENAME, **valuation_options):
    """`valuation_options` : current_year, brands_json_path, catalog_path, references_path (voir Valuation)."""
    # Un simple nom de fichier est placé dans output/ ; un chemin explicite est respecté.
    out = Path(output_filename)
    self.output_filename = str(out if out.parent != Path(".") else paths.OUTPUT_DIR / out)
    self.star_bounds: Dict[str, tuple] = {}  # segment -> (indice min, indice max) du dernier export
    super().__init__(**valuation_options)

  def process_and_export(self, cars: list, verbose: bool = True) -> pd.DataFrame:
    if not cars:
      if verbose:
        print("⚠️ Aucun véhicule à analyser.")
      return pd.DataFrame()

    records = [self._flatten_record(car) for car in cars]
    df = pd.DataFrame(records)

    df["price"] = pd.to_numeric(df.get("price"), errors="coerce")
    df["mileage_km"] = pd.to_numeric(df.get("mileage_km"), errors="coerce")
    df["year"] = pd.to_numeric(df.get("year"), errors="coerce")
    df["soh_percent"] = pd.to_numeric(df.get("soh_percent"), errors="coerce")

    if verbose:
      print(f"\n📋 === STATUT DE LA COLLECTE ({len(df)} véhicules analysés) ===")
      summary_grp = (
          df.groupby(["norm_brand", "norm_model"])
          .agg(
              Total=("price", "count"),
              Prix_Moyen=("price", "mean"),
              Prix_Min=("price", "min"),
              Prix_Max=("price", "max"),
          )
          .reset_index()
      )
      summary_grp["Prix_Moyen"] = summary_grp["Prix_Moyen"].round(0)
      print(summary_grp.to_string(index=False))
      print("=" * 60)

    # Revues IA d'offres (batch\\review.bat) : colonnes d'affichage et note de confiance, qui entre dans le prix
    # estimé via le Coef. Revue IA (voir _compute_valuation). Lues AVANT l'estimation pour cette raison.
    reviews = review_store.load_reviews()
    rev = pd.DataFrame(
        [review_store.summary(reviews.get(review_store.url_key(u))) if isinstance(u, str) else review_store.summary(None)
         for u in df["url"]],
        index=df.index,
    )
    df = pd.concat([df, rev], axis=1)
    if verbose and reviews:
      print(f"🤖 {int(rev['revue_ia'].notna().sum())} offre(s) avec une revue IA (data/offer_reviews.json),"
            f" prix ajusté de ±{self.ai_max_adjust:.0%} au plus selon la note de confiance.")

    val_df = df.apply(self._compute_valuation, axis=1)
    df = pd.concat([df, val_df], axis=1)

    # Barrière road trip : n'exclut que l'impossible, et seulement dans les segments concernés
    # (par défaut B et C). Les autres segments (A) sont conservés et simplement étiquetés.
    impossible = df["roadtrip_status"].isin(self.ROADTRIP_EXCLUDED)
    gated = impossible & df["segment"].isin(self.roadtrip_gate_segments)
    kept_flagged = int((impossible & ~gated).sum())
    unknown = int((df["roadtrip_status"] == "Inconnu").sum())
    df = df[~gated].copy()
    if verbose:
      if int(gated.sum()):
        print(
            f"🧹 {int(gated.sum())} véhicule(s) exclu(s) : road trip impossible"
            f" (> {self.roadtrip_max_lost_min:.0f} min perdues, trajet irréalisable ou autonomie autoroute"
            f" < {self.roadtrip_min_range_km:.0f} km) en segment {'/'.join(self.roadtrip_gate_segments)}"
            f" (Reste : {len(df)} véhicules)."
        )
      if kept_flagged:
        print(f"ℹ️ {kept_flagged} véhicule(s) 'Rédhibitoire' / 'Impossible' conservés (segment hors barrière).")
      if unknown:
        print(f"ℹ️ {unknown} véhicule(s) sans simulation road trip (statut 'Inconnu', conservés).")

    df = df.sort_values(
        by=["opportunity_ratio", "price"], ascending=[False, True], na_position="last"
    )

    # Étoiles et rang : ce que le site public montre et trie à la place du prix estimé et de l'indice.
    # Chaque segment a SA propre échelle (bornes min / max de ses indices) : la référence d'un segment ne pèse pas sur
    # l'autre. Rang : ordre global sur la position dans l'échelle du segment (0 = moins bon, 1 = meilleur).
    score = self.segment_scores(df)
    df["etoiles"] = self.stars_from_scores(score)
    order = pd.DataFrame({"s": score, "p": pd.to_numeric(df["price"], errors="coerce")}, index=df.index)
    ranked = order.sort_values(["s", "p"], ascending=[False, True], na_position="last").index
    df["rang"] = pd.Series(range(1, len(df) + 1), index=ranked)

    present = [c for c in COLUMNS if c.key in df.columns]
    export_df = df[[c.key for c in present]].rename(columns={c.key: c.title for c in present})

    Path(self.output_filename).parent.mkdir(parents=True, exist_ok=True)
    excel_path = f"{self.output_filename}.xlsx"
    csv_path = f"{self.output_filename}.csv"
    export_df.to_csv(csv_path, index=False, encoding="utf-8-sig")

    review_levels = list(df["revue_niveau"]) if "revue_niveau" in df.columns else []
    self.write_workbook(export_df, excel_path, review_levels)
    # Version publiable (site) : sans prix estimé, indice ni coefficients ; voir public_export.py.
    from public_export import write_public_export
    public_path = write_public_export(self, export_df, review_levels, verbose=verbose)

    if verbose:
      cols_to_show = [
          c
          for c in [
              "Marque",
              "Modèle",
              "Temps perdu (min)",
              "Road trip",
              "Coef. Électrique",
              "Coef. Marque",
              "Coef. Revue IA",
              "Prix Estimé (€)",
              "Prix Demandé (€)",
              "Indice Opportunité",
              "Étoiles",
          ]
          if c in export_df.columns
      ]
      print("\n🏆 --- TOP 10 DES OPPORTUNITÉS ---")
      print(export_df[cols_to_show].head(10).to_string(index=False))
      if "Étoiles" in export_df.columns:
        counts = export_df["Étoiles"].value_counts().sort_index(ascending=False)
        print("⭐ Étoiles : " + " · ".join(f"{int(k)}★ {v}" for k, v in counts.items()))
      print(f"\n💾 Fichier Excel généré : {os.path.abspath(excel_path)}")
      print(f"🌐 Version publiable (sans prix estimé ni indice) : {os.path.abspath(public_path)}")

    return export_df

  def segment_scores(self, df: pd.DataFrame) -> pd.Series:
    """Position de chaque offre dans l'échelle de SON segment : (indice − min) / (max − min) des indices du segment,
    de 0 (moins bonne) à 1 (meilleure). Segments indépendants : la voiture de référence d'un segment (prix, temps
    1000 km, plateforme...) multiplie tous ses indices par une même constante et n'a donc presque plus d'effet.
    Indice absent -> NaN ; tous les indices du segment égaux -> 0,5. Mémorise les bornes dans self.star_bounds."""
    r = pd.to_numeric(df["opportunity_ratio"], errors="coerce")
    score = pd.Series(float("nan"), index=df.index)
    self.star_bounds = {}
    for seg, idx in df.groupby("segment").groups.items():
      rs = r.loc[idx]
      lo, hi = rs.min(), rs.max()
      if pd.isnull(lo):
        continue
      self.star_bounds[str(seg)] = (float(lo), float(hi))
      score.loc[idx] = (rs - lo) / (hi - lo) if hi > lo else rs.where(rs.isna(), 0.5)
    return score

  def stars_from_scores(self, score: pd.Series) -> pd.Series:
    """Étoiles (1 à self.stars) : l'échelle du segment découpée en self.stars parts égales ; le max a self.stars.
    Entier nullable (« 3 » et non « 3.0 » dans le CSV ; vide si pas d'indice)."""
    k = score.apply(lambda x: x if pd.isnull(x) else min(self.stars, int(x * self.stars) + 1))
    return k.astype("Int64")

  def write_workbook(self, export_df: pd.DataFrame, excel_path: str, review_levels: List[Any],
                     public: bool = False) -> None:
    write_workbook(export_df, excel_path, review_levels, self, public=public)


def load_json_robust(path: str) -> Any:
  """Lit un JSON en UTF-8 strict, avec repli cp1252 puis latin-1 (évite 'Citroën' -> 'CitroÃ«n')."""
  raw = Path(path).read_bytes()
  for enc in ("utf-8-sig", "cp1252", "latin-1"):
    try:
      return json.loads(raw.decode(enc))
    except (UnicodeDecodeError, json.JSONDecodeError):
      continue
  raise ValueError(f"Impossible de lire {path} comme JSON")


if __name__ == "__main__":
  import sys
  if paths.RESOLVED_DB.exists():
    try:
      estimator = MarketEstimator()
    except MissingReferenceError as e:
      print(f"❌ {e}")
      sys.exit(2)
    print(f"📂 Chargement du cache {paths.RESOLVED_DB}...")
    raw_data = load_json_robust(str(paths.RESOLVED_DB))
    cars_data = list(raw_data.get("_default", raw_data).values())
    estimator.process_and_export(cars_data, verbose=True)
    print("Références : " + " | ".join(f"{seg} = {b['ref_name']} ({b['real_new_price']:.0f} €)"
                                        for seg, b in sorted(estimator.REFERENCE_BENCHMARKS.items())))
  else:
    print(f"❌ {paths.RESOLVED_DB} introuvable : lancer d'abord le pipeline (batch\\full.bat).")
    sys.exit(1)
