"""Scraper Renew, sur des pages miniatures qui reprennent la structure de `window.APP_STATE`."""
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from carhelper import CarHelper
from renewscraper import RenewScraper, read_results, to_listing

RECORD = {"productId": "VEH_1", "brand": {"label": "Renault"}, "model": {"label": "5"},
          "version": {"label": "Techno | 52 KWH 150 cv"}, "firstRegistrationDate": "2026-06-01", "mileage": 5834,
          "prices": [{"customerDisplayPrice": 28790}], "engine": {"powerOutputHp": 150},
          "battery": {"type": 55.18, "soh": 100, "autonomy": 406, "leasingMode": "B"},
          "warrantyInfo": {"duration": 12}, "vehicleExhibitionSite": {"address": {"locality": "LIEGE"}}}


def page(current, total, records=(RECORD,)):
    state = {"page": {"slice1": {"data": {"currentPage": current, "totalPages": total, "data": list(records)}}}}
    return f"<script>window.APP_STATE=JSON.parse({json.dumps(json.dumps(state))});</script>"


class TestRenew(unittest.TestCase):
    def test_record(self):
        car = to_listing(read_results(page(0, 1))["data"][0])
        self.assertEqual((car.title, car.price, car.year, car.mileage_km, car.power_hp, car.battery_kwh,
                          car.soh_percent, car.range_wltp_km, car.warranty_months, car.dealer_city),
                         ("Renault 5 Techno | 52 KWH 150 cv", 28790, 2026, 5834, 150, 52.0, 100, 406, 12, "LIEGE"))

    def test_rented_battery_is_skipped(self):
        self.assertIsNone(to_listing({**RECORD, "battery": {"leasingMode": "L"}}))

    def collect(self, *pages, max_pages=5):
        scraper = RenewScraper(CarHelper())
        with patch.object(scraper, "_get", side_effect=pages):
            scraper._scrape_search("https://x/?a=1", max_pages)
        return scraper.complete

    def test_completeness(self):
        self.assertTrue(self.collect(page(0, 2), page(1, 2)))
        self.assertFalse(self.collect(page(0, 2), None))
        self.assertFalse(self.collect(page(0, 2), "captcha"))
        self.assertFalse(self.collect(page(0, 2), page(0, 2)))  # pagination ignorée par le site
        self.assertFalse(self.collect(page(0, 2), max_pages=1))


if __name__ == "__main__":
    unittest.main()
