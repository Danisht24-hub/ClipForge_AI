@echo off
setlocal
cd /d "%~dp0"
if exist ClipForge.exe (
  start "" "%~dp0ClipForge.exe"
  exit /b 0
)
call Setup_ClipForge.cmd
exit /b %ERRORLEVEL%
