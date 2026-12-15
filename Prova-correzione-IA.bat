@echo off
rem Prova-correzione-IA.bat - mostra il testo del menu di Fantasia letto dall'IA (Ollama) e corretto
chcp 65001 >nul
cd /d "%~dp0"
python Menu.py --leggi-ia menu\fantasia.jpg
echo.
pause
