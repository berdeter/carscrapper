"""Scraper MyWay : conversion d'un nœud de l'API et détection d'une collecte incomplète."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from carhelper import CarHelper
from mywayscraper import MyWayScraper, to_listing

NODE = {"url": "/fr/x/1", "make": "VOLKSWAGEN", "model": "ID.3", "version": "Pro 58 kWh 426 km WLTP",
        "kw": 150, "warranty": 2, "price": 25000, "dealer": {"city": " Liège "}}


def page(more, cursor="c"):
    return {"totalCount": 1, "edges": [{"node": NODE}], "pageInfo": {"hasNextPage": more, "endCursor": cursor}}


class TestMyWay(unittest.TestCase):
    def test_node(self):
        car = to_listing(NODE)
        self.assertEqual((car.brand, car.url, car.battery_kwh, car.range_wltp_km, car.power_hp,
                          car.warranty_months, car.dealer_city),
                         ("Volkswagen", "https://www.myway.be/fr/x/1", 58.0, 426, 204, 24, "Liège"))

    def collect(self, *pages, max_pages=5):
        scraper = MyWayScraper(CarHelper())
        with patch.object(scraper, "_post", side_effect=pages), patch("mywayscraper.time.sleep"):
            scraper.scrape_base_data(max_pages)
        return scraper.complete

    def test_completeness(self):
        self.assertTrue(self.collect(page(True), page(False)))
        self.assertFalse(self.collect(page(True), RuntimeError("x")))
        self.assertFalse(self.collect(page(True, cursor=None)))
        self.assertFalse(self.collect(page(True), max_pages=1))


if __name__ == "__main__":
    unittest.main()
