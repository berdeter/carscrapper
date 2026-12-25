@echo off
rem  marquer-lachaineev.bat : marque comme verifiees les variantes testees par La Chaine EV (rapport seul sans --apply).
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
"%PY%" src\marquer_lachaineev.py %*
exit /b %errorlevel%
