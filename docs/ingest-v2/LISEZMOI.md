# Branche historique-json : envoi JSON et historique des offres

Cette branche prépare le passage de l'envoi Excel (archive zip) à une charge utile JSON (schema_version 2) et
l'historique des offres (collecte, prix, retraits, offres similaires). **Elle ne doit pas être fusionnée avant que le
site Base44 sache lire ce format** (crédits attendus début janvier 2027).

## Contenu de ce dossier
| Fichier | Rôle |
|---|---|
| `prompt_base44_json_historique.md` | Prompt à coller dans Base44 (import, base de données, fiches, offres similaires). |
| `ingest_v2.schema.json` | Contrat de la charge utile (JSON Schema), utilisé par `ingest_payload.validate`. |
| `ingest_v2.example.json` | Exemple valide : une offre active, une retirée, un document. |
| `analyse_json_historique.md` | Analyse initiale des changements de code (les points ci-dessous sont faits). |

## Ce que fait le code de la branche
- `pipeline.py` : journalise retraits et retours (`gone_log`, `back_log`) dans `data/raw_listings.json`.
- `history_export.py` (nouveau) : historique par offre, identifiant public de 12 caractères, liste des offres retirées
  (365 jours).
- `ingest_payload.py` (nouveau) : construit `output/ingest/ingest.json` par liste blanche de champs et le valide.
  Appelé à la fin de l'estimation ; un échec n'empêche pas l'export actuel.
- `excel_doc.py` : les pages de documentation publiques sortent aussi en Markdown (`docs[]`).
- `upload_report.py --format json [--dry-run]` : valide et envoie la charge utile en gzip. Le format par défaut reste
  l'archive zip actuelle.
- Garde-fou : tant que `ENVOI_JSON_DESACTIVE.txt` existe à la racine, l'envoi JSON réel est refusé (`--dry-run` reste
  possible).

## Pour essayer sans rien envoyer
```
.\batch\estimate.bat
.\.venv\Scripts\python.exe src\upload_report.py --format json --dry-run
```
Le fichier généré est `output\ingest\ingest.json`. Il est écrit hors de `output\public`, donc il ne part pas dans
l'archive zip de l'ancien format.

## À faire à l'intégration
1. Coller le prompt dans Base44 et vérifier les points de la section 8 du prompt.
2. Supprimer `ENVOI_JSON_DESACTIVE.txt`.
3. Premier envoi : `upload_report.py --format json --dry-run`, puis sans `--dry-run`. Contrôler les fiches.
4. Passer `--format json` par défaut dans `upload_report.py` et `full-publish.bat`, puis demander à Base44 de retirer
   l'ancien format.
5. Fusionner `main` dans la branche avant de fusionner la branche dans `main` (la branche segment C modifie aussi
   `models.json` et les scrapers).
6. Réviser le vocabulaire des documents publics : ils parlent encore d'« onglet » et de « classeur ».
7. Ajouter au document « Colonnes » les notions de collecte, de retrait et d'historique.

## Limites connues
- « Première collecte » n'est pas la date de mise en ligne par le vendeur ; l'historique commence le 9 décembre 2026.
- Les offres retirées avant l'ajout de `gone_log` n'ont qu'un retrait daté de leur `gone_at`.
- Une offre qui réapparaît sous une autre adresse devient une nouvelle offre.
- `data/` n'est pas versionné : sauvegarder `raw_listings.json`, qui contient tout l'historique.
