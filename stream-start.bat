@echo off
setlocal
title WitchStats - stream start
cd /d "%~dp0"

REM Run by Streamer.bot when OBS starts streaming (OBS Studio > Streaming
REM Started). Starts the stats overlays and, if it is installed next to this
REM folder, the hitless recorder -- each in its own minimised window -- then
REM closes. Nothing here waits for a key press.
REM
REM Safe to run twice: a second overlay server cannot take the port and a
REM second recorder refuses the lock, so either one just closes again and the
REM copy already running carries on. Neither needs anything else open first:
REM OBS's overlay sources wait for the server, and the recorder waits for
REM AutoHitCounter.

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

echo   Starting the stats overlays...
start "WitchStats overlays" /min %PY% -m slippi_stats overlay WITCH#0 --challenge --ranked --window stream

set "REC=%~dp0..\hitless-recorder"
if not exist "%REC%\hitless\__main__.py" goto :done
echo   Starting the hitless recorder...
%PY% "%REC%\update.py"
start "Hitless recorder" /min /d "%REC%" %PY% -m hitless watch

:done
exit /b 0
