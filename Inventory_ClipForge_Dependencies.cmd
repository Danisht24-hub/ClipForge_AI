@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Run Setup_ClipForge.cmd first.
  exit /b 1
)
.venv\Scripts\python.exe tools\dependency_inventory.py > ClipForge_Dependency_Inventory.json
if errorlevel 1 exit /b 1
echo Wrote ClipForge_Dependency_Inventory.json for private license review.
