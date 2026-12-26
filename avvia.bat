@echo off
rem Apre l interfaccia; se il server non e attivo lo avvia in questa finestra.
cd /d "%~dp0"
start "" http://localhost:5000
powershell -NoProfile -Command "if (Test-NetConnection 127.0.0.1 -Port 5000 -InformationLevel Quiet -WarningAction SilentlyContinue) { exit 0 } else { exit 1 }"
if errorlevel 1 python app.py
