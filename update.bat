@rem update.bat - shared part "update_bat" of shared_modules (Windows twin of update.command). Do not edit copies.
@echo off
rem Pull the latest commits from origin into this folder (the app-side clone) with git pull --ff-only.
rem Same arguments, exit codes and conditions as update.command. The work is done by update_win.py
rem (next to this file, Python 3.7 or newer). Japanese messages come from update_win.py; keep this file ASCII.
rem Do not edit or commit here: fix things on the development side, commit there, then run this.
rem
rem   update.bat          Opened by hand. If it cannot pull, shows the reason and stops (exit code 1).
rem                       After pulling (or when already up to date), runs after_update.bat here if present.
rem   update.bat --auto   Called by start.bat before the app starts. Always ends with exit code 0, so the
rem                       app starts with the current version when the pull is not possible (offline,
rem                       not fast-forward, tracked files edited here, time limit). Does not run
rem                       after_update.bat. Does nothing in a development repo (a folder named app_dev
rem                       in the path) or when APP_NO_UPDATE is set.
rem   APP_UPDATE_TIMEOUT  seconds before the pull is stopped (default 10 with --auto, 300 by hand).
rem
rem A pull may replace this file while it runs. cmd keeps reading a batch file by byte offset, so every
rem step that runs after a pull is on the same line or in the same ( ) block as the pull.
setlocal
set "UPD_HERE=%~dp0"
set "UPD_AUTO=0"
if /i "%~1"=="--auto" set "UPD_AUTO=1"
if not exist "%UPD_HERE%update_win.py" goto nohelper

set "UPD_PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 7) else 1)" >nul 2>nul
if not errorlevel 1 set "UPD_PY=py -3"
if defined UPD_PY goto run
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 7) else 1)" >nul 2>nul
if not errorlevel 1 set "UPD_PY=python"
if defined UPD_PY goto run
goto nopython

:run
%UPD_PY% "%UPD_HERE%update_win.py" %* & exit /b

:nohelper
set "UPD_WHY=update_win.py is missing next to update.bat. Copy it from the shared part update_bat."
goto nopython_common

:nopython
set "UPD_WHY=Python 3.7 or newer was not found (tried: py -3, python)."

:nopython_common
if "%UPD_AUTO%"=="1" goto noauto
goto gitonly

:noauto
rem --auto without Python: do not pull (no time limit is possible here), tell what to install, keep starting.
if defined APP_NO_UPDATE exit /b 0
set "UPD_T=%UPD_HERE:\app_dev\=%"
if not "%UPD_T%"=="%UPD_HERE%" exit /b 0
echo Could not update (starting the current version): %UPD_WHY%
echo To update before each start, install Python 3 (for example: winget install Python.Python.3.12,
echo or https://www.python.org/downloads/windows/ ) and Git for Windows, then open start.bat again.
exit /b 0

:gitonly
rem Opened by hand without Python: minimal pull with git only (no time limit; the user is watching).
echo %UPD_WHY%
echo Falling back to a plain git pull --ff-only. Install Python 3 to get the full update.bat.
where git >nul 2>nul
if errorlevel 1 goto nogit
if exist "%UPD_HERE%.git" goto checkdirty
echo This folder is not a git clone: %UPD_HERE%
goto failhand

:checkdirty
set "GIT_TERMINAL_PROMPT=0"
set "GCM_INTERACTIVE=never"
set "UPD_DIRTY="
for /f "delims=" %%A in ('git -C "%UPD_HERE%." status --porcelain --untracked-files^=no 2^>^&1') do set "UPD_DIRTY=1"
if not defined UPD_DIRTY goto pull
echo Tracked files in this folder were edited directly. The update was stopped.
echo Fix them on the development side and commit there; here, undo with: git checkout -- ^<file^>
git -C "%UPD_HERE%." status --short --untracked-files=no
goto failhand

:pull
(
  git -C "%UPD_HERE%." -c advice.diverging=false -c credential.interactive=false pull --ff-only -q
  if errorlevel 1 (
    echo git pull --ff-only failed ^(offline, or not a fast-forward^).
    pause
    exit /b 1
  )
  git -C "%UPD_HERE%." log -1 --format="Done (pulled or already up to date): %%h %%s"
  if exist "%UPD_HERE%after_update.bat" call "%UPD_HERE%after_update.bat"
  pause
  exit /b 0
)

:nogit
echo git was not found. Install Git for Windows: https://git-scm.com/download/win
goto failhand

:failhand
pause
exit /b 1
