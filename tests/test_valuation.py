"""Calculs de l'estimateur, sur un catalogue miniature : aucun fichier de data/ n'est nécessaire."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import pandas as pd

from valuation import Valuation, age_depreciation, parse_mileage, parse_soh, parse_year, usage_factor


def variant(vid, minutes, lost=20.0, doable=True):
    return {"variante_id": vid, "nom_variante": vid, "donnees_techniques": {},
            "simulation_humaine_1000km": {"temps_minutes": minutes, "temps_perdu_min": lost,
                                          "autonomie_autoroute_km": 300, "realisable": doable}}


class TestPureFunctions(unittest.TestCase):
    def test_parsing(self):
        self.assertEqual(parse_mileage("71.712 km"), 71712)
        self.assertIsNone(parse_mileage(2_000_000))
        self.assertEqual(parse_soh(0.92), 92)
        self.assertEqual(parse_soh("91,5 %"), 91)
        self.assertIsNone(parse_soh(5))
        self.assertEqual(parse_year("06-2021"), 2021)

    def test_age_depreciation(self):
        for age, expected in ((0, 0.10), (1, 0.15), (5, 0.47), (7, 0.57)):
            self.assertAlmostEqual(age_depreciation(age), expected)

    def test_usage_factor(self):
        self.assertEqual(usage_factor(1, 15_000), 0.85)
        self.assertEqual(usage_factor(1, 25_000), 0.84)    # 10 000 km de trop : -1 %
        self.assertEqual(usage_factor(4, 0), 0.64)         # peu roulé : bonus de 3 %
        self.assertEqual(usage_factor(10, 0), 0.33)        # bonus kilométrique plafonné à 5 %
        self.assertEqual(usage_factor(40, 900_000), 0.10)  # valeur résiduelle minimale


class TestValuation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.reference = variant("ref", 600)
        model = {"id": "m", "nom_canonique": "Modèle", "segment": "C", "variantes": [self.reference]}
        brand = {"marque_id": "mq", "marque_nom": "Marque", "modeles": [model]}
        files = {"models.json": {"catalogue_filtrage": [brand]},
                 "brands.json": {"marques": [{"id": "mq", "nom": "Marque", "feeling_global": {"score": 80}}]},
                 "references.json": {"references": {"C": {"variante_id": "ref", "prix_neuf": 40000}}}}
        for name, content in files.items():
            (root / name).write_text(json.dumps(content), encoding="utf-8")
        # année imposée : le calcul se place au milieu de 2020, le résultat ne dépend pas de la date du jour
        self.valuation = Valuation(current_year=2020, catalog_path=root / "models.json",
                                   brands_json_path=root / "brands.json",
                                   references_path=root / "references.json")

    def value(self, price=20_000, year=2019, **fields):
        record = {"marque_id": "mq", "marque_nom": "Marque", "segment": "C", "variante_resolue": self.reference,
                  "listing": {"price": price, "year": year, "mileage_km": 15_000}, **fields}
        flat = self.valuation._flatten_record(record)
        return self.valuation._compute_valuation(pd.Series(flat))

    def test_full_estimate(self):
        result = self.value()
        # même voiture que la référence : seuls l'âge (1 an) et le kilométrage (normal) comptent
        self.assertEqual(result["estimated_price"], 34_000)
        self.assertEqual(result["opportunity_ratio"], 1.7)
        self.assertEqual(result["roadtrip_status"], "OK")
        self.assertEqual(result["fiabilite"], "Moyenne")  # SoH inconnu

    def test_no_price_no_ratio(self):
        self.assertTrue(pd.isna(self.value(price=None)["opportunity_ratio"]))

    def test_uncertain_variant_uses_worst_case(self):
        result = self.value(variante_resolue=None,
                            variantes_candidates=[variant("rapide", 600), variant("lente", 900, lost=120)])
        self.assertLess(result["ev_factor"], 1.0)
        self.assertGreater(result["opportunity_ratio_best"], result["opportunity_ratio"])
        self.assertEqual(result["roadtrip_status"], "Rédhibitoire ?")

    def test_factors(self):
        v = self.valuation
        self.assertEqual(v._ev_factor(600, 600), 1.0)
        self.assertEqual(v._ev_factor(None, 600, realisable=False), round(0.5 ** 0.65, 3))
        self.assertIsNone(v._ev_factor(None, 600))
        self.assertEqual(v._soh_factor(None, 3), 1.0)
        self.assertEqual(v._soh_factor(100, 10), 1.10)  # plafond

    def test_roadtrip_thresholds(self):
        status = self.valuation._roadtrip_status
        for lost, expected in ((29, "OK"), (30, "Long"), (60, "Très long"), (90, "Très long"), (91, "Rédhibitoire")):
            self.assertEqual(status(True, lost, 300), expected)
        self.assertEqual(status(True, 10, 100), "Impossible")
        self.assertEqual(status(None, None, None), "Inconnu")


if __name__ == "__main__":
    unittest.main()
