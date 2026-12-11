@echo off
rem ===========================================================================
rem  full.bat : traitement COMPLET, du scraping jusqu'a l'estimation.
rem    scrape (toutes les pages) -> match -> details -> resolve -> estimation
rem    -> revue IA des meilleures offres (Ollama) -> estimation (colonnes Revue IA)
rem  - les annonces non revues sont marquees inactives (--mark-missing)
rem  - les fiches orphelines sont retirees du cache final (--prune, avec sauvegarde)
rem  Revue IA : 5 meilleures offres par segment, seulement celles pas encore revues ;
rem  sautee sans erreur si la tour Ollama est injoignable.
rem    full.bat --no-review            (traitement rapide, sans IA)
rem    full.bat --review-top 10        (10 meilleures offres par segment)
rem    set CARSCRAPPER_REVIEW=0        (desactive la revue par defaut sur ce PC ;
rem                                     setx pour le rendre permanent)
rem  Autres arguments transmis au pipeline, ex. :
rem    full.bat --scraper renew        (une seule source)
rem    full.bat --headless             (navigateur invisible)
rem ===========================================================================
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
set "REVIEW=1"
if "%CARSCRAPPER_REVIEW%"=="0" set "REVIEW=0"
set "REVIEW_N="
set "ARGS="
:args
if "%~1"=="" goto :run
if /i "%~1"=="--no-review" (
  set "REVIEW=0"
  shift /1
  goto :args
)
if /i "%~1"=="--review" (
  set "REVIEW=1"
  shift /1
  goto :args
)
if /i "%~1"=="--review-top" (
  set "REVIEW_N=%~2"
  shift /1
  shift /1
  goto :args
)
set ARGS=%ARGS% %1
shift /1
goto :args
:run
echo === Pipeline complet (%STAMP%) ===
"%PY%" src\pipeline.py --max-pages 200 --mark-missing --prune %ARGS%
if errorlevel 1 goto :erreur
call "%~dp0_estimate.bat"
if errorlevel 1 goto :erreur
if "%REVIEW%"=="1" (
  call "%~dp0_review.bat" %REVIEW_N%
  if errorlevel 1 goto :erreur
) else (
  echo.
  echo Revue IA desactivee.
)
echo.
echo Termine : output\best_ev_opportunities.xlsx
exit /b 0
:erreur
echo.
echo [ERREUR] Pipeline interrompu (voir les messages ci-dessus).
exit /b 1
