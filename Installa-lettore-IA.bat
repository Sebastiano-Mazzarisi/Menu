@echo off
rem Installa-lettore-IA.bat - prepara la lettura dei menu scritti a mano (Ollama + modello qwen2.5vl:7b)
rem e la prova sulla foto di Fantasia. Va lanciato DOPO aver installato Ollama da https://ollama.com
chcp 65001 >nul
cd /d "%~dp0"
set "OLLAMA=ollama"
where ollama >nul 2>nul || set "OLLAMA=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
if not exist "%OLLAMA%" if not "%OLLAMA%"=="ollama" (
  echo.
  echo Ollama non e' installato.
  echo Scaricalo da https://ollama.com  ^(pulsante Download, versione Windows^), installalo
  echo e poi lancia di nuovo questo file.
  echo.
  start "" https://ollama.com/download/windows
  pause
  exit /b 1
)
echo.
echo === 1. Scarico il modello qwen2.5vl:7b (circa 6 GB, solo la prima volta) ===
"%OLLAMA%" pull qwen2.5vl:7b
if errorlevel 1 (
  echo Download non riuscito: controlla la connessione e riprova.
  pause
  exit /b 1
)
echo.
echo === 2. Provo a leggere il menu di Fantasia ===
python Menu.py --leggi-ia menu\fantasia.jpg
echo.
echo Fatto. Da ora Menu legge da solo i menu scritti a mano a ogni giro.
pause
