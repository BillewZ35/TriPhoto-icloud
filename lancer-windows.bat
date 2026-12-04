@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv (
  echo Premiere utilisation : installation, quelques minutes...
  py -3 -m venv .venv 2>nul || python -m venv .venv
  if errorlevel 1 (
    echo Python n'est pas installe. Installe-le depuis https://www.python.org/downloads/
    echo en cochant "Add python.exe to PATH", puis relance ce fichier.
    pause
    exit /b 1
  )
)
call .venv\Scripts\activate.bat
python -m pip install -q --disable-pip-version-check -r requirements.txt
python tri_photos.py %*
pause
