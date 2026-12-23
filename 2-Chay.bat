@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".venv\Scripts\python.exe" (
  echo Hay chay 1-Cai-dat.bat truoc.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -B main.py %*
if errorlevel 1 pause
