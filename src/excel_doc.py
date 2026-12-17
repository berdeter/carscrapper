"""Onglets de documentation ajoutés au classeur exporté (output/best_ev_opportunities.xlsx).

But : qu'un lecteur qui reçoit seulement le fichier Excel (sans le code) comprenne ce qu'il regarde.
Les valeurs chiffrées (seuils, poids, barèmes, références) sont relues dans l'estimateur et le simulateur
au moment de l'export : la documentation suit automatiquement un changement de paramètre.
Le texte, lui, est écrit à la main : le mettre à jour quand une RÈGLE change (pas seulement une valeur).

Onglets : Lisez-moi, Colonnes, Méthode prix, Road trip, Revue IA ; plus une info-bulle (commentaire)
sur chaque en-tête de colonne de l'onglet d'analyse.
Version publique (public=True, classeur envoyé au site par public_export.py) : le site ne montre que des étoiles, donc
la documentation n'explique AUCUN calcul de prix : onglet « Méthode » (au lieu de « Méthode prix ») = liste qualitative
des critères, présentés comme des choix de l'auteur ; ni formule, ni coefficient, ni pondération, ni voiture de
référence (pour les étoiles, calculées segment par segment, elle n'a presque plus d'effet).
"""
import inspect
import json
import math
from datetime import date
from typing import Any, Dict, List, Optional, Sequence

from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import paths

# ----------------------------------------------------------------------------------------------------
# Description des colonnes : (groupe, signification, unité / format, origine de la donnée)
# ----------------------------------------------------------------------------------------------------
COLUMNS: Dict[str, tuple] = {
    "Marque": ("Identification", "Marque du véhicule (nom du catalogue).", "Texte", "Annonce, rapprochée du catalogue"),
    "Modèle": ("Identification", "Modèle reconnu dans le catalogue models.json.", "Texte", "Annonce, rapprochée du catalogue"),
    "Variante": ("Identification",
                 "Version technique retenue (batterie, puissance, année). « ? N possibles, pire cas : … » : l'annonce "
                 "ne permet pas de trancher entre N variantes ; la voiture est valorisée avec la moins favorable.",
                 "Texte", "Résolution automatique (règles déterministes)"),
    "Seg.": ("Identification", "Segment : A = petite citadine, B = polyvalente. Chaque segment a sa propre voiture de référence.",
             "A / B", "Catalogue"),
    "Année": ("Annonce", "Année de première immatriculation (supposée au milieu de l'année pour le calcul de l'âge).",
              "Année", "Annonce"),
    "Kilométrage": ("Annonce", "Kilométrage affiché.", "km", "Annonce"),
    "SoH (%)": ("Annonce", "State of Health : capacité restante de la batterie par rapport au neuf, si l'annonce la donne.",
                "%", "Annonce (souvent absent)"),
    "Batterie (kWh)": ("Technique", "Capacité UTILE de la batterie de la variante.", "kWh", "Catalogue (sinon annonce)"),
    "WLTP (km)": ("Technique", "Autonomie homologuée WLTP (cycle mixte, optimiste sur autoroute).", "km", "Catalogue (sinon annonce)"),
    "Charge DC (kW)": ("Technique", "Puissance maximale de recharge rapide en courant continu.", "kW", "Catalogue"),
    "Temps 1000km (min)": ("Road trip", "Durée totale simulée d'un trajet de 1 000 km, pauses et recharges comprises "
                           "(voir onglet Road trip).", "minutes", "Simulation"),
    "Temps perdu (min)": ("Road trip", "Minutes de plus qu'une voiture thermique sur le même trajet, au même rythme.",
                          "minutes", "Simulation"),
    "Autonomie autoroute (km)": ("Road trip", "Distance parcourable sur autoroute, batterie pleine jusqu'à la réserve.",
                                 "km", "Simulation"),
    "Road trip": ("Road trip", "Verdict sur le trajet de 1 000 km (OK, Long, Très long, Rédhibitoire, Impossible, Inconnu). "
                  "Un « ? » signale une variante incertaine dont la meilleure version possible passe.", "Statut", "Calcul"),
    "Confiance Marque": ("Valorisation", "Score de la marque sur 100 (fiabilité, maturité électrique, réseau en Belgique, "
                         "géopolitique).", "/100", "classification_marques_belgique-v3.json"),
    "Prix Neuf Réf. (€)": ("Valorisation", "Prix neuf réellement payé pour la voiture de référence du segment (point de départ du calcul).",
                           "€", "Choix de l'utilisateur"),
    "Coef. Électrique": ("Valorisation", "Pénalité ou bonus selon le temps du trajet 1000 km comparé à la référence.",
                         "Multiplicateur", "Calcul"),
    "Coef. Âge/Km": ("Valorisation", "Valeur restante après la décote d'âge et l'ajustement kilométrique.", "Multiplicateur", "Calcul"),
    "Coef. Marque": ("Valorisation", "Écart de score de marque avec la marque de la référence.", "Multiplicateur", "Calcul"),
    "Plateforme": ("Valorisation", "Type de plateforme : dédiée à l'électrique, multi-énergie ou thermique convertie ; "
                   "« air passif » = batterie sans refroidissement actif ; « (?) » = donnée peu sûre.", "Texte", "Catalogue"),
    "Coef. Plateforme": ("Valorisation", "Qualité de la plateforme comparée à celle de la référence.", "Multiplicateur", "Calcul"),
    "Coef. SoH": ("Valorisation", "SoH déclaré comparé au SoH normal pour l'âge (1,000 si SoH inconnu).", "Multiplicateur", "Calcul"),
    "Équipement hiver": ("Valorisation", "Équipements d'hiver crédités (de série et vérifiés) : PAC = pompe à chaleur, précond. = "
                         "préconditionnement batterie, NMC = chimie de batterie, sièges / volant / pare-brise chauffants, "
                         "préclim. = préclimatisation à distance. « — » = rien de crédité.", "Texte", "Catalogue"),
    "Coef. Hiver": ("Valorisation", "Petit bonus pour l'équipement d'hiver (jamais un malus).", "Multiplicateur", "Calcul"),
    "Confiance revue IA": ("Revue IA", "Note de l'annonce tirée de la revue IA, de −1 (très mauvaise : accident, réparation douteuse, "
                           "vente sans garantie…) à +1 (très bonne : garanties, équipements très valorisants) ; 0 = neutre. "
                           "Calculée sans IA à partir des seuls points dont la citation a été retrouvée dans l'annonce. "
                           "Vide = offre pas encore revue.", "−1 à +1", "Revue IA"),
    "Coef. Revue IA": ("Valorisation", "Ajustement du prix selon la note de confiance de la revue IA (1,000 sans revue).",
                       "Multiplicateur", "Calcul"),
    "Prix Estimé (€)": ("Résultat", "Ce que la voiture « vaut » pour vous, comparée à la référence neuve : prix neuf de la "
                        "référence × tous les coefficients.", "€", "Calcul"),
    "Prix Demandé (€)": ("Résultat", "Prix affiché sur l'annonce.", "€", "Annonce"),
    "Indice Opportunité": ("Résultat", "Prix estimé ÷ prix demandé. ≥ 1 : l'occasion vaut son prix ; < 1 : mieux vaut acheter la "
                           "référence neuve. Le tableau est trié sur cette colonne.", "Ratio", "Calcul"),
    "Indice si meilleure variante": ("Résultat", "Variante incertaine seulement : indice si la voiture est en fait la variante la plus "
                                     "favorable possible (potentiel, à vérifier auprès du vendeur).", "Ratio", "Calcul"),
    "Étoiles": ("Résultat", "Classement de l'offre de 1 (moins bonnes offres de son segment) à 5 (meilleures), d'après l'indice "
                "d'opportunité : dans CHAQUE segment, l'écart entre le plus bas et le plus haut indice est découpé en 5 parts "
                "égales. Relatif au tableau du jour : ce n'est pas une note absolue ; 5 étoiles en A et en B ne se comparent pas.",
                "Entier 1 à 5", "Calcul"),
    "Rang": ("Résultat", "Ordre de tri (1 = meilleure) : les offres sont rangées selon leur position dans l'échelle de leur "
             "propre segment, à égalité la moins chère d'abord. A et B s'y intercalent sans se pénaliser.", "Entier", "Calcul"),
    "Fiabilité": ("Résultat", "Confiance dans l'estimation : nombre d'informations connues parmi variante exacte, SoH et kilométrage.",
                  "Haute / Moyenne / Faible / Aucune", "Calcul"),
    "Revue IA": ("Revue IA", "Résultat de la lecture de l'annonce par une IA locale : ➖ points négatifs, ➕ positifs, ❓ à vérifier, "
                 "et date de la revue. Vide = pas encore revue. Voir aussi « Confiance revue IA ».", "Compteurs + date", "Revue IA"),
    "Revue IA : points clés": ("Revue IA", "Résumé des points notables relevés dans l'annonce (tronqué ; le détail est dans le rapport).",
                               "Texte", "Revue IA"),
    "Rapport revue": ("Revue IA", "Lien vers le rapport complet de la revue (fichier .md dans le dossier reviews à côté du classeur).",
                      "Lien", "Revue IA"),
    "Source": ("Annonce", "Site d'où provient l'annonce.", "Texte", "Collecte"),
    "Lien Annonce": ("Annonce", "Lien vers l'annonce en ligne (elle peut avoir disparu depuis la date du classeur).", "Lien", "Collecte"),
}

# Version publique : définitions qui ne parlent ni de prix estimé, ni d'indice, ni de coefficient.
PUBLIC_COLUMNS: Dict[str, tuple] = {
    "Variante": ("Identification",
                 "Version technique retenue (batterie, puissance, année). « ? N possibles, pire cas : … » : l'annonce "
                 "ne permet pas de trancher entre N variantes ; l'offre est classée avec la moins favorable.",
                 "Texte", "Résolution automatique (règles déterministes)"),
    "Seg.": ("Identification", "Segment : A = petite citadine, B = polyvalente.", "A / B", "Catalogue"),
    "Année": ("Annonce", "Année de première immatriculation.", "Année", "Annonce"),
    "Confiance Marque": ("Critères", "Score de la marque sur 100 (fiabilité, maturité électrique, réseau en Belgique, "
                         "origine géopolitique), selon l'appréciation de l'auteur.", "/100", "Choix de l'auteur"),
    "Plateforme": ("Critères", "Plateforme conçue pour l'électrique, partagée avec le thermique ou convertie ; « air passif » = "
                   "batterie sans refroidissement actif ; « (?) » = donnée peu sûre.", "Texte", "Catalogue"),
    "Équipement hiver": ("Critères", "Équipements d'hiver de série et vérifiés : PAC = pompe à chaleur, précond. = "
                         "préconditionnement batterie, NMC = chimie de batterie, sièges / volant / pare-brise chauffants, "
                         "préclim. = préclimatisation à distance. « — » = rien de vérifié.", "Texte", "Catalogue"),
    "Confiance revue IA": ("Revue IA", "Appréciation de l'annonce tirée de la revue IA, de −1 (préoccupante : accident, "
                           "réparation douteuse, vente sans garantie…) à +1 (rassurante : garanties, équipements valorisants) ; "
                           "0 = neutre. Vide = offre pas encore revue.", "−1 à +1", "Revue IA"),
    "Étoiles": ("Résultat", "Classement de l'offre de 1 (moins bien placées) à 5 (mieux placées) parmi les offres de SON segment "
                "collectées le même jour, selon les critères décrits dans l'onglet Méthode. Ce n'est ni une cote ni une "
                "estimation de valeur ; 5 étoiles en A et 5 étoiles en B ne se comparent pas.", "Entier 1 à 5", "Calcul"),
    "Rang": ("Résultat", "Ordre de tri (1 = meilleure) : position de l'offre dans le classement de son segment ; les segments A "
             "et B s'intercalent sans se pénaliser.", "Entier", "Calcul"),
    "Fiabilité": ("Résultat", "Complétude des données qui fondent le classement : variante exacte, SoH et kilométrage connus ou non.",
                  "Haute / Moyenne / Faible / Aucune", "Calcul"),
}

# ----------------------------------------------------------------------------------------------------
# Mise en forme
# ----------------------------------------------------------------------------------------------------
BLUE = "1F4E78"
TITLE_FONT = Font(name="Calibri", size=16, bold=True, color=BLUE)
H2_FONT = Font(name="Calibri", size=12, bold=True, color=BLUE)
TEXT_FONT = Font(name="Calibri", size=11)
BOLD_FONT = Font(name="Calibri", size=11, bold=True)
NOTE_FONT = Font(name="Calibri", size=10, italic=True, color="595959")
HEAD_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
HEAD_FILL = PatternFill(start_color=BLUE, end_color=BLUE, fill_type="solid")
ZEBRA_FILL = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid")
H2_BORDER = Border(bottom=Side(style="medium", color=BLUE))
CELL_BORDER = Border(*(Side(style="thin", color="D9D9D9"),) * 4)
WRAP = Alignment(wrap_text=True, vertical="top")
DOC_TAB_COLOR = "8EA9DB"
WINTER_NAMES = {
    "pompe_a_chaleur": "Pompe à chaleur", "preconditionnement_batterie": "Préconditionnement de la batterie",
    "chimie_batterie": "Chimie de batterie NMC", "sieges_chauffants": "Sièges chauffants", "volant_chauffant": "Volant chauffant",
    "pare_brise_chauffant": "Pare-brise chauffant", "preclimatisation_distance": "Préclimatisation à distance",
}


def fr(x: Any, decimals: int = 2) -> str:
  """Nombre au format belge : 0,65 ; 31 495 ; « — » si absent."""
  if x is None or (isinstance(x, float) and math.isnan(x)):
    return "—"
  if isinstance(x, (int, float)) and float(x).is_integer() and decimals == 0:
    return f"{int(x):,}".replace(",", " ")
  s = f"{float(x):,.{decimals}f}".replace(",", " ").replace(".", ",")
  return s


def hm(hours: float) -> str:
  """12.0 -> « 12 h », 14.5 -> « 14 h 30 »."""
  h, m = int(hours), round((hours - int(hours)) * 60)
  return f"{h} h {m:02d}" if m else f"{h} h"


def pct(x: float, decimals: int = 0) -> str:
  return f"{fr(x * 100, decimals)} %"


class DocSheet:
  """Petit générateur de page : titre, sections, paragraphes et tableaux, sur des colonnes de largeur fixe."""

  def __new__(cls, wb, title: str, widths: Sequence[float]):
    if isinstance(wb, DocCollector):   # sortie Markdown pour l'envoi JSON au site
      return MdSheet(wb, title)
    return super().__new__(cls)

  def __init__(self, wb, title: str, widths: Sequence[float]):
    self.ws = wb.create_sheet(title)
    self.ws.sheet_properties.tabColor = DOC_TAB_COLOR
    self.ws.sheet_view.showGridLines = False
    self.widths = list(widths)
    self.ncols = len(widths)
    for i, w in enumerate(widths, 1):
      self.ws.column_dimensions[get_column_letter(i)].width = w
    self.row = 1

  def _height(self, text: str, width_chars: float, font_size: int = 11) -> float:
    """Hauteur de ligne estimée (Excel n'ajuste pas seul la hauteur des cellules fusionnées)."""
    per_line = max(10.0, width_chars * 1.1)
    lines = sum(max(1, math.ceil(len(part) / per_line)) for part in str(text).split("\n"))
    return max(15.0, lines * (font_size + 4.0))

  def _merged(self, text: str, font: Font, height_font: int = 11, first_col: int = 1) -> None:
    ws = self.ws
    cell = ws.cell(row=self.row, column=first_col, value=text)
    cell.font = font
    cell.alignment = WRAP
    if self.ncols > first_col:
      ws.merge_cells(start_row=self.row, start_column=first_col, end_row=self.row, end_column=self.ncols)
    ws.row_dimensions[self.row].height = self._height(text, sum(self.widths[first_col - 1:]), height_font)
    self.row += 1

  def title(self, text: str, subtitle: Optional[str] = None) -> "DocSheet":
    c = self.ws.cell(row=self.row, column=1, value=text)
    c.font = TITLE_FONT
    self.ws.row_dimensions[self.row].height = 26
    self.row += 1
    if subtitle:
      self._merged(subtitle, NOTE_FONT, 10)
    self.row += 1
    return self

  def h2(self, text: str) -> "DocSheet":
    self.row += 1
    for col in range(1, self.ncols + 1):
      self.ws.cell(row=self.row, column=col).border = H2_BORDER
    c = self.ws.cell(row=self.row, column=1, value=text)
    c.font = H2_FONT
    self.ws.row_dimensions[self.row].height = 20
    self.row += 1
    return self

  def p(self, text: str, font: Font = TEXT_FONT) -> "DocSheet":
    self._merged(text, font)
    return self

  def note(self, text: str) -> "DocSheet":
    self._merged(text, NOTE_FONT, 10)
    return self

  def bullets(self, items: Sequence[str]) -> "DocSheet":
    for it in items:
      self._merged(f"•  {it}", TEXT_FONT)
    return self

  def kv(self, rows: Sequence[Sequence[Any]]) -> "DocSheet":
    """Libellé en gras dans la 1re colonne, texte fusionné sur les suivantes."""
    for label, text in rows:
      c = self.ws.cell(row=self.row, column=1, value=label)
      c.font = BOLD_FONT
      c.alignment = WRAP
      self._merged(str(text), TEXT_FONT, first_col=2)
    return self

  def table(self, headers: Sequence[str], rows: Sequence[Sequence[Any]],
            fills: Optional[Sequence[Optional[tuple]]] = None, fill_col: int = 0) -> "DocSheet":
    """Tableau sur les premières colonnes ; `fills[i]` = (fond, texte) appliqué à la colonne `fill_col` de la ligne i."""
    ws = self.ws
    for j, h in enumerate(headers, 1):
      c = ws.cell(row=self.row, column=j, value=h)
      c.font, c.fill, c.border = HEAD_FONT, HEAD_FILL, CELL_BORDER
      c.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[self.row].height = 20
    self.row += 1
    for i, r in enumerate(rows):
      height = 15.0
      for j, v in enumerate(r, 1):
        c = ws.cell(row=self.row, column=j, value=v)
        c.font, c.border, c.alignment = TEXT_FONT, CELL_BORDER, WRAP
        if i % 2:
          c.fill = ZEBRA_FILL
        if j <= len(self.widths):
          height = max(height, self._height(str(v if v is not None else ""), self.widths[j - 1]))
      if fills and i < len(fills) and fills[i]:
        bg, fg = fills[i]
        c = ws.cell(row=self.row, column=fill_col + 1)
        c.fill = PatternFill(start_color=bg, end_color=bg, fill_type="solid")
        c.font = Font(name="Calibri", size=11, bold=True, color=fg)
      ws.row_dimensions[self.row].height = height
      self.row += 1
    return self

  def gap(self) -> "DocSheet":
    self.row += 1
    return self


def _md_cell(v: Any) -> str:
  return str(v if v is not None else "").replace("|", "/").replace("\n", " ; ").strip()


class DocCollector:
  """Remplace le classeur openpyxl : récupère chaque page de documentation en Markdown (id, titre, texte)."""

  def __init__(self):
    self.pages: List[Dict[str, str]] = []


class MdSheet:
  """Même interface que DocSheet, mais produit du Markdown (aucun HTML brut, aucun style)."""
  IDS = {"Lisez-moi": "lisez-moi", "Colonnes": "colonnes", "Méthode": "methode", "Road trip": "road-trip",
         "Revue IA": "revue-ia"}

  def __init__(self, collector: DocCollector, title: str):
    self.collector, self.page_title, self.lines = collector, title, []
    collector.pages.append({"id": self.IDS.get(title, title.lower().replace(" ", "-")), "title": title, "markdown": ""})

  def _flush(self) -> "MdSheet":
    self.collector.pages[-1]["markdown"] = "\n".join(self.lines).strip() + "\n"
    return self

  def _add(self, *lines: str) -> "MdSheet":
    self.lines.extend(lines)
    return self._flush()

  def title(self, text: str, subtitle: Optional[str] = None) -> "MdSheet":
    self._add(f"# {text}", "")
    return self._add(f"*{subtitle}*", "") if subtitle else self

  def h2(self, text: str) -> "MdSheet":
    return self._add("", f"## {text}", "")

  def p(self, text: str, font: Any = None) -> "MdSheet":
    return self._add(str(text), "")

  def note(self, text: str) -> "MdSheet":
    return self._add(f"> {text}", "")

  def bullets(self, items: Sequence[str]) -> "MdSheet":
    return self._add(*[f"- {it}" for it in items], "")

  def kv(self, rows: Sequence[Sequence[Any]]) -> "MdSheet":
    return self._add(*[f"- **{label}** : {text}" for label, text in rows], "")

  def table(self, headers: Sequence[str], rows: Sequence[Sequence[Any]], fills: Any = None, fill_col: int = 0) -> "MdSheet":
    self._add("| " + " | ".join(_md_cell(h) for h in headers) + " |", "|" + " --- |" * len(headers))
    return self._add(*["| " + " | ".join(_md_cell(v) for v in r) + " |" for r in rows], "")

  def gap(self) -> "MdSheet":
    return self._add("")


# ----------------------------------------------------------------------------------------------------
# Lecture des paramètres réels
# ----------------------------------------------------------------------------------------------------
def _sim_defaults() -> Dict[str, Any]:
  """Paramètres par défaut du simulateur de road trip (ceux utilisés pour models.json)."""
  try:
    import algorithme_simulation_humaine as sim
  except Exception:  # noqa: BLE001 - la doc ne doit jamais empêcher l'export
    return {}
  params = {k: p.default for k, p in inspect.signature(sim.SimulateurRoadTripHumain.__init__).parameters.items()
            if p.default is not inspect.Parameter.empty}
  params["VERSION"] = getattr(sim, "VERSION", "?")
  return params


def _brand_metadata() -> Dict[str, Any]:
  try:
    with paths.BRANDS.open("r", encoding="utf-8") as f:
      return json.load(f).get("metadata", {})
  except Exception:  # noqa: BLE001
    return {}


def _brand_min_score() -> Optional[float]:
  try:
    from brandfilter import BrandFilter
    return inspect.signature(BrandFilter.__init__).parameters["min_score"].default
  except Exception:  # noqa: BLE001
    return None


# ----------------------------------------------------------------------------------------------------
# Onglets
# ----------------------------------------------------------------------------------------------------
def _star_rows(est, public: bool) -> List[List[str]]:
  """Lignes du tableau des étoiles ; bornes chiffrées seulement dans la version complète."""
  bounds = getattr(est, "star_bounds", None) or {}
  n = est.stars
  rows = []
  for k in range(n, 0, -1):
    label = "★" * k + "☆" * (n - k)
    if k == n:
      meaning = "Meilleures offres du segment."
    elif k == 1:
      meaning = "Offres les moins intéressantes du segment."
    else:
      meaning = f"{k}e part sur {n} de l'échelle du segment."
    if bounds and not public:
      parts = []
      for seg, (lo, hi) in sorted(bounds.items()):
        a, b = lo + (hi - lo) * (k - 1) / n, lo + (hi - lo) * k / n
        parts.append(f"{seg} : {fr(a)} à {fr(b)}")
      meaning += " Indice " + " ; ".join(parts) + (" (inclus)." if k == n else ".")
    rows.append([label, meaning])
  return rows


def _sheet_readme(wb, est, export_df, data_sheet: str, public: bool = False) -> None:
  d = DocSheet(wb, "Lisez-moi", [30, 34, 22, 22, 46])
  today = date.today().strftime("%d/%m/%Y")
  d.title("Comment lire ce classeur",
          f"Généré le {today} par carscrapper (outil libre d'aide au choix d'une voiture électrique d'occasion en Belgique). "
          f"Les annonces sont une photographie à cette date : prix et disponibilité ont pu changer depuis.")

  d.h2("En une phrase")
  if public:
    d.p("Chaque annonce de voiture électrique d'occasion reçoit de 1 à 5 étoiles selon des critères choisis par l'auteur de "
        "l'outil pour son propre usage : praticité sur long trajet, âge et kilométrage, marque, plateforme, état de la batterie, "
        "équipement d'hiver, contenu de l'annonce, le tout rapporté au prix demandé. Les étoiles situent les offres les unes par "
        "rapport aux autres : ce n'est PAS une cote du marché ni une estimation de valeur.")
  else:
    d.p("Chaque annonce de voiture électrique d'occasion est comparée à une voiture NEUVE de référence du même segment : "
        "l'outil estime combien l'occasion vaut pour vous en tenant compte de ce qu'elle fait moins bien (ou mieux) que la neuve, "
        "puis compare cette valeur au prix demandé. Ce n'est PAS une cote du marché de l'occasion.")
  if not public:
    _reference_table(d, est)

  _readme_body(d, est, data_sheet, public)


def _reference_table(d, est) -> None:
  d.h2("Les voitures de référence")
  rows = []
  for seg, b in sorted(est.REFERENCE_BENCHMARKS.items()):
    rows.append([seg, b["ref_name"], f"{fr(b['real_new_price'], 0)} €",
                 f"{fr(b['ref_sim_min'], 0)} min", f"Score marque {fr(b['ref_feeling'], 1)}/100"])
  d.table(["Segment", "Voiture neuve de référence", "Prix neuf payé", "Trajet 1000 km", "Remarque"], rows)
  d.note("Le prix neuf est celui que l'utilisateur paierait réellement (remises déduites). Changer de référence change tous les indices. "
         "Pour les étoiles, la référence ne joue presque plus : dans un segment, elle multiplie toutes les offres par le même "
         "facteur, et chaque segment a sa propre échelle d'étoiles : elle ne change pratiquement pas l'ordre.")


def _readme_body(d, est, data_sheet: str, public: bool) -> None:
  d.h2("Lire le résultat en 30 secondes")
  if public:
    d.kv([
        ("Étoiles", "De 1 à 5 : position de l'offre parmi celles de son segment (A ou B, classés séparément). C'est LA "
                    "colonne à regarder ; le tableau est trié sur le rang, meilleures offres en haut."),
        ("Road trip", "L'occasion permet-elle un long trajet (1 000 km) sans trop de temps perdu par rapport à une thermique ?"),
        ("Fiabilité", "Le classement repose-t-il sur des données complètes (variante exacte, SoH, kilométrage) ?"),
        ("Revue IA", "Ce que dit le texte de l'annonce et que les données chiffrées ignorent (accident, options, garantie…)."),
    ])
    d.gap()
    d.table(["Étoiles", "Signification"], _star_rows(est, public=True))
    d.note("Les étoiles sont relatives au tableau du jour et au segment : 5 étoiles signifie « parmi les meilleures offres "
           "collectées dans ce segment », "
           "pas « bonne affaire garantie ». Aucun prix de revente ni estimation de valeur n'est publié.")
  else:
    d.kv([
        ("Indice Opportunité", "Prix estimé ÷ prix demandé. C'est LA colonne à regarder ; le tableau est trié dessus, meilleures offres en haut."),
        ("Étoiles", "Indice ramené à une échelle de 1 à 5, segment par segment : seule information de classement publiée sur le site."),
        ("Road trip", "L'occasion permet-elle un long trajet (1 000 km) sans trop de temps perdu par rapport à une thermique ?"),
        ("Fiabilité", "L'estimation repose-t-elle sur des données complètes (variante exacte, SoH, kilométrage) ?"),
        ("Revue IA", "Ce que dit le texte de l'annonce et que les données chiffrées ignorent (accident, options, garantie…) ; "
                     "sa note de confiance ajuste légèrement le prix estimé."),
    ])
    d.gap()
    d.table(["Indice Opportunité", "Signification"], [
        ["≥ 1,00", "L'occasion vaut au moins son prix comparée à la neuve : à considérer."],
        ["0,90 à 0,99", "Un peu chère : à négocier."],
        ["< 0,90", "Trop chère : à ce prix, la voiture neuve de référence est un meilleur choix."],
    ], fills=[("C6EFCE", "006100"), ("FFEB9C", "9C6500"), ("FFC7CE", "9C0006")])
    d.gap()
    d.table(["Étoiles", "Signification"], _star_rows(est, public=False))
    d.note("Les étoiles découpent en parts égales, dans chaque segment, l'écart entre le plus bas et le plus haut indice : une "
           "seule offre extrême suffit à décaler l'échelle de son segment. Le site ne reçoit ni prix estimé, ni indice, ni coefficients.")
  d.gap()
  d.table(["Road trip", "Signification"], [
      ["OK", f"Moins de {fr(est.roadtrip_ok_lost_min, 0)} min perdues sur 1 000 km."],
      ["Long", f"De {fr(est.roadtrip_ok_lost_min, 0)} à {fr(est.roadtrip_long_lost_min, 0)} min perdues."],
      ["Très long", f"De {fr(est.roadtrip_long_lost_min, 0)} à {fr(est.roadtrip_max_lost_min, 0)} min perdues."],
      ["Rédhibitoire", f"Plus de {fr(est.roadtrip_max_lost_min, 0)} min perdues."],
      ["Impossible", f"Trajet irréalisable, ou autonomie autoroute < {fr(est.roadtrip_min_range_km, 0)} km."],
      ["Inconnu", "Pas de simulation pour cette variante (et donc " + ("pas d'étoiles)." if public else "pas de prix estimé).")],
  ], fills=[("C6EFCE", "006100"), ("FFEB9C", "9C6500"), ("F8CBAD", "833C0B"), ("FFC7CE", "9C0006"),
            ("FFC7CE", "9C0006"), ("E7E6E6", "595959")])
  gated = "/".join(est.roadtrip_gate_segments) or "aucun"
  d.note(f"« Rédhibitoire » et « Impossible » sont retirés du tableau en segment {gated} ; ailleurs (petites citadines) "
         "ils restent affichés, le road trip y étant seulement indicatif.")
  d.gap()
  last = ("Aucune", "Pas de classement possible (simulation road trip absente)." if public
          else "Pas d'estimation possible (simulation absente).")
  d.table(["Fiabilité", "Signification"], [
      ["Haute", "Variante exacte connue, SoH et kilométrage donnés par l'annonce."],
      ["Moyenne", "Une de ces trois informations manque."],
      ["Faible", "Deux ou trois manquent : " + ("classement" if public else "estimation") + " à prendre avec prudence."],
      list(last),
  ], fills=[("C6EFCE", "006100"), ("FFEB9C", "9C6500"), ("FFC7CE", "9C0006"), ("E7E6E6", "595959")])

  d.h2("Conseils d'utilisation")
  d.bullets([
      f"Onglet « {data_sheet} » : les filtres sont actifs sur l'en-tête (flèches) ; s'en servir pour ne garder qu'un segment, "
      "un statut road trip ou une fiabilité. L'en-tête reste figé au défilement.",
      "Survoler un en-tête de colonne affiche sa définition (petit triangle rouge) ; l'onglet « Colonnes » les reprend toutes.",
      "Une ligne dont la variante commence par « ? » est valorisée au pire cas : demander au vendeur la batterie exacte"
      + (" (la voiture peut mériter plus d'étoiles)." if public else ", puis regarder « Indice si meilleure variante »."),
      "Avant de se déplacer : lire la revue IA si elle existe, ouvrir l'annonce et vérifier Car-Pass, garantie batterie et SoH.",
      "Les liens « Ouvrir » de la colonne Rapport revue ne fonctionnent que si le dossier « reviews » accompagne le classeur.",
  ])

  d.h2("Les autres onglets")
  d.kv([
      ("Colonnes", "Définition, unité et origine de chaque colonne."),
      ("Méthode", "Les critères qui fondent les étoiles, et pourquoi ce sont des choix personnels.")
      if public else ("Méthode prix", "Comment le prix estimé et l'indice sont calculés, coefficient par coefficient, avec un exemple chiffré."),
      ("Road trip", "Hypothèses de la simulation du trajet de 1 000 km."),
      ("Revue IA", "Ce que fait l'analyse complémentaire de l'annonce par IA, et ses limites."),
  ])

  d.h2("Limites à garder en tête")
  d.bullets([
      "Les annonces sont lues automatiquement : une erreur du site (année, kilométrage, batterie) se retrouve dans le "
      + ("classement." if public else "calcul."),
      "Les données techniques viennent d'un catalogue tenu à la main ; certaines valeurs sont marquées « à vérifier ».",
      ("Les critères et leur importance traduisent des préférences personnelles de l'auteur (road trip, marque, hiver) : "
       "ils ne conviennent pas forcément à tout le monde." if public else
       "Les coefficients traduisent des préférences personnelles (importance du road trip, de la marque, de l'hiver) : "
       "ils ne conviennent pas forcément à tout le monde."),
      "L'état réel de la voiture (carrosserie, pneus, entretien, historique) n'est pas évalué, sauf ce que relève la revue IA "
      "dans le texte de l'annonce.",
  ])


def _column_info(col: str, public: bool) -> tuple:
  return (PUBLIC_COLUMNS.get(col) if public else None) or COLUMNS.get(col, ("—", "", "", ""))


def _sheet_columns(wb, export_df, public: bool = False) -> List[str]:
  d = DocSheet(wb, "Colonnes", [28, 16, 70, 20, 30])
  d.title("Définition des colonnes", "Dans l'ordre de l'onglet d'analyse.")
  rows = []
  for col in export_df.columns:
    grp, sig, unit, src = _column_info(col, public)
    rows.append([col, grp, sig, unit, src])
  d.table(["Colonne", "Groupe", "Signification", "Unité / format", "Origine"], rows)
  return list(export_df.columns)


def _example_row(export_df) -> Optional[Dict[str, Any]]:
  if "Prix Estimé (€)" not in export_df.columns:
    return None
  ok = export_df[export_df["Prix Estimé (€)"].notna() & export_df["Prix Demandé (€)"].notna()]
  return None if ok.empty else ok.iloc[0].to_dict()


def _sheet_method(wb, est, export_df, public: bool = False) -> None:
  d = DocSheet(wb, "Méthode prix", [26, 56, 24, 24, 34])
  d.title("Méthode d'estimation du prix et de l'indice",
          "Valeurs relues dans le paramétrage de l'outil au moment de la génération du classeur.")

  d.h2("Formule")
  d.p("Prix estimé = Prix neuf de la référence × Coef. Électrique × Coef. Âge/Km × Coef. Marque × Coef. Plateforme "
      "× Coef. SoH × Coef. Hiver × Coef. Revue IA", BOLD_FONT)
  d.p("Indice Opportunité = Prix estimé ÷ Prix demandé", BOLD_FONT)
  d.p(f"Étoiles = dans chaque segment séparément, l'écart entre le plus bas et le plus haut indice, découpé en {est.stars} "
      f"parts égales (1 étoile pour la part la plus basse, {est.stars} pour la plus haute).", BOLD_FONT)
  if public:
    d.note("Cette version du classeur ne contient ni le prix estimé, ni l'indice, ni les coefficients de chaque offre : "
           "seulement les étoiles et le rang qui en découlent.")
  d.p("Chaque coefficient vaut 1 quand l'occasion est équivalente à la référence neuve sur ce critère, moins de 1 quand elle "
      "fait moins bien, plus de 1 quand elle fait mieux. Ils se multiplient : deux coefficients de 0,90 donnent 0,81.")

  d.h2("Les coefficients")
  min_score = _brand_min_score()
  pf = est.platform_factors
  d.table(["Coefficient", "Calcul", "Paramètres actuels", "Si donnée absente", "Commentaire"], [
      ["Coef. Électrique",
       "(temps 1000 km de la référence ÷ temps 1000 km de la voiture) ^ exposant",
       f"exposant {fr(est.ev_exponent)} ; trajet irréalisable compté {fr(est.impossible_sim_min, 0)} min",
       "pas d'estimation", "Mesure la praticité sur long trajet ; l'exposant < 1 atténue l'écart de temps."],
      ["Coef. Âge/Km",
       "1 − (décote d'âge + ajustement km), décote totale plafonnée",
       f"plafond {pct(0.90)} ; norme 15 000 km/an",
       "âge : 1 an ; km : 15 000 km/an", "Barème détaillé ci-dessous."],
      ["Coef. Marque",
       "1 + (score marque − score de la marque de la référence) ÷ 100",
       f"marques sous {fr(min_score, 0)}/100 exclues d'office" if min_score else "",
       "score de la référence (coef. 1)", "Score expliqué ci-dessous."],
      ["Coef. Plateforme",
       "qualité de la plateforme de la voiture ÷ qualité de celle de la référence",
       f"dédiée {fr(pf.get('dediee'))} ; multi-énergie {fr(pf.get('multi_energie'))} ; convertie {fr(pf.get('convertie'))} ; "
       f"× {fr(est.passive_cooling_factor)} si batterie refroidie par air passif",
       "1", "Une plateforme dédiée gère mieux l'implantation et le refroidissement de la batterie."],
      ["Coef. SoH",
       "SoH déclaré ÷ SoH attendu pour l'âge, plafonné",
       f"attendu = max({fr(est.soh_expected_floor, 0)} %, 100 % − {fr(est.soh_loss_per_year, 0)} % × âge) ; "
       f"plafond {fr(est.soh_factor_max)}",
       "1", "L'usure normale est déjà dans la décote d'âge : seul l'écart à la normale compte."],
      ["Coef. Hiver",
       "1 + bonus max × score hiver (0 à 1)",
       f"bonus max {pct(est.winter_max_bonus)}",
       "1", "Bonus seul, jamais un malus ; non relatif à la référence. Poids ci-dessous."],
      ["Coef. Revue IA",
       "1 + ajustement max × note de confiance de l'annonce (−1 à +1)",
       f"ajustement max {pct(est.ai_max_adjust)}",
       "1 (offre pas encore revue)", "Note tirée des points de la revue IA dont la citation est vérifiée. Détail ci-dessous."],
  ])

  d.h2("Décote d'âge et kilométrage")
  d.p("L'âge est compté en années (décimales) depuis le milieu de l'année d'immatriculation jusqu'à la date du classeur. "
      "Décote : 10 % dès l'immatriculation puis +5 %/an la 1re année, +8 %/an de 1 à 5 ans, +5 %/an au-delà.")
  rows = []
  for age in (0, 0.5, 1, 2, 3, 4, 5, 6, 8, 10):
    dep = est._age_depreciation(age)
    rows.append([fr(age, 1).replace(",0", "") + " an" + ("s" if age >= 2 else ""), pct(dep), fr(1 - dep, 3)])
  d.table(["Âge", "Décote", "Coef. (kilométrage normal)"], rows)
  d.p("Kilométrage : la norme est 15 000 km par an d'âge. Au-delà, −1 % de valeur par tranche de 10 000 km en trop ; "
      "en dessous, +0,5 % par tranche de 10 000 km en moins, bonus limité à 5 %. La décote totale (âge + km) ne dépasse "
      "jamais 90 % : la voiture garde au moins 10 % de la valeur de la référence.")

  d.h2("Score de marque")
  meta = _brand_metadata()
  fg = meta.get("axes", {}).get("feeling_global", {}) if isinstance(meta.get("axes"), dict) else {}
  pond = fg.get("ponderation") or {}
  labels = {"fiabilite": "Fiabilité générale (études tous moteurs)", "maturite_ev": "Maturité électrique (logiciel, appli, recharge ; étude USCALE)",
            "reseau_belgique": "Densité du réseau après-vente en Belgique", "geopolitique": "Origine géopolitique (UE et alliés favorisés)"}
  if pond:
    names = {"fiabilite": "Fiabilité", "maturite_ev": "Maturité électrique", "reseau_belgique": "Réseau Belgique",
             "geopolitique": "Géopolitique"}
    d.table(["Critère", "Contenu", "Poids"], [[names.get(k, k), labels.get(k, k), pct(v)] for k, v in pond.items()])
  else:
    d.p("Score sur 100 combinant fiabilité, maturité électrique, réseau en Belgique et géopolitique.")
  if fg.get("echelle_verdict"):
    d.note(f"Échelle : {fg['echelle_verdict']}.")
  d.note("Exemple : référence d'une marque à 80, voiture d'une marque à 70 → Coef. Marque = 1 + (70 − 80) / 100 = 0,90.")

  d.h2("Équipement d'hiver")
  d.p("Seuls comptent les équipements DE SÉRIE sur la variante (et la chimie de batterie NMC), avec une source jugée fiable. "
      "Une option, un équipement « selon finition » ou inconnu ne rapporte rien : l'annonce ne permet pas de le vérifier.")
  d.table(["Élément", "Poids dans le score hiver", "Bonus maximal"],
          [[WINTER_NAMES.get(k, k) + f" (« {est.WINTER_LABELS.get(k, k)} »)", pct(w), pct(w * est.winter_max_bonus, 1)]
           for k, w in est.winter_weights.items()])

  d.h2("Note de confiance de la revue IA")
  try:
    import review_store as rs
    d.p("Chaque point retenu par la revue IA (citation retrouvée dans l'annonce) reçoit un poids = sens × impact × certitude ; "
        "la note est la tangente hyperbolique de la somme, donc toujours entre −1 et +1, et de moins en moins sensible aux "
        "points supplémentaires. Les points écartés (citation introuvable) ne comptent pas. Calcul sans IA, reproductible. "
        "Les atouts fiscaux (« TVA déductible », utile seulement à un professionnel) sont ignorés ; les points fiscaux "
        "négatifs (prix hors TVA…) comptent.")
    d.table(["Facteur", "Valeurs"], [
        ["Sens", " ; ".join(f"{k.replace('_', ' ')} {fr(v, 2)}" for k, v in rs.CONF_SENS.items())],
        ["Impact", " ; ".join(f"{k} {fr(v, 2)}" for k, v in rs.CONF_IMPACT.items())],
        ["Certitude", " ; ".join(f"{k} {fr(v, 2)}" for k, v in rs.CONF_CERTITUDE.items())],
    ])
    d.note(f"Repères : un point négatif fort et certain (accident déclaré) donne −0,91, soit "
           f"{pct(-0.91 * est.ai_max_adjust, 1)} sur le prix ; un point positif fort et certain +0,76 "
           f"({pct(0.76 * est.ai_max_adjust, 1)}) ; cinq détails de confort +0,24 ({pct(0.24 * est.ai_max_adjust, 1)}).")
  except Exception:  # noqa: BLE001
    pass

  d.h2("Variante incertaine")
  d.p("Quand l'annonce ne permet pas de distinguer plusieurs variantes (ex. deux tailles de batterie), la voiture est valorisée "
      "avec la variante la MOINS favorable (trajet 1000 km le plus long). La colonne « Indice si meilleure variante » donne "
      "l'indice si c'était la plus favorable. Pour le road trip, la voiture n'est exclue que si même la meilleure variante "
      "l'est ; sinon le statut s'affiche avec un « ? ».")

  ex = None if public else _example_row(export_df)
  if ex:
    d.h2("Exemple chiffré (première ligne du tableau)")
    d.p(f"{ex.get('Marque', '')} {ex.get('Modèle', '')} — {ex.get('Variante') or ''} ({ex.get('Année') and int(ex['Année']) or '?'}, "
        f"{fr(ex.get('Kilométrage'), 0)} km)", BOLD_FONT)
    steps, total = [], float(ex["Prix Neuf Réf. (€)"])
    steps.append(["Prix neuf de la référence", "", f"{fr(total, 0)} €"])
    for col in ("Coef. Électrique", "Coef. Âge/Km", "Coef. Marque", "Coef. Plateforme", "Coef. SoH", "Coef. Hiver",
                "Coef. Revue IA"):
      v = ex.get(col)
      if v is None or (isinstance(v, float) and math.isnan(v)):
        continue
      total *= float(v)
      steps.append([f"× {col}", fr(v, 3), f"{fr(total, 0)} €"])
    steps.append(["= Prix estimé", "", f"{fr(ex['Prix Estimé (€)'], 0)} €"])
    steps.append(["÷ Prix demandé", "", f"{fr(ex['Prix Demandé (€)'], 0)} €"])
    steps.append(["= Indice Opportunité", "", fr(ex.get("Indice Opportunité"), 2)])
    d.table(["Étape", "Coefficient", "Cumul"], steps)
    d.note("De petits écarts d'arrondi sont possibles : les coefficients sont affichés à 3 décimales.")


def _sheet_method_public(wb, est) -> None:
  """Onglet « Méthode » de la version publique : les critères, sans formule, poids ni chiffre propre à une offre."""
  d = DocSheet(wb, "Méthode", [34, 100])
  d.title("Comment les étoiles sont établies",
          "Un classement personnel : les critères et leur importance sont des choix de l'auteur de l'outil.")

  d.h2("Le principe")
  d.p("Pour chaque annonce, l'outil apprécie ce que la voiture apporte à l'usage visé (petits trajets rechargés à domicile, "
      "un format facile à garer, deux grands voyages par an, l'hiver belge), puis le rapporte au prix demandé. Les offres "
      "sont ensuite rangées, segment par segment, de la mieux placée à la moins bien placée, et l'écart entre la première et "
      f"la dernière de chaque segment est découpé en {est.stars} parts égales : {est.stars} étoiles pour la meilleure part, "
      "1 pour la moins bonne.")
  d.p("Les citadines (segment A) et les polyvalentes (segment B) sont classées séparément, chacune avec sa propre échelle : "
      "5 étoiles en A et 5 étoiles en B ne se comparent pas. Les étoiles comparent donc les offres d'un même segment, "
      "collectées le même jour, entre elles. Elles ne disent pas ce qu'une voiture "
      "vaut, ni si son prix est « bon » dans l'absolu : 5 étoiles signifie « parmi les mieux placées de la liste ».")

  d.h2("Les critères")
  d.kv([
      ("Prix demandé", "Le point de comparaison : à qualités égales, l'offre la moins chère est mieux classée."),
      ("Long trajet", "Temps perdu sur un trajet simulé de 1 000 km par rapport à une thermique (autonomie sur autoroute, "
                      "vitesse de recharge). C'est le critère auquel l'auteur tient le plus. Voir l'onglet Road trip."),
      ("Âge et kilométrage", "Une voiture plus récente et peu roulée est mieux classée ; un kilométrage au-dessus de la "
                             "normale pour l'âge pénalise, un kilométrage faible aide un peu."),
      ("Marque", "Appréciation de la marque : fiabilité, maturité électrique (logiciel, application, recharge), réseau "
                 "après-vente en Belgique, origine géopolitique (colonne Confiance Marque)."),
      ("Plateforme", "Une plateforme conçue pour l'électrique est préférée à une plateforme partagée avec le thermique, "
                     "elle-même préférée à une thermique convertie ; une batterie sans refroidissement actif pénalise."),
      ("État de la batterie", "Quand l'annonce donne le SoH, il est comparé à l'usure normale pour l'âge : une batterie "
                              "en meilleur état que la normale aide, une batterie plus usée pénalise. SoH inconnu : neutre."),
      ("Équipement d'hiver", "Pompe à chaleur, préconditionnement de la batterie, chimie NMC, sièges, volant et pare-brise "
                             "chauffants, préclimatisation : petit avantage, seulement s'ils sont de série et vérifiés ; "
                             "jamais de pénalité."),
      ("Contenu de l'annonce", "Quand l'annonce a été lue par la revue IA : garanties et équipements valorisants aident un peu, "
                               "accident, réparation ou conditions de vente douteuses pénalisent un peu (colonne Confiance revue IA)."),
  ])
  d.note("L'importance relative de ces critères reflète les priorités de l'auteur. Quelqu'un qui ne part jamais en long "
         "voyage, ou qui privilégie une marque, classerait autrement les mêmes annonces.")

  d.h2("Cas particuliers")
  d.bullets([
      "Variante incertaine (l'annonce ne permet pas de choisir entre deux batteries, par exemple) : l'offre est classée avec "
      "la variante la moins favorable. Si le vendeur confirme la meilleure, elle mériterait peut-être plus d'étoiles.",
      "Road trip « Rédhibitoire » ou « Impossible » : ces offres sont retirées du segment B ; en segment A (citadines), "
      "elles restent, le long trajet n'y étant qu'indicatif.",
      "Une offre sans étoiles n'a pas pu être classée (simulation road trip absente pour sa variante).",
  ])

  d.h2("Ce qui n'est pas pris en compte")
  d.bullets([
      "L'état réel de la voiture (carrosserie, pneus, intérieur, entretien), sauf ce que l'annonce en dit et que relève la revue IA.",
      "Les prix du marché de l'occasion : aucune cote n'est consultée.",
      "Les frais annexes (livraison, préparation, garantie étendue) s'ils ne figurent pas dans le prix affiché.",
  ])


def _sheet_roadtrip(wb, est, public: bool = False) -> None:
  d = DocSheet(wb, "Road trip", [34, 30, 80])
  s = _sim_defaults()
  d.title("Simulation du road trip de 1 000 km",
          f"Simulateur « rythme humain » version {s.get('VERSION', '?')}. Calculé une fois par variante du catalogue.")

  d.h2("Principe")
  d.p("On simule un long trajet sur autoroute conduit EXACTEMENT comme avec une voiture thermique : mêmes étapes, mêmes pauses. "
      "Pendant chaque pause prévue, la voiture électrique recharge sans perte de temps. On ne compte comme temps perdu que ce "
      "qui dépasse le rythme habituel : étape écourtée faute d'autonomie (arrêt supplémentaire) ou pause prolongée pour finir "
      "la recharge. Le résultat est comparé au même trajet en thermique.")

  d.h2("Hypothèses")
  def g(k, default=None):
    return s.get(k, default)
  d.table(["Hypothèse", "Valeur", "Commentaire"], [
      ["Distance", f"{fr(g('longueur_totale_km', 1000), 0)} km", "Un grand départ en vacances par an."],
      ["Vitesse moyenne", f"{fr(g('vitesse_moyenne_kmh', 120), 0)} km/h", "Roulage autoroutier soutenu."],
      ["Départ", f"{g('heure_depart', '08:00')}, batterie à {pct(g('soc_depart', 1.0))}", "Voiture chargée la veille à domicile."],
      ["Étape maximale", f"{fr(g('duree_etape_min', 90), 0)} min", "Puis pause, comme en thermique."],
      ["Pause courte", f"{fr(g('duree_courte_pause_min', 15), 0)} min", "Recharge pendant la pause."],
      ["Pause déjeuner", f"{fr(g('duree_longue_pause_min', 45), 0)} min",
       f"Une seule, au premier arrêt entre {hm(g('debut_dejeuner_h', 12))} et {hm(g('fin_dejeuner_h', 14.5))}."],
      ["Réserve à l'arrivée en borne", pct(g('soc_min_borne', 0.10)), "On ne descend pas plus bas avant de recharger."],
      ["Recharge jusqu'à", "80 %" if g('arret_auto_80_pct', True) else "100 %", "Au-delà, la recharge rapide devient trop lente."],
      ["Branchement / paiement", f"{fr(g('delai_branchement_min', 3), 0)} min par arrêt", "Temps mort ajouté à chaque recharge."],
      ["Consommation autoroute", "WLTP × 1,35 (segment B) ou × 1,30 (segment A)",
       "Sauf mesure réelle disponible pour la variante."],
      ["Vitesse de recharge", "Moyenne déduite du temps de charge 10 → 80 % annoncé", "Puissance supposée constante sur la plage."],
      ["Capacité de batterie", "Capacité utile (× SoH s'il est connu)", "Le catalogue est simulé avec une batterie neuve."],
  ])

  d.h2("Ce que donnent les colonnes")
  d.kv([
      ("Temps 1000km (min)", "Durée totale du trajet en électrique, pauses comprises."),
      ("Temps perdu (min)", "Différence avec la même route en thermique au même rythme."),
      ("Autonomie autoroute (km)", "Distance de 100 % jusqu'à la réserve, à la consommation autoroute."),
  ])

  d.h2("Verdict et effet sur le classement" if public else "Verdict et effet sur le prix")
  d.table(["Statut", "Règle", "Effet"], [
      ["OK", f"temps perdu < {fr(est.roadtrip_ok_lost_min, 0)} min",
       "Le temps total compte dans le classement." if public else "Aucun, en dehors du Coef. Électrique."],
      ["Long", f"< {fr(est.roadtrip_long_lost_min, 0)} min", "Idem."],
      ["Très long", f"≤ {fr(est.roadtrip_max_lost_min, 0)} min", "Idem."],
      ["Rédhibitoire", f"> {fr(est.roadtrip_max_lost_min, 0)} min",
       f"Retirée du tableau en segment {'/'.join(est.roadtrip_gate_segments) or '—'}."],
      ["Impossible", f"trajet irréalisable ou autonomie autoroute < {fr(est.roadtrip_min_range_km, 0)} km", "Idem."],
  ])
  if public:
    d.p("Indépendamment du statut, le temps total du trajet compte dans le classement : plus il est long, moins l'offre est "
        "bien placée. Une voiture incapable du trajet est plus pénalisée que toute voiture qui le réussit.")
  else:
   d.p(f"Indépendamment du statut, le temps total alimente le Coef. Électrique : (temps de la référence ÷ temps de la voiture) "
      f"^ {fr(est.ev_exponent)}. Exemple : une voiture qui met 20 % de temps de plus que la référence obtient "
      f"(1 / 1,2) ^ {fr(est.ev_exponent)} = {fr((1 / 1.2) ** est.ev_exponent, 3)}. Un trajet irréalisable est compté "
      f"{fr(est.impossible_sim_min, 0)} min, plus pénalisant que toute voiture capable du trajet.")
  d.note("Les petites citadines (segment A) visent un usage urbain avec des sorties occasionnelles : leur statut road trip est "
         "indicatif et ne les exclut pas.")


def _sheet_review(wb, est, public: bool = False) -> None:
  d = DocSheet(wb, "Revue IA", [30, 90])
  d.title("Analyse complémentaire : revue de l'annonce par IA",
          "Facultative : seules certaines annonces (en général les meilleures de chaque segment) sont revues.")

  d.h2("Pourquoi")
  d.p(("Le classement" if public else "Le prix estimé") + " ne voit que des données structurées (modèle, année, kilométrage, SoH). Le texte de l'annonce peut "
      "contenir bien plus : accident ou réparation, options au-delà de la version de base, garantie, conditions de vente "
      "(export, vente en l'état), ex-voiture de location… La revue IA lit la page et relève ces éléments.")

  d.h2("Comment")
  d.bullets([
      "La page de l'annonce est téléchargée et convertie en texte.",
      "Des mots signal (accident, Car-Pass, ex-leasing, garantie, TVA…) sont recherchés SANS IA, en français, néerlandais, "
      "anglais et allemand : filet de sécurité si le modèle rate une mention.",
      "Un modèle d'IA générative LOCAL (exécuté sur un PC personnel, rien n'est envoyé à un service en ligne) liste les points "
      "positifs, négatifs et à vérifier qui ne sont PAS déjà pris en compte dans le calcul, chacun avec une citation exacte de la page.",
      "Contrôle anti-invention : un point dont la citation est introuvable dans la page est écarté du résumé.",
  ])

  d.h2("Lire les colonnes")
  d.table(["Élément", "Signification"], [
      ["➖ n · ➕ n · ❓ n (date)", "Nombre de points négatifs, positifs et à vérifier, et date de la revue."],
      ["Rouge (alerte)", "Au moins un point négatif d'impact fort (ex. accident déclaré, vente sans garantie)."],
      ["Vert (favorable)", "Au moins un point positif fort ou moyen, et aucun négatif fort ou moyen."],
      ["Jaune (neutre)", "Ni l'un ni l'autre."],
      ["Points clés", "Résumé des points ; les détails de confort et doutes mineurs ne figurent que dans le rapport."],
      ["Rapport revue", "Rapport complet avec les citations (fichier dans le dossier reviews à côté du classeur)."],
      ["Confiance revue IA", "Note de −1 (très mauvaise annonce) à +1 (très bonne) ; 0 = neutre. Voir l'onglet "
       + ("Méthode." if public else "Méthode prix.")],
  ], fills=[None, ("FFC7CE", "9C0006"), ("C6EFCE", "006100"), ("FFEB9C", "9C6500"), None, None, None])

  d.h2("Limites")
  d.bullets([
      ("La revue n'influence le classement que de peu" if public else
       f"La revue n'ajuste le prix estimé que de ±{pct(est.ai_max_adjust)} au plus (Coef. Revue IA)")
      + " : un accident réparé peut justifier bien plus. C'est une aide à la lecture, à vous de pondérer.",
      "Elle ne voit que ce que l'annonce écrit : une annonce muette n'est pas une garantie de bon état.",
      "Une revue n'est pas refaite si l'annonce change ensuite (seulement si on la relance explicitement) : vérifier sa date.",
      "Un modèle d'IA peut mal interpréter une phrase : les citations du rapport permettent de contrôler chaque point.",
  ])


def _header_comments(ws, headers: Sequence[str], public: bool = False) -> None:
  for j, h in enumerate(headers, 1):
    info = _column_info(h, public)
    if not info or info[0] == "—":
      continue
    grp, sig, unit, _src = info
    text = f"{sig}\n[{unit}]" if unit else sig
    c = Comment(text, "carscrapper")
    c.width, c.height = 320, max(60, 18 * math.ceil(len(text) / 45) + 20)
    ws.cell(row=1, column=j).comment = c


def add_documentation(wb, data_ws, estimator, export_df, public: bool = False) -> None:
  """Ajoute les onglets de documentation et les info-bulles d'en-tête. L'onglet d'analyse reste le premier et l'onglet actif.
  public=True : version du site, sans aucun chiffre qui donne le prix estimé ou l'indice d'une offre."""
  try:
    _header_comments(data_ws, list(export_df.columns), public=public)
    _sheet_readme(wb, estimator, export_df, data_ws.title, public=public)
    _sheet_columns(wb, export_df, public=public)
    if public:
      _sheet_method_public(wb, estimator)  # critères seulement : ni formule, ni coefficient, ni référence
    else:
      _sheet_method(wb, estimator, export_df)
    _sheet_roadtrip(wb, estimator, public=public)
    _sheet_review(wb, estimator, public=public)
    wb.active = wb.index(data_ws)
  except Exception as e:  # noqa: BLE001 - un problème de documentation ne doit pas bloquer l'export des résultats
    print(f"⚠️ Onglets de documentation non générés : {e}")


def public_docs_markdown(estimator, export_df, data_sheet_title: str = "Analyse Opportunités EV") -> List[Dict[str, str]]:
  """Les pages de documentation publiques en Markdown, pour le champ `docs` de l'envoi JSON."""
  collector = DocCollector()
  _sheet_readme(collector, estimator, export_df, data_sheet_title, public=True)
  _sheet_columns(collector, export_df, public=True)
  _sheet_method_public(collector, estimator)
  _sheet_roadtrip(collector, estimator, public=True)
  _sheet_review(collector, estimator, public=True)
  return collector.pages
