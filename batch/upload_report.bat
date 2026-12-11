@echo off
rem ===========================================================================
rem  upload_report.bat : envoie le dossier output\public (classeur Excel SANS prix
rem  estime, indice ni coefficients + reviews\*.md nettoyes, ecrit par l'estimation)
rem  au site Carscrapper Belgique : zip output.zip puis POST sur la route d'import.
rem  Un dossier contenant encore ces donnees (ex. --dir output) est refuse avant envoi.
rem    upload_report.bat                      envoie le dossier output\public
rem    upload_report.bat --dry-run            controle la structure et cree le zip,
rem                                           sans rien envoyer
rem    upload_report.bat --keep-zip           garde output.zip dans le dossier courant
rem    upload_report.bat --dir autre\dossier  envoie un autre dossier que output\public
rem    upload_report.bat --url https://...    autre site (test, pre-production)
rem    upload_report.bat --timeout 600        delai d'attente en secondes (300 par defaut)
rem  Le jeton est lu dans la variable d'environnement EV_INGEST_TOKEN (en-tete
rem  x-ingest-token, secret INGEST_TOKEN du site). L'adresse du site vient de
rem  EV_INGEST_URL, sinon de la valeur par defaut ci-dessous.
rem  L'import cree les nouvelles offres, met a jour les prix modifies et desactive les
rem  offres disparues. Avant envoi, refus local si le classeur contient un prix estime,
rem  un indice, un coefficient, ou s'il manque Etoiles, Rang ou la documentation
rem  publique (Lisez-moi, Colonnes, Methode, Road trip, Revue IA). Si la structure du zip
rem  n'est pas conforme, le site refuse (422) et ne modifie rien.
rem  Code retour 0 = succes, 1 = echec (utilisable depuis full.bat).
rem ===========================================================================
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
if not defined EV_INGEST_URL set "EV_INGEST_URL=https://ev-score-belgium.base44.app"
if not defined EV_INGEST_TOKEN (
  echo Variable d'environnement EV_INGEST_TOKEN non definie : jeton d'import du site manquant.
  exit /b 1
)
"%PY%" src\upload_report.py %*
exit /b %errorlevel%
