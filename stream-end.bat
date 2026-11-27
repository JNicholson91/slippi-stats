@echo off
setlocal
title WitchStats - publishing after the stream
cd /d "%~dp0"

REM Run by Streamer.bot when OBS stops streaming (OBS Studio > Streaming
REM Stopped). The same publish as publish.bat, without the key press at the
REM end, so it can run with nobody at the keyboard. What it printed goes to
REM publish.log; open that if the site did not update.

set "PY="
py -3 -c "print(1)" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto :got_python
python -c "print(1)" >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto :got_python
echo   Python is missing. Run setup.bat first.
exit /b 1

:got_python
REM Check for updates first. cmd reads this whole block before running it,
REM so the update may safely replace this very file; the fresh copy then
REM starts again from the top with --updated and skips this step.
if not "%~1"=="--updated" (
  %PY% "%~dp0update.py"
  call "%~f0" --updated %*
  exit /b
)

echo   Publishing the site. This window closes by itself.
>>"publish.log" echo(
>>"publish.log" echo ===== %date% %time% =====
%PY% -m slippi_stats publish --quiet >>"publish.log" 2>&1
if errorlevel 1 (
  >>"publish.log" echo [!] publish failed - the lines above say why.
  exit /b 1
)
exit /b 0
