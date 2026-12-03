param(
    [Parameter(Mandatory=$true)][ValidateSet('install','start','stop','status','remove')][string]$Action,
    [ValidatePattern('^[a-z][a-z0-9_-]{0,31}$')][string]$Profile='default',
    [switch]$AtLogon
)
$ErrorActionPreference='Stop'
$root=$PSScriptRoot
$name="ClipForge-$Profile"
$config=if ($Profile -eq 'default') { Join-Path $root 'config.yaml' } else { Join-Path $root "data/profiles/$Profile/config.yaml" }
$python=Join-Path $root '.venv/Scripts/python.exe'
if ($Action -eq 'install') {
    if (!(Test-Path $python) -or !(Test-Path $config)) { throw 'Python environment or configuration missing' }
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { throw 'Task already exists; remove it before reinstalling' }
    $launcher=Join-Path $root 'background_runner.py'
    $argsLine='-u "'+$launcher+'" --config "'+$config+'"'
    $taskAction=New-ScheduledTaskAction -Execute $python -Argument $argsLine -WorkingDirectory $root
    $settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    $identity=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $principal=New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
    $params=@{TaskName=$name;Action=$taskAction;Settings=$settings;Principal=$principal;Description='ClipForge orchestrator; honors local safety configuration'}
    if ($AtLogon) { $params.Trigger=New-ScheduledTaskTrigger -AtLogOn -User $identity }
    Register-ScheduledTask @params | Out-Null
    Write-Host "Registered $name. No task has been started."
} elseif ($Action -eq 'start') { Start-ScheduledTask -TaskName $name }
elseif ($Action -eq 'stop') { Stop-ScheduledTask -TaskName $name }
elseif ($Action -eq 'remove') { Unregister-ScheduledTask -TaskName $name -Confirm:$true }
else { Get-ScheduledTask -TaskName $name | Select-Object TaskName,State; Get-ScheduledTaskInfo -TaskName $name }
