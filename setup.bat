@echo off
setlocal
title WitchStats setup
cd /d "%~dp0"

echo(
echo   ============================
echo    WitchStats - first-time setup
echo   ============================
echo(

REM ---------------------------------------------------------------- Python
REM Test that Python actually runs. On Windows a bare "python" can be a
REM Microsoft Store stub that opens the Store instead, so run something.
set "PY="
py -3 -c "print(1)" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto :got_python
python -c "print(1)" >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto :got_python

echo   [X] Python is not installed yet.
echo(
echo   1. Open https://www.python.org/downloads/
echo   2. Click the big yellow "Download Python" button, then run the file
echo   3. On the FIRST installer screen, tick the box that says
echo         Add python.exe to PATH
echo      This is the step everyone misses. It matters.
echo   4. Click Install Now and let it finish
echo   5. Close this window and double-click setup.bat again
echo(
pause
exit /b 1

:got_python
echo   [ok] Python is installed

REM ------------------------------------------------------------------- Git
where git >nul 2>&1
if not errorlevel 1 goto :got_git

echo   [X] Git is not installed yet.
echo(
echo   1. Open https://git-scm.com/download/win
echo   2. Run the installer. Every default is fine - just keep clicking Next
echo   3. Close this window and double-click setup.bat again
echo(
pause
exit /b 1

:got_git
echo   [ok] Git is installed

REM ---------------------------------------------------------- updates
REM Switch on automatic updates (and get the latest version) before doing
REM anything else. cmd reads this whole block before running it, so the
REM update may safely replace this file; the fresh copy then starts again.
if not "%~1"=="--updated" (
  %PY% "%~dp0update.py"
  call "%~f0" --updated
  exit /b
)

REM -------------------------------------------------------- replay folder
set "SLIPPI=%USERPROFILE%\Documents\Slippi"
if exist "%SLIPPI%" goto :got_slippi

echo(
echo   I could not find your replay folder at:
echo      %SLIPPI%
echo(
echo   In Slippi Launcher it is under Settings, next to "Replay Root Directory".
set /p "SLIPPI=  Paste that folder path here and press Enter: "

:got_slippi
if not exist "%SLIPPI%" (
  echo(
  echo   [X] That folder does not exist. Check the path and run setup again.
  echo(
  pause
  exit /b 1
)
echo   [ok] Replays: %SLIPPI%

REM ----------------------------------------------------------- git identity
set "GNAME="
for /f "delims=" %%A in ('git config --global user.name 2^>nul') do set "GNAME=%%A"
if defined GNAME goto :got_identity

echo(
echo   Git needs a name and email to label your saves. Nobody sees these
echo   except on the commits in your own repo.
set /p "GNAME=  Your name: "
set /p "GMAIL=  Your email: "
git config --global user.name "%GNAME%"
git config --global user.email "%GMAIL%"

:got_identity
echo   [ok] Git knows who you are

REM ------------------------------------------------------------------ work
echo(
echo   Reading your replays. The first time takes a minute or two.
echo(
%PY% -m slippi_stats index "%SLIPPI%"
if errorlevel 1 goto :failed

REM Load the ratings written down before this tool existed. Safe to repeat:
REM a reading already stored is left alone. Runs here rather than only in
REM backfill.bat so it cannot be forgotten.
if exist "ratings.csv" (
  echo(
  %PY% -m slippi_stats rating WITCH#0 --csv ratings.csv
)

echo(
%PY% -m slippi_stats publish --setup https://github.com/JNicholson91/WitchStats.git --code WITCH#0
if errorlevel 1 goto :failed

echo(
echo   Building and uploading your stats page.
echo   If a GitHub sign-in window pops up, sign in - that only happens once.
echo(
%PY% -m slippi_stats publish
if errorlevel 1 goto :failed

echo(
echo   ============================================
echo    Done. Your stats are at:
echo      https://jnicholson91.github.io/WitchStats/
echo(
echo    From now on, just double-click publish.bat
echo    after you stream to update it.
echo   ============================================
echo(
pause
exit /b 0

:failed
echo(
echo   Something went wrong - the message above says what.
echo   Run check.bat for a checklist of what is still missing.
echo(
pause
exit /b 1
