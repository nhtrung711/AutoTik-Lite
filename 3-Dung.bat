@echo off
cd /d "%~dp0"
if exist "data\" type nul >"data\STOP"
echo Da yeu cau dung. Doi cua so chay thoat truoc khi mo lai.
timeout /t 3 >nul
