@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run Setup_ClipForge.cmd first.
  exit /b 1
)
.venv\Scripts\python.exe tools\desktop_smoke.py --require-exe
exit /b %ERRORLEVEL%
