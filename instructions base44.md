CONTEXTE
Nouvelle règle : le site ne montre plus, n'explique plus et ne stocke plus aucun prix estimé, indice d'opportunité,
coefficient ni voiture de référence. Le classement public est un nombre d'ÉTOILES (1 à 5) et un RANG. Le site explique
seulement les critères qui fondent les étoiles, sans formule ni pondération, en disant clairement que ce sont des choix
personnels de l'auteur. Tout le reste (filtres, road trip, revue IA, comparateur, fiches) est conservé.

1. IMPORT (route /api/public-routes/ingest et lecture du classeur et des rapports)
- Colonnes reçues dans l'onglet « Analyse Opportunités EV », dans cet ordre :
  Marque, Modèle, Variante, Seg., Année, Kilométrage, SoH (%), Batterie (kWh), WLTP (km), Charge DC (kW),
  Temps 1000km (min), Temps perdu (min), Autonomie autoroute (km), Road trip, Confiance Marque, Plateforme,
  Équipement hiver, Confiance revue IA, Prix Demandé (€), Étoiles, Rang, Fiabilité, Revue IA,
  Revue IA : points clés, Rapport revue, Source, Lien Annonce.
- Colonnes qui disparaissent : ne plus les exiger. Prix Neuf Réf. (€), Prix Estimé (€), Indice Opportunité,
  Indice si meilleure variante, et toutes les colonnes « Coef. … ».
- Nouvelles colonnes :
  • « Étoiles » : entier de 1 à 5, peut être vide (offre non classée). La cellule s'affiche « ★★★☆☆ » grâce à un format :
    lire la VALEUR brute (le nombre), pas le texte affiché.
  • « Rang » : entier, 1 = meilleure offre, toujours rempli. C'est le critère de tri.
  • « Confiance revue IA » : nombre de −1 à +1, vide si l'offre n'a pas de revue.
- Garde-fou : refuser l'import (422, rien n'est écrit) si l'en-tête contient une des colonnes disparues ou une colonne
  qui commence par « Coef. ». Exiger les colonnes Étoiles et Rang.
- Onglets de documentation reçus : « Lisez-moi », « Colonnes », « Méthode » (remplace « Méthode prix »), « Road trip »,
  « Revue IA ». Garder ceux du DERNIER import, effacer les anciens (dont « Méthode prix » et son exemple chiffré)
  et les afficher tels quels sur /comprendre. Ils sont déjà rédigés pour le public.
- Rapports reviews/*.md : la ligne « **Évaluation de l'outil** » ne contient plus ni prix estimé ni indice. La synthèse
  peut être remplacée par « _Synthèse non publiée : elle commentait l'estimation de prix._ ». Accepter les deux cas.

2. BASE DE DONNÉES
- Supprimer des entités les champs prix estimé, indice, indice si meilleure variante, prix neuf de référence,
  coefficients, et tout ce qui sert à « Modèles de référence » et à son historique (« Changements de référence »).
  EFFACER ces valeurs dans tous les enregistrements existants : annonces actives et inactives, historiques,
  documentation déjà importée.
- Ajouter : etoiles (entier, peut être vide), rang (entier), confiance_revue_ia (nombre, peut être vide).
- Aucune fonction serveur, réponse d'API ou donnée envoyée au navigateur ne doit encore contenir ces champs.

3. RECHERCHE (accueil, vues Tableau et Cartes)
- Accroche : remplacer « indice face au neuf » par « un classement en étoiles selon des critères assumés ».
  Ajouter sous la phrase « Pensé pour… » : « Les étoiles reflètent les priorités de l'auteur, pas une cote du marché. »
- Tableau : supprimer les colonnes PRIX ESTIMÉ et INDICE, ainsi que l'affichage « → 1,02 ». Ajouter une colonne
  ÉTOILES (★★★★☆, ou « — » si vide) juste après PRIX DEMANDÉ.
- Cartes : remplacer la pastille d'indice par les étoiles et supprimer PRIX ESTIMÉ.
- Tri : remplacer « Indice d'opportunité » par « Meilleures offres » (Rang croissant), qui reste le tri par défaut.
- Filtres : renommer le bloc « OPPORTUNITÉ » en « CLASSEMENT ». Y remplacer « Indice minimum » par « Étoiles minimum »
  (Indifférent, 2+, 3+, 4+, 5) et supprimer « Statut de l'indice » (À considérer / À négocier / Trop chère).
- Bloc REVUE : renommer « Fiabilité de l'estimation » en « Fiabilité des données ».
- Anciens liens partagés : ignorer sans erreur les paramètres d'URL liés à l'indice et trier par rang.

4. FICHE ANNONCE (/annonce/:id)
- En-tête : remplacer « 1,08 » par les étoiles.
- Bloc VERDICT : supprimer la formule de l'indice, PRIX ESTIMÉ, ÉCART et STATUT DE L'INDICE.
  À la place : les étoiles en grand, « n° X sur N offres classées », le prix demandé, le SoH et le verdict road trip,
  avec la phrase : « Les étoiles situent l'offre parmi celles collectées ce jour-là, selon les critères de l'auteur.
  Ce n'est ni une cote ni une estimation de valeur. »
- Supprimer entièrement « Comment le prix estimé est calculé » (la cascade depuis le prix neuf de référence) et la phrase
  sur les coefficients. La remplacer par une section courte « Ce qui compte dans le classement », SANS aucun chiffre,
  poids ni montant :
  prix demandé · temps perdu sur 1 000 km · âge et kilométrage · marque · plateforme · état de la batterie ·
  équipement d'hiver · contenu de l'annonce (revue IA).
  Terminer par : « Ces critères et leur importance sont des choix personnels de l'auteur. Détails sur la page
  Comprendre. » (lien vers /comprendre, section Méthode).
- Section Road trip : supprimer la ligne « Référence du segment — Segment X : … km ». Garder temps total, temps perdu,
  autonomie autoroute et temps sans recharge.
- Revue de l'annonce : afficher « Confiance revue IA » sous forme de libellé, et rien si l'offre n'a pas de revue :
  à partir de 0,5 « Annonce très rassurante » ; à partir de 0,15 « Annonce rassurante » ;
  au-dessus de −0,15 « Annonce neutre » ; au-dessus de −0,5 « Annonce à surveiller » ; sinon « Annonce préoccupante ».
  Ajouter en petit : « Cette appréciation influence un peu le classement. »
- Pied de page : remplacer « Les estimations reposent sur des hypothèses » par
  « Le classement repose sur des choix personnels de l'auteur ».

5. COMPARATEUR
- Supprimer les lignes Prix estimé, Indice d'opportunité et Statut.
- Ajouter en tête une ligne « Étoiles » (la meilleure valeur est celle qui a le plus d'étoiles) et une ligne « Rang »
  (la meilleure est la plus petite).
- Renommer « Fiabilité de l'estimation » en « Fiabilité des données ».
- Ajouter une ligne « Appréciation de l'annonce » (libellé du point 4).

6. COMPRENDRE (/comprendre)
- Titre de la page : « Comprendre le classement ». Sous-titre : « Comment les étoiles sont établies, sur quels critères,
  et pourquoi ce sont des choix personnels. »
- Sommaire et contenu : Lisez-moi, Méthode, Road trip, Revue IA, Colonnes, Petit glossaire, Limites à garder en tête,
  tirés du dernier classeur importé (point 1). La date « Généré le … » est celle de cet import.
- SUPPRIMER la section « Modèles de référence » et « Changements de référence » : la page ne parle plus de voiture
  de référence ni de prix neuf.
- Glossaire : supprimer l'entrée « Indice ». Ajouter :
  « Étoiles : de 1 à 5, la place de l'offre parmi celles collectées le même jour, selon les critères de l'auteur.
    Ce n'est ni une cote ni une estimation de valeur. »
  « Appréciation de l'annonce : ce que la revue IA retient du texte de l'annonce (garanties, options, accident,
    conditions de vente), de préoccupante à très rassurante. »
  Entrée « Variante » : remplacer « valorisée au pire cas » par « classée avec la version la moins favorable ».
- Limites : remplacer le premier paragraphe par « Les critères et leur importance traduisent les priorités de l'auteur
  (long trajet, marque, hiver). Ce ne sont pas des vérités universelles : d'autres priorités classeraient autrement
  les mêmes annonces. »

7. À PROPOS, MENTIONS LÉGALES, BANDEAUX
- À propos : remplacer « l'indice d'opportunité face à une voiture neuve de référence » par « un classement en étoiles
  établi selon les priorités de l'auteur », et « la fiabilité de l'estimation » par « la fiabilité des données ».
- Mentions légales (Responsabilité) et bandeau répété en bas des pages : « Le classement repose sur des choix
  personnels et ne constitue pas un conseil d'achat. Aucune estimation de valeur ni de prix n'est publiée. »
- Confidentialité : ne pas modifier.

8. VÉRIFICATIONS APRÈS MODIFICATION
- Sur l'accueil, une fiche, le comparateur et /comprendre, le HTML et les données reçues par le navigateur ne contiennent
  plus « prix estimé », « indice », « coefficient », « prix neuf » ni « référence du segment ».
- Un import de l'ancien classeur (avec Prix Estimé (€)) est refusé en 422 sans rien modifier.
- Le tri par défaut, le filtre Étoiles minimum et le comparateur fonctionnent avec des offres sans étoiles.

COMPLÉMENT : ÉTOILES PAR SEGMENT
- Les étoiles sont calculées séparément pour le segment A et pour le segment B : chacun a sa propre échelle.
  5 étoiles en A et 5 étoiles en B ne se comparent pas. Le dire partout où les étoiles sont expliquées
  (accueil, fiche, comparateur, glossaire) : « Les étoiles situent l'offre parmi celles de son segment. »
- « Rang » reste l'ordre de tri global (1 = meilleure). Il intercale A et B sans que l'un pénalise l'autre ;
  le tri par défaut « Meilleures offres » utilise toujours le Rang croissant.
- Fiche annonce : remplacer « n° X sur N offres classées » par « n° X sur N en segment A » (ou B). X = 1 + le nombre
  d'offres actives du même segment qui ont un Rang plus petit ; N = le nombre d'offres classées de ce segment.
- Comparateur : si les annonces comparées ne sont pas toutes du même segment, ne pas mettre de « meilleure valeur »
  sur les lignes Étoiles et Rang, et afficher sous le tableau : « Segments différents : les étoiles ne se comparent pas
  d'un segment à l'autre. »
- Filtre « Étoiles minimum » : inchangé, il s'applique aux étoiles du segment de chaque offre.
- Glossaire, entrée « Étoiles » : « de 1 à 5, la place de l'offre parmi celles de son segment (A ou B, classés
  séparément) collectées le même jour, selon les critères de l'auteur. Ce n'est ni une cote ni une estimation
  de valeur. »