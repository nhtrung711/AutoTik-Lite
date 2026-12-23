@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if exist ".venv\Scripts\python.exe" goto deps
py -3 -m venv .venv
if not exist ".venv\Scripts\python.exe" python -m venv .venv
if not exist ".venv\Scripts\python.exe" goto err
:deps
".venv\Scripts\python.exe" -c "import sys; assert sys.version_info >= (3,10)" || goto err
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto err
".venv\Scripts\python.exe" -m playwright install chromium || goto err
".venv\Scripts\python.exe" -B main.py --test || goto err
echo Da cai xong. Mo 2-Chay.bat de bat dau.
pause
exit /b 0
:err
echo Kiem tra Python 3.10 tro len, ket noi mang va thong bao loi o tren.
pause
exit /b 1
