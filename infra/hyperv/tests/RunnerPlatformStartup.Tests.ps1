. (Join-Path $PSScriptRoot '..\Ensure-RunnerPlatformStartup.ps1') -TimeoutSeconds 0

Describe 'Runner platform boot recovery' {
    Mock Write-StartupLog {}
    Mock Get-Service { [pscustomobject]@{ Status = 'Running' } }
    Mock Get-VM {
        @('rnr-control', 'rnr-linux-1', 'rnr-windows-1', 'macos-runner') | ForEach-Object {
            [pscustomobject]@{ Name = $_; State = 'Running'; MemoryStartup = 4GB }
        }
    }
    Mock Get-NetIPAddress { [pscustomobject]@{ IPAddress = '192.168.178.19' } }
    Mock Test-DashboardResponse { $true }
    Mock Get-PlatformReadiness { [pscustomobject]@{ ready = $true; maintenance = $false; online = 17; desired = 17 } }
    Mock Get-NetTCPConnection { [pscustomobject]@{ LocalPort = 9200 } }
    Mock Set-DashboardForwarding {}
    Mock Restart-Service {}
    Mock Start-VM {}

    It 'keeps a healthy deployment running without service or VM restarts' {
        Invoke-RunnerPlatformStartup
        Assert-MockCalled Restart-Service -Times 0 -Exactly -Scope It
        Assert-MockCalled Start-VM -Times 0 -Exactly -Scope It
        Assert-MockCalled Set-DashboardForwarding -Times 0 -Exactly -Scope It
    }

    It 'refreshes forwarding when the guest is ready but its LAN listener is missing' {
        Mock Get-NetTCPConnection { $null }
        Invoke-RunnerPlatformStartup
        Assert-MockCalled Set-DashboardForwarding -Times 1 -Exactly -Scope It
        Assert-MockCalled Restart-Service -Times 1 -Exactly -Scope It -ParameterFilter { $Name -eq 'iphlpsvc' }
        Assert-MockCalled Start-VM -Times 0 -Exactly -Scope It
    }

    It 'fails visibly when the guest is unavailable without restarting networking' {
        Mock Test-DashboardResponse { $false }
        $caughtError = $null
        try { Invoke-RunnerPlatformStartup } catch { $caughtError = $_.Exception.Message }
        $caughtError | Should Match 'Runner startup did not become healthy'
        Assert-MockCalled Restart-Service -Times 0 -Exactly -Scope It
        Assert-MockCalled Set-DashboardForwarding -Times 0 -Exactly -Scope It
    }

    It 'refuses a VM start that would exhaust the host commit reserve' {
        Mock Get-CimInstance { [pscustomobject]@{ CommitLimit = 24GB; CommittedBytes = 8GB } }
        $vm = [pscustomobject]@{ Name = 'rnr-control'; State = 'Off'; MemoryStartup = 4GB }
        $caughtError = $null
        try { Start-RunnerVmIfNeeded $vm } catch { $caughtError = $_.Exception.Message }
        $caughtError | Should Match 'less than 20 GiB commit would remain'
        Assert-MockCalled Start-VM -Times 0 -Exactly -Scope It
    }

    It 'does not declare success when the dashboard responds but a runner is offline' {
        Mock Get-PlatformReadiness { [pscustomobject]@{ ready = $false; maintenance = $false; online = 16; desired = 17 } }
        { Invoke-RunnerPlatformStartup } | Should Throw 'Runner startup did not become healthy'
        Assert-MockCalled Restart-Service -Times 0 -Exactly -Scope It
        Assert-MockCalled Start-VM -Times 0 -Exactly -Scope It
    }

    It 'honors platform maintenance without starting VMs or refreshing forwarding' {
        Mock Get-PlatformReadiness { [pscustomobject]@{ ready = $false; maintenance = $true } }
        Invoke-RunnerPlatformStartup
        Assert-MockCalled Start-VM -Times 0 -Exactly -Scope It
        Assert-MockCalled Set-DashboardForwarding -Times 0 -Exactly -Scope It
    }
}
