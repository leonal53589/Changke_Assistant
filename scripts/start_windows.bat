@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0.." || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv
    if errorlevel 1 (
        echo Install Python 3.12 x64 with the Windows Python launcher, then try again.
        goto failed
    )
)
if not exist ".venv\changke-requirements.txt" goto install
fc /b "requirements.txt" ".venv\changke-requirements.txt" >nul
if not errorlevel 1 goto start
:install
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
copy /y "requirements.txt" ".venv\changke-requirements.txt" >nul
:start
".venv\Scripts\python.exe" -X utf8 gui_app.py --check-runtime
if errorlevel 1 goto failed
start "" ".venv\Scripts\pythonw.exe" -X utf8 "gui_app.py"
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo Startup failed. See docs\platforms.md for Windows requirements.
pause
popd
exit /b 1
