@echo off
setlocal
title WitchStats - load past ratings
cd /d "%~dp0"

set "PY="
py -3 -c "print(1)" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto :run
python -c "print(1)" >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto :run

echo(
echo   Python is missing. Run setup.bat first.
echo(
pause
exit /b 1

:run
if not exist "ratings.csv" goto :nofile

echo(
echo   Loading your past ratings...
echo(
REM Safe to run more than once: a reading already stored is left alone.
%PY% -m slippi_stats rating WITCH#0 --csv ratings.csv
if errorlevel 1 goto :failed

echo(
echo   Done. Double-click publish.bat to put them on your page.
echo(
pause
exit /b 0

:nofile
echo(
echo   No ratings.csv here, so there is nothing to load.
echo   That is fine - new readings get recorded every time you
echo   run publish.bat from now on.
echo(
pause
exit /b 0

:failed
echo(
echo   That did not work. Run check.bat to see what is missing.
echo(
pause
exit /b 1
