@echo off
rem  datasheets.bat : complete models.json depuis des fiches techniques web (sans EV Database).
rem    Essai sur un modele :  datasheets.bat --models audi_q4_etron --limit 1
rem    Nuit complete       :  datasheets.bat --segment C --min-interval 5
rem    Ecrire les valeurs   :  datasheets.bat --apply   (reprend le cache, ne re-telecharge rien)
rem    Appliquer les choix  :  annoter "Ajouter" / "Supprimer" / "Ignorer" dans le .md,
rem                            puis datasheets.bat --apply-choices
rem    Adresses manuelles  :  data\datasheet_urls.json  {"id_modele": ["https://...", ...]}
rem    Rapport             :  output\datasheets_propositions.md
rem    Autres options      :  --max-sites 4  --model qwen2.5:14b  --max-queries-per-variant 1
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
"%PY%" src\enrich_datasheets.py %*
exit /b %errorlevel%
