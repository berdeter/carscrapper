@echo off
rem ===========================================================================
rem  debug-renew.bat : diagnostic de la lecture du kilometrage et du SoH Renew.
rem    debug-renew.bat                  annonce VEH_879106477 (par defaut)
rem    debug-renew.bat VEH_220100364    une autre annonce Renew
rem  Verifie la version de renewscraper.py chargee, le HTML recu, le parsing de la
rem  fiche et de la carte, et ce qui est deja stocke dans data\*.json.
rem  Sauvegarde le HTML recu dans data\debug_renew_detail.html.
rem ===========================================================================
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
"%PY%" src\debug_renew.py %*
exit /b %errorlevel%
