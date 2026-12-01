<#
.SYNOPSIS
    The runner platform's network and VMs (design phase 5: T-0601, T-0602,
    T-0604). Run elevated, after Prepare-RunnerPlatform.ps1.

.DESCRIPTION
    Creates, only where missing:
      - the Internal switch and the host's address on it (OPEN-6),
      - each cloud-init Linux VM in settings.psd1 (Role control-plane or
        linux-worker): Generation 2, Secure Boot for Ubuntu, static memory
        (OPEN-5), its own disk made from the verified base image, its seed
        image in the DVD drive, one adapter on the Internal switch and one on
        the Default Switch for outbound traffic - and starts it.

    A VM of any other Role (a Windows guest, for instance) is not this
    script's to make - it has no cloud-init seed and never will - so it is
    skipped with a printed line naming it and why, the same way an existing
    VM is skipped and left alone.

    No NAT is made on the host. Touches nothing else: no existing VM or switch
    is changed, the macOS appliance and the Default Switch included; an
    existing one with the same name is left as it is.

    Refuses to create a VM when, with that VM's memory reserved, less than
    CommitReserveGB of commit would be left: the host has no pagefile, a
    static reservation is committed at once, and commit exhaustion is what has
    killed the WSL VM - and every running job with it - twice (R-2).

    -WhatIf shows what would be done without doing it.
#>
[CmdletBinding(SupportsShouldProcess)]
param()
. "$PSScriptRoot\lib.ps1"
$s = Get-RunnerPlatformSettings

if (-not (Test-Elevated)) {
    throw "Run this elevated: Hyper-V and the host's network need an administrator."
}
$base = Join-Path $s.Root 'base\noble-server-cloudimg-amd64.vhdx'
if (-not (Test-Path $base)) { throw "No base image at $base; run Prepare-RunnerPlatform.ps1 first." }

# --- network -------------------------------------------------------------------
$switch = Get-VMSwitch -Name $s.Switch -ErrorAction SilentlyContinue
if (-not $switch) {
    if ($PSCmdlet.ShouldProcess($s.Switch, 'create Internal switch')) {
        $switch = New-VMSwitch -Name $s.Switch -SwitchType Internal
    }
} elseif ($switch.SwitchType -ne 'Internal') {
    throw "A switch named $($s.Switch) exists and is $($switch.SwitchType), not Internal; not touching it."
}

$alias = "vEthernet ($($s.Switch))"
$hostIp = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -eq $s.HostAddress }
if ($hostIp -and $hostIp.InterfaceAlias -ne $alias) {
    throw "$($s.HostAddress) is already in use on $($hostIp.InterfaceAlias)."
}
if (-not $hostIp -and $PSCmdlet.ShouldProcess($alias, "assign $($s.HostAddress)/$($s.PrefixLength)")) {
    New-NetIPAddress -InterfaceAlias $alias -IPAddress $s.HostAddress -PrefixLength $s.PrefixLength | Out-Null
}

# Outbound goes through the Default Switch, which Hyper-V keeps itself; no
# NAT of ours is made (settings.psd1 says why).
if (-not (Get-VMSwitch -Name $s.UplinkSwitch -ErrorAction SilentlyContinue)) {
    throw "There is no '$($s.UplinkSwitch)' for the VMs' outbound traffic."
}

# --- VMs -------------------------------------------------------------------------
$planned = ($s.VMs.Values | Measure-Object -Property MemoryGB -Sum).Sum
if ($planned -gt $s.VmBudgetGB) {
    throw "settings.psd1 asks for $planned GB of VM memory, over the $($s.VmBudgetGB) GB budget."
}
# The control plane first: the workers report to it.
$order = $s.VMs.Keys | Sort-Object { if ($s.VMs[$_].Role -eq 'control-plane') { 0 } else { 1 } }, { $_ }
foreach ($name in $order) {
    $spec = $s.VMs[$name]
    if (Get-VM -Name $name -ErrorAction SilentlyContinue) {
        Write-Host "$name exists; left as it is."
        continue
    }
    # This script only knows how to provision the cloud-init Linux guests;
    # a Windows guest has no seed image and never will (New-WindowsGuest.ps1
    # is its own script, run by hand, once, at the console).
    if ($spec.Role -notin @('control-plane', 'linux-worker')) {
        Write-Host "$name is a $($spec.Role); this script only provisions cloud-init Linux guests - skipped."
        continue
    }
    $headroom = Get-CommitHeadroomGB
    $after = $headroom - $spec.MemoryGB
    if ($after -lt $s.CommitReserveGB) {
        throw ("Not creating ${name}: {0} GB of commit free, {1} GB after its {2} GB, " +
               "under the {3} GB reserve.") -f $headroom, $after, $spec.MemoryGB, $s.CommitReserveGB
    }
    $seed = Join-Path $s.Root "seed\$name.iso"
    if (-not (Test-Path $seed)) { throw "No seed image for $name at $seed." }
    $dir = Join-Path $s.Root "vms\$name"
    $disk = Join-Path $dir "$name.vhdx"
    $memoryWords = if ($spec.ContainsKey('DynamicMemory')) {
        "{0} GB at start, dynamic {1}-{2} GB" -f $spec.MemoryGB, $spec.DynamicMemory.MinGB, $spec.DynamicMemory.MaxGB
    } else { "{0} GB static" -f $spec.MemoryGB }
    if (-not $PSCmdlet.ShouldProcess($name, ("create: {0}, {1} vCPU, {2} GB disk, {3}" -f
            $memoryWords, $spec.Cpus, $spec.DiskGB, $spec.Address))) { continue }

    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    if (-not (Test-Path $disk)) {
        Convert-VHD -Path $base -DestinationPath $disk -VHDType Dynamic
        Resize-VHD -Path $disk -SizeBytes ([uint64]$spec.DiskGB * 1GB)
    }
    New-VM -Name $name -Generation 2 -Path (Join-Path $s.Root 'vms') -VHDPath $disk `
        -MemoryStartupBytes ([int64]$spec.MemoryGB * 1GB) -SwitchName $s.Switch | Out-Null
    # Two adapters, told apart in the guest by these addresses (the seed's
    # network-config): management on rnr-internal, outbound on the uplink.
    Get-VMNetworkAdapter -VMName $name | Rename-VMNetworkAdapter -NewName 'mgmt'
    Set-VMNetworkAdapter -VMName $name -Name 'mgmt' -StaticMacAddress $spec.MgmtMac
    Add-VMNetworkAdapter -VMName $name -Name 'uplink' -SwitchName $s.UplinkSwitch -StaticMacAddress $spec.UplinkMac
    if ($spec.ContainsKey('DynamicMemory')) {
        # The owner's choice for the Linux worker (2026-10-23): the VM holds
        # what its runners use and grows to the ceiling under load, with a
        # buffer so a job's burst is served before Hyper-V has to add more.
        $dm = $spec.DynamicMemory
        Set-VMMemory -VMName $name -DynamicMemoryEnabled $true `
            -MinimumBytes ([int64]$dm.MinGB * 1GB) -MaximumBytes ([int64]$dm.MaxGB * 1GB) `
            -StartupBytes ([int64]$spec.MemoryGB * 1GB) -Buffer $dm.BufferPct
    } else {
        Set-VMMemory -VMName $name -DynamicMemoryEnabled $false
    }
    Set-VMProcessor -VMName $name -Count $spec.Cpus
    if ($spec.ContainsKey('DataDiskGB')) {
        # A second, dynamic disk for the runners' own storage, made only when
        # missing; a disk that exists is attached as it is, never resized.
        $dataDir = Join-Path $s.Root 'data'
        New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
        $dataDisk = Join-Path $dataDir "$name-data.vhdx"
        if (-not (Test-Path $dataDisk)) {
            New-VHD -Path $dataDisk -Dynamic -SizeBytes ([uint64]$spec.DataDiskGB * 1GB) | Out-Null
        }
        $dataIo = @{}
        if ($spec.ContainsKey('DataMaximumIOPS')) {
            $dataIo.MaximumIOPS = [uint64]$spec.DataMaximumIOPS
        }
        Add-VMHardDiskDrive -VMName $name -ControllerType SCSI -Path $dataDisk @dataIo
    }
    Set-VMFirmware -VMName $name -EnableSecureBoot On -SecureBootTemplate 'MicrosoftUEFICertificateAuthority'
    Add-VMDvdDrive -VMName $name -Path $seed
    # The OS disk by its path: a worker with a data disk has two drives.
    Set-VMFirmware -VMName $name -FirstBootDevice (Get-VMHardDiskDrive -VMName $name | Where-Object { $_.Path -eq $disk })
    # Back after a host restart; shut down cleanly with the host, never saved
    # (a saved VM keeps a file the size of its memory on disk).
    Set-VM -Name $name -AutomaticStartAction Start -AutomaticStartDelay 30 `
        -AutomaticStopAction ShutDown -Notes "runner platform: $($spec.Role), $($spec.Address)"
    # No automatic checkpoints: client Hyper-V switches them on by default,
    # and every start then writes to a differencing disk whose merge, hours
    # long on this array, fires the next time the VM is turned off
    # (2026-10-23: an 807 GB merge starved every VM on the host).
    Set-VM -Name $name -AutomaticCheckpointsEnabled $false -CheckpointType Disabled
    Start-VM -Name $name
    Write-Host ("{0} created and started: {1}, {2} vCPU, {3}; commit free now {4} GB" -f
        $name, $memoryWords, $spec.Cpus, $spec.Address, (Get-CommitHeadroomGB))
}

Write-Host ""
Write-Host "Done. Next, not elevated: $PSScriptRoot\Initialize-RunnerPlatform.ps1"
