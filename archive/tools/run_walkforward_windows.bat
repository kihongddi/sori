@echo off
REM ASCII only (avoid cmd UTF-8 / special-char glitches).
REM Double-click from Explorer: prompts for date range, then runs walkforward.
cd /d "%~dp0..\.."
title SORI walkforward
echo.
echo Start date YYYY-MM-DD:
set /p WF_SINCE=
echo End date YYYY-MM-DD:
set /p WF_UNTIL=
if "%WF_SINCE%"=="" (
  echo ERROR: start date is empty.
  pause
  exit /b 1
)
if "%WF_UNTIL%"=="" (
  echo ERROR: end date is empty.
  pause
  exit /b 1
)
py archive/tools/daily_swing_walkforward.py --since %WF_SINCE% --until %WF_UNTIL%
echo.
echo Tip: close the .md in Word before re-run, or the tool saves a new timestamped file.
echo Done. Summary *_brief.md opens by default. Add --detail-md for huge simulator .md
echo Files: data\daily_swing_walkforward_*.json, *_brief.md, optional *.md
pause
