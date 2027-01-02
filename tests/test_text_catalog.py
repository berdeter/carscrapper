"""Normalisations de texte et accès au catalogue partagés."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import paths
from catalog import generation_years, iter_variants, load_catalog, save_catalog
from text import compact, fold, words


class TestText(unittest.TestCase):
    def test_normalisations(self):
        self.assertEqual(fold("Škoda Coupé"), "skoda coupe")
        self.assertEqual(compact("Škoda Enyaq-Coupé"), "skodaenyaqcoupe")
        self.assertEqual(words(" Batterie : 80 % ! ", keep="%"), "batterie 80 %")
        self.assertEqual(words("ID.3 Pro"), "id 3 pro")
        self.assertEqual(compact(None), "")


class TestCatalog(unittest.TestCase):
    def test_generation_years(self):
        for text, expected in (("Phase 1 (2019-2023)", (2019, 2023)), ("2024+", (2024, 2030)),
                               ("Gén 1 (2025)", (2025, 2025)), ("Neo", None)):
            self.assertEqual(generation_years(text), expected)

    def test_save_keeps_versioned_format(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "models.json"
            save_catalog(load_catalog(), target)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), load_catalog())
            self.assertIn(b"\r\n", target.read_bytes())
            ids = [v["variante_id"] for _, _, v in iter_variants(load_catalog(paths.CATALOG))]
            self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
