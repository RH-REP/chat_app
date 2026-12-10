@echo off
rem Start chat_app on Windows (double-click). Needs Python 3.8+ from python.org or the Microsoft Store.
setlocal
cd /d "%~dp0"
if not defined APP_START_UPDATED if exist "%~dp0update.bat" (
  call "%~dp0update.bat" --auto
  set "APP_START_UPDATED=1"
  call "%~f0" %*
  exit /b
)
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info[0] == 3 else 1)" >nul 2>nul && set "PY=python"
if not defined PY goto nopython
%PY% chat.py %*
set "CODE=%ERRORLEVEL%"
echo.
pause
exit /b %CODE%

:nopython
echo Python 3 was not found.
echo Install Python 3 from https://www.python.org/downloads/windows/
echo and check "Add python.exe to PATH" in the installer. Then run start.bat again.
pause
exit /b 1
