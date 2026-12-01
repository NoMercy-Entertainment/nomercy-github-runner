<#
.SYNOPSIS
    Install a bounded, unattended boot task for the existing runner platform.
#>
[CmdletBinding(SupportsShouldProcess)]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
if (-not (Test-Elevated)) { throw 'Run this installer as Administrator.' }
$names = @('rnr-control', 'rnr-linux-1', 'rnr-windows-1', 'macos-runner')
$vms = @(Get-VM -Name $names)
if ($vms.Count -ne $names.Count) { throw 'The four expected runner VMs must already exist.' }
if (-not $PSCmdlet.ShouldProcess('BEAST-UNIT', 'install runner startup recovery without rebooting')) { return }

$destination = 'C:\ProgramData\NoMercy\RunnerStartup'
$taskName = 'NoMercy Runner Platform Startup'
New-Item -ItemType Directory -Path $destination -Force | Out-Null
if ((Get-Item -LiteralPath $destination).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'The installed startup directory must not be a reparse point.'
}
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
    $identity = [Security.Principal.SecurityIdentifier]::new($sid)
    $rule = [Security.AccessControl.FileSystemAccessRule]::new($identity, 'FullControl',
        'ContainerInherit,ObjectInherit', 'None', 'Allow')
    $acl.AddAccessRule($rule)
}
Set-Acl -LiteralPath $destination -AclObject $acl
$installed = Join-Path $destination 'Ensure-RunnerPlatformStartup.ps1'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
if (Test-Path -LiteralPath $installed) { Copy-Item -LiteralPath $installed -Destination "$installed.$stamp.bak" }
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing) {
    Export-ScheduledTask -TaskName $taskName | Set-Content -LiteralPath (Join-Path $destination "task.$stamp.xml")
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Ensure-RunnerPlatformStartup.ps1') -Destination $installed
foreach ($vm in $vms) {
    if ([string]$vm.AutomaticStartAction -ne 'Start') { Set-VM -Name $vm.Name -AutomaticStartAction Start }
    $delay = @{ 'rnr-control' = 15; 'rnr-linux-1' = 60; 'rnr-windows-1' = 90; 'macos-runner' = 120 }[$vm.Name]
    Set-VM -Name $vm.Name -AutomaticStartDelay $delay
}
foreach ($name in @('vmms', 'iphlpsvc')) { Set-Service -Name $name -StartupType Automatic }

$trigger = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = 'PT45S'
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) `
    -RepetitionInterval (New-TimeSpan -Minutes 5)
$action = New-ScheduledTaskAction -Execute 'C:\Program Files\PowerShell\7\pwsh.exe' `
    -Argument "-NoProfile -NonInteractive -File `"$installed`""
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Minutes 20) `
    -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($trigger, $repeat) `
    -Principal $principal -Settings $settings `
    -Description 'Verify runner VMs, dashboard and fleet at boot and every five minutes. Recover missing startup only; never reboot the physical host.' `
    -Force | Out-Null
Start-ScheduledTask -TaskName $taskName
Write-Output "Installed and started $taskName; logs: $destination\startup.log"
