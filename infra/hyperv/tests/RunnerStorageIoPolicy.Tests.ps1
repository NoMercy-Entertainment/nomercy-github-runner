. (Join-Path $PSScriptRoot '..\Set-RunnerStorageIoPolicy.ps1')
# Pester 3 otherwise converts mock objects to the real Hyper-V input type.
function Set-VMHardDiskDrive {
    [CmdletBinding()]
    param($VMHardDiskDrive, $MaximumIOPS)
    throw 'Unmocked storage mutation is forbidden in tests.'
}

Describe 'Live runner storage I/O budget' {
    BeforeEach {
    Mock Get-RunnerPlatformSettings {
        @{Root='D:\HyperV\runner-platform';VMs=@{'rnr-linux-1'=@{Role='linux-worker';DataMaximumIOPS=4096}}}
    }
    Mock Test-Elevated { $true }
    Mock Get-VM { [pscustomobject]@{State='Running';Uptime=[timespan]::FromHours(3)} }
    Mock Get-VMHardDiskDrive {
        [pscustomobject]@{VMName='rnr-linux-1';Path='D:\HyperV\runner-platform\data\rnr-linux-1-data.vhdx';
            ControllerType='SCSI';ControllerNumber=0;ControllerLocation=1;MaximumIOPS=0}
    }
    Mock Get-VMHardDiskDrive {
        [pscustomobject]@{VMName='rnr-linux-1';Path='D:\HyperV\runner-platform\data\rnr-linux-1-data.vhdx';
            ControllerType='SCSI';ControllerNumber=0;ControllerLocation=1;MaximumIOPS=0}
    } -ParameterFilter { $ControllerLocation -eq 1 }
    Mock Set-VMHardDiskDrive {}
    }

    It 'reads the policy without changing storage' {
        $result = Set-RunnerStorageIoPolicy -CheckOnly
        $result.before | Should Be 0
        $result.maximum_iops | Should Be 4096
        Assert-MockCalled Set-VMHardDiskDrive -Times 0 -Exactly -Scope It
    }

    It 'applies only the owned data disk and verifies the live setting' {
        Mock Get-VMHardDiskDrive {
            [pscustomobject]@{VMName='rnr-linux-1';Path='D:\HyperV\runner-platform\data\rnr-linux-1-data.vhdx';
                ControllerType='SCSI';ControllerNumber=0;ControllerLocation=1;MaximumIOPS=4096}
        } -ParameterFilter { $ControllerLocation -eq 1 }
        (Set-RunnerStorageIoPolicy).changed | Should Be $true
        Assert-MockCalled Set-VMHardDiskDrive -Times 1 -Exactly -Scope It -ParameterFilter {
            $MaximumIOPS -eq 4096 -and $VMHardDiskDrive.Path -eq 'D:\HyperV\runner-platform\data\rnr-linux-1-data.vhdx'
        }
    }

    It 'refuses an unexpected path' {
        Mock Get-VMHardDiskDrive {
            [pscustomobject]@{Path='D:\some-other.vhdx';ControllerType='SCSI';MaximumIOPS=0}
        }
        { Set-RunnerStorageIoPolicy } | Should Throw 'Expected exactly one owned'
        Assert-MockCalled Set-VMHardDiskDrive -Times 0 -Exactly -Scope It
    }

    It 'refuses to overwrite another configured policy' {
        Mock Get-VMHardDiskDrive {
            [pscustomobject]@{Path='D:\HyperV\runner-platform\data\rnr-linux-1-data.vhdx';
                ControllerType='SCSI';MaximumIOPS=1234}
        }
        { Set-RunnerStorageIoPolicy } | Should Throw 'another I/O policy'
        Assert-MockCalled Set-VMHardDiskDrive -Times 0 -Exactly -Scope It
    }

    It 'restores the original limit if runtime verification fails' {
        { Set-RunnerStorageIoPolicy } | Should Throw 'verification failed'
        Assert-MockCalled Set-VMHardDiskDrive -Times 1 -Exactly -Scope It -ParameterFilter { $MaximumIOPS -eq 0 }
    }

    It 'leaves an already installed budget unchanged' {
        Mock Get-VMHardDiskDrive {
            [pscustomobject]@{Path='D:\HyperV\runner-platform\data\rnr-linux-1-data.vhdx';
                ControllerType='SCSI';MaximumIOPS=4096}
        }
        (Set-RunnerStorageIoPolicy).changed | Should Be $false
        Assert-MockCalled Set-VMHardDiskDrive -Times 0 -Exactly -Scope It
    }

    It 'can explicitly remove the installed budget without changing another disk' {
        Mock Get-VMHardDiskDrive {
            [pscustomobject]@{Path='D:\HyperV\runner-platform\data\rnr-linux-1-data.vhdx';
                ControllerType='SCSI';ControllerNumber=0;ControllerLocation=1;MaximumIOPS=4096}
        }
        Mock Get-VMHardDiskDrive {
            [pscustomobject]@{Path='D:\HyperV\runner-platform\data\rnr-linux-1-data.vhdx';
                ControllerType='SCSI';ControllerNumber=0;ControllerLocation=1;MaximumIOPS=0}
        } -ParameterFilter { $ControllerLocation -eq 1 }
        (Set-RunnerStorageIoPolicy -MaximumIOPS 0).changed | Should Be $true
        Assert-MockCalled Set-VMHardDiskDrive -Times 1 -Exactly -Scope It -ParameterFilter { $MaximumIOPS -eq 0 }
    }
}
