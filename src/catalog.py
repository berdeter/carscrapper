"""Accès à models.json : lecture, écriture, parcours des variantes, années de génération."""
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

import paths


def load_catalog(catalog_path: Path = paths.CATALOG) -> Dict[str, Any]:
    return json.loads(Path(catalog_path).read_text(encoding="utf-8"))


def save_catalog(catalog: Dict[str, Any], catalog_path: Path = paths.CATALOG) -> None:
    """Écrit le catalogue avec des fins de ligne CRLF, comme le fichier versionné."""
    text = json.dumps(catalog, ensure_ascii=False, indent=2)
    Path(catalog_path).write_bytes(text.replace("\n", "\r\n").encode("utf-8"))


def iter_variants(catalog: Dict[str, Any]) -> Iterator[Tuple[Dict, Dict, Dict]]:
    """(marque, modèle, variante) pour tout le catalogue."""
    for brand in catalog.get("catalogue_filtrage", []):
        for model in brand.get("modeles", []):
            for variant in model.get("variantes", []):
                yield brand, model, variant


def generation_years(generation: str) -> Optional[Tuple[int, int]]:
    """'Gén 1 (2021-2024)' -> (2021, 2024) ; '2025+' -> (2025, 2030) ; '(2025)' -> (2025, 2025)."""
    g = generation or ""
    m = re.search(r"(\d{4})\s*[-–]\s*(\d{4})", g)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d{4})\s*\+", g)
    if m:
        return int(m.group(1)), 2030
    m = re.search(r"\((\d{4})\)", g)
    return (int(m.group(1)),) * 2 if m else None
