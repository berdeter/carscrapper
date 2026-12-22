@echo off
rem  evdb.bat : complete models.json avec EV Database (variantes pas encore sourcees).
rem    evdb.bat                  rapport seul : output\evdb_propositions.md (rien n est ecrit)
rem    evdb.bat --llm            Ollama aide a lire les fiches quand les motifs echouent
rem    evdb.bat --apply          ecrit dans models.json les propositions sures
rem    evdb.bat --segment A,B,C  autres segments ; --variants id1,id2 ; --limit 5
rem    evdb.bat --top 5          lot de 5 variantes interrogeant le site (defaut 10, 0 = sans limite)
rem    evdb.bat --debug-page URL affiche ce qui est lu sur une fiche
rem  Ambiguites : data\evdb_decisions.json  {"variante_id": "adresse de la fiche" ou "skip"}
setlocal
call "%~dp0_env.bat"
if errorlevel 1 exit /b 1
"%PY%" src\enrich_evdb.py %*
exit /b %errorlevel%
