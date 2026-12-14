<# Read-only sampling on BEAST-UNIT. No VM management permissions required.
   Pipe the results to Export-Csv for a bounded capture during real CI jobs. #>
[CmdletBinding()]
param(
    [ValidateRange(1,3600)][int]$Samples = 24,
    [ValidateRange(1,60)][int]$IntervalSeconds = 5
)
$ErrorActionPreference = 'Stop'
$paths = @(
    '\PhysicalDisk(* D:)\% Idle Time',
    '\PhysicalDisk(* D:)\Avg. Disk Queue Length',
    '\PhysicalDisk(* D:)\Avg. Disk sec/Read',
    '\PhysicalDisk(* D:)\Avg. Disk sec/Write',
    '\PhysicalDisk(* D:)\Disk Bytes/sec',
    '\Memory\Available MBytes',
    '\Memory\Committed Bytes',
    '\Memory\Commit Limit',
    '\Hyper-V Dynamic Memory VM(rnr-linux-1)\Physical Memory',
    '\Hyper-V Virtual Storage Device(*)\Read Bytes/sec',
    '\Hyper-V Virtual Storage Device(*)\Write Bytes/sec'
)

function Get-RunnerCounterValue($Counters, [string]$Suffix) {
    $values = @($Counters | Where-Object { $_.Path.EndsWith($Suffix, [StringComparison]::OrdinalIgnoreCase) })
    if ($values.Count -ne 1 -or $values[0].Status -notin @(0,1)) {
        throw "Expected one valid counter for $Suffix"
    }
    return [double]$values[0].CookedValue
}

Get-Counter -Counter $paths -SampleInterval $IntervalSeconds -MaxSamples $Samples | ForEach-Object {
    $c = $_.CounterSamples
    $idle = Get-RunnerCounterValue $c '\% Idle Time'
    $committed = Get-RunnerCounterValue $c '\Committed Bytes'
    $limit = Get-RunnerCounterValue $c '\Commit Limit'
    $row = [ordered]@{
        Utc = $_.Timestamp.ToUniversalTime().ToString('o')
        BusyPct = [math]::Round([math]::Max(0,100-$idle),2)
        Queue = [math]::Round((Get-RunnerCounterValue $c '\Avg. Disk Queue Length'),3)
        ReadMs = [math]::Round(1000*(Get-RunnerCounterValue $c '\Avg. Disk sec/Read'),2)
        WriteMs = [math]::Round(1000*(Get-RunnerCounterValue $c '\Avg. Disk sec/Write'),2)
        DiskMiBps = [math]::Round((Get-RunnerCounterValue $c '\Disk Bytes/sec')/1MB,2)
        FreeMiB = Get-RunnerCounterValue $c '\Available MBytes'
        FreeCommitMiB = [math]::Floor(($limit-$committed)/1MB)
        LinuxMiB = Get-RunnerCounterValue $c '\Physical Memory'
    }
    # Guest traffic can be cached or amplified by VHDX. It need not sum to D:.
    $devices = @($c | Where-Object { $_.Path -like '*\hyper-v virtual storage device(*' })
    $patterns = [ordered]@{
        LinuxData = '*-rnr-linux-1-data.vhdx'
        LinuxOS = '*-rnr-linux-1.vhdx'
        Windows = '*-rnr-windows-1*.vhdx'
        MacOS = '*-macos-*.vhdx'
        Control = '*-rnr-control.vhdx'
    }
    foreach ($key in $patterns.Keys) {
        $matched = @($devices | Where-Object { $_.InstanceName -like $patterns[$key] })
        $value = $null
        if ($matched.Count -and -not ($matched | Where-Object { $_.Status -notin @(0,1) })) {
            $value = [math]::Round(($matched | Measure-Object CookedValue -Sum).Sum/1MB,2)
        }
        $row["${key}MiBps"] = $value
    }
    [pscustomobject]$row
}
