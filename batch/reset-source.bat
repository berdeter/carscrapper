@echo off
rem ===========================================================================
rem  reset-source.bat : oublie les annonces d'UNE source pour les re-scraper comme
rem  nouvelles (apres une correction du scraper : km, SoH, etc.).
rem    reset-source.bat renew                     simulation (rien n'est modifie)
rem    reset-source.bat renew --apply             applique (sauvegardes .bak-... dans data\)
rem    reset-source.bat renew --apply --reviews   efface aussi leurs revues IA memorisees
rem  Sources : renew, myway, cardoen, spoticar, autoscout24, 2ememain.
rem  Le scraping ne met a jour que le prix des annonces deja connues : sans cette
rem  commande, les anciennes fiches gardent leurs anciennes valeurs.
rem  Ensuite : update.bat (ou full.bat / full-publish.bat).
rem ===========================================================================
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
if "%~1"=="" (
  echo Usage : reset-source.bat ^<renew^|myway^|cardoen^|spoticar^|autoscout24^|2ememain^> [--apply] [--reviews]
  exit /b 1
)
"%PY%" src\reset_source.py %*
exit /b %errorlevel%
