CONTEXTE
L'envoi des données au site change de format : un fichier JSON (schema_version 2) remplace le classeur Excel zippé. Il
apporte aussi un HISTORIQUE par offre : dates de collecte, évolution du prix, retrait, et liste des offres similaires
(même variante), y compris les offres RETIRÉES. Les dates sont des dates de COLLECTE par l'outil (environ une fois par
jour), pas des dates de mise en ligne par le vendeur : le dire chaque fois que ces dates apparaissent. L'historique
commence le 2026-12-09.
Tout ce qui existe reste inchangé : étoiles, rang, filtres, road trip, revue IA, comparateur, /comprendre.
Ne pas coder en dur les segments « A » et « B » : un segment « C » arrive. Afficher la valeur reçue.

1. IMPORT (route /api/public-routes/ingest, authentification inchangée)
- Nouveau format : requête POST, Content-Type application/json, éventuellement Content-Encoding gzip. Taille acceptée :
  jusqu'à 15 Mo après décompression.
- Ancien format (archive zip avec classeur .xlsx) : continuer à l'accepter TEMPORAIREMENT avec le comportement actuel,
  puis le signaler dans la réponse (« format_obsolete »: true). Il sera retiré sur demande.
- Réponse : le résumé actuel (crees, mises_a_jour, prix_modifies, detail_prix, desactivees, erreurs…) + format
  (« json » ou « xlsx »), retirees, evenements_prix_ajoutes, offres_avec_historique, champs_ignores (liste).
- Structure de la charge utile (tous les noms sont en anglais, en minuscules avec « _ ») :
  {
    schema_version: 2, generated_at, data_date (AAAA-MM-JJ),
    offers: [ … ], retired_offers: [ … ], docs: [ … ]
  }
  Dates-heures : « AAAA-MM-JJ HH:MM:SS » (ou avec « T »), heure locale belge, sans fuseau.
- offers[] (offres ACTIVES) :
  id (12 caractères hexadécimaux, stable pour toute la vie de l'offre : c'est LA clé), status = « active »,
  brand, model, variant {id (peut être null), name}, segment, year, mileage_km, soh_percent, battery_kwh, wltp_km,
  dc_charge_kw, time_1000km_min, time_lost_min, highway_range_km, road_trip (OK, Long, Très long, Rédhibitoire,
  Impossible, Inconnu), brand_score (0 à 100), platform, winter_equipment, data_reliability,
  price {asking, initial, last_change_at (null si jamais modifié)}, first_seen_at, last_seen_at,
  history [ {at, price, event} ] avec event parmi first_collection, price_change, retirement, return,
  ranking {stars (1 à 5 ou null), rank (entier ≥ 1)}, source, url,
  review (objet ou null) {confidence (−1 à +1 ou null), summary (texte), key_points (texte), report_md (Markdown)}.
  Correspondance avec les anciennes colonnes : Marque=brand, Modèle=model, Variante=variant.name, Seg.=segment,
  Année=year, Kilométrage=mileage_km, SoH (%)=soh_percent, Batterie (kWh)=battery_kwh, WLTP (km)=wltp_km,
  Charge DC (kW)=dc_charge_kw, Temps 1000km (min)=time_1000km_min, Temps perdu (min)=time_lost_min,
  Autonomie autoroute (km)=highway_range_km, Road trip=road_trip, Confiance Marque=brand_score,
  Plateforme=platform, Équipement hiver=winter_equipment, Confiance revue IA=review.confidence,
  Prix Demandé (€)=price.asking, Étoiles=ranking.stars, Rang=ranking.rank, Fiabilité=data_reliability,
  Revue IA=review.summary, Revue IA : points clés=review.key_points, Rapport revue=review.report_md,
  Source=source, Lien Annonce=url.
- retired_offers[] (offres disparues du site du vendeur) : id, status = « retired », brand, model, variant,
  segment, year, mileage_km, soh_percent, battery_kwh, wltp_km, dc_charge_kw,
  price {initial, last_known, last_change_at}, first_seen_at, last_seen_at, retired_at, history, source.
  Ces objets n'ont NI url, NI ranking, NI review.
- docs[] : documentation publique, remplace les anciens onglets du classeur : {id, title, markdown}, avec id parmi
  lisez-moi, colonnes, methode, road-trip, revue-ia. Garder ceux du DERNIER import, effacer les anciens, les afficher
  sur /comprendre (rendu Markdown sûr : aucun HTML brut, aucun script, liens externes en rel="noopener nofollow").
  Même règle de rendu pour review.report_md.
- Garde-fous : répondre 422 en ne modifiant RIEN, avec la liste des erreurs (50 au maximum, chemin du champ + cause), si :
  schema_version différent de 2 ; id invalide ou en double (dans offers, dans retired_offers, ou entre les deux) ;
  champ obligatoire absent ; event inconnu ; date illisible ; retired_offers contenant url, ranking ou review ;
  doc avec un id inconnu ; présence d'un champ privé dont le nom contient « estimat », « index », « coef » ou
  « reference ». Les autres champs inconnus sont IGNORÉS et listés dans champs_ignores (compatibilité future).
- L'import est IDEMPOTENT : réimporter la même charge utile ne crée ni doublon d'offre ni doublon d'événement.
  Clé d'un événement : (id de l'offre, at, event).

2. BASE DE DONNÉES
- Offre : ajouter identifiant (texte, UNIQUE, indexé), variante_id (peut être vide), premiere_collecte,
  derniere_collecte, prix_initial, derniere_variation_prix (peut être vide), statut (« active » ou « retiree »),
  date_retrait (peut être vide), date_retrait_approximative (booléen, faux par défaut), dernier_prix_connu.
  Pour une offre active, dernier_prix_connu = prix demandé actuel.
- Nouvelle entité EvenementPrix : identifiant_offre, date, prix, type (premiere_collecte, changement_prix, retrait,
  reapparition). Unique sur (identifiant_offre, date, type).
- Une offre retirée garde TOUT ce qui est connu. Son lien vers l'annonce d'origine est EFFACÉ et n'est plus jamais
  affiché ni envoyé au navigateur.
- Rattrapage au premier import JSON : repérer les offres déjà en base par leur lien (url) et leur attribuer
  l'identifiant reçu. Les offres déjà désactivées avant cette version et jamais revues dans la charge utile
  deviennent « retiree », avec date_retrait = leur date de désactivation connue, sinon la date de cet import, et
  date_retrait_approximative = vrai ; elles n'ont pas d'historique de prix, c'est normal.

3. LOGIQUE D'IMPORT (remplace la notion actuelle de « désactivée »)
- Offre dans offers[] : statut « active » ; champs et événements de history ajoutés (upsert).
- Offre dans retired_offers[] : statut « retiree », date_retrait = retired_at, dernier_prix_connu = price.last_known.
- Offre connue du site mais présente dans AUCUNE des deux listes : « retiree », date_retrait = date de l'import,
  date_retrait_approximative = vrai, dernier_prix_connu = dernier prix en base, événement « retrait » ajouté.
- Offre « retiree » qui revient dans offers[] : redevient « active », lien rétabli, date_retrait vidée, événement
  « reapparition » si history n'en fournit pas.
- Les chiffres et classements (n° X sur N, étoiles, comparateur, accueil, statistiques, filtres) ne comptent QUE les
  offres actives. Les offres retirées n'apparaissent jamais dans la recherche, les cartes, le tableau ni le comparateur.

4. FICHE ANNONCE (/annonce/:id) — offre active
Ajouter, après le bloc Verdict, deux sections.
A) « Historique de l'offre » :
   - Synthèse : « Collectée pour la première fois le JJ/MM/AAAA à X € · dernière collecte le JJ/MM/AAAA ».
   - Si le prix a changé : « Prix modifié N fois, dernier changement le JJ/MM/AAAA », puis la liste chronologique des
     événements : date, prix, variation en € et en % par rapport au prix précédent (vert si baisse, rouge si hausse).
     Si au moins 2 points de prix : petit graphique en escalier prix/temps.
   - En petit : « Dates de collecte par l'outil, pas de mise en ligne par le vendeur. Une offre peut être en ligne
     depuis plus longtemps que sa première collecte. »
B) « Offres similaires » (même variante_id, offre courante exclue). Si variante_id est vide : « Variante non
   déterminée : pas de comparaison possible », rien d'autre.
   - Titre avec compteurs : « 12 offres similaires · 7 actives · 5 retirées ».
   - Liste (tableau sur ordinateur, cartes sur téléphone) avec EXACTEMENT : Variante, Année de mise en circulation,
     Kilométrage, Dernier prix connu, Statut (« Active » ou « Retirée le JJ/MM/AAAA »). Chaque ligne mène à sa fiche
     /annonce/:id (même pour une offre retirée).
   - Filtre de statut : Toutes (défaut) · Actives · Retirées. Tri par défaut : actives d'abord, puis kilométrage le plus
     proche de l'offre courante. Autres tris : prix, année, kilométrage, date de retrait.
   - Filtre et tri conservés dans l'URL (paramètres) pour partager le lien.

5. FICHE D'UNE OFFRE RETIRÉE (même route /annonce/:id)
- Bandeau en haut : « Offre retirée le JJ/MM/AAAA — dernier prix connu : X € » (si date_retrait_approximative :
  « retirée vers le JJ/MM/AAAA (date approximative) »).
- Afficher les caractéristiques connues. NE PAS afficher : étoiles, rang, verdict, road trip, revue IA, lien ou bouton
  vers l'annonce d'origine, bouton « comparer ».
- Garder « Historique de l'offre » (avec la ligne « Retirée le … ») et « Offres similaires » (point 4).
- Balise noindex sur ces pages.

6. RECHERCHE, ACCUEIL, COMPARATEUR : aucun changement visible. Aucun écran n'inclut une offre retirée.

7. COMPRENDRE, À PROPOS, GLOSSAIRE
- Glossaire : ajouter « Collecte » (« passage de l'outil sur les sites de vente, environ une fois par jour ») et
  « Offre retirée » (« annonce qui n'est plus présente chez le vendeur lors de la collecte : vendue, retirée ou modifiée.
  On ne peut pas savoir laquelle »).
- À propos : « Le site conserve l'historique des prix et des retraits des offres collectées depuis le 9 décembre 2026. »

8. VÉRIFICATIONS APRÈS MODIFICATION
- Un envoi au format zip/xlsx actuel est toujours accepté et réponse « format_obsolete ».
- Envoyer deux fois la même charge utile JSON : mêmes totaux, aucun événement en double.
- Une charge utile avec un id en double, un champ privé, ou une offre retirée contenant url renvoie 422 et n'écrit rien.
- Une offre retirée n'apparaît ni sur l'accueil, ni dans le comparateur, ni dans le calcul « n° X sur N ».
- Aucun lien vers l'annonce d'origine n'est envoyé au navigateur pour une offre retirée (vérifier la réponse réseau).
- La fiche d'une offre retirée s'ouvre depuis la liste des offres similaires, avec un historique complet.
- Le filtre « Retirées » de la liste des offres similaires fonctionne et se retrouve dans l'URL.
- Un review.report_md ou un doc contenant du HTML brut ou un script s'affiche comme texte inerte.
