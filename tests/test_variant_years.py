"""Le filtre par année du résolveur comprend toutes les écritures de `generation`."""
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from variant_resolver import VariantResolver


class TestStepYear(unittest.TestCase):
    def kept(self, year, *generations):
        pool = [{"generation": g} for g in generations]
        hits, _ = VariantResolver()._step_year(year, pool)
        return [v["generation"] for v in hits]

    def test_every_notation(self):
        for old in ("Gén 1 (2018-2020)", "2018-2020", "2018–2020", "(2019)"):
            self.assertEqual(self.kept(2025, old, "2024+"), ["2024+"], old)

    def test_unknown_generation_is_kept(self):
        self.assertEqual(self.kept(2025, "Neo", "2018-2020"), ["Neo"])


if __name__ == "__main__":
    unittest.main()
