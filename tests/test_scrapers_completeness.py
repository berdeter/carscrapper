"""Une collecte interrompue ou tronquée ne doit jamais être déclarée complète (sinon --mark-missing désactive des annonces)."""
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import requests

from autoscoutscraper import AutoscoutScraper
from carhelper import CarHelper


class Response:
    def __init__(self, status=200, ids=(), text=None):
        self.status_code = status
        items = [{"url": f"/offres/vw-id3-{i}", "vehicle": {"make": "VW", "model": "ID.3"}} for i in ids]
        data = {"props": {"pageProps": {"listings": items}}}
        self.text = text if text is not None else f'<script id="__NEXT_DATA__">{json.dumps(data)}</script>'


class TestAutoscoutCompleteness(unittest.TestCase):
    def collect(self, *responses):
        scraper = AutoscoutScraper(CarHelper())
        scraper.SEARCH_URLS = scraper.SEARCH_URLS[:1]
        with patch("autoscoutscraper.requests.get", side_effect=responses), patch("autoscoutscraper.time.sleep"):
            listings = scraper.scrape_base_data()
        return scraper.complete, len(listings)

    def test_natural_end(self):
        self.assertEqual(self.collect(Response(ids=[1]), Response()), (True, 1))

    def test_http_error(self):
        self.assertEqual(self.collect(Response(ids=[1]), Response(503)), (False, 1))

    def test_network_error(self):
        self.assertEqual(self.collect(Response(ids=[1]), requests.ConnectionError()), (False, 1))

    def test_page_without_data(self):
        self.assertEqual(self.collect(Response(ids=[1]), Response(text="captcha")), (False, 1))

    def test_truncated_at_page_limit(self):
        limit = AutoscoutScraper.PAGE_LIMIT
        pages = [Response(ids=range(p * 20, p * 20 + 20)) for p in range(limit)]
        self.assertEqual(self.collect(*pages), (False, limit * 20))


if __name__ == "__main__":
    unittest.main()
