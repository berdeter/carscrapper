"""Classeur Excel mis en forme à partir de la table d'export (colonnes : columns.py)."""
from pathlib import Path
from typing import Any, List, Optional

import pandas as pd
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from excel_doc import add_documentation
from columns import BY_TITLE, Column

# (fond, texte) des cellules colorées : statuts road trip / fiabilité, niveau d'une revue IA, indice.
GOOD, WARN, BAD = ("C6EFCE", "006100"), ("FFEB9C", "9C6500"), ("FFC7CE", "9C0006")

STATUS_COLORS = {
    "OK": GOOD, "Haute": GOOD, "Long": WARN, "Moyenne": WARN, "Très long": ("F8CBAD", "833C0B"),
    "Rédhibitoire": BAD, "Impossible": BAD, "Faible": BAD,
    "Rédhibitoire ?": ("FCE4D6", "9C0006"), "Impossible ?": ("FCE4D6", "9C0006"),
    "Aucune": ("E7E6E6", "595959"), "Inconnu": ("E7E6E6", "595959"),
}

REVIEW_COLORS = {"alerte": BAD, "favorable": GOOD, "neutre": WARN}

def _badge(cell, colors) -> None:
  bg, fg = colors
  cell.fill = PatternFill(start_color=bg, end_color=bg, fill_type="solid")
  cell.font = Font(name="Calibri", size=11, bold=True, color=fg)

def _link(cell, target: str, label: str) -> None:
  cell.value = label
  cell.hyperlink = target
  cell.font = Font(name="Calibri", size=11, color="0563C1", underline="single")

def style_cell(cell, column: Optional[Column], val: Any, niveau: Any, stars: int) -> None:
  """Applique à la cellule la mise en forme de sa colonne (columns.py). `niveau` : niveau de la revue IA."""
  column = column or Column("", "")
  cell.alignment = Alignment(horizontal=column.align, vertical="center")
  if column.number_format and column.kind != "opportunity":
    cell.number_format = column.number_format
  if column.bold:
    cell.font = Font(name="Calibri", size=11, bold=True)

  if column.kind == "soh" and pd.notnull(val):
    cell.number_format = '#,##0"%"'
  elif column.kind == "stars" and isinstance(val, (int, float)):
    n = int(val)
    # Valeur entière (lue par le site) ; affichage ★★★☆☆ par format de nombre, sans changer la valeur.
    cell.number_format = f'"{"★" * n}{"☆" * max(0, stars - n)}"'
    cell.font = Font(name="Calibri", size=12, bold=True, color="BF8F00")
  elif column.kind == "opportunity":
    cell.number_format = column.number_format
    if isinstance(val, (int, float)):
      _badge(cell, GOOD if val >= 1.00 else WARN if val >= 0.90 else BAD)
  elif column.kind == "status":
    _badge(cell, STATUS_COLORS.get(str(val), ("FFFFFF", "000000")))
  elif column.kind == "review" and niveau in REVIEW_COLORS:
    _badge(cell, REVIEW_COLORS[niveau])
  elif column.kind == "link" and pd.notnull(val):
    _link(cell, val, "Voir l'annonce")
  elif column.kind == "report" and val:
    _link(cell, str(val), "Ouvrir")  # relatif au classeur (output/) : reviews/<site>_<id>.md


def write_workbook(export_df: pd.DataFrame, excel_path: str, review_levels: List[Any], estimator: Any,
                   public: bool = False) -> None:
  """Classeur mis en forme : onglet d'analyse + documentation. public=True : version du site (public_export.py),
  la documentation y omet ce qui n'est pas publié."""
  wb = openpyxl.Workbook()
  ws = wb.active
  ws.title = "Analyse Opportunités EV"
  ws.views.sheetView[0].showGridLines = True

  header_fill = PatternFill(
      start_color="1F4E78", end_color="1F4E78", fill_type="solid"
  )
  header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
  regular_font = Font(name="Calibri", size=11)
  zebra_fill = PatternFill(
      start_color="F9FAFB", end_color="F9FAFB", fill_type="solid"
  )
  white_fill = PatternFill(
      start_color="FFFFFF", end_color="FFFFFF", fill_type="solid"
  )
  border_light = Border(
      left=Side(style="thin", color="D9D9D9"),
      right=Side(style="thin", color="D9D9D9"),
      top=Side(style="thin", color="D9D9D9"),
      bottom=Side(style="thin", color="D9D9D9"),
  )

  headers = list(export_df.columns)
  ws.append(headers)

  for col_num, header in enumerate(headers, 1):
    cell = ws.cell(row=1, column=col_num)
    cell.fill = header_fill
    cell.font = header_font
    cell.alignment = Alignment(
        horizontal="center", vertical="center", wrap_text=True
    )
    cell.border = border_light
  ws.row_dimensions[1].height = 30

  for row_idx, row in enumerate(export_df.itertuples(index=False), 2):
    # NaN / pd.NA -> cellule vide ; types numpy -> types Python (isinstance(..., int) plus bas)
    row_data = [None if v is pd.NA or (isinstance(v, float) and v != v) else (v.item() if hasattr(v, "item") else v)
                for v in row]
    ws.append(row_data)
    ws.row_dimensions[row_idx].height = 22
    row_fill = zebra_fill if (row_idx % 2 == 0) else white_fill

    for col_idx, val in enumerate(row_data, 1):
      cell = ws.cell(row=row_idx, column=col_idx)
      cell.font = regular_font
      cell.fill = row_fill
      cell.border = border_light
      niveau = review_levels[row_idx - 2] if row_idx - 2 < len(review_levels) else None
      style_cell(cell, BY_TITLE.get(headers[col_idx - 1]), val, niveau, estimator.stars)

  for col in ws.columns:
    max_len = 0
    col_letter = get_column_letter(col[0].column)
    for cell in col:
      val_str = str(cell.value or "")
      max_len = max(max_len, len(val_str))
    ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 70)  # points clés : texte complet dans la cellule

  ws.freeze_panes = "A2"
  ws.auto_filter.ref = ws.dimensions  # filtres prêts à l'emploi sur l'en-tête
  # Onglets de documentation (Lisez-moi, Colonnes, Méthode prix, Road trip, Revue IA) et info-bulles d'en-tête :
  # valeurs relues dans les paramètres de l'estimateur, voir excel_doc.py.
  add_documentation(wb, ws, estimator, export_df, public=public)
  Path(excel_path).parent.mkdir(parents=True, exist_ok=True)
  wb.save(excel_path)
