@echo off
setlocal
cd /d "%~dp0"
set PYTHONDONTWRITEBYTECODE=1
python -X utf8 -B serve.py --root "%~dp0.via-workbench" %*
if errorlevel 1 pause
