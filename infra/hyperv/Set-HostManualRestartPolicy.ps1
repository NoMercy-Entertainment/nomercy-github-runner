<#
.SYNOPSIS
    Enforce manual-only host restart settings without restarting anything.
#>
[CmdletBinding()]
param([switch] $CheckOnly)
$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\NoMercy\HostRestartPolicy'
trap {
    [ordered]@{Time=(Get-Date).ToString('o');Error=$_.Exception.Message;Stack=$_.ScriptStackTrace} |
        ConvertTo-Json -Depth 3 | Set-Content -LiteralPath (Join-Path $root 'last-error.json')
    exit 1
}
$policy = @(
    @{Path='HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU';Name='NoAutoUpdate';Value=1},
    @{Path='HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU';Name='AUOptions';Value=2},
    @{Path='HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU';Name='NoAutoRebootWithLoggedOnUsers';Value=1},
    @{Path='HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU';Name='AlwaysAutoRebootAtScheduledTime';Value=0},
    @{Path='HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate';Name='SetAutoRestartDeadline';Value=0},
    @{Path='HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate';Name='SetComplianceDeadline';Value=0},
    @{Path='HKLM:\SYSTEM\CurrentControlSet\Control\CrashControl';Name='AutoReboot';Value=0}
)
$changes = @()
$failures = @()
foreach ($entry in $policy) {
    $item = Get-ItemProperty -LiteralPath $entry.Path -ErrorAction SilentlyContinue
    $property = if ($item) { $item.PSObject.Properties[$entry.Name] } else { $null }
    $current = if ($property) { $property.Value } else { $null }
    if ($null -eq $current -or $current -ne $entry.Value) {
        $changes += [ordered]@{Setting=$entry.Name;Before=$current;After=$entry.Value}
        if (-not $CheckOnly) {
            if (-not (Test-Path -LiteralPath $entry.Path)) { New-Item -Path $entry.Path -Force | Out-Null }
            New-ItemProperty -LiteralPath $entry.Path -Name $entry.Name -PropertyType DWord -Value $entry.Value -Force | Out-Null
        }
    }
}

$tasks = @(Get-ScheduledTask -TaskPath '\Microsoft\Windows\UpdateOrchestrator\' -ErrorAction SilentlyContinue |
    Where-Object { $_.TaskName -match '^Reboot(?:_AC|_Battery)?$' })
$taskChanges = @()
foreach ($task in $tasks) {
    if ($task.Settings.Enabled) {
        $taskChanges += $task.TaskName
        if (-not $CheckOnly) {
            try { Disable-ScheduledTask -InputObject $task | Out-Null } catch { $failures += "$($task.TaskName): $($_.Exception.Message)" }
        }
    }
}

if (-not ('HostServiceRecovery' -as [type])) {
    Add-Type -Path @((Join-Path $PSScriptRoot 'HostServiceAcl.cs'), (Join-Path $PSScriptRoot 'HostServiceRecovery.cs'))
}
$recovery = @([HostServiceRecovery]::Apply([string[]]@(Get-Service | Select-Object -ExpandProperty Name), [bool]$CheckOnly))
$failures += @($recovery | Where-Object Error | ForEach-Object { "$($_.Service): $($_.Error)" })
$report = [ordered]@{
    Time=(Get-Date).ToString('o');CheckOnly=[bool]$CheckOnly
    RegistryChanges=$changes;EnabledRebootTasks=$taskChanges
    ServiceRecovery=$recovery;Failures=$failures
}
if (-not $CheckOnly -and ($changes.Count -or $taskChanges.Count -or $recovery.Count -or $failures.Count)) {
    $report | ConvertTo-Json -Depth 6 -Compress | Add-Content -LiteralPath (Join-Path $root 'changes.jsonl')
}
$report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $root 'last-check.json') -Encoding utf8
if ($failures.Count) { throw ($failures -join '; ') }
if ($CheckOnly -and ($changes.Count -or $taskChanges.Count -or $recovery.Count)) {
    throw 'Automatic host restart settings are not fully disabled.'
}
