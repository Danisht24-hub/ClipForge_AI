# A single interactive Windows task owns both channel profiles through Master Control.
param([ValidateSet('install','status','start','stop','remove')][string]$Action='install',[int]$Port=8772)
$ErrorActionPreference='Stop'
$root=$PSScriptRoot
$name='ClipForge-Master'
$python=Join-Path $root '.venv\Scripts\python.exe'
if ($Action -eq 'install') {
    if (!(Test-Path $python) -or !(Test-Path (Join-Path $root 'config.yaml'))) { throw 'Existing ClipForge configuration and .venv required.' }
    $legacy=@(Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object { $_.TaskName -like 'ClipForge-*' -and $_.TaskName -ne $name -and $_.State -ne 'Disabled' })
    if ($legacy.Count -gt 0) { throw 'Disable older ClipForge per-profile scheduled tasks first to avoid duplicate orchestrators.' }
    $identity=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $taskAction=New-ScheduledTaskAction -Execute $python -Argument ('-u "'+(Join-Path $root 'clipforge.py')+'" master --port '+$Port+' --autostart') -WorkingDirectory $root
    $trigger=New-ScheduledTaskTrigger -AtLogOn -User $identity
    $settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    $principal=New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { throw 'Master task already exists. Use status/start, or remove before reinstalling.' }
    Register-ScheduledTask -TaskName $name -Action $taskAction -Trigger $trigger -Settings $settings -Principal $principal -Description 'ClipForge laptop-first master. Existing profile switches and upload gates are honored.' | Out-Null
    Write-Host 'Registered automatic start at Windows sign-in. Start the task only after closing any manually running Master Control.'
} elseif ($Action -eq 'start') { Start-ScheduledTask -TaskName $name }
elseif ($Action -eq 'stop') { Stop-ScheduledTask -TaskName $name }
elseif ($Action -eq 'remove') { Unregister-ScheduledTask -TaskName $name -Confirm:$true }
else { Get-ScheduledTask -TaskName $name | Select-Object TaskName,State; Get-ScheduledTaskInfo -TaskName $name }
