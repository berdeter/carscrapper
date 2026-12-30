import sys
import os
# Add the project root to the python path
root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

import unittest
from unittest.mock import MagicMock, patch
# Now we can import from src
from src.autoscoutscraper import AutoscoutScraper

class TestScraperCompleteness(unittest.TestCase):
    def setUp(self):
        self.helper = MagicMock()
        self.scraper = AutoscoutScraper(helper=self.helper)

    def test_scrape_adaptive_max_depth_reaches(self):
        # Test that self.complete is set to False when max_depth is reached
        # We need to mock _scrape_search to return some listings so it doesn't fail there
        with patch.object(self.scraper, '_scrape_search', return_value=[]):
            # Mocking budget to ensure it doesn't trigger the budget[0] <= 0 condition first
            self.scraper._scrape_adaptive(
                base_url="http://example.com",
                max_pages=10,
                low=10000,
                high=20000,
                current_depth=1,
                max_depth=1
            )
            self.assertFalse(self.scraper.complete, "self.complete should be False when max_depth is reached")

    def test_scrape_adaptive_budget_exhausted(self):
        # Test that self.complete is set to False when budget is exhausted
        with patch.object(self.scraper, '_scrape_search', return_value=[]):
            self.scraper._scrape_adaptive(
                base_url="http://example.com",
                max_pages=10,
                low=10000,
                high=10100,  # Within MIN_BAND
                budget=[0]    # Budget exhausted
            )
            self.assertFalse(self.scraper.complete, "self.complete should be False when budget is exhausted")

if __name__ == "__main__":
    unittest.main()
