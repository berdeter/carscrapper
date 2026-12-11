# carscrapper

Outil personnel d'aide au choix d'une voiture électrique d'occasion (Belgique, segments A et B).
Langue du projet : français (code commenté, messages, documentation).

## Ce que calcule l'outil

`MarketEstimator` ne donne PAS une valeur de marché : il compare chaque annonce à une voiture de
**référence neuve** par segment, choisie par l'utilisateur (`data/references.json`, via `batch/set_reference_variant.bat` ;
seuls `variante_id` et prix neuf y sont stockés, le reste est relu dans le catalogue par `references.py`).
Aucune référence en dur dans le code : l'estimateur refuse de tourner (`MissingReferenceError`) tant qu'un segment n'en a pas.
`Indice Opportunité` = prix estimé / prix demandé ; **< 1 : mieux vaut acheter la référence neuve.**
Prix estimé = prix neuf de la référence × coef. électrique (simulation 1000 km) × coef. âge/km × coef. marque
× coef. plateforme × coef. SoH × coef. hiver × coef. revue IA.

- Coef. Plateforme : champ `plateforme` de chaque variante (dediee 1,00 / multi_energie 0,95 / convertie 0,90, ×0,95 si batterie « air passif »),
  relatif à la plateforme de la variante de référence du segment. Chaque `plateforme` indique sa `source` et sa `confiance`
  (vérifiées par Bernard le 26/11/2026) : documenter la source de toute nouvelle valeur.
- Coef. SoH : SoH mesuré / SoH attendu pour l'âge. L'usure normale est déjà dans la décote d'âge : ne pas la compter deux fois.
- Coef. Hiver : champ `hiver` de chaque variante (chimie NMC/LFP, pompe à chaleur, préconditionnement batterie, sièges,
  volant et pare-brise chauffants, préclimatisation à distance). **Bonus seul** (max +4 %, `winter_max_bonus`), non relatif
  à la référence : ne comptent que « serie » (et NMC) de confiance haute ou moyenne ; option / selon finition / inconnu = 0,
  car invérifiable sur l'annonce. Relu dans `models.json` à chaque estimation (`estimate.bat` suffit). Données initiales
  du 05/12/2026 : PAC / préconditionnement vérifiés sur le web pour les modèles des annonces (sources dans `remarque`),
  le reste écrit de mémoire et à vérifier. Un rapport d'IA externe (Gemini) n'est pas une source : vérifier chaque « série ».
- Coef. Revue IA : 1 + `ai_max_adjust` (5 %) × note de confiance de l'annonce, de -1 (accident réparé...) à +1 (garanties,
  équipements valorisants). Note calculée **sans IA** par `review_store.confidence` (tanh de la somme sens × impact × certitude)
  sur les seuls points à citation vérifiée ; atouts fiscaux (« TVA déductible ») ignorés. Pas de revue -> 1,0.
- Étoiles (1 à 5) : **par segment**, intervalle [min, max] des indices du segment découpé en 5 parts égales
  (`segment_scores`, `stars_from_scores`) : la référence d'un segment ne pénalise pas l'autre. Rang = tri global sur la
  position dans l'échelle du segment (à égalité, prix croissant).
- Variante incertaine : valorisée au **pire cas** parmi `variantes_possibles`.
- Road trip (temps perdu vs thermique) : OK < 30 min, Long < 60, Très long ≤ 90, Rédhibitoire > 90 ; exclusion en segment B seulement.
- Segment A = voiture urbaine pour un usage différent (sorties occasionnelles, recharge sur bornes pendant les courses) : le road trip y est indicatif.

## Pipeline (`src/pipeline.py`)

`scrape → match → details → resolve`, puis `src/market_estimator.py`. Chaque étape persiste son résultat
et se rejoue seule, sans refaire les précédentes :

| Fichier | Écrit par | Contenu |
|---|---|---|
| `data/raw_listings.json` | scrape, details | faits bruts, historique de prix, `active`, `details_at` / `details_failures` |
| `data/catalog_matches.json` | match | (marque_id, modele_id) ou raison du rejet |
| `data/resolution_log.json` | resolve | variante choisie, méthode, `pool_ids`, empreinte d'entrée |
| `data/resolved_cars.json` | resolve | cache final (TinyDB) lu par l'estimateur |
| `data/offer_reviews.json` | `review.bat` (`offer_review.py`) | revues IA par annonce, lues par l'estimateur (colonnes « Revue IA ») |
| `data/references.json` | `set_reference_variant.bat` | voitures de référence choisies (conservé par `reset-all`) |
| `output/best_ev_opportunities.xlsx` / `.csv` | estimateur | résultat complet à consulter (local) |
| `output/public/` | estimateur (`public_export.py`) | ce qui part sur le site : classeur sans prix estimé, indice ni coefficients, rapports nettoyés |
| `models.json` | à la main + simulateur | référentiel modèles/variantes et simulations 1000 km |
| `classification_marques_belgique-v3.json` | à la main | scores de marque : filtre ≥ 55 (`BrandFilter`) et coef. marque ; axe `maturite_ev` issu des études USCALE |

Tous les chemins viennent de `src/paths.py` (indépendants du dossier courant) : sources et référentiels à la racine,
état du pipeline dans `data/`, résultats dans `output/` (tous deux non versionnés). Les cas d'usage
courants sont dans `batch/` : voir `batch/LISEZMOI.txt` avant d'en ajouter un.

## Revue d'une offre (`src/offer_review.py`, `batch/review.bat`)

Hors pipeline : écrit `data/offer_reviews.json` (clé = URL normalisée, `review_store.url_key`) et
`output/reviews/`. Une revue mémorisée n'est pas refaite sans `--force`. `MarketEstimator` lit ce magasin via
`review_store.summary` pour les colonnes « Revue IA » et la note de confiance (Coef. Revue IA, voir plus haut). Le modèle
ne reçoit **ni prix estimé ni indice** (`CSV_FIELDS_FOR_PROMPT`) : sa revue ne doit pas juger son propre effet sur le prix,
et ses rapports sont publiés. Contexte relu dans l'export CSV,
`data/resolved_cars.json` et `models.json` (équipement hiver crédité / non crédité, mêmes règles que l'estimateur :
garder `winter_split` aligné sur `MarketEstimator._winter_items`). Appel direct de l'API Ollama `/api/chat` avec
un schéma JSON (`format`), sans LangChain. Garde-fou : tout point dont la `citation` est introuvable dans le texte
de la page est écarté (`check_points`) ; ne pas l'assouplir. Le texte réellement envoyé au modèle est conservé
(`*.page.txt`) pour vérifier un rapport.

## Publication sur le site (`src/public_export.py`, `src/upload_report.py`)

Le site (Base44) ne montre **jamais** le prix estimé ni l'indice d'opportunité : il classe par « Étoiles » et « Rang ».
L'estimateur écrit `output/public/` : même onglet d'analyse sans `PRIVATE_COLUMNS` (résultat brut et tout ce qui permet de
le recalculer : prix neuf de référence, coefficients), documentation en mode `public` : aucun calcul de prix expliqué, onglet « Méthode » = critères
qualitatifs présentés comme choix de l'auteur, sans formule, poids, coefficient ni voiture de référence (qui, pour les
étoiles, calculées par segment, ne change pratiquement pas l'ordre), rapports `.md` passés par `sanitize_report` (pas de `.page.txt`). `upload_report.py` envoie ce dossier et
**refuse** un classeur avec une colonne privée ou un rapport où `find_leaks` trouve un prix estimé / indice chiffré.
Toute nouvelle colonne de calcul : décider si elle est publiable (sinon l'ajouter à `PRIVATE_COLUMNS` ; « Coef. … » l'est d'office).

## Documentation du classeur (`src/excel_doc.py`)

L'export Excel contient, après l'onglet d'analyse, les onglets Lisez-moi, Colonnes, Méthode prix, Road trip et Revue IA,
plus une info-bulle par en-tête de colonne (dictionnaire `COLUMNS`). Les valeurs chiffrées sont relues dans `MarketEstimator`
et le simulateur ; le texte est écrit à la main : **toute nouvelle colonne ou règle de calcul se documente aussi dans `excel_doc.py`**.

## Responsabilités (une seule place par règle)

- **Scrapers** (`*scraper.py`, héritent de `CarScraperBase`) : extraient uniquement ce que le site affirme. Aucune déduction.
  `scrape_details` **lève une exception** en cas d'échec (`DetailsGoneError` si 404/410, sinon `DetailsFetchError`) :
  renvoyer l'annonce inchangée la ferait passer pour lue.
- **`SpecHints`** : heuristiques batterie / WLTP déduites (tables, regex sur titre et URL).
- **`VariantResolver`** : seul endroit qui choisit une variante, par règles déterministes
  (année ±1, batterie nominale puis utile, mots-clés, puissance, année stricte, WLTP). Le LLM est désactivé par défaut (`--llm`).
- Toute modification d'une règle de résolution : incrémenter `RULES_VERSION` (ou `VERSION` dans `spec_hints.py`),
  sinon `resolve` réutilise les anciennes décisions via l'empreinte.
- Une variante mal résolue se corrige d'abord **dans les données** de `models.json` :
  `mots_cles` (variante) et `donnees_techniques.puissance_moteur_kw` (nombre ou liste), puis `batch/replay.bat`.

## Pièges connus

- Encodage : tout fichier JSON s'écrit en **UTF-8** (TinyDB reçoit `encoding="utf-8"`, sinon Windows écrit en cp1252).
  `models.json` est en CRLF, indentation 2, `ensure_ascii=False` : préserver ce format en le réécrivant.
- `StageStore` refuse un fichier illisible : ne jamais contourner en repartant d'un magasin vide (perte de l'historique).
- `--mark-missing` n'est valable que si `--max-pages` couvre tout le catalogue de la source.
- Spoticar : le champ `maximumPowerHP` est en **kW**, converti en ch par le scraper.
- Les `simulation_humaine_1000km` de `models.json` sont relues à chaque `resolve` (annonces) et à chaque estimation (références).
- Données techniques ajoutées par Claude (puissances, mots-clés, futures puissances AC) : signalées « à vérifier », à confirmer par Bernard.

## Vérifier un changement

Pas de tests automatisés. Avant de modifier les fichiers de données réels, travailler sur une copie des JSON
et comparer `data/resolution_log.json` avant/après (méthode, variante) : toute résolution qui change doit être justifiée.

## Git

Dépôt **public** (licence MIT), travaillé depuis deux PC Windows. Versionnés : code, `batch/`, référentiels
(`models.json`, `classification_marques_*.json`), documentation. Non versionnés (`.gitignore`) : annonces scrapées,
`data/`, `output/`, `archives/`, `.venv`.
- L'historique Git remplace les copies de sauvegarde : plus de `bkp/` ni de fichiers `.before-*`.
- Rien de personnel dans le dépôt : identifiants, coordonnées précises, adresses e-mail, données d'annonces.
- `.gitattributes` désactive la conversion des fins de ligne : préserver CRLF dans `models.json` et les `.bat`.
