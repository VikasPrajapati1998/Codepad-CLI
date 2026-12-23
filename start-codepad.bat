@echo off
title Codepad-CLI
cd /d "%~dp0"
python "%~dp0codepad_cli.py" "%USERPROFILE%\Documents"
if errorlevel 1 echo Codepad-CLI stopped with an error.
pause
