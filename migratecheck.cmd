@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
python "%SCRIPT_DIR%migration-impossible\scripts\migratecheck.py" %*
exit /b %ERRORLEVEL%
