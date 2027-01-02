"""Les colonnes de l'export, définies une seule fois : ordre, titre, mise en forme, publication.

Ajouter une colonne = ajouter une ligne ici (et son explication dans excel_doc.COLUMNS).
`public=False` : jamais publiée (prix estimé, indice et tout ce qui permettrait de les recalculer).
"""
from typing import NamedTuple, Optional


class Column(NamedTuple):
    key: str                             # nom dans le DataFrame de calcul
    title: str                           # en-tête du CSV et du classeur
    align: str = "left"
    number_format: Optional[str] = None
    bold: bool = False
    kind: Optional[str] = None           # rendu particulier, voir MarketEstimator._style_cell
    public: bool = True


def _number(key: str, title: str, number_format: str = "#,##0", **options) -> Column:
    return Column(key, title, "right", number_format, **options)


def _coef(key: str, title: str) -> Column:
    return _number(key, title, "0.000", public=False)


def _center(key: str, title: str, **options) -> Column:
    return Column(key, title, "center", **options)


_EUROS = '#,##0 "€"'

COLUMNS = (
    Column("norm_brand", "Marque"),
    Column("norm_model", "Modèle"),
    Column("variante_nom", "Variante"),
    _center("segment", "Seg."),
    _center("year", "Année"),
    _number("mileage_km", "Kilométrage"),
    _center("soh_percent", "SoH (%)", kind="soh"),
    _number("norm_battery_kwh", "Batterie (kWh)", "0.0"),
    _number("wltp_km", "WLTP (km)"),
    _number("dc_kw", "Charge DC (kW)"),
    _number("sim_humaine_1000km_min", "Temps 1000km (min)"),
    _number("temps_perdu_min", "Temps perdu (min)"),
    _number("autonomie_autoroute_km", "Autonomie autoroute (km)"),
    _center("roadtrip_status", "Road trip", kind="status"),
    _number("feeling_marque", "Confiance Marque", "0.0"),
    _number("ref_new_price", "Prix Neuf Réf. (€)", _EUROS, public=False),
    _coef("ev_factor", "Coef. Électrique"),
    _coef("usage_factor", "Coef. Âge/Km"),
    _coef("brand_factor", "Coef. Marque"),
    Column("plateforme_label", "Plateforme"),
    _coef("platform_factor", "Coef. Plateforme"),
    _coef("soh_factor", "Coef. SoH"),
    Column("hiver_label", "Équipement hiver"),
    _coef("winter_factor", "Coef. Hiver"),
    _center("revue_confiance", "Confiance revue IA", number_format="+0.00;-0.00;0.00"),
    _coef("ai_factor", "Coef. Revue IA"),
    _number("estimated_price", "Prix Estimé (€)", _EUROS, bold=True, public=False),
    _number("price", "Prix Demandé (€)", _EUROS, bold=True),
    _center("opportunity_ratio", "Indice Opportunité", number_format="0.00", bold=True, kind="opportunity",
            public=False),
    _center("opportunity_ratio_best", "Indice si meilleure variante", number_format="0.00", public=False),
    _center("etoiles", "Étoiles", kind="stars"),
    _center("rang", "Rang"),
    _center("fiabilite", "Fiabilité", kind="status"),
    _center("revue_ia", "Revue IA", kind="review"),
    Column("revue_points", "Revue IA : points clés"),
    _center("revue_rapport", "Rapport revue", kind="report"),
    Column("source", "Source"),
    _center("url", "Lien Annonce", kind="link"),
)

BY_TITLE = {c.title: c for c in COLUMNS}
PRIVATE_TITLES = tuple(c.title for c in COLUMNS if not c.public)
