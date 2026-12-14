# Runner platform on Hyper-V (phase 5)

The original deployment notes below describe phase 5, not current capacity.

For the current fleet, see the [2026-12-12 resource investigation and operating
procedure](../../docs/operations/incidents/2026-12-12-runner-memory-io.md).
Use `Measure-RunnerPressure.ps1` on the host for bounded read-only samples.
The I/O and memory services run inside `rnr-linux-1`.

## Original phase 5 deployment

Two VMs on an internal network of their own: the control plane, running the
controller, and the first Linux worker, running the agent and its runner units.
They sit beside the WSL fleet and change nothing about it. The 13 runners and
the dashboard in WSL keep running as they are, and the controller manages only
the runners it creates.

| VM | Role | Memory (static) | vCPU | Disk | Address |
| --- | --- | --- | --- | --- | --- |
| `rnr-control` | controller + receiver | 4 GB | 2 | 64 GB | 10.77.0.10 |
| `rnr-linux-1` | agent + runner units (2 x 6 GB) | 16 GB | 8 | 400 GB | 10.77.0.20 |

The switch is `rnr-internal` (Internal, 10.77.0.0/24), with the host at
10.77.0.1, for management. Outbound traffic goes through a second adapter on
the Default Switch, as the macOS appliance's does: no NAT is made on the
host, because WinNAT beside WSL's own NAT is a known source of conflict and
WSL's network is every running job's. Every value is
in `settings.psd1`. Why these values: design section 20, OPEN-5 and OPEN-6.

## Order

In one go, after step 1: `Deploy-RunnerPlatform.ps1`, elevated, runs steps
2, 3 and 4 in order, stops at the first failure, and logs everything to
`D:\HyperV\runner-platform\deploy-<time>.log`. Or step by step:

```powershell
# 1. Not elevated. Downloads and verifies the Ubuntu 24.04 cloud image,
#    converts it, and writes one seed image per VM. Changes nothing on the host.
.\infra\hyperv\Prepare-RunnerPlatform.ps1

# 2. ELEVATED. The switch and the two VMs. -WhatIf first shows the plan.
.\infra\hyperv\New-RunnerPlatformVMs.ps1 -WhatIf
.\infra\hyperv\New-RunnerPlatformVMs.ps1

# 3. Not elevated. Software, the controller's authority, the worker enrolled
#    and its agent running. Ends when the worker reports healthy.
.\infra\hyperv\Initialize-RunnerPlatform.ps1
```

```powershell
# 4. ELEVATED. This host as the Windows worker (OPEN-2): the agent as the
#    service rnr-agent, enrolled with the controller.
.\infra\hyperv\Install-WindowsWorker.ps1
```

Then the first runner, on the control plane (`ssh -i D:\HyperV\runner-platform\ssh\id_ed25519 rnr-admin@10.77.0.10`):

```sh
sudo docker exec rnr-controller python -m control capacity forgejo-linux-x64 1
sudo docker exec rnr-controller python -m control status
```

## What protects the host and the running CI

- **Commit.** The host has no pagefile, and a static reservation is committed
  at once. `New-RunnerPlatformVMs.ps1` refuses a VM if less than 20 GB of commit
  would be left after it. It also refuses a plan whose VMs add up to more than
  30 GB, the part of the `.wslconfig` margin set aside for them.
- **No External switch.** Creating one would briefly take the host's network
  down, and every running job's network with it.
- **Forgejo runners carry the production labels.** During the pilot the
  controller registered them with `rnr-pilot:docker://node:20`, a label no
  workflow asks for. Since 2026-09-20 the controller's runners are the fleet,
  so `FORGEJO_RUNNER_LABELS` comes from `.env` and the Windows cell takes
  `Windows.Labels` from `settings.psd1`. A fleet's own labels, set on the
  Settings page, win over both. (On 2026-09-22 the pilot labels were found
  still in place: every Forgejo runner showed idle and no job matched it.)
- **Each unit is held to 6 GB.** A runaway job cannot take the worker down, and
  the agent with it.
- **Only two secrets leave the host.** `FORGEJO_INSTANCE_URL` and
  `FORGEJO_API_TOKEN` go to the control plane in a 0600 file. OIDC, `GH_TOKEN`
  and the rest of `.env` stay where they are.
- **Nothing reaches the worker but the controller and the host.** Its firewall
  accepts the agent's port from 10.77.0.10 and SSH from 10.77.0.1, and nothing
  else.

## Rollback

The Linux data disk's shared-HDD I/O budget is separate from platform removal.
`Set-RunnerStorageIoPolicy.ps1 -CheckOnly` reads it; running the script elevated
applies `DataMaximumIOPS` from `settings.psd1` to the existing owned disk without
stopping the VM. The current budget is 8192 normalized IOPS, about 64 MiB/s for
large combined reads/writes (4096 until a bounded trial on 2026-11-30 showed the
physical array keeping 47-57 % idle at 8192). Disk-heavy builds may take longer to preserve host
and control-plane responsiveness. `-MaximumIOPS 0` explicitly restores unlimited
I/O; the ordinary invocation reinstalls the configured budget. Hyper-V persists
the value and new VM provisioning uses it too. See
[the incident record](../../docs/operations/incidents/2026-11-30-host-hang-and-runners.md).

```powershell
# ELEVATED. Refuses while a worker still holds runners: scale their fleets to 0
# first, so their records are deleted at the forge.
.\infra\hyperv\Remove-RunnerPlatform.ps1
```

This removes the VMs and the switch, by the names in `settings.psd1`
and nothing else. The WSL fleet was never changed, so nothing needs restoring
there.
