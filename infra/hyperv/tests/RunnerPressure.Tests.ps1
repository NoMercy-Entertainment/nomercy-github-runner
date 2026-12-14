$measurement = Join-Path $PSScriptRoot '..\Measure-RunnerPressure.ps1'

function New-RunnerPressureCounter([string]$Path, [double]$Value, [int]$Status = 0, [string]$Device = '') {
    [pscustomobject]@{
        Path = "\\host\$Path"
        CookedValue = $Value
        Status = $Status
        InstanceName = $Device
    }
}

Describe 'Read-only runner pressure measurements' {
    BeforeEach {
        $read = New-RunnerPressureCounter 'PhysicalDisk(1 D:)\Avg. Disk sec/Read' 0.008
        $instance = 'd--hyperv-data-rnr-linux-1-data.vhdx'
        $write = New-RunnerPressureCounter "Hyper-V Virtual Storage Device($instance)\Write Bytes/sec" 2MB 1 $instance
        $sample = [pscustomobject]@{
            Timestamp = [datetime]::UtcNow
            CounterSamples = @(
                New-RunnerPressureCounter 'PhysicalDisk(1 D:)\% Idle Time' 75
                New-RunnerPressureCounter 'PhysicalDisk(1 D:)\Avg. Disk Queue Length' 0.2
                $read
                New-RunnerPressureCounter 'PhysicalDisk(1 D:)\Avg. Disk sec/Write' 0.001
                New-RunnerPressureCounter 'PhysicalDisk(1 D:)\Disk Bytes/sec' 5MB
                New-RunnerPressureCounter 'Memory\Available MBytes' 2048
                New-RunnerPressureCounter 'Memory\Committed Bytes' 3GB
                New-RunnerPressureCounter 'Memory\Commit Limit' 8GB
                New-RunnerPressureCounter 'Hyper-V Dynamic Memory VM(rnr-linux-1)\Physical Memory' 1024
                New-RunnerPressureCounter "Hyper-V Virtual Storage Device($instance)\Read Bytes/sec" 1MB 0 $instance
                $write
            )
        }
        Mock Get-Counter { $sample }
    }

    It 'reports host activity, latency and available commit separately from guest traffic' {
        $row = & $measurement -Samples 1 -IntervalSeconds 2
        $row.BusyPct | Should Be 25
        $row.ReadMs | Should Be 8
        $row.WriteMs | Should Be 1
        $row.DiskMiBps | Should Be 5
        $row.FreeCommitMiB | Should Be 5120
        $row.LinuxDataMiBps | Should Be 3
        ($null -eq $row.WindowsMiBps) | Should Be $true
        Assert-MockCalled Get-Counter -Times 1 -Exactly -Scope It -ParameterFilter {
            $MaxSamples -eq 1 -and $SampleInterval -eq 2
        }
    }

    It 'does not present an invalid host counter as an idle disk' {
        $read.Status = 5
        { & $measurement -Samples 1 } | Should Throw 'Expected one valid counter'
    }

    It 'does not silently report one direction for an invalid virtual device' {
        $write.Status = 5
        $row = & $measurement -Samples 1
        ($null -eq $row.LinuxDataMiBps) | Should Be $true
    }
}
