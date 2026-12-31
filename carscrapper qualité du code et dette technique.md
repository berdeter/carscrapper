# carscrapper : qualité du code et dette technique

Revue de code du 30 décembre 2026 · branche `add-segent-C` (commit ea6b502)

## Synthèse

Le **cœur est mieux conçu que la périphérie** : le découpage en étapes rejouables, `StageStore`, `paths`, `references`, la publication filtrée et la revue d’offres sont solides. La dette se concentre à trois endroits :

1. `market_estimator.py`, le fichier le plus critique, est aussi l’un des plus difficiles à modifier, et il n’a aucun test.
2. Les scrapers ont chacun leur façon de faire le réseau, la pagination, la gestion d’erreur et l’extraction de texte. C’est là que se cachent des bugs réels.
3. Les outils d’enrichissement du catalogue (`enrich_datasheets`, `enrich_evdb`) sont gros, se recouvrent et écrivent dans `models.json`.

**Réduction de code** : sur environ 10 900 lignes, je vise 30 à 35 % sans perte de fonction utile, à condition de retirer `enrich_evdb.py`. Sans ce retrait, plutôt 28 %. 40 % est réaliste sur certains fichiers, pas sur l’ensemble. Ce sont des estimations de lecture, pas des mesures.

## À corriger avant tout refactoring

| Problème | Conséquence | Correction | Preuve | Statut |
| --- | --- | --- | --- |
| Collecte partielle considérée comme complète (AutoScout ; même logique lue dans Cardoen, MyWay, Spoticar, Renew) | Avec `full.bat` (`--mark-missing --prune`), une page en erreur fait passer des annonces vivantes pour disparues et les retire du cache final | Mettre `complete = False` à toute sortie sur erreur, comme le fait déjà 2ememain | Reproduit (HTTP 503 en page 2) | Corrigé |
| `reset_source.py --reviews` n’efface rien | Il cherche au mauvais niveau du JSON (`records` ignoré) | Passer par `StageStore` | Reproduit | corrigé |
| `enrich_datasheets`, `appliquer()` : un seul champ confirmé pose `verification_donnees` sur toute la variante | Les autres champs ne seront plus jamais vérifiés | Vérification champ par champ | Lu dans le code | corrigé |
| `enrich_datasheets`, `appliquer_choix()` : la capacité brute peut être écrite comme capacité utile, et des valeurs empruntées à une variante voisine sont marquées vérifiées | Données fausses qui entrent dans la simulation, donc dans le prix | Refuser l’ajout, ou marquer « estimé » | Lu dans le code | corrigé |
| `deuxiememainscraper._apply_detail` : sans prix, année ou km structurés, on lit le **HTML entier** de la page | Valeur prise dans une publicité ou un script | Limiter au titre, à la description et aux attributs | Lu dans le code | non corrigé |

## Tableau de priorisation

Qualité : **A** bon, **B** correct, **C** à simplifier, **D** à réorganiser. Criticité : **1** fausse le classement ou le site, **2** alimente les données, **3** outil annexe.

| Fichier | Lignes → cible | Crit. | Qualité | Action | Statut |
| --- | --- | --- | --- | --- | --- |
| market\_estimator.py | 1026 → 680 | 1 | D | Refactorer en premier | à faire |
| enrich\_datasheets.py | 1521 → 900 | 2 | D | Corriger, puis découper | à faire |
| renewscraper.py | 565 → 350 | 2 | C | Simplifier | à faire |
| mywayscraper.py | 393 → 230 | 2 | C | Simplifier | à faire |
| deuxiememainscraper.py | 424 → 280 | 2 | C | Simplifier | à faire |
| cardoenscraper.py | 278 → 150 | 2 | D | Réécrire | à faire |
| autoscoutscraper.py | 299 → 220 | 2 | B | Socle commun | à faire |
| spoticarscraper.py | 324 → 250 | 2 | B | Socle commun | à faire |
| excel\_doc.py | 802 → 620 | 1 | C | Avec l’estimateur | à faire |
| offer\_review.py | 830 → 660 | 2 | B | Découper, sans urgence | à faire |
| enrich\_evdb.py | 623 → 0 | 3 | C | Retirer si inutilisé | à faire |
| pipeline.py | 618 → 560 | 1 | B | Retouches | à faire |
| variant\_resolver.py | 414 → 300 | 1 | B | Retirer le LLM | à faire |
| model\_catalog\_matcher.py | 204 → 140 | 1 | C | Simplifier, données dans le catalogue | à faire |
| algorithme\_simulation\_humaine.py | 364 → 240 | 1 | B | Supprimer les restes de la v1 | à faire |
| analyzer.py | 232 → 0 | 3 | — | Supprimer (code mort) | à faire |
| debug\_renew.py | 105 → 0 | 3 | — | Supprimer | à faire |

## Cœur du calcul

### market\_estimator.py — D, criticité 1

- Une classe fait tout : aplatir les données, calculer, classer, afficher, écrire CSV et Excel.
- `write_workbook` est une longue chaîne de `if col_name == …`. `_flatten_record`, `_compute_valuation` et `process_and_export` sont aussi très complexes.
- Ajouter une colonne oblige à toucher `key_columns`, `rename_map`, les formats, `PRIVATE_COLUMNS` et `excel_doc`. Un oubli peut publier un coefficient qui ne porte pas le préfixe « Coef. ».
- Le constructeur a plus de vingt paramètres, qui semblent presque tous rester à leur valeur par défaut.

**Cible** : `valuation.py` (fonctions pures, une par coefficient), `columns.py` (une seule table : clé, titre, format, publiable, aide) et `workbook.py`. Cette table supprime à elle seule la plupart des répétitions.

### algorithme\_simulation\_humaine.py — B, criticité 1

La docstring est claire et le bilan d’énergie bien pensé. En revanche, `simuler_recharge` et plusieurs attributs de résultat ne sont lus nulle part (signalés par `vulture`). `main()` vise par défaut `model.json` au lieu de `models.json` (sans effet via `simulate.bat`). Le commentaire final demande de mettre à jour `ref_sim_min` à la main, ce qui n’est plus vrai.

### variant\_resolver.py — B, criticité 1

L’enchaînement des règles, avec une trace de la méthode retenue, est le meilleur morceau du projet. Le chemin LLM, désactivé par défaut, représente environ un quart du fichier avec son cache et sa gestion d’erreur : s’il ne sert plus, le retirer allège aussi `pipeline.py`.

### spec\_hints.py — B, criticité 1

Bonne idée de séparer les déductions des faits. La table par marque, modèle et puissance double toutefois `models.json` : à terme, ces valeurs devraient venir du catalogue. Le chargement de règles externes et `dump_default` ne sont appelés nulle part.

### model\_catalog\_matcher.py — C, criticité 1

Les exceptions sont codées en dur dans des expressions régulières (liste de modèles Stellantis répétée deux fois, liste d’indices électriques). Elles devraient être des champs de `models.json`. Le second essai via `_clean_for_matching` refait un nettoyage déjà fait. Le bloc `__main__` est un reste d’essais.

### references.py — A, criticité 1

Clair, validé, messages d’erreur utiles. Rien à faire.

### brandfilter.py — C, criticité 1

Il n’exclut plus sur le score : il reste un test « marque connue » écrit avec un seuil, une classe et des imports en double. Une fonction de quelques lignes suffit.

## Pipeline et stockage

### pipeline.py — B, criticité 1

Architecture saine et bien documentée : étapes persistées, empreinte de résolution, échecs de fiches retentés. À retoucher : la découverte des scrapers par `glob` et `importlib` (une liste explicite est plus sûre et plus courte), `run_all` inutilisé, et la gestion des fiches orphelines, qui découle du second stockage décrit ci-dessous.

### cache.py — C, criticité 1

`resolved_cars.json` passe par TinyDB alors que tout le reste utilise `StageStore`. Deux formats, deux façons d’écrire, et une écriture non atomique ici. `ensure_present` et `ensure_all_present` sont morts. **Passer à `StageStore` et régénérer le fichier à chaque `resolve`** supprime `cache.py`, la logique d’orphelins, `--prune` et la dépendance TinyDB.

### stagestore.py, paths.py — A

Petits, nets, prudents face à un fichier illisible. À garder tels quels.

### cardata.py — B

Le contrat des scrapers est bien formulé. `scrape_details` reçoit parfois un objet enveloppe (`hasattr(listing, "listing")`), héritage disparu que plusieurs scrapers testent encore.

## Scrapers

**Problème commun** : requête, délai entre requêtes, reprises, 404/410, pagination et lecture du texte sont réécrits dans chaque fichier. Un `HttpScraper` commun (session, politesse, erreurs, boucle de pages, indicateur `complete`) et le déplacement des extractions dans `carhelper.py` corrigeraient le bug de collecte partielle à un seul endroit. Le bloc `__main__` de test, recopié dans chaque scraper, fait double emploi avec `pipeline.py --scraper`.

### cardoenscraper.py — D, criticité 2

Le plus « vibe codé » : imports répétés jusqu’à trois fois, imports en bas de fichier, sélecteurs devinés avec plusieurs replis, `except Exception: pass`, message « TEST AUTOSCOUT24 ». Le prix d’une fiche peut venir de n’importe quel montant de la page. À réécrire à partir de pages enregistrées comme jeux de test.

### renewscraper.py — C, criticité 2

- Le préfiltre `_SEGMENT_PATTERNS` n’est actif que dans le `__main__` : environ 40 lignes sans effet dans le pipeline.
- `brand_json_path` et `min_brand_score` sont des paramètres jamais lus.
- Le filtre de marque est fait ici **et** à l’étape `match`, contre la règle de `CLAUDE.md`.
- Trois couches d’extraction (carte, fiche, texte libre) relisent les mêmes champs.

### mywayscraper.py — C, criticité 2

L’API est structurée, donc ce scraper devrait être le plus court. Neuf paramètres de construction ne sont jamais changés, la requête GraphQL demande des champs inutilisés, et `scrape_details` recopie les champs un à un. `has_service_history=True` est une supposition, contraire à la règle « faits seulement ».

### deuxiememainscraper.py — C, criticité 2

Le seul qui signale correctement une collecte incomplète. Il réimplémente l’extraction de puissance et d’attributs, avec deux fonctions d’attributs presque identiques. Le fichier commence par un BOM, ce qui gêne certains outils d’analyse.

### autoscoutscraper.py — B, criticité 2

Lecture du JSON de la page et découpe par tranches de prix : bien pensés. Les conversions `_to_float`, `_to_int` et `_year_of` doublent `carhelper`.

### spoticarscraper.py — B, criticité 2

Le piège de pagination est documenté et l’analyse du HTML est séparée du navigateur. `_parse_card` est très long : séparer le JSON embarqué et le HTML. Le lancement de Playwright devrait passer par `browser_fetch`.

### carhelper.py — B

Bonnes fonctions pures, qu’il faut utiliser partout. La classe conserve `cache` et `enrich_details`, qui ne servent plus : des fonctions de module suffisent.

## Publication et documentation

### public\_export.py — A, criticité 1

Défense claire contre la fuite du prix estimé. Le nettoyage du texte libre par expressions régulières reste fragile par nature : à couvrir par quelques tests.

### upload\_report.py — B, criticité 1

Contrôles utiles avant envoi et erreurs lisibles. `check_structure` pourrait être une liste de petites règles.

### excel\_doc.py — C, criticité 1

La classe `DocSheet` est propre. Le reste est du texte mêlé au code, qui **a déjà dérivé** : les colonnes parlent des segments A et B alors que le C existe (`CLAUDE.md` aussi). Sortir les textes dans des fichiers Markdown à variables et tirer l’aide des colonnes de la table unique.

### review\_store.py — A, criticité 2

Petit et bien expliqué.

### offer\_review.py — B, criticité 2

Le contrôle des citations est une très bonne protection. Le fichier mêle lecture de page, prompt, appel Ollama, rapport et ligne de commande : quatre modules le rendraient plus lisible. La règle d’hiver et ses libellés sont **recopiés** de l’estimateur : à partager.

## Enrichissement du catalogue

### enrich\_datasheets.py — D, criticité 2

- Les garde-fous sont sérieux (chiffres vérifiés dans la page, deux sources concordantes, robots.txt).
- Mais quatre métiers tiennent dans un fichier : accès web poli, extraction par IA, rapprochement, application des choix.
- `traiter_modele`, `appliquer_choix` et `versions_orphelines` sont les fonctions les plus complexes du dépôt avec `score_version`.
- La branche « Supprimer » est morte : `rems` est toujours vide.
- Le repli par LLM pour lire « Ajouter / Ignorer » est inutile avec un format strict.
- Les tests intégrés passent : les déplacer dans `tests/`.

### enrich\_evdb.py — C, criticité 3

Il duplique `recompute`, le rapprochement, le robots.txt, le cache et l’écriture de `models.json`. `enrich_datasheets` se présente comme la solution « sans EV Database ». **Si tu ne l’utilises plus, le retirer.** Sinon, partager le socle.

### browser\_fetch.py — A

Court et ciblé. C’est l’endroit naturel pour tout l’usage de Playwright.

### marquer\_lachaineev.py et extraire\_lachaineev.py — B et C, criticité 3

Le premier est lisible mais redéfinit `norm` et la lecture des années. Le second est écrit en style condensé, hors de `src/` : acceptable pour un outil ponctuel.

## Outils annexes

- `priorites_modeles.py` (B) : correct, avec une ligne de tableau construite de façon illisible.
- `reset_source.py` (C) : bug ci-dessus, lit et écrit le JSON à la main, ignore `paths`.
- `debug_renew.py` : diagnostic d’un bug passé, à supprimer.
- `analyzer.py` : importé nulle part, dépend de LangChain, à supprimer.

## Répétitions transverses

| Ce qui est répété | Où | Cible | Statut |
| --- | --- | --- | --- |
| Normalisation de texte | 11 fonctions dans 11 fichiers | `text.py` | à faire |
| Parcours marque, modèle, variante et écriture CRLF de `models.json` | estimateur, références, revue, enrichissements, marquage | `catalog.py` | à faire |
| Années de génération | résolveur, deux enrichissements, marquage | `catalog.py` | à faire |
| Puissance, batterie, WLTP, km dans du texte | scrapers, `spec_hints`, résolveur | `carhelper` | à faire |
| Règle d’équipement d’hiver | estimateur, revue, documentation | une seule fonction | à faire |
| Client Ollama | résolveur, analyzer, revue, deux enrichissements | `ollama.py` | à faire |

## Plan proposé

1. **Corriger les bugs** du premier tableau. - en cours
2. **Poser un filet** : sur une copie des données, figer le CSV de l’estimateur et `resolution_log.json`, puis comparer après chaque changement. Ajouter quelques pages HTML enregistrées pour les scrapers.
3. **Supprimer le code mort** : `analyzer.py`, `debug_renew.py`, méthodes et paramètres inutilisés (environ 400 lignes, risque faible).
4. **Créer `catalog.py` et `text.py`**.
5. **Refactorer l’estimateur** autour de la table des colonnes.
6. **Unifier les scrapers**, un par un, en commençant par Cardoen.
7. **Découper l’enrichissement** après avoir décidé du sort d’`enrich_evdb.py`.

## À savoir aussi

Le dépôt est public et les URL de recherche contiennent des coordonnées précises près de Liège (`spoticarscraper.py`), ce que `CLAUDE.md` interdit. Les mettre dans un fichier de configuration non versionné règle le présent, mais elles restent dans l’historique Git.

## Portée de la revue

J’ai lu le code de la branche `add-segent-C`, avec des lignes longues tronquées et `excel_doc.py` lu en partie seulement. J’ai lancé des outils d’analyse, les tests intégrés des deux enrichissements (ils passent) et deux reproductions de bugs. Les scrapers n’ont pas été exécutés contre les vrais sites. Les fichiers propres à `historique-json` (`history_export.py`, `ingest_payload.py`) ne sont pas couverts : à revoir avant la fusion.
