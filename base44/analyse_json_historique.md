# Passage à JSON et historique des offres : changements de code (branche main)

## Ce qui existe déjà
`data/raw_listings.json` garde pour chaque annonce `first_seen`, `last_seen`, `seen_count`, `active`, `gone_at` et
`price_history` (prix à la première collecte, puis à chaque changement). Sur tes données du 15/12 : 1 262 annonces,
111 inactives (toutes avec `gone_at`), 55 avec au moins un changement de prix. L'historique commence le 2026-12-09.
`catalog_matches.json` et `resolution_log.json` gardent modèle et variante, y compris pour les inactives.

## Ce qui manque
1. L'export ne contient que les offres actives (le cache final retire les disparues).
2. Aucune de ces dates n'est envoyée.
3. Une offre qui disparaît puis réapparaît perd sa date de retrait (`gone_at` est effacé).
4. Il n'y a pas d'identifiant public stable (aujourd'hui : le lien, qu'on ne publie pas pour une offre retirée).

## Changements de code
| Fichier | Changement |
|---|---|
| `pipeline.py` (stage_scrape, stage_details) | Journaliser retraits et retours (`gone_log`, `back_log`). |
| nouveau `history_export.py` | Lit raw_listings, catalog_matches, resolution_log, models.json. Renvoie pour chaque offre active et retirée : dates, prix initial, historique d'événements, variante. Identifiant = 12 premiers caractères du SHA-1 de la clé d'annonce. Conservation des retirées : 365 jours par défaut. |
| nouveau `ingest_payload.py` | Construit la charge utile v2 par LISTE BLANCHE de champs (plus de liste noire `PRIVATE_COLUMNS`), à partir du tableau d'export, de `history_export` et des revues (chaque rapport de revue va dans `review.report_md`). |
| `excel_doc.py` | `DocSheet` (titre, paragraphe, note, puces, kv, tableau) reçoit une seconde sortie Markdown : les 5 documents publics sortent en `docs[]`. Mettre à jour la définition du segment C. |
| `public_export.py` | Écrit `output/public/ingest.json` ; plus de classeur public (inutile). Les contrôles de fuite (`find_leaks`) portent sur les rapports et les documents Markdown. |
| `upload_report.py` | Envoie le JSON (gzip), `--dry-run` valide avec `ingest_v2.schema.json` sans rien envoyer. L'envoi d'archive zip est supprimé après la transition. |
| `market_estimator.py` | Le classeur Excel complet reste généré pour ton usage local, sans changement de calcul. |
| `reset_source.py` | Avertir que réinitialiser une source EFFACE son historique. |
| `requirements.txt` | `jsonschema` (validation locale). |

## Contrat
`ingest_v2.schema.json` (JSON Schema) et `ingest_v2.example.json` (exemple validé). Le prompt `prompt_base44_json_historique.md`
décrit le même contrat pour Base44. L'exemple passe la validation ; une offre retirée avec `url` et un id invalide sont refusés.

## Transition
1. Coller le prompt dans Base44 : l'ancien format zip/xlsx reste accepté un temps, donc aucun risque pour la production.
2. Implémenter le côté Python sur `main`, vérifier avec `upload_report --dry-run`.
3. Premier envoi JSON réel, contrôle des fiches, puis demande de retrait de l'ancien format.
4. Fusionner `main` dans la branche segment C.

## Limites
- « Première collecte » n'est pas la date de mise en ligne par le vendeur.
- Un vendeur qui republie la même voiture sous une nouvelle adresse crée une nouvelle offre non reliée à l'ancienne.
- On ne sait pas pourquoi une offre disparaît (vendue, retirée, corrigée).
- `data/` n'est pas versionné : c'est la seule copie de l'historique. À sauvegarder.
- Les offres jamais appariées au catalogue ne sont ni publiées ni historisées.
