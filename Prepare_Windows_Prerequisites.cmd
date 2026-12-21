@echo off
setlocal
cd /d "%~dp0"
echo ClipForge AI - Windows prerequisite check
echo Requires Windows x64, Python 3.11 with Tk, FFmpeg and ffprobe.
py -3.11 -c "import sys,struct,tkinter; assert sys.version_info[:2]==(3,11) and struct.calcsize('P')==8" >nul 2>&1
if errorlevel 1 goto python_missing
goto ffmpeg_check
:python_missing
echo Python 3.11 x64 with Tk was not detected.
where winget >nul 2>&1
if errorlevel 1 goto manual_python
choice /M "Use Windows Package Manager to install Python 3.11"
if errorlevel 2 goto manual_python
winget install --id Python.Python.3.11 --exact --source winget
if errorlevel 1 goto manual_python
echo Close this terminal, reopen the candidate folder and run Setup_ClipForge.cmd again.
pause
exit /b 2
:manual_python
echo Install Python 3.11 x64 with pip, Tk and the py launcher from python.org or your trusted package manager.
pause
exit /b 1
:ffmpeg_check
where ffmpeg >nul 2>&1
if errorlevel 1 goto ffmpeg_missing
where ffprobe >nul 2>&1
if errorlevel 1 goto ffmpeg_missing
echo Prerequisites detected.
exit /b 0
:ffmpeg_missing
echo FFmpeg or ffprobe is not available on PATH.
where winget >nul 2>&1
if errorlevel 1 goto manual_ffmpeg
choice /M "Use Windows Package Manager to install FFmpeg"
if errorlevel 2 goto manual_ffmpeg
winget install --id Gyan.FFmpeg --exact --source winget
if errorlevel 1 goto manual_ffmpeg
echo Close this terminal, reopen the candidate folder and run Setup_ClipForge.cmd again.
pause
exit /b 2
:manual_ffmpeg
echo Install FFmpeg and ffprobe from a trusted distribution listed at ffmpeg.org/download.html, then add bin to PATH.
pause
exit /b 1
