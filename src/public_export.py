"""Version publiable des résultats (site Base44) : ni prix estimé, ni indice d'opportunité, ni coefficients.

Le calcul ne change pas et l'Excel complet (output/best_ev_opportunities.xlsx) garde tout. Ce module écrit à côté
une copie destinée au site, dans output/public/ :
  best_ev_opportunities.xlsx  même onglet « Analyse Opportunités EV », sans les colonnes PRIVATE_COLUMNS ; le
                              classement passe par « Étoiles » (1 à 5) et « Rang » (1 = meilleure offre) ;
  reviews/*.md                rapports de revue IA, sans la ligne « prix estimé / indice » ni phrase chiffrée
                              à ce sujet (les .page.txt ne sont pas publiés).
upload_report.py envoie ce dossier et refuse d'envoyer un classeur ou un rapport qui contiendrait encore une donnée
privée (`find_leaks`, `private_headers`) : filet de sécurité si on lui passe le mauvais dossier.
"""
import re
from pathlib import Path
from typing import Any, Iterable, List

import pandas as pd

import paths

# Colonnes jamais publiées : le résultat brut et tout ce qui permettrait de le recalculer
# (prix neuf de la référence × coefficients = prix estimé).
PRIVATE_COLUMNS = (
    "Prix Neuf Réf. (€)",
    "Coef. Électrique",
    "Coef. Âge/Km",
    "Coef. Marque",
    "Coef. Plateforme",
    "Coef. SoH",
    "Coef. Hiver",
    "Coef. Revue IA",
    "Prix Estimé (€)",
    "Indice Opportunité",
    "Indice si meilleure variante",
)


def private_headers(headers: Iterable[Any]) -> List[str]:
  """En-têtes qui ne doivent pas être publiés (liste ci-dessus, plus tout « Coef. … » ajouté plus tard)."""
  return [str(h) for h in headers if h is not None and (str(h) in PRIVATE_COLUMNS or str(h).startswith("Coef."))]


# ----------------------------------------------------------------------------------------------------
# Rapports de revue
# ----------------------------------------------------------------------------------------------------
_NUM = r"\d[\d\s \xa0.,]*\d|\d"
# Ligne d'en-tête écrite par offer_review.render_markdown : « … · prix estimé 19950 € · **indice 0.849** »
_HEADER_RX = re.compile(r"\s*·\s*prix estimé[^·\n]*?€\s*·\s*\*\*indice[^*\n]*\*\*", re.I)
# Texte libre du modèle qui juge l'offre par rapport à l'estimation ou à l'indice (« plus attractive que ne le suggère
# l'indice », « prix nettement supérieur à l'estimation ») : retiré de la version publique, chiffré ou non.
_TOPIC_RX = re.compile(r"\bindice|estim|opportunit|\bscore\s+(?:de\s+)?[01][.,]\d", re.I)
# Phrase = suite de caractères jusqu'à . ! ? (un point suivi d'un chiffre, « 0.702 », ne coupe pas) et espaces suivants.
_SENTENCE_RX = re.compile(r"(?:[^.!?\n]|[.!?](?=\d))+(?:[.!?]+\s*|$)")
_STRUCTURED = ("#", "-", ">", "<", "_", "|", "**")  # titres, points, citations, liens, notes : pas de la prose


def sanitize_report(md: str) -> str:
  """Rapport publiable : retire le prix estimé et l'indice de l'en-tête, les phrases de prose qui jugent l'offre par
  rapport à l'estimation ou à l'indice, et toute autre ligne qui en cite un chiffre (find_leaks)."""
  md = _HEADER_RX.sub("", md.replace("\r\n", "\n"))
  out = []
  for line in md.splitlines():
    if line.strip() and not line.lstrip().startswith(_STRUCTURED) and _TOPIC_RX.search(line):
      line = "".join(m.group(0) for m in _SENTENCE_RX.finditer(line) if not _TOPIC_RX.search(m.group(0))).strip()
      if not line:
        continue
    if find_leaks(line):
      continue
    out.append(line)
  text = re.sub(r"\n{3,}", "\n\n", "\n".join(out))
  # Synthèse entièrement consacrée à l'estimation : le dire plutôt que laisser une section vide.
  text = re.sub(r"(## Synthèse\n)\n(?=## |---)", r"\1\n_Synthèse non publiée : elle commentait l'estimation de prix._\n\n", text)
  return text + ("\n" if md.endswith("\n") else "")


def find_leaks(md: str) -> List[str]:
  """Lignes d'un rapport qui citent encore un prix estimé ou un indice chiffré (contrôle avant envoi)."""
  leaks = []
  for line in md.splitlines():
    if line.lstrip().startswith("<http"):
      continue
    if re.search(r"prix estimé\s*:?\s*(" + _NUM + r")", line, re.I) or re.search(
        r"\b(?:indice|score|ratio)\b[^.\n]{0,40}?(?<![\w-])(0[.,]\d{2,3}|1[.,]\d{2,3})\b", line, re.I):
      leaks.append(line.strip()[:160])
  return leaks


# ----------------------------------------------------------------------------------------------------
# Écriture
# ----------------------------------------------------------------------------------------------------
def write_public_export(estimator, export_df: pd.DataFrame, review_levels: List[Any], verbose: bool = True,
                        public_dir: Path = paths.PUBLIC_DIR, reviews_dir: Path = paths.REVIEWS_DIR) -> Path:
  """Écrit output/public/ (classeur + rapports nettoyés) ; renvoie le chemin du classeur."""
  public_dir = Path(public_dir)
  public_df = export_df.drop(columns=private_headers(export_df.columns))
  xlsx = public_dir / f"{paths.EXPORT_BASENAME}.xlsx"
  estimator.write_workbook(public_df, str(xlsx), review_levels, public=True)

  # Rapports : copie nettoyée de chaque .md ; un rapport disparu de output/reviews/ est retiré aussi.
  dst = public_dir / "reviews"
  dst.mkdir(parents=True, exist_ok=True)
  src_names = set()
  if Path(reviews_dir).is_dir():
    for md in sorted(Path(reviews_dir).glob("*.md")):
      src_names.add(md.name)
      clean = sanitize_report(md.read_text(encoding="utf-8"))
      target = dst / md.name
      if not target.exists() or target.read_text(encoding="utf-8") != clean:
        target.write_text(clean, encoding="utf-8")
  for old in dst.iterdir():
    if old.is_file() and old.name not in src_names:
      try:
        old.unlink()
      except OSError as e:
        print(f"⚠️ {old} non supprimé : {e}")
  leaks = [(f.name, l) for f in sorted(dst.glob("*.md")) for l in find_leaks(f.read_text(encoding="utf-8"))]
  if verbose and leaks:
    print(f"⚠️ {len(leaks)} ligne(s) de rapport publiable citent encore un prix estimé ou un indice "
          f"(upload_report refusera l'envoi) :\n  " + "\n  ".join(f"{n} : {l}" for n, l in leaks[:10]))
  return xlsx
