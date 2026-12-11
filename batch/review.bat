@echo off
rem ===========================================================================
rem  review.bat : revue d'offres par IA locale (Ollama de la tour), puis estimation
rem  pour mettre a jour les colonnes "Revue IA" de l'Excel.
rem    review.bat "https://www.autoscout24.be/fr/offres/..."   une offre
rem    review.bat --top 10                    les 10 meilleures offres de la liste
rem    review.bat --top 5 --segment B         les 5 meilleures du segment B
rem    review.bat --top 10 --force            refait les revues deja memorisees
rem    review.bat "<url>" --model qwen3.5:9b  autre modele Ollama
rem    review.bat "<url>" --show-browser      navigateur visible (cookies, captcha)
rem    review.bat "<url>" --text-file page.txt  texte de l'annonce copie a la main
rem    review.bat --list-models               modeles installes sur la tour
rem  Releve les points positifs / negatifs de l'annonce que l'evaluation ne prend
rem  pas en compte (accident, options, garantie...), chacun avec une citation
rem  verifiee dans la page. Memorise dans data\offer_reviews.json (pas refait sans
rem  --force), rapports dans output\reviews\*.md. La note de confiance de la revue
rem  ajuste le prix estime de +/-5 % au plus (Coef. Revue IA).
rem  Mettre l'URL entre guillemets (les & casseraient la ligne de commande).
rem ===========================================================================
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
if "%~1"=="" (
  echo Usage : review.bat "<url de l'annonce>"  ou  review.bat --top N [--segment A^|B] [--force]
  exit /b 1
)
"%PY%" src\offer_review.py %*
if errorlevel 1 exit /b 1
if /i "%~1"=="--list-models" exit /b 0
call "%~dp0_estimate.bat"
exit /b %errorlevel%
