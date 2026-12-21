@echo off
setlocal
cd /d "%~dp0"
py -3.11 tools\pack_desktop_installer.py
if errorlevel 1 (
  echo Distribution build or native extraction self-test failed.
  pause
  exit /b 1
)
echo ClipForge_Setup.exe is the single-file PRIVATE installer candidate.
pause
