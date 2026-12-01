<#
.SYNOPSIS
    Set the Linux runner data disk's persistent I/O budget without stopping a VM.
.DESCRIPTION
    Uses the measured budget in settings.psd1. CheckOnly reads without changes.
    MaximumIOPS 0 explicitly restores unlimited I/O. No reboot or restart is used.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [switch] $CheckOnly,
    [Nullable[uint64]] $MaximumIOPS
)
. "$PSScriptRoot\lib.ps1"

function Set-RunnerStorageIoPolicy {
    [CmdletBinding(SupportsShouldProcess)]
    param(
        [switch] $CheckOnly,
        [Nullable[uint64]] $MaximumIOPS
    )
    $settings = Get-RunnerPlatformSettings
    $name = 'rnr-linux-1'
    $spec = $settings.VMs[$name]
    if ($spec.Role -ne 'linux-worker' -or -not $spec.ContainsKey('DataMaximumIOPS')) {
        throw 'Expected the configured Linux worker I/O budget.'
    }
    $configured = [uint64]$spec.DataMaximumIOPS
    $target = if ($null -eq $MaximumIOPS) { $configured } else { [uint64]$MaximumIOPS }
    $path = [IO.Path]::GetFullPath((Join-Path $settings.Root "data\$name-data.vhdx"))
    $drives = @(Get-VMHardDiskDrive -VMName $name | Where-Object { $_.Path -eq $path })
    if ($drives.Count -ne 1 -or [string]$drives[0].ControllerType -ne 'SCSI') {
        throw 'Expected exactly one owned Linux SCSI data disk; no change made.'
    }
    $drive = $drives[0]
    $before = [uint64]$drive.MaximumIOPS
    $vm = Get-VM -Name $name
    $initialUptime = $vm.Uptime
    $result = [ordered]@{at=[DateTime]::UtcNow.ToString('o');vm=$name;path=$path;
        before=$before;maximum_iops=$target;changed=$false;state=[string]$vm.State}
    if (-not $CheckOnly -and $before -ne $target) {
        if ($before -notin @(0, $configured, $target)) {
            throw 'The disk has another I/O policy; refusing to overwrite it.'
        }
        if ([string]$vm.State -ne 'Running') { throw 'Expected the running Linux VM.' }
        if (-not (Test-Elevated)) { throw 'Apply this live I/O policy from an elevated session.' }
        if ($PSCmdlet.ShouldProcess($path, "set maximum normalized IOPS to $target")) {
            try {
                Set-VMHardDiskDrive -VMHardDiskDrive $drive -MaximumIOPS $target -ErrorAction Stop
                $after = Get-VMHardDiskDrive -VMName $name -ControllerType SCSI `
                    -ControllerNumber $drive.ControllerNumber -ControllerLocation $drive.ControllerLocation
                $afterVm = Get-VM -Name $name
                if ($after.Path -ne $path -or $after.MaximumIOPS -ne $target -or
                    [string]$afterVm.State -ne 'Running' -or $afterVm.Uptime -lt $initialUptime) {
                    throw 'Live I/O policy verification failed.'
                }
                $result.changed = $true
            } catch {
                $owned = Get-VMHardDiskDrive -VMName $name -ControllerType SCSI `
                    -ControllerNumber $drive.ControllerNumber -ControllerLocation $drive.ControllerLocation
                if ($owned.Path -eq $path) {
                    Set-VMHardDiskDrive -VMHardDiskDrive $owned -MaximumIOPS $before -ErrorAction Stop
                }
                throw
            }
        }
    }
    [pscustomobject]$result
}

if ($MyInvocation.InvocationName -ne '.') {
    Set-RunnerStorageIoPolicy -CheckOnly:$CheckOnly -MaximumIOPS $MaximumIOPS -WhatIf:$WhatIfPreference
}
