# carscrapper

Outil d'aide au choix d'une **voiture électrique d'occasion** en Belgique (segments A et B).

Il collecte les annonces de plusieurs sites (AutoScout24, MyWay, Spoticar, Renew, Cardoen),
identifie la variante technique exacte de chaque voiture, puis la compare à une **voiture de référence
neuve** du même segment, que vous choisissez vous-même (voir ci-dessous).

L'**indice d'opportunité** = prix estimé / prix demandé. Sous 1, mieux vaut acheter la référence neuve.
Le prix estimé tient compte :

- du temps perdu sur un trajet de 1 000 km par rapport à une thermique (simulation « rythme humain ») ;
- de l'âge et du kilométrage ;
- de la marque : fiabilité, réseau en Belgique, géopolitique et maturité électrique
  (étude [USCALE EV Satisfaction](https://uscale.digital/en/2026/10/20/ev-satisfaction-study-2026/)) ;
- de la plateforme : dédiée à l'électrique, partagée avec le thermique ou convertie ;
- de l'état de la batterie (SoH) quand l'annonce le donne ;
- de l'équipement d'hiver et, si l'annonce a été revue par l'IA locale, de sa note de confiance (±5 % au plus).

Résultat : `output/best_ev_opportunities.xlsx`, trié par indice, avec le statut road trip
(OK < 30 min perdues, Long < 60, Très long ≤ 90, Rédhibitoire au-delà) et une note de 1 à 5 **étoiles**
(dans chaque segment séparément, écart entre le plus bas et le plus haut indice, découpé en 5 parts égales).

La version publiée sur le site (`output/public/`, `batch\upload_report.bat`) ne contient **ni prix estimé, ni indice,
ni coefficients** : seulement les étoiles et le rang.

## Installation (Windows)

```bat
git clone <url-du-dépôt> carscrapper
cd carscrapper
py -3.14 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m playwright install chromium
```

Puis choisir les voitures de référence (section suivante) et lancer `batch\full.bat`.

## Choisir les voitures de référence (obligatoire)

Chaque annonce est comparée à la voiture **neuve** que vous achèteriez à la place, dans le même segment.
L'estimation est refusée tant qu'une référence n'a pas été choisie pour chaque segment du catalogue :

```bat
batch\set_reference_variant.bat A dacia_spring_27kwh 17890
batch\set_reference_variant.bat B hyundai_ioniq_3_42kwh 31495 "finition Select, remise 2000 € déduite"
```

- 1er argument : le segment (`A` ou `B`).
- 2e argument : l'identifiant de la variante (`variante_id` dans `models.json`).
- 3e argument : le prix neuf réellement payé, remises déduites.
- 4e argument (facultatif) : une remarque.

`batch\set_reference_variant.bat` sans argument affiche les références actuelles et toutes les variantes
disponibles par segment. Le choix est enregistré dans `data/references.json` (propre à chaque PC, non versionné).
Le reste (simulation 1 000 km, plateforme, score de marque) est relu dans le catalogue à chaque estimation.
Relancez ensuite `batch\estimate.bat`.

## Utilisation

Les cas courants sont dans `batch\` (détails dans [`batch/LISEZMOI.txt`](batch/LISEZMOI.txt)) :

| Batch | Usage |
|---|---|
| `full.bat` | scraping complet $\rightarrow$ estimation $\rightarrow$ revue IA des meilleures offres (`--no-review` pour s'en passer) |
| `update.bat` | mise à jour rapide (premières pages) |
| `replay.bat` | rejeu hors ligne après modification de `models.json` ou des règles |
| `estimate.bat` | estimation seule |
| `set_reference_variant.bat` | choix des voitures de référence (voir plus haut) |
| `reset-all.bat` | archive les annonces et repart de zéro |
| `review.bat "<url>"` / `review.bat --top 10` | revue d'offres par IA locale (Ollama) : points positifs / négatifs absents de l'évaluation, repris dans l'Excel |

Les annonces collectées (`data/`) et les résultats (`output/`) ne sont **pas** versionnés : un nouveau clone
commence par `batch\full.bat`.

## Revue d'une offre par IA locale (facultatif)

`batch\review.bat "<url>"` lit la page d'une annonce et demande à un modèle **local** (Ollama) ce qu'elle dit
et que l'indice ignore : accident ou réparation, options au-delà de la variante, garantie, conditions de vente...
Chaque point cite la page mot pour mot ; une citation introuvable écarte le point (hallucination probable).
Des mots signal (accident, Car-Pass, ex-leasing...) sont aussi repérés sans IA. Rapport : `output/reviews/`.

`batch\review.bat --top 10` (option `--segment A|B`) traite les 10 meilleures offres de la liste. Chaque revue est
mémorisée dans `data/offer_reviews.json` et n'est pas refaite (`--force` pour la refaire) ; l'estimation qui suit
ajoute à l'Excel les colonnes « Revue IA » (nombre de points, en rouge si un point négatif est fort),
« Revue IA : points clés », un lien vers le rapport et la « Confiance revue IA » : note de -1 (très mauvaise annonce)
à +1 (très bonne), calculée sans IA à partir des points à citation vérifiée, qui ajuste le prix estimé de $\pm$5 % au plus
(« Coef. Revue IA »).

`batch\full.bat` enchaîne automatiquement cette revue pour les 5 meilleures offres de chaque segment
(`--review-top N` pour en changer). Elle est sautée sans erreur si Ollama est injoignable ; `full.bat --no-review`
ou la variable `CARSCRAPPER_REVIEW=0` la désactivent.

- Ollama : variable `OLLAMA_BASE_URL` (ou `--ollama-url`), modèle `CARSCRAPPER_REVIEW_MODEL` (ou `--model`),
  par défaut `gemma4:12b`, qui tient dans 12 Go de VRAM : `ollama pull gemma4:12b` sur la machine Ollama.
- Site qui bloque la lecture : copier le texte de l'annonce dans un fichier et ajouter `--text-file page.txt`.

## Batches (Détails)

Les batchs permettent d'exécuter les différentes étapes du pipeline de manière isolée ou complète.

| Batch | Description |
|---|---|
| `full.bat` | Traitement complet : scraping $\rightarrow$ match $\rightarrow$ details $\rightarrow$ résolution $\rightarrow$ estimation. Les annonces non revues deviennent inactives. Puis revue IA (Ollama) des 5 meilleures offres de chaque segment. |
| `full-publish.bat` | Chaîne complète jusqu'à la publication : `full.bat` suivi de `upload_report.bat`. Aucun envoi si le traitement échoue. |
| `upload_report.bat` | Publie `output/public/` sur le site. Zip des fichiers et POST vers la route d'import. Vérifie la conformité (pas de prix estimé/indice/coefficients). |
| `reset-all.bat` | Archive les dossiers `data/` et `output/` dans `archives/` puis relance `full.bat`. |
| `update.bat` | Mise à jour rapide (3 premières pages par source) : nouvelles annonces, prix, retentatives de fiches. |
| `replay.bat` | Rejeu hors ligne après modification de `models.json` ou des règles. Refait le matching, la résolution et l'estimation. |
| `estimate.bat` | Estimation seule. Calcule l'indice et exporte les résultats (y compris `output/public/`). |
| `set_reference_variant.bat` | Choix des voitures de référence (obligatoire avant estimation). Enregistre dans `data/references.json`. |
| `simulate.bat` | Recalcule la simulation 1000 km de toutes les variantes de `models.json`, puis `resolve` + `estimate`. |
| `review.bat` | Revue d'offres par IA locale (Ollama, `gemma4:12b`). Analyse les points ignorés par l'indice (accidents, options, etc.). |
| `details-retry.bat` | Retente les fiches de détail en échec (même abandonnées après 3 essais). |
| `refresh-source.bat` | Après correction d'un scraper : re-scrape UNE source et relit ses fiches de détail, puis estimation. |
| `debug-renew.bat` | Diagnostic de la lecture des annonces Renew (km, SoH) : enregistre le HTML reçu. |
| `_env.bat`, `_estimate.bat`, `_review.bat` | Utilitaires internes (ne pas lancer directement). |

## Fichiers Python et fonctionnalités

| Fichier | Fonctionnalité |
|---|---|
| `pipeline.py` | Orchestration principale du flux de données (scrape $\rightarrow$ match $\rightarrow$ details $\rightarrow$ resolve). |
| `market_estimator.py` | Moteur de calcul du prix estimé, de l'indice d'opportunité et des étoiles. |
| `variant_resolver.py` | Sélection déterministe de la variante de modèle la plus probable. |
| `spec_hints.py` | Heuristiques pour extraire les informations de batterie et WLTP. |
| `offer_review.py` | Interface avec Ollama pour générer des revues d'offres par IA. |
| `public_export.py` | Génération des fichiers destinés à la publication (sans données privées). |
| `upload_report.py` | Envoi du package de publication vers le site Base44. |
| `excel_doc.py` | Génération de la documentation et des onglets explicatifs dans le fichier Excel. |
| `paths.py` | Centralisation des chemins de fichiers et des constantes du projet. |
| `model_catalog_matcher.py` | Correspondance entre les annonces scrapées et le catalogue de modèles. |
| `review_store.py` | Gestion et mise en cache des revues IA. |
| `stagestore.py` | Gestion de la persistance des données étape par étape du pipeline. |
| `brandfilter.py` | Filtrage des marques basé sur les scores de maturité EV. |
| `enrich_datasheets.py` | Enrichissement des données techniques des fiches. |
| `enrich_evdb.py` | Enrichissement de la base de données EV. |
| `algorithme_simulation_humaine.py` | Calcul des simulations de consommation réelle. |
| `scrapers (*scraper.py)` | Extraction des données sources (AutoScout24, MyWay, Spoticar, Renew, Cardoen). |

## Fichiers de données (JSON)

| Fichier | Description | Format / Contenu |
|---|---|---|
| `data/raw_listings.json` | Faits bruts et historique | Données brutes de chaque annonce, historique des prix, statut `active`, `details_at` / `details_failures`. |
| `data/catalog_matches.json` | Résultat du matching | Correspondance `(marque_id, modele_id)` ou raison du rejet pour chaque annonce. |
| `data/resolution_log.json` | Log de résolution | Détails sur la variante choisie, la méthode utilisée, les `pool_ids` et l'empreinte d'entrée. |
| `data/resolved_cars.json` | Cache final (TinyDB) | Données finalisées utilisées par l'estimateur. |
| `data/offer_reviews.json` | Magasin de revues IA | Revues générées par Ollama, indexées par URL normalisée. |
| `data/references.json` | Références de segment | Liste des voitures de référence choisies par segment (via `set_reference_variant.bat`). |
| `models.json` | Référentiel modèles | Liste exhaustive des variantes, données techniques et simulations de 1000 km. |
| `classification_marques_belgique-v3.json` | Scores de marques | Scores de maturité et de confiance par marque pour le filtrage et les coefficients. |

## Sorties et résultats

| Fichier / Dossier | Description | Format |
|---|---|---|
| `output/best_ev_opportunities.xlsx` | Résultat complet pour analyse locale | Classeur Excel avec indices, coefficients et revue IA. |
| `output/best_ev_opportunities.csv` | Résultat complet pour analyse locale | Version CSV du classeur Excel. |
| `output/public/` | Contenu destiné au site web | Classeur Excel sans données privées, rapports nettoyés. |
| `output/reviews/` | Rapports de revue IA détaillés | Fichiers Markdown (`.md`) pour chaque annonce revue. |
| `data/` | État du pipeline | Contient les fichiers de transition et les caches (`raw_listings`, `catalog_matches`, `resolution_log`, `resolved_cars`). |
| `archives/` | Historique | Archives des dossiers `data/` et `output/` lors de l'exécution de `reset-all.bat`. |

## Avertissements

- Outil personnel, partagé tel quel. Les estimations reposent sur des hypothèses et des données en partie
  estimées (signalées « à vérifier » dans les fichiers). Ce n'est pas un conseil d'achat.
- Respectez les conditions d'utilisation des sites consultés. Les scrapers limitent leur rythme de requêtes,
  et le scraper Ayvens a été retiré : son robots.txt interdit la collecte.

## Licence

[MIT](LICENSE) : libre à chacun de s'en servir.
