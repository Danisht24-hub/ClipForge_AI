# Build the local Windows launcher using the installed .NET Framework compiler.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$root = $PSScriptRoot
$source = Join-Path $root 'tools\ClipForgeLauncher.cs'
$target = Join-Path $root 'ClipForge.exe'
$candidates = @(
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'),
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe')
)
$compiler = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (-not $compiler) { throw 'The .NET Framework C# compiler is unavailable. Check Windows .NET Framework 4.x installation.' }
if (Test-Path -LiteralPath $target) { throw 'ClipForge.exe already exists. Rename or remove the old launcher before rebuilding.' }
& $compiler /nologo /target:winexe /optimize+ /reference:System.Windows.Forms.dll "/out:$target" $source
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $target -PathType Leaf)) { throw 'Launcher compilation failed.' }
Write-Host "Built $target. Keep the full application directory with the executable."
