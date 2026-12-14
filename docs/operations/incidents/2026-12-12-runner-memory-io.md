# Runner availability, memory and disk activity on 2026-12-12

Times are UTC. The physical host BEAST-UNIT must never be restarted. Its
recorded boot time was 2026-11-29 23:36:26 UTC. No VM was restarted during
this work. The Linux agent was reloaded with no operation in flight. All 13
Linux runner containers kept their original start times, CPU sets and limits.

## What is running

| Worker | GitHub | Forgejo | RAM per runner | Owned storage per runner |
| --- | ---: | ---: | --- | ---: |
| rnr-linux-1 | 10 | 3 | 16 GiB on GitHub, 8 GiB on Forgejo | 100 GiB |
| rnr-windows-1 | 1 | 1 | 8 GiB | 100 GiB |
| macos-appliance-1 | 1 | 1 | 8 GiB in each appliance | 100 GiB |

GitHub Windows and macOS clean up through job hooks. Forgejo Windows and
macOS keep the existing drain, clear and resume cycle after each job. Each
has a single runner, so that platform can briefly be unavailable during
cleanup. The controller still checks for a fresh idle state first.
The [December 5 incident](2026-12-05-runner-disks-full-and-array-saturated.md)
describes the Linux cleanup, direct I/O and earlier cache changes.

## Evidence

On December 11 between 04:40 and 04:50, the Linux worker's available
memory fell from 84,611,756 to 27,378,088 KiB. The ten-minute survey showed
882.45 pages swapped out per second, 202.72 ms mean disk wait and an average
queue of 54.55. The journal recorded memory pressure. GitHub listener logs
recorded timeouts and expired sessions. Five Linux runners went offline
between 04:48 and 05:15. These observations link the symptoms in time.
Registration refreshes and network issues also need to be considered when
investigating individual disconnects.

During idle time the control plane repeatedly opened and closed the same
SQLite databases. Reads generated more filesystem notifications and the
last connection repeatedly removed the WAL. In one three-second capture
there were 1,047 creations of `control.db-wal` and 623 of `history.db-wal`.
CPU use on the two-vCPU VM was about 89% of a core for the controller and
100% for the dashboard. After the change a three-second sample counted
zero and five creations respectively. A repeat on the final version counted
zero and one. Two 60-second intervals measured 4.35% and 3.21% of a core
for the controller, 4.04% and 4.03% for the dashboard. Load varies over time.

The host's physical Ethernet receive error count increased from 13,631
to 13,648 between approximately 00:15 and 01:04. See the
[earlier connectivity investigation](2026-11-17-runner-connectivity.md).
The physical link remains a risk. No adapter setting or cable was changed.

## Changes in service

- On Linux the control plane holds a read-only SQLite connection without
  an open transaction. It compares [data_version](https://www.sqlite.org/pragma.html#pragma_data_version)
  on that connection when the kernel signals a change. A second check
  50 ms after writes catches early notifications from a writer that stays
  open. File replacement and user changes still wake subscribers. The
  collector shares an inventory lookup per worker per pass and skips
  idle history updates after mapping the runners.
- On controller startup the latest event must still be the last completed
  job. Skipping a second cleanup requires a later successful automatic
  cleanup with results for every configured scope, no errors and no partial
  result. New work still triggers normal cleanup.
- Linux runner cgroups now have 512 MiB of soft memory protection. The
  agent and outer Docker daemon each have 512 MiB and the parent system
  slice has 8 GiB. See [memory.low](https://docs.kernel.org/6.8/admin-guide/cgroup-v2.html#memory).
  Existing hard RAM limits and the additional matching swap limits remain.
  The agent reports the configured Docker RAM limit for capped units. The
  daemon's dynamic memory snapshot had reported 15.32 GiB for a 16 GiB cap.
- `runner-memory.service` sets swappiness to 1 and enables
  [zswap](https://docs.kernel.org/6.8/admin-guide/mm/zswap.html) with an
  8% pool limit, zsmalloc and the existing LZO compressor. The 640 GiB
  backing swap file remains available. The data filesystem measured 82%
  allocated with 427 GiB available. Allocation and active time are separate
  metrics. There was no swap cycling, reformatting or volume pruning.
- The Hyper-V data disk retained its 8,192 normalized IOPS ceiling.
  `runner-io-cost.service` keeps the measured random and sequential model,
  targets 50 ms read and 75 ms write latency at the 95th percentile and
  permits 30–50% of the [cost model](https://docs.kernel.org/6.8/admin-guide/cgroup-v2.html#io).
  The earlier settings were 250 ms and 30–60%.
- `runner-io-guard.service` samples [disk busy time](https://docs.kernel.org/6.8/admin-guide/iostats.html)
  every five seconds on the dedicated Linux data device. At 85% or more it
  reduces the model ceiling by five points, down to 40%. Three consecutive
  samples below 60% restore one step. The service checks ownership of the
  policy before each change. An external policy is left intact. The guest
  sees its own device. Other VMs, Docker Desktop and host activity can
  independently saturate the shared physical array.

## Verification

- The Linux test run covered `dashboard/tests`, `agent/tests` and
  `infra/hyperv/tests`, with 4,123 passes, 58 skips and two expected failures.
  Windows ran 67 targeted Python tests successfully with eight skipped.
  All three PowerShell pressure tests and seven mocked storage policy tests
  passed. The two deployed `pressure-*-20261212c` images matched the tested
  source hashes. A replay against a database copy confirmed the prior
  completed cleanups. Both registries still had all 17 runners and no new
  cleanup operation was requested during the controller updates.
- Sustained open-writer test with 5,000 individually acknowledged commits
  after adding the follow-up check recorded zero missed notifications.
- A transient cgroup with an 80 MiB cap held a 96 MiB compressible test
  workload. 27,160,576 bytes of swapped data occupied 2,201,346 compressed
  bytes. The data could be read back and no OOM kill occurred.
- A bounded direct I/O test used four separate cgroups and 24 MiB temporary
  files. Each reached 14 reads and seven writes per second for 45 seconds.
  Mean completion times were 0.8–1.2 ms for reads and 0.4 ms for writes.
  The maximum host busy sample in this capture was 44%. The guard's rate
  changes and restoration were separately exercised with simulated busy
  values against the live kernel. This avoided driving the array to saturation.
- [First GitHub check](https://github.com/NoMercy-Entertainment/nomercy-runner-health-check/actions/runs/48906481043)
  reached all three runners. Each failed the anonymous network check while
  the GitHub API returned HTTP 403 with zero requests left. The peak
  five-second host sample during the jobs was 93%. All jobs had ended by
  00:34:48. One sample at 00:36:07 reached 100% during the local test image
  build. No runner went offline at that time.
- After the anonymous API quota reset, [GitHub run 48909703772](https://github.com/NoMercy-Entertainment/nomercy-runner-health-check/actions/runs/48909703772)
  and [Forgejo run 186](https://forgejo.phillippepelzer.me/FiLL/forgejo-runners-health-check/actions/runs/186)
  passed on Linux, Windows and macOS. The six jobs overlapped. Each history
  row had a successful result and resource samples. Jobs ran on one runner
  in each provider and OS combination. The other 11 registrations were
  verified through live status checks.

The host capture covered 00:59:20–01:05:17, including the six jobs and
Windows cleanup. Across 72 five-second samples, D: averaged 30.46% active,
peaked at 96% and exceeded 85% three times. Its maximum average queue length
was 3.12. The 95th percentiles of interval mean read and write latency were
49.85 and 3.06 ms. At 01:04:31 and 01:04:36, after the last job had ended,
reads averaged 180 and 236 ms. Windows virtual disk throughput reached 18
and 29 MiB/s while the Linux data disk rounded to 0.00 MiB/s in both samples.
There was at least 111 GiB of physical RAM available and 153 GiB of unused
commit capacity throughout. D: had 1.89 TB of free space.

The Linux guard recorded 93.9% busy at 01:00:03, reduced its ceiling to 45%
and restored 50% at 01:00:23. The independent six-minute Linux capture
measured a minimum of 43,205 MiB available, 1,596 pages read back from swap,
zero pages swapped out and zero OOM kills. One five-second Linux data disk
interval still averaged 172 ms per read. This test did not simulate 17
simultaneous production builds. Future workloads can still saturate the array.

Forgejo automatically cleared workspace, tool cache and temp with no partial
result or scope errors. Windows reported 838,133,050 bytes freed and macOS
136,302,592. Both resume operations succeeded. A further 24 host samples
through macOS recovery peaked at 5% active time. At 01:07 both registries
reported all 17 managed runners idle. The three workers were healthy, with
no outstanding operation, runner error or active alarm. Both live databases
passed integrity checks. History had consumed the latest job event (28,880).

## Operating checks

From the repository on BEAST-UNIT, use the following read-only measurement
while jobs run. Compare host busy time with queue length, latency, memory
headroom and individual VM traffic. VHDX caching and write amplification
can make the guest totals differ from the physical counters.

```powershell
.\infra\hyperv\Measure-RunnerPressure.ps1 -Samples 60 -IntervalSeconds 5 |
    Export-Csv -NoTypeInformation -Path .\runner-pressure.csv
Get-NetAdapterStatistics -Name Ethernet |
    Select-Object ReceivedPacketErrors, ReceivedDiscardedPackets
```

In the Linux worker, check the services, cgroups and swap without changing them.

```bash
systemctl is-active runner-agent docker runner-io-cost runner-io-guard runner-memory
systemctl is-enabled runner-io-cost runner-io-guard runner-memory
/usr/local/sbin/configure-runner-io-cost.sh --check
/usr/local/sbin/configure-runner-memory.sh --check
journalctl -u runner-io-guard --since '30 minutes ago' --no-pager
cat /proc/pressure/memory /proc/pressure/io
grep -H '^oom_kill ' /sys/fs/cgroup/system.slice/docker-*.scope/memory.events
df -h /var/lib/runner-data
```

To install on the dedicated worker, stage the two configuration scripts,
`runner_io_guard.py` and `runner-io-guard.service` together from
`infra/hyperv/guest`. Once the separate ext4 filesystem and its swap file
are active, run both scripts there as root with `--apply`. The worker setup
also stages these files. If provisioning precedes the disk or swap, follow
the setup warning and apply the missing policy after provisioning.

## Recovery

Keep the physical host running. Check fresh worker and forge status before
maintenance. Wait for idle runners and no operations in flight. Keep newer
job history and credentials when changing application versions.

- Control VM backups are in `/etc/runner-platform/maintenance/pressure-20261212/`
  for Compose and `/data/maintenance/pressure-20261212/` inside the controller
  for SQLite. The suffixed directories `20261212b` and `20261212c` save
  intermediate versions. The databases passed integrity checks. To roll
  back code, check for intervening Compose changes, restore only the original
  image references, validate with `docker compose config -q` and apply one
  service at a time with `docker compose up -d --no-deps --timeout 90 controller`,
  then `dashboard` after a fresh controller heartbeat. The earlier controller
  can request an extra cleanup on startup. Verify login, all three workers,
  both registries and the history cursor.
- The Linux originals are in `/opt/runner-agent/backup-pressure-20261212/`.
  Disable and stop only `runner-io-guard.service` before applying the
  original `configure-runner-io-cost.sh --apply` from that directory.
  Confirm the old limits with `--check`. The `--off` option disables the
  entire I/O policy and is unsuitable for restoring the previous limits.
- For the old memory settings, disable `runner-memory.service`, disable
  new zswap allocations, restore the previous zbud pool, 20% cap and
  swappiness 10 recorded in `before-memory.log`. Existing compressed pages
  can drain naturally. Never force them all back into memory. Remove only
  the three owned `90-runner-memory.conf` drop-ins under `system.slice.d`,
  `runner-agent.service.d` and `docker.service.d` in `/etc/systemd/system`.
  Reload systemd and verify the actual cgroup values.
- Restore the agent module only after checking for newer deployments.
  Verify `KillMode=process` before reloading the idle agent. Compare the
  runner IDs, start times and limits against `before-containers.log`.
  Docker on this worker ignores a live zero reservation. To remove the soft
  limit entirely, use the previous agent and the existing controlled
  replacement flow for one idle runner at a time in a maintenance window.
