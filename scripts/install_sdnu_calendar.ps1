# Run once on the Windows workstation that can reach SDNU. Remove with
# Unregister-ScheduledTask -TaskName JobRadar-SDNU-Calendar
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python.exe).Source
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
$script = Join-Path $PSScriptRoot 'sdnu_calendar.py'
if (-not (Test-Path -LiteralPath $pythonw)) { throw "Missing $pythonw" }

$action = New-ScheduledTaskAction -Execute $pythonw -WorkingDirectory $root `
    -Argument ('-B -X utf8 "{0}" --publish-local' -f $script)
# Before the afternoon NAS run and in the evening for the overnight run (China time).
$triggers = @('11:30', '19:30') | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'JobRadar-SDNU-Calendar' -Action $action -Trigger $triggers `
    -Principal $principal -Settings $settings -Description 'Update Job Radar public SDNU calendar supplement'
