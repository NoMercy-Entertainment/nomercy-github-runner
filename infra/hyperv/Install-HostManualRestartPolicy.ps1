[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
if (-not (Test-Elevated)) { throw 'Run this installer as Administrator.' }
$root = 'C:\ProgramData\NoMercy\HostRestartPolicy'
New-Item -ItemType Directory -Path $root -Force | Out-Null
if ((Get-Item -LiteralPath $root).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'Host policy directory must not be a reparse point.'
}
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
    $identity = [Security.Principal.SecurityIdentifier]::new($sid)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        $identity, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
}
Set-Acl -LiteralPath $root -AclObject $acl
$backup = Join-Path $root ('before-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $backup | Out-Null
& reg.exe export 'HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate' (Join-Path $backup 'WindowsUpdate.reg') /y | Out-Null
& reg.exe export 'HKLM\SYSTEM\CurrentControlSet\Control\CrashControl' (Join-Path $backup 'CrashControl.reg') /y | Out-Null
$names = @('BrokerInfrastructure','CoreMessagingRegistrar','DcomLaunch','mpssvc','Power','RpcSs','SystemEventsBroker')
foreach ($name in $names) {
    & sc.exe qfailure $name | Set-Content -LiteralPath (Join-Path $backup "$name.recovery.txt")
    & reg.exe export "HKLM\SYSTEM\CurrentControlSet\Services\$name" (Join-Path $backup "$name.reg") /y | Out-Null
}
Get-ScheduledTask -TaskPath '\Microsoft\Windows\UpdateOrchestrator\' |
    Where-Object TaskName -match '^Reboot(?:_AC|_Battery)?$' | ForEach-Object {
        Export-ScheduledTask -TaskName $_.TaskName -TaskPath $_.TaskPath |
            Set-Content -LiteralPath (Join-Path $backup ($_.TaskName + '.xml'))
    }
foreach ($name in @('Set-HostManualRestartPolicy.ps1','HostServiceRecovery.cs','HostServiceAcl.cs')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination (Join-Path $root $name)
}
$script = Join-Path $root 'Set-HostManualRestartPolicy.ps1'
$action = New-ScheduledTaskAction -Execute 'C:\Program Files\PowerShell\7\pwsh.exe' `
    -Argument "-NoProfile -NonInteractive -File `"$script`""
$boot = New-ScheduledTaskTrigger -AtStartup
$boot.Delay = 'PT15S'
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(15) -RepetitionInterval (New-TimeSpan -Minutes 15)
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$taskName = 'NoMercy Manual Host Restart Policy'
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($boot,$repeat) `
    -Principal $principal -Settings $settings -Force `
    -Description 'Keep Windows updates and recovery from automatically rebooting BEAST-UNIT. Never initiates or aborts a shutdown.' | Out-Null
& wevtutil.exe sl Microsoft-Windows-TaskScheduler/Operational /e:true
Start-ScheduledTask -TaskName $taskName
$deadline = (Get-Date).AddMinutes(2)
do {
    Start-Sleep -Seconds 2
    $task = Get-ScheduledTask -TaskName $taskName
    $info = $task | Get-ScheduledTaskInfo
} while (($task.State -eq 'Running' -or $info.LastTaskResult -eq 267011) -and (Get-Date) -lt $deadline)
Get-Content -LiteralPath (Join-Path $root 'last-check.json')
if ($task.State -eq 'Running' -or $info.LastTaskResult -ne 0) {
    throw "Host restart policy task failed or is still running: $($info.LastTaskResult)"
}
& $script -CheckOnly
Get-Content -LiteralPath (Join-Path $root 'last-check.json')
Write-Output "Manual restart policy applied and verified. Backups: $backup"
