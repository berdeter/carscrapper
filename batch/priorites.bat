@echo off
rem  priorites.bat : classe les modeles absents du catalogue (volume, La Chaine EV, quasi-neuves).
rem  Exclusions : copier docs\prio_exclus.exemple.txt vers data\prio_exclus.txt puis l adapter.
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
"%PY%" src\priorites_modeles.py %*
exit /b %errorlevel%
