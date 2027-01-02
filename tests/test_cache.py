"""Cache final : mise à jour groupée, une seule écriture du fichier."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from cache import CarCache


class TestCarCache(unittest.TestCase):
    def test_upsert_many(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = CarCache(str(Path(folder) / "cars.json"))
            cache.upsert_many([{"url": "a", "prix": 1, "note": "x"}, {"url": "b", "prix": 2}])
            with patch.object(cache.db.storage, "write", wraps=cache.db.storage.write) as write:
                cache.upsert_many([{"url": "a", "prix": 3}, {"url": "c"}, {"url": None}])
            self.assertEqual(write.call_count, 1)
            self.assertEqual([(r.doc_id, r["url"], r.get("prix"), r.get("note")) for r in cache.all_records()],
                             [(1, "a", 3, "x"), (2, "b", 2, None), (3, "c", None, None)])
            cache.db.close()


if __name__ == "__main__":
    unittest.main()
