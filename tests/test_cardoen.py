"""Scraper Cardoen, sur des pages miniatures qui reprennent la structure du site."""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cardata import CarListing, DetailsFetchError
from carhelper import CarHelper
from cardoenscraper import CardoenScraper

PATH = "/fr/auto/fiat/e-500/24-kwh-95-at/1?vehicleId=1"


def ld(element_id, data):
    return f'<script type="application/ld+json" id="{element_id}">{json.dumps(data)}</script>'


def search_page(has_next):
    item = {"name": "Fiat E-500", "url": "https://www.cardoen.be" + PATH, "offers": {"price": 14499}}
    return (('<link rel="next" href="?page=2">' if has_next else "")
            + ld("srp-item-list-jsonld", {"itemListElement": [{"item": item}]})
            + f'<li><a href="{PATH}">Fiat</a><span>14\u202f499 €</span><span>128 € /mois</span><span>41 687 km</span>'
              '<p>2023 • Électrique • Auto. • 190 km WLTP</p></li>')


DETAIL = (ld("vdp-car-jsonld", {"offers": {"price": 14499}, "mileageFromOdometer": {"value": 41687},
                                "dateVehicleFirstRegistered": "2023-09-26"})
          + "<p>Garantie commerciale 12 mois</p><p>Autonomie WLTP 190 km</p>"
            "<p>Capacité de la batterie 24 kWh</p><p>État de la batterie (SOH) 94 %</p>")


class TestCardoen(unittest.TestCase):
    def setUp(self):
        self.scraper = CardoenScraper(CarHelper())

    def test_card(self):
        (car,), has_next = self.scraper.parse_search_page(search_page(True))
        self.assertTrue(has_next)
        self.assertEqual((car.price, car.mileage_km, car.year, car.range_wltp_km, car.battery_kwh, car.power_hp),
                         (14499, 41687, 2023, 190, 24.0, 95))

    def test_detail(self):
        car = self.scraper.apply_detail_page(CarListing(source="cardoen", title="t"), DETAIL)
        self.assertEqual((car.soh_percent, car.warranty_months, car.year, car.battery_kwh), (94, 12, 2023, 24.0))
        with self.assertRaises(DetailsFetchError):
            self.scraper.apply_detail_page(car, "<p>autre page</p>")

    def collect(self, *pages, max_pages=5):
        self.scraper.complete = True
        responses = [SimpleNamespace(status_code=code, text=text) for code, text in pages]
        with patch.object(self.scraper, "_get", side_effect=responses), patch("cardoenscraper.time.sleep"):
            self.scraper._scrape_search("https://x/", max_pages)
        return self.scraper.complete

    def test_completeness(self):
        self.assertTrue(self.collect((200, search_page(True)), (200, search_page(False))))
        self.assertFalse(self.collect((200, search_page(True)), (503, "")))
        self.assertFalse(self.collect((200, search_page(True)), (200, "captcha")))
        self.assertFalse(self.collect((200, search_page(True)), max_pages=1))


if __name__ == "__main__":
    unittest.main()
