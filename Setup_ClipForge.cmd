@echo off
setlocal
cd /d "%~dp0"
echo ClipForge AI - private desktop candidate setup
call Prepare_Windows_Prerequisites.cmd
if errorlevel 2 exit /b 2
if errorlevel 1 goto failed
py -3.11 tools\verify_release_manifest.py
if errorlevel 1 goto failed
if exist .clipforge-runtime-ready del /q .clipforge-runtime-ready
py -3.11 setup_environment.py --project . --install --repair --install-tzdata --install-model
if errorlevel 1 goto failed
call Build_ClipForge_EXE.cmd
if errorlevel 1 goto failed
.venv\Scripts\python.exe tools\desktop_smoke.py --require-exe
if errorlevel 1 goto failed
> .clipforge-runtime-ready echo verified-private-candidate
if errorlevel 1 goto failed
echo Setup and local smoke test passed. Open ClipForge.exe to create a workspace.
pause
exit /b 0
:failed
echo Setup or verification failed. Existing production installations and accounts were not modified. Review the message above and rerun setup in this candidate folder.
pause
exit /b 1
