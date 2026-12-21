@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run Setup_ClipForge.cmd first.
  pause
  exit /b 1
)
.venv\Scripts\python.exe tools\release_acceptance.py %*
set "result=%errorlevel%"
pause
exit /b %result%
