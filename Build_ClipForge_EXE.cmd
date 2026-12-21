@echo off
setlocal
cd /d "%~dp0"
if exist "ClipForge.exe" (
  echo Existing ClipForge.exe preserved. Use a fresh extracted candidate to rebuild.
  exit /b 0
)
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo .NET Framework C# compiler unavailable. Install or enable a trusted Windows .NET Framework 4.x installation.
  exit /b 1
)
"%CSC%" /nologo /target:winexe /optimize+ /reference:System.Windows.Forms.dll /out:ClipForge.exe tools\ClipForgeLauncher.cs
if errorlevel 1 exit /b 1
if not exist "ClipForge.exe" exit /b 1
echo ClipForge.exe built locally. Keep the full application folder.
