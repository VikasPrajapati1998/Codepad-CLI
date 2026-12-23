@echo off
rem Starts Codepad-CLI in the current folder. Add this folder to PATH to use "codepad" anywhere.
setlocal
rem Windows looks for python in the current folder first. A project must not be able to bring its own.
if not defined NoDefaultCurrentDirectoryInExePath set "CODEPAD_BAT=1"
set "NoDefaultCurrentDirectoryInExePath=1"
python "%~dp0codepad_cli.py" %*
