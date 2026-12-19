@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0.." || exit /b 1
python -X utf8 "scripts\build_windows.py"
set "result=%errorlevel%"
popd
exit /b %result%
