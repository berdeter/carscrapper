@echo off
rem ===========================================================================
rem  refresh-source.bat : re-scrape UNE source ET relit ses fiches de detail
rem  (km, SoH, WLTP...), puis estimation. A utiliser apres la correction d'un scraper.
rem    refresh-source.bat renew
rem    refresh-source.bat myway --max-pages 50
rem    refresh-source.bat Deuxieme --max-pages 5   (2ememain.be)
rem  Equivaut a : pipeline --scraper <source> --refresh-details. Les etapes suivant le
rem  scraping ne portent que sur les annonces vues dans CE scraping : seules les fiches
rem  de la source sont relues (pas les autres sites). Pas de --mark-missing : un
rem  scraping partiel ne dit pas quelles annonces ont disparu.
rem  Les nouvelles valeurs ecrasent les anciennes (valeurs non nulles seulement).
rem  Ensuite, pour publier : upload_report.bat
rem ===========================================================================
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
if "%~1"=="" (
  echo Usage : refresh-source.bat ^<renew^|myway^|cardoen^|spoticar^|autoscout^|Deuxieme^> [options du pipeline]
  exit /b 1
)
set "SRC=%~1"
shift /1
set "ARGS="
:args
if "%~1"=="" goto :run
set ARGS=%ARGS% %1
shift /1
goto :args
:run
echo === Rafraichissement de la source %SRC% (%STAMP%) ===
"%PY%" src\pipeline.py --scraper %SRC% --refresh-details --max-pages 200 %ARGS%
if errorlevel 1 goto :erreur
call "%~dp0_estimate.bat"
if errorlevel 1 goto :erreur
exit /b 0
:erreur
echo [ERREUR] Rafraichissement interrompu.
exit /b 1
