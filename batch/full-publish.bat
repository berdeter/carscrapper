@echo off
rem ===========================================================================
rem  full-publish.bat : TOUTE la chaine, du scraping a la publication sur le site.
rem    full.bat (scrape -> match -> details -> resolve -> estimation
rem              -> revue IA de TOUTES les offres -> estimation)
rem    -> upload_report.bat (zip output.zip -> POST sur le site)
rem  Par defaut la revue IA couvre tout le dataset (--review-top 10000), mais
rem  seules les offres pas encore revues sont traitees (data\offer_reviews.json) :
rem  la premiere fois c'est long, ensuite seules les nouvelles offres sont revues.
rem  L'envoi n'a lieu que si full.bat s'est termine sans erreur : un traitement
rem  interrompu ne publie jamais un Excel incomplet.
rem    full-publish.bat                  chaine complete puis publication
rem    full-publish.bat --dry-run        chaine complete, publication simulee
rem                                      (controle de structure + zip, aucun envoi)
rem    full-publish.bat --review-top 10  limite la revue aux 10 meilleures par segment
rem    full-publish.bat --no-review      sans revue IA (traitement rapide)
rem  Tous les autres arguments sont transmis a full.bat (donc au pipeline), ex. :
rem    full-publish.bat --headless
rem  Prerequis : variable d'environnement EV_INGEST_TOKEN (voir upload_report.bat).
rem  Pour publier sans retraiter : upload_report.bat
rem ===========================================================================
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
if not defined EV_INGEST_TOKEN (
  echo Variable d'environnement EV_INGEST_TOKEN non definie : jeton d'import du site manquant.
  echo Verifier avant de lancer un long traitement.
  exit /b 1
)
set "DRY="
set "ARGS="
set "HAS_TOP=0"
:args
if "%~1"=="" goto :run
if /i "%~1"=="--dry-run" (
  set "DRY=--dry-run"
  shift /1
  goto :args
)
if /i "%~1"=="--review-top" set "HAS_TOP=1"
set ARGS=%ARGS% %1
shift /1
goto :args
:run
if not defined DRY if exist PUBLICATION_DESACTIVEE.txt (
  echo [ERREUR] Publication desactivee dans ce dossier. Utiliser full.bat ou full-publish.bat --dry-run.
  exit /b 1
)
if "%HAS_TOP%"=="0" set "ARGS=%ARGS% --review-top 10000"
echo === Chaine complete + publication (%STAMP%) ===
call "%~dp0full.bat" %ARGS%
if errorlevel 1 goto :erreur
echo.
echo === Publication sur le site ===
call "%~dp0upload_report.bat" %DRY%
if errorlevel 1 goto :erreur_upload
echo.
echo Termine : traitement et publication.
exit /b 0
:erreur
echo.
echo [ERREUR] Traitement interrompu : rien n'a ete publie.
exit /b 1
:erreur_upload
echo.
echo [ERREUR] Traitement termine mais publication en echec. Relancer : upload_report.bat
exit /b 1
