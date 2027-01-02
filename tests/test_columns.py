"""La table des colonnes reste cohérente avec la documentation et la publication."""
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from columns import COLUMNS, PRIVATE_TITLES
from excel_doc import COLUMNS as DOCUMENTED


class TestColumns(unittest.TestCase):
    def test_keys_and_titles_are_unique(self):
        self.assertEqual(len({c.key for c in COLUMNS}), len(COLUMNS))
        self.assertEqual(len({c.title for c in COLUMNS}), len(COLUMNS))

    def test_every_column_is_documented(self):
        self.assertEqual([c.title for c in COLUMNS if c.title not in DOCUMENTED], [])

    def test_estimate_is_never_published(self):
        for c in COLUMNS:
            if c.title.startswith("Coef.") or "Indice" in c.title or c.key in ("estimated_price", "ref_new_price"):
                self.assertIn(c.title, PRIVATE_TITLES)


if __name__ == "__main__":
    unittest.main()
