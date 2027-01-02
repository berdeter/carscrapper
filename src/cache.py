"""Cache final des annonces résolues (resolved_cars.json, format TinyDB), lu par l'estimateur."""
from pathlib import Path
from typing import Any, Dict, Iterable

from tinydb import TinyDB


class CarCache:

  def __init__(self, db_path: str):
    # encoding explicite : sans lui, TinyDB écrit dans l'encodage du système (cp1252 sous Windows).
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    self.db = TinyDB(db_path, encoding="utf-8", ensure_ascii=False, indent=2)

  def upsert_many(self, records: Iterable[Dict[str, Any]]) -> None:
    """Insère ou met à jour les annonces (clé : `url`) en UNE lecture et UNE écriture du fichier.
    Les opérations TinyDB à l'unité relisent et réécrivent tout le fichier : coût quadratique."""
    data = self.db.storage.read() or {}
    table = data.setdefault("_default", {})
    ids = {doc.get("url"): doc_id for doc_id, doc in table.items()}
    next_id = max(map(int, table), default=0) + 1
    for record in records:
      url = record.get("url")
      if not url:
        continue
      if url not in ids:
        ids[url], next_id = str(next_id), next_id + 1
      table[ids[url]] = {**table.get(ids[url], {}), **record}
    self.db.storage.write(data)
    self.db.table("_default").clear_cache()

  def all_records(self) -> list:
    """Tous les enregistrements du cache."""
    return self.db.all()
