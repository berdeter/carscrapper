@echo off
rem ---------------------------------------------------------------------------
rem  Etape commune (full.bat) : revue IA des N meilleures offres de CHAQUE segment,
rem  puis nouvelle estimation pour l'Excel. Ne fait jamais echouer l'appelant :
rem  tour eteinte ou modele absent -> revue sautee (--if-available).
rem  Les offres deja revues ne sont pas refaites (data\offer_reviews.json).
rem  Argument : N (defaut %CARSCRAPPER_REVIEW_TOP%, sinon 5).
rem ---------------------------------------------------------------------------
set "REVIEW_N=%~1"
if "%REVIEW_N%"=="" set "REVIEW_N=%CARSCRAPPER_REVIEW_TOP%"
if "%REVIEW_N%"=="" set "REVIEW_N=5"
echo.
echo === Revue IA des %REVIEW_N% meilleures offres par segment (Ollama) ===
"%PY%" src\offer_review.py --top %REVIEW_N% --per-segment --if-available
if errorlevel 1 echo [AVERTISSEMENT] Revue IA incomplete : l'Excel reprend les revues deja faites.
call "%~dp0_estimate.bat"
exit /b %errorlevel%
