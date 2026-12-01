# BEAST UNIT hang and seven unavailable runners

Times are Europe/Amsterdam (CET) unless a log excerpt explicitly uses UTC.
The operator reported that the server was unreachable over the network and
also unresponsive locally, and performed a forced restart. The physical host,
its VMs and their shared Docker daemons were not restarted by this investigation.

Recovery completed at **02:08:21 CET on November 30**: the dashboard reported
**17 total, 17 online, 11 busy and 0 requiring attention**. The independent
live GitHub list also confirmed the replacement Windows and macOS registrations
online. The original Windows hang's cause remains unproven.

## Findings

The Windows hang and the subsequent runner recovery failures are separate
findings. The exact component that caused the Windows hang is not established.
There is no new crash dump or recorded bugcheck identifying a driver. Seven
runners were initially unavailable for several independently observed reasons;
restarting the host again would not repair the two missing GitHub registrations.

The initial investigation snapshot at **01:14:45 on November 30** showed **17 managed runners,
10 online, 10 busy and 7 requiring attention**. All ten available runners were
GitHub Linux runners. All four Hyper-V VMs and all three worker agents were up.

| Runner group | Count | Confirmed blocker |
| --- | --- | --- |
| GitHub Windows | 1 | GitHub registration 2921 is absent. Both the complete organization runner list and a direct request for that registration confirm absence; the latter returns HTTP 404. Its local log repeatedly says its registration was deleted. |
| GitHub macOS | 1 | GitHub registration 2908 is absent, also confirmed by the complete list and direct HTTP 404. Startup first exceeded the 600-second guest readiness deadline, then reported that its owned APFS volume was not mounted at its owned root. |
| Forgejo Linux | 3 | Their containers were stopped after the forced shutdown. On recovery, two internal Docker daemons repeatedly failed with `failed to start containerd: timeout waiting for containerd to start`. The third runner's filesystem mount exceeded the agent's 120-second deadline while ext4 recovery was in progress. |
| Forgejo Windows | 1 | Its existing stopped unit cannot start because storage validation reports `Reparse ancestor is forbidden: D:\runners\3927524b-c801-4e47-b373-d9db7ecb253e\`. This is an ownership/mount validation refusal, not evidence that its data should be deleted. |
| Forgejo macOS | 1 | Its appliance was stopped. A direct pinned guest check timed out during banner exchange, and the guarded recovery start ultimately failed its 600-second guest readiness deadline. |

The GitHub audit-log endpoint returned HTTP 404 with the available credential.
The deletion time and responsible actor or automation therefore remain unknown.
The runner's generic message about automatic removal is not proof that automatic
removal caused these particular deletions.

## Windows hang timeline

- The final pre-reset Defender health event is November 28 at **23:11:35**.
- The final pre-reset Task Scheduler event is November 28 at **23:13:13**.
- The final pre-reset Application event is November 28 at **22:58:26**.
- The final pre-reset System event is November 28 at **23:16:56**, a BITS
  startup-type change. This event does not establish BITS as the cause.
- The Linux worker continued writing scheduled activity through November 30
  at **00:30:10**, and the controller VM continued logging DNS failures through
  approximately **00:34:20**. Guest activity continued after Windows logging
  stopped; this was not a loss of all VM execution for that entire interval.
- Windows boot time after the operator's forced restart is November 30 at
  **00:36:28.500**. Kernel-Power 41 follows at **00:36:39** with BugcheckCode 0.
  There is no new User32 1074 planned restart event for this occurrence.

EventLog 6008 names November 28 at 23:14:48 as the previous unexpected shutdown.
That timestamp must not be treated as the proven power-off time: the guest logs
demonstrate later execution. Kernel-Power 41 records the unclean shutdown; it
does not identify the cause of the preceding hang. This interpretation follows
[Microsoft's Event 41 troubleshooting guidance](https://learn.microsoft.com/en-us/troubleshoot/windows-client/performance/event-id-41-restart).

## Hardware and resource observations

The Realtek physical Ethernet adapter continues accumulating receive errors:
50 errors at approximately 00:57, 78 around 01:01, and 88 at 01:06:53, all since
this boot. A read-only NDIS query at **01:11:27** classified all **92** receive
errors then present as **CRC errors**, with zero receive-buffer shortages,
overruns or alignment errors. The link remains at 1 Gbps. This is a current network fault that
requires isolation; these counters alone do not prove why Windows also became
unresponsive locally. The related unresolved physical-link investigation is in
[the November 17 incident](2026-11-17-runner-connectivity.md).

The Adaptec controller reports the three-drive RAID 0 logical device `Optimal`,
all segments present, and no failed stripes. The C: SSD's SMART prediction
reports no predicted failure. Neither check rules out an intermittent fault.

The Storage-ClassPnP errors on the C: SanDisk SSD have SRB status 6 and a
command beginning with 0x42. SRB status 6 means an unsupported request according
to [Microsoft's storage driver documentation](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/srb/ns-srb-_storage_request_block).
These records are not sufficient evidence of failed ordinary disk reads or of
the hang's cause. No new WHEA event identifies a hardware failure at this hang;
the newest observed WHEA records are from October.

After restart, storage congestion is directly measurable. D: samples had
17, 27 and later 84 queued operations. A Linux worker sample showed 56.11%
I/O wait, approximately 4.3-second read latency and 4.1-second write latency on
its data device. Containerd was observed in uninterruptible I/O sleep. This
supports storage delay as a contributor to the runner recovery timeouts.
It does not establish storage congestion as the original Windows hang cause.

The Linux worker's retained historical samples through 00:30 before reset show
about 99.76% CPU idle, roughly 37 GiB available memory and negligible I/O wait.
There is no evidence in those samples of Linux resource exhaustion immediately
before reset. Historical Windows host memory use at the actual hang is not
available, so current free memory is not used to exclude earlier host exhaustion.

## Startup behavior and recovery attempts

The SYSTEM startup task ran successfully: at **00:39:36** it confirmed all four
VMs running and HTTP 200 from the guest and LAN dashboard. Its success criteria
cover VMs and dashboard reachability, not all runner registrations being online.

The deployed controller is `nomercy/runner-dashboard:startup-20261118` and already
processes non-macOS units first. Its pass still waits synchronously for macOS
readiness, so a slow or failing macOS start postpones the next recovery pass.
Changing the runner ordering alone has not eliminated that delay.

The initial recovery used only the existing authenticated agent protocol and only existing
units with desired state `running`, no current operation, and a fresh stopped
status. During that initial phase no registration was replaced, no runner data was deleted and no running
GitHub Linux job was stopped.

- Starts of Forgejo Linux runners 1 and 2 succeeded at the outer container
  level, but their nested engines failed and retried. This is not online proof.
- The first start of Linux runner 3 timed out mounting its ext4 image. Kernel
  logs subsequently confirmed filesystem recovery completed at **01:06:18**.
  A second guarded start then succeeded after the mount had completed.
- The Windows Forgejo start was refused by the storage check quoted above.
- The Forgejo macOS appliance was started through its agent. Guest readiness
  and actual Forgejo connectivity remain separate checks. Its start request
  was still awaiting guest readiness at the final snapshot and subsequently
  failed with `macOS guest was not ready within 600s`.

The two missing GitHub registrations need registration recovery after local
storage and guest health have been established. The Windows mount needs its
manifest, disk, partition, volume and mount target compared before correction;
the ownership check must not simply be disabled. Internal Docker readiness and
macOS APFS/SSH readiness remain recovery work. The original Windows hang cannot
be attributed to a specific driver or component from the retained evidence.

## Evidence

Sanitized diagnostic snapshots and repeatable read-only collection scripts are
under the ignored workspace directory `scratchpad/incident-20261130/`:

- `host-evidence.json`: boot, unclean-reset XML, final pre-reset Windows events,
  network counters and current disk queues.
- `controller-evidence.json`: the runner snapshot, desired state, current forge
  lists and direct HTTP results for both missing GitHub registrations.
- `final-controller-evidence.json`: the final snapshot at 01:14:45, still
  showing 10 of 17 online and all five managed Forgejo registrations offline.
- `nic-ndis-evidence.json`: the read-only driver counters distinguishing CRC
  failures from receive-buffer shortages and overruns.
- `macos-guest-evidence.jsonl`: a later pinned SSH check reached the GitHub
  guest and found its Listener process; the Forgejo guest still timed out.
- `controller-snapshot.py` and `inspect-macos.py`: repeatable diagnostics;
  secrets are read through the installed platform code and are not printed.

The physical host's manual restart policy remains effective: `AutoReboot=0`,
no policy drift or service-recovery changes were reported by its existing guard.
No deliberate crash, reboot, stress test or filesystem repair was used to test
the physical host.

## Disk activity followup

The operator supplied a Task Manager screenshot showing D: at 100% active
time, approximately 10 MB/s read and 1.1 MB/s write, with 224 ms average
response time. Active time measures whether requests occupy the device; it is
not a percentage of the array's maximum sequential MB/s. Queueing and latency
must be considered alongside throughput. See
[Microsoft's I/O bottleneck guidance](https://learn.microsoft.com/en-us/troubleshoot/azure/virtual-machines/linux/troubleshoot-performance-bottlenecks-linux).

Read-only measurements at 01:18 to 01:21 attributed the activity to specific
virtual disks and runner filesystems. No benchmark, cache purge, job stop or
production configuration change was used for these measurements.

The Windows Hyper-V sample, from 01:18:57 to 01:19:23, showed:

| Virtual disk | Read MiB/s | Write MiB/s | Average outstanding requests |
| --- | ---: | ---: | ---: |
| Linux runner data | 1.054 | 48.965 | 57.75 |
| Windows runner system | 3.848 | 0.021 | 1.08 |
| macOS appliance data | 1.078 | 0.256 | 5.29 |
| Linux runner system | 0.388 | 0.094 | 1.76 |
| Controller system | 0.001 | 0.471 | 0.26 |
| Docker Desktop data | 0.000 | 0.005 | 0.01 |

The physical D: counters over that sample showed 0% idle time, an average
queue of 24.15, about 138 ms read latency and 43 ms write latency. These are
measurements at different layers; their queue counts must not be added.
The Linux runner data disk accounts for almost all of the measured virtual
disk writes. Windows process I/O counters include other I/O such as network
traffic, so they were not used as physical-disk attribution.

A separate 20.23-second Linux sample starting at 01:17:56 measured 103.179
MiB/s written to the worker data disk. Its three largest runner filesystems
accounted for 98.4% of those writes:

| Runner | Write MiB/s |
| --- | ---: |
| Forgejo Linux 2 | 37.689 |
| GitHub Linux 7 | 34.978 |
| GitHub Linux 8 | 28.858 |

A second 20.20-second sample starting at 01:20:17 showed a changing workload:
GitHub Linux 8 wrote 25.906 MiB/s and GitHub Linux 5 wrote 24.421 MiB/s. The
data device was approximately 100% busy, with a queue averaging 109.21 and
average read/write completion times of about 819/639 ms. The corresponding
active processes included `tar`, two `dotnet` processes and `pip`. An earlier
large writer was the Node runtime executing a cache restore in the
`nomercy-media-server` workspace. This supports build, test and cache restore
traffic as the current load rather than an unexplained loop-device workload.

In the second sample, the idle Forgejo Linux 3 filesystem recorded zero read
and write operations. The runner agent's measured activity was small compared
with the job processes. Its storage telemetry uses filesystem usage queries,
not a recursive `du` on every heartbeat. All 13 loop devices retained `DIO 1`,
and the existing mq-deadline and 64/256 MiB dirty-writeback policy remained
effective. The historical buffered-loop double-cache issue was not reproduced.
Kernel loop-worker bytes represent the same requests at another layer and
must not be added to application bytes as additional independent traffic.

The live containers had no explicit Docker block-I/O rate limits. CPU,
memory and filesystem-size limits do not themselves reserve I/O service
for other runners. At 01:20:29 the dashboard showed **14 online, 12 busy,
3 requiring attention**, so many active jobs were sharing the same three HDDs.
The recovered runners were the three Forgejo Linux runners and Forgejo Windows;
the two missing GitHub registrations and Forgejo macOS remained unavailable.

The deployed cleanup code also has a concrete inefficiency: the ordinary
GitHub completion hook and runner startup invoke `cleanup.py`, whose default
scopes run both `docker builder prune -af` and `docker image prune -af`.
The live environment did not override those scopes. The stored runner cache
policy enables a 40 GiB budget but does not override the scopes either.
The full unused-cache prune therefore operates in addition to the configured
size-based builder garbage collection. Its semantics are documented by
[Docker](https://docs.docker.com/reference/cli/docker/builder/prune/).

This can discard reusable layers and images, causing later jobs to rebuild or
pull them again. It is an avoidable contributor to investigate and correct;
the two short I/O samples do not quantify its share of the ongoing load.
A correction should retain useful cache under its existing space budget,
and workload admission or I/O budgets should be validated at the actual
backing-device layer. No cache or concurrency policy was changed by this
diagnostic followup.

The repeatable collectors and raw results are in the same ignored evidence
directory: `sample-runner-io.py`, `sample-host-vm-io.ps1`, `runner-io-1.json`,
`runner-io-2.json`, `host-vm-io.json`, and `runner-io-policy-evidence.json`.

## Completed recovery of the last two GitHub runners

The Forgejo runners subsequently recovered, leaving the two deleted GitHub
registrations. Before replacing each registration, the complete live GitHub list
and direct HTTP 404 were checked again, and the affected unit was confirmed
stopped without an active job. Protected controller database backups were made.

Windows was repaired through the controller's existing recreate operation
`71cefcde-017f-4731-afec-d24332c65776`, which succeeded at **01:38:06 CET**.
GitHub registration **2927** replaced the absent **2921**. The runner data VHDX,
disk identity, volume identity and 100 GiB quota were retained. Both Windows
runner services were verified running, and both Windows runners were online.

The standard macOS recreate attempt failed its drain check because the
controller's ten-second agent read deadline was shorter than the native guest
status check. Recovery instead used the authenticated registration primitive
on the existing stopped GitHub unit, retaining its work and cache. Only this
maintenance client's timeout was extended; the production controller's timeout
configuration was not changed. The Forgejo macOS guest remained available.

This exposed a separate, reproducible bug in the macOS registration template:
replacement deleted `.runner`, `.credentials` and `.credentials_rsaparams`,
but retained `.runner_migrated` and `.credentials_migrated`. The pinned GitHub
runner's `ConfigurationStore.IsConfigured()` accepts either ordinary or
migrated configuration. Consequently, the attempted new registration failed
with `Cannot configure the runner because it is already configured`.

The replacement cleanup now removes both migration files as well. The change
was applied to the repository template, this guest's working registration
script and its installed reusable template. Previous scripts and ordinary and
migrated credential files were backed up under the guest's protected
`/Library/NoMercy/maintenance/registration-recovery-20261130/` directory;
backup directories use mode 700 and files mode 600. No credential contents
were printed or added to the repository. Immutable base images were not rebuilt.

Two regression tests passed in an isolated temporary directory on the
controller: replacement clears migrated state before configuring while retaining
cache contents, and an existing registration is left unchanged without replace.
The tests are in `agent/tests/test_macos_registration_template.py`.

GitHub registration **2928** replaced the absent macOS registration **2908**
at approximately **02:07 CET**. The spec registration pointer was updated with
its version check and audit record, and only that guest's listener was started.
The **02:08:21 CET** dashboard snapshot confirmed all **17 online**, with no
runner needing attention; the live GitHub response independently showed both
**2927** and **2928** online. The physical host's boot time was checked again
and remained **00:36:28.500 CET**. No physical host, Hyper-V VM or shared worker
daemon was restarted during this recovery, and the other running jobs continued.

The actor and reason behind the two original GitHub registration deletions
remain unknown; the migration cleanup defect explains the failed repair, not
the original deletion or host hang. The measured HDD congestion also remains
a separate issue; bringing all runners online does not resolve that bottleneck.

Recovery evidence is retained in the ignored incident directory, including
`windows-registration-recovery.json`, `macos-registration-error.jsonl`,
`macos-registration-patch.jsonl`,
`macos-inplace-registration-recovery-migration2.jsonl` and
`recovery-final-confirmed.json`.

## Persistent startup hardening requested after recovery

The operator then requested durable startup and automatic recovery. These
changes were tested and installed on November 30; they are described in
[runner startup operations](../runner-startup.md#host-boot-and-automatic-recovery).

- The SYSTEM startup task now repeats every five minutes and requires fresh
  aggregate fleet readiness, in addition to the four VMs and both dashboard
  addresses. It respects maintenance, rotates its log, honors VM startup
  delays and starts at most one missing VM per check. The configured delays
  are controller 15 seconds, Linux 60, Windows 90 and macOS host 120. The
  existing 20 GiB host commit reserve remains enforced.
- The controller's start and cancel-drain steps now submit/revisit persisted
  asynchronous requests. A guest waiting for boot no longer holds those
  steps for the other workers. One pending start per worker bounds cold
  recovery I/O, failures wait five minutes before automatic retry, and
  native macOS reads use one bounded attempt instead of overlapping retries.
- Deleted GitHub identities are recovered only with a complete fresh forge
  list, no same-name collision and independent stopped-unit evidence from a
  healthy worker. Windows uses its existing preserving recreate flow, now
  also allowed from stopped; Linux/macOS can replace the existing unit's
  registration. Unknown evidence holds the operation without deleting data.
- The macOS agent clears migrated registration files for older immutable
  guest templates too, and refuses replacement while a `Runner.Worker`
  exists or its process check is unavailable. Guest base disks were not
  rebuilt or modified while in use.
- Linux managed containers now use restart policy `no`, with the controller
  owning recovery after storage validation. This prevents Docker auto-start
  from racing the agent's loop mounts or booting all thirteen units at once.
  The enabled worker-agent services retain automatic process recovery;
  controller/dashboard containers retain `unless-stopped`.
- Routine Linux cleanup now retains build cache under its configured budget
  with `--keep-storage`, and removes unused images only beyond its retention
  age. Explicit operator cache clearing keeps its existing semantics. Live
  scripts and the future fleet image defaults were updated together.

The controller and dashboard now use
`nomercy/runner-dashboard:recovery-20261130`, recorded in the persistent
`/etc/runner-platform/compose.yml`. The previous compose file and controller
database were backed up under the respective protected
`maintenance/startup-hardening-20261130` directories. Agent code and the
original live cleanup files were backed up under
`/var/lib/runner-agent/maintenance/startup-hardening-20261130` on their workers.
No secret values were included in the source changes or evidence output.

The future Linux fleet defaults pin these derived local images:

| Fleet | Image | Pinned image ID |
| --- | --- | --- |
| GitHub Linux | `nomercy/runner-unit-github:cache-20261130` | `sha256:c98841a0024fb47c706b6d739c5a0c4a5db11f9739ab143a3efc8a1e4a68cc8b` |
| Forgejo Linux | `nomercy/runner-unit-forgejo:cache-20261130` | `sha256:ae06361c7759886bb8227aee7fe813366f966b8ae8d4a3256149fb00f7972fe6` |

These retain each fleet's actual previous image, including its toolchains and
the GitHub Worker startup derivative. Only `cleanup.py` and a cache-policy
label changed. Old image IDs remain available under backup tags. The defaults
apply to future creation/recreation; existing unit image identities were not
rewritten in the spec store and healthy units were not recreated.

Validation passed: **333 controller tests, 193 agent tests and 6 PowerShell
startup tests**, including actual controller/agent protocol tests, pending
start persistence, per-worker start serialization, missing identity handling,
job/rollback safety, stale readiness and migrated-file replacement. Python
tests ran in an isolated container without production data or credentials,
with test databases in a private RAM filesystem. No reboot test was performed.

At **02:50:01 CET**, the dashboard still showed **17 total, 17 online, 10 busy
and 0 requiring attention**. The controller was running outside maintenance,
with no last error. The real installed SYSTEM task completed successfully
and logged at **02:48:48 CET** that all four VMs, both dashboard addresses
and all **17/17** intended runners were healthy. Its next trigger was
**02:52:52 CET**, and its repeat interval was verified as five minutes.
An earlier run correctly held recovery while maintenance was enabled.

The subsequent automatic five-minute trigger also completed with result 0.
At **02:53:18 CET** the task was ready for its next trigger at **02:57:57**;
its repeat run logged all **17/17** intended runners healthy, and a fresh LAN
readiness request at **02:53:20 CET** again returned ready with **17 online**.
All thirteen Linux start timestamps remained unchanged, every live cleanup
hash matched the deployed source and every outer restart policy was `no`.
The Windows management agent was verified running with automatic startup;
the two runner services were running with demand startup, as required for
their controller-validated data-disk mounts.

The physical Ethernet adapter's receive-error count had risen to **306** by
**02:53:18 CET**, with zero outbound errors. Earlier in this same boot, the
92 errors at 01:11:27 were individually identified as CRC errors. The newer
aggregate counter does not classify every additional error, but confirms that
receive errors are still accumulating. Cable, switch port and NIC isolation
remain necessary; the startup fixes must not be presented as a physical-link
repair or proof that the host cannot hang again.

The physical host boot time remained **00:36:28.500 CET**, all four VMs stayed
running, and the installed host restart policy passed its read-only check.
Only the controller/dashboard containers and the Linux/macOS management-agent
services were restarted to load code. Runner containers and running jobs were
left in place. The live Linux verification checks all thirteen container
start timestamps, restart policies and cleanup hashes against their originals.

This does not establish the original host hang's cause or remove the observed
HDD saturation and physical-link CRC errors. Those remain real capacity and
hardware investigation items; reliable recovery is not a guarantee against
future hardware, firmware, power or external-service faults.

Additional raw evidence is retained in the ignored incident directory:
`hardening-controller-confirmed.log`, `hardening-agent-final-tests.log`,
`startup-pester-confirmed.log`, `hardening-linux-installed.log`,
`hardening-macos-installed.log`, `hardening-controller-installed.log`,
`hardening-linux-before.json`, `hardening-linux-verified.json`,
`hardening-images.json` and `hardening-final-fleet.json`.

## Persistent HDD activity: measured causes and live corrections

The follow-up investigation measured both Hyper-V per-VHDX counters on the
physical host and Linux process I/O deltas. The Linux data VHDX dominated D:;
at 03:49:47-03:50:13 CET it produced 61.6 MiB/s of writes while Linux root wrote
0.057 MiB/s and the controller wrote about 0.225 MiB/s. D: had zero idle time,
queue 19.8, read latency 177 ms and write latency 23.5 ms. Active processes
included nested Docker (20.5 MiB/s writes), two .NET processes (19.4 and
11.1 MiB/s), and Java (10.2 MiB/s). These rates vary with workflow steps;
kernel, loop-device and process counters overlap and must not be added together.

The Adaptec 6805T reported the three-disk Toshiba HDD RAID0 array optimal, with
protected write-back/read caches enabled, no rebuild/verify operation and no
failed stripes. This snapshot found no disabled-cache or rebuild explanation.
Host physical/commit headroom and guest available RAM did not show memory
exhaustion or active paging as the source of the observed traffic.

Two avoidable sources were independently identified:

- Multiple job-start Python processes copied Android SDK libraries back from
  the pristine tree after `free-disk-space` had removed the live SDK. This ran
  even before unrelated jobs. The tree contains **45,938 files / 1,382,061,254
  payload bytes**. The managed private SDK view now makes the unchanged guarded
  restoration hook recreate links instead of recopying that payload. Real
  directories preserve recursive-delete behavior; small launcher scripts retain
  their live SDK location. All ten running GitHub Linux containers received the
  view without a container restart. The agent prepares it after future starts.
  In an isolated real-image test, repeated SDK removal/recovery, `adb 1.0.41`
  and `sdkmanager 12.0` passed; bulk payload copied was zero, with 109,846 bytes
  of small launcher scripts copied. This removes bulk copying, not all metadata
  work or real build I/O.
- The light Linux CPU/memory measurement also probed all thirteen mounted
  runner filesystems with `blkid`. Its disk fields were then discarded by the
  light telemetry filter. Under load this exceeded the measurement deadline
  and made healthy jobs temporarily appear offline after an agent restart.
  Those redundant probes are removed; availability runs independently of deep
  storage telemetry. Deep ownership/filesystem validation remains in place.
  Fresh aggregate readiness returned to **17/17 online** before any I/O budget
  was applied. The Linux agent service was restarted to load code; all thirteen
  runner container start times remained unchanged.

NuGet archive extraction was also observed writing about 30 MiB/s in one sample.
The live `NoMercyMediaServer` dev action uses `actions/cache@v5` for
`~/.nuget/packages` even on persistent self-hosted runners. A one-line patch to
skip that remote cache step on self-hosted runners is prepared in
`scratchpad/incident-20261130/nomercy-media-server-selfhosted-nuget.patch` from
the actual remote source (blob `4717ec30e7b9457147a9691a17f2592487e1b913`).
It retains local NuGet repair/restore and hosted-runner caching. Publication was
held pending explicit approval for the other repository. After the user approved,
the exact one-line change was published to dev as
[`322ebefa555b2e40a03ca1edc941c8e7a1a07aa0`](https://github.com/NoMercy-Entertainment/nomercy-media-server/commit/322ebefa555b2e40a03ca1edc941c8e7a1a07aa0).
Verification at **06:10:34 CET** confirmed one changed file, one added line,
zero deletions, and remote blob `a680f23002104e045009e9a44512769b0792cda1`.
The YAML parsed successfully and validation confirmed that local repair/restore
and hosted caching were retained. An isolated sparse checkout was used; the
existing NoMercyMediaServer worktree was not modified. The change applies to
new jobs using the updated dev version, not already running or older branches.
The triggered CI/CD pipeline was pending and its push workflow in progress at
verification, so no completed build result was claimed. LAN readiness at
**06:10:33 CET** remained **17/17 online**, outside maintenance. Evidence is in
`nuget-publish-validation.json` and `nuget-published.json` in the incident scratchpad.

SDK restoration and measurement fixes alone did **not** eliminate saturation:
real concurrent .NET, Gradle, Yarn and nested Docker builds still filled the
shared HDD array. At 03:57-03:58 CET a bounded, automatically restored experiment
limited only `rnr-linux-1-data.vhdx` to **4096 normalized IOPS**, approximately
32 MiB/s for large combined reads/writes. No VM was stopped.

| Sample | Physical idle | Physical queue | Read latency | Write latency |
| --- | ---: | ---: | ---: | ---: |
| Unlimited, 03:57:11-03:57:38 | 0% | 10.36 | 114.3 ms | 13.2 ms |
| Budget, 03:57:38-03:58:04 | 40.0% | 1.91 | 26.3 ms | 1.85 ms |
| Budget, 03:58:04-03:58:29 | 27.0% | 3.32 | 35.3 ms | 2.50 ms |
| Restored unlimited, 03:59:56-04:00:22 | 0% | 22.87 | 102.2 ms | 19.1 ms |
| Installed budget, 04:02:43-04:03:09 | 16.6% | 3.51 | 6.38 ms | 1.64 ms |
| Follow-up budget, 04:05:25-04:05:51 | 37.2% | 3.61 | 7.86 ms | 1.32 ms |

The production workload changes between samples, so these are not identical
benchmark runs. Guest-side throttling increases the Linux virtual disk queue;
that is expected and distinct from the much shorter physical disk queue. The
tradeoff is lower throughput for disk-heavy Linux builds, preserving capacity
and response time for the host/control plane. This is resource isolation, not
an increase in HDD capacity or removal of legitimate CI work.

The tested budget was installed live at **04:02:09 CET**, verified on the exact
owned SCSI data disk, and is stored persistently in Hyper-V. The matching source
setting is `DataMaximumIOPS` in `infra/hyperv/settings.psd1`; new VM provisioning
uses it too. `Set-RunnerStorageIoPolicy.ps1` supports read-only inspection,
idempotent application and explicit rollback to unlimited with `-MaximumIOPS 0`.
It rejects another existing policy and verifies the live VM before accepting
the change. Seven PowerShell policy tests passed, including wrong-disk refusal,
another-policy refusal, verification rollback and explicit budget removal.
PowerShell source parsing and `git diff --check` also passed.

The SDK/runtime/heartbeat regression selection passed **293 tests, one skipped**
(an opt-in real loop-mount test); the actual SDK integration passed separately.
Live verification confirmed all ten SDK views, matching deployed source hashes,
the active management agent and **all thirteen unchanged container start times**.
At **04:03:43 CET**, readiness again reported **17 desired, 17 online**, outside
maintenance. All four VMs stayed running and the physical host boot time stayed
**00:36:28.500 CET**.

At **04:05:36 CET**, reapplying the policy was idempotent, and inspection of
every VM disk confirmed that only the intended Linux data disk had a nonzero
maximum. The follow-up physical sample averaged **62.8% active time**, while
the Linux data disk continued about 31.6 MiB/s of combined traffic. Fresh LAN
readiness at **04:05:58 CET** still reported **17/17 online** outside maintenance.

The original host hang and the precise historical onset of increased I/O remain
unproven. These measurements establish the current traffic sources and show
better physical responsiveness with the budget. Brief 100% bursts can still
occur; neither this policy nor a readiness endpoint can guarantee the physical
server will never fail again.

Additional evidence: `activity-live-2.json`, `activity-process-files.json`,
`activity-sdk-real-test-v4.jsonl`, `activity-sdk-installed.jsonl`,
`activity-light-telemetry-installed.log`, `activity-telemetry-tests.log`,
`activity-qos-before.json`, `activity-qos-limited-1.json`,
`activity-qos-limited-2.json`, `activity-qos-restored.json`,
`activity-storage-policy-tests.log`, `activity-storage-policy-installed.json`,
`activity-storage-policy-final-host.json` and
`activity-final-runner-verification.json` in the ignored incident directory.
The final checks are in `activity-storage-policy-followup-host.json`,
`activity-storage-policy-verified.json` and `activity-final-readiness.json`.

Microsoft documents the per-VHD maximum and the normalized I/O accounting in
[Set-VMHardDiskDrive](https://learn.microsoft.com/en-us/powershell/module/hyper-v/set-vmharddiskdrive)
and [Storage QoS](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-server-2012-r2-and-2012/dn282281(v=ws.11)).
