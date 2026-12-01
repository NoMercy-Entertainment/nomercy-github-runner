<#
.SYNOPSIS
    Recover runner VM startup and the dashboard listener without rebooting the host.
#>
[CmdletBinding()]
param(
    [ValidateRange(0, 1800)] [int] $TimeoutSeconds = 900,
    [string] $LogPath = (Join-Path $PSScriptRoot 'startup.log')
)
$ErrorActionPreference = 'Stop'

function Write-StartupLog([string] $Message) {
    $line = '{0:o} {1}' -f [DateTime]::Now, $Message
    if ((Test-Path -LiteralPath $LogPath) -and (Get-Item -LiteralPath $LogPath).Length -gt 1MB) {
        Move-Item -LiteralPath $LogPath -Destination "$LogPath.previous" -Force
    }
    Add-Content -LiteralPath $LogPath -Value $line
    Write-Output $line
}

function Get-PlatformReadiness {
    $request = [Net.HttpWebRequest]::Create('http://10.77.0.10:9200/health/ready')
    $request.Proxy = $null
    $request.Timeout = 5000
    $response = $null
    $reader = $null
    try {
        try { $response = $request.GetResponse() } catch [Net.WebException] {
            $response = $_.Exception.Response
            if (-not $response) { return $null }
        }
        $reader = [IO.StreamReader]::new($response.GetResponseStream())
        $result = $reader.ReadToEnd() | ConvertFrom-Json
        if ($result.ready -isnot [bool] -or $result.maintenance -isnot [bool]) { return $null }
        return $result
    } catch {
        return $null
    } finally {
        if ($reader) { $reader.Dispose() }
        if ($response) { $response.Close() }
    }
}

function Test-DashboardResponse([string] $Address) {
    $request = [Net.HttpWebRequest]::Create("http://${Address}:9200/login")
    $request.Proxy = $null
    $request.Timeout = 5000
    $response = $null
    try {
        $response = $request.GetResponse()
        return [int]$response.StatusCode -eq 200
    } catch {
        return $false
    } finally {
        if ($response) { $response.Close() }
    }
}

function Set-DashboardForwarding {
    & netsh.exe interface portproxy set v4tov4 listenaddress=192.168.178.19 `
        listenport=9200 connectaddress=10.77.0.10 connectport=9200 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        & netsh.exe interface portproxy add v4tov4 listenaddress=192.168.178.19 `
            listenport=9200 connectaddress=10.77.0.10 connectport=9200 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Could not restore the dashboard forwarding rule.' }
    }
}

function Start-RunnerVmIfNeeded($VM) {
    if ([string]$VM.State -notin @('Off', 'Saved')) { return }
    if ($VM.AutomaticStartDelay -gt 0) {
        $booted = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime
        if (([DateTime]::Now - $booted).TotalSeconds -lt $VM.AutomaticStartDelay) { return }
    }
    $memory = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
    $remaining = $memory.CommitLimit - $memory.CommittedBytes - $VM.MemoryStartup
    if ($remaining -lt 20GB) {
        throw "Refusing to start $($VM.Name): less than 20 GiB commit would remain."
    }
    Start-VM -Name $VM.Name | Out-Null
    Write-StartupLog "Started $($VM.Name) from $($VM.State)."
}

function Invoke-RunnerPlatformStartup {
    $names = @('rnr-control', 'rnr-linux-1', 'rnr-windows-1', 'macos-runner')
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    $proxyRepaired = $false
    Write-StartupLog 'Checking runner startup; the physical host is never rebooted.'
    foreach ($name in @('vmms', 'iphlpsvc')) {
        if ((Get-Service -Name $name).Status -ne 'Running') {
            Start-Service -Name $name
            Write-StartupLog "Started service $name."
        }
    }
    do {
        $readiness = Get-PlatformReadiness
        if ($readiness -and $readiness.maintenance) {
            Write-StartupLog 'Platform maintenance is enabled; automatic recovery is held.'
            return
        }
        $vms = @(Get-VM -Name $names)
        foreach ($vm in ($vms | Sort-Object { [array]::IndexOf($names, $_.Name) })) {
            if ([string]$vm.State -in @('Off', 'Saved')) {
                Start-RunnerVmIfNeeded $vm
                break
            }
        }
        $lanReady = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress '192.168.178.19' `
            -ErrorAction SilentlyContinue).Count -gt 0
        $guestReady = Test-DashboardResponse '10.77.0.10'
        if ($lanReady -and $guestReady) {
            $listener = Get-NetTCPConnection -LocalAddress '192.168.178.19' `
                -LocalPort 9200 -State Listen -ErrorAction SilentlyContinue
            if (-not $listener -and -not $proxyRepaired) {
                Set-DashboardForwarding
                Restart-Service -Name iphlpsvc
                $proxyRepaired = $true
                Write-StartupLog 'Refreshed IP Helper after the LAN address and dashboard became ready.'
            }
            if (@($vms | Where-Object { [string]$_.State -ne 'Running' }).Count -eq 0 `
                    -and (Test-DashboardResponse '192.168.178.19')) {
                if ($readiness -and $readiness.ready) {
                    Write-StartupLog "READY: all four VMs, both dashboard addresses and $($readiness.online)/$($readiness.desired) intended runners are healthy."
                    return
                }
                $counts = if ($readiness) { "$($readiness.online)/$($readiness.desired) intended runners online" } else { 'fleet readiness unavailable' }
                Write-StartupLog "Waiting for runner recovery: $counts."
            }
        }
        if ([DateTime]::UtcNow -lt $deadline) { Start-Sleep -Seconds 15 }
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'Runner startup did not become healthy within the allotted time; inspect startup.log and the guests.'
}

if ($MyInvocation.InvocationName -ne '.') {
    try { Invoke-RunnerPlatformStartup } catch {
        Write-StartupLog "FAILED: $($_.Exception.Message)"
        exit 1
    }
}
