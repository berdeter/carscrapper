"""Normalisations de texte communes (comparaison de noms, de marques, de citations)."""
import re
import unicodedata
from typing import Any


def fold(value: Any) -> str:
    """Minuscules sans accents (les caractères non ASCII restants sont retirés)."""
    return unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()


def compact(value: Any) -> str:
    """Lettres et chiffres seuls : 'Škoda Enyaq Coupé' -> 'skodaenyaqcoupe'."""
    return re.sub(r"[^a-z0-9]+", "", fold(value))


def words(value: Any, keep: str = "") -> str:
    """Mots séparés par une espace ; `keep` liste les signes à conserver (ex. '%')."""
    return re.sub(rf"[^a-z0-9{re.escape(keep)}]+", " ", fold(value)).strip()
