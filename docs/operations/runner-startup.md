# GitHub Listener and Worker startup

Every GitHub runtime sets `GITHUB_ACTIONS_RUNNER_CHANNEL_TIMEOUT=300`.
This is GitHub's supported maximum wait for its Listener to send the initial
job message. The official Worker independently waits only 30 seconds to
receive it: the setting alone does not fix slow Worker startup. Neither
startup timeout limits the job, its steps, or an already running process.

The runner loads its private `.env` after inheriting the service environment.
Creation therefore normalizes the same setting in `.env`, preserving other
entries. Existing registrations receive the same preparation without
changing their credential files or stopping a listener. A running Listener
reads the prepared setting on its next normal service start.

On 2026-10-11, run `38157335286` never reached a workflow step: its Listener
cancelled Worker startup after 30 seconds, stopped renewing the job, and
GitHub reported lost communication. This is separate from a workflow job
timeout. The replacement setting extended the Listener's timeout only.

On 2026-11-16, FFmpeg run `43776377514`, attempt 1, exposed the remaining
Worker timeout on Linux runners 4 and 9. Both Workers exited before receiving
their job; the Listener continued renewing the abandoned job. A controlled
IPC test reproduced this with the real upstream Worker, an inherited setting
of 300, and a 35-second delayed message. The corrected Worker received that
message and a 45-second delayed message.

`images/github-worker-startup/` rebuilds only `Runner.Worker.dll` from the
checksum-pinned v2.338.0 source and the exact original distribution's
dependencies. It applies the Listener's environment setting to the Worker's
receive timeout as well: default 30 seconds, clamped to 30..300. The build
refuses other source/binary versions. This is a local derivative, identified
by its image label, assembly informational version and build manifest.

The operator approved the Linux deployment on 2026-11-16. The install utility
replaces the DLL atomically, retaining the original for rollback. Linux keeps
the old inode mapped for existing Workers; only the next Worker uses the new
assembly. Registrations, listeners and current jobs are preserved. This was
verified with a mapped-file test on the Linux worker. Windows and macOS are
not patched by this Linux build.

Disk writeback and read scheduling on `rnr-linux-1` are described in
[the incident record](incidents/2026-11-16-linux-runner-startup.md). Those
changes reduce storage stalls; they do not increase the physical HDD array's
capacity or guarantee that external services cannot fail.

Self-hosted GitHub workflow jobs specify `timeout-minutes: 7200` for the full
five-day service allowance. Omitting this workflow setting selects GitHub's
six-hour default. Worker startup settings cannot change those GitHub limits.

Sources: [runner startup timeout](https://github.com/actions/runner/blob/v2.338.0/src/Runner.Listener/JobDispatcher.cs),
[Worker receive timeout](https://github.com/actions/runner/blob/v2.338.0/src/Runner.Worker/Worker.cs),
[environment loading](https://github.com/actions/runner/blob/v2.338.0/src/Runner.Listener/Program.cs).

## Host boot and automatic recovery

The physical host must never be rebooted by automation or maintenance. The
installed manual-restart policy continues to enforce this restriction. The
startup task starts missing runner VMs; it never restarts a running VM.

`NoMercy Runner Platform Startup` runs as SYSTEM 45 seconds after boot and
every five minutes, without overlapping instances. It honors platform maintenance
and checks the four VMs, the guest and LAN dashboard addresses, and
`GET /health/ready`. A login page returning HTTP 200 is insufficient. The
readiness endpoint reads existing observations only and returns aggregate
counts, HTTP 200 when ready and HTTP 503 when incomplete. It requires the
controller heartbeat, healthy workers, fresh running-unit observations and
fresh forge-online observations for the intended capacity. Intentionally
stopped or drained runners are respected.

VM automatic start delays are 15 seconds for the controller, 60 for Linux,
90 for Windows and 120 for the macOS host. The fallback task honors those
delays, starts at most one missing VM per check, and retains the 20 GiB host
commit reserve. Its log is bounded and rotates at 1 MiB. The installed task
and script are under `C:\ProgramData\NoMercy\RunnerStartup`.

The controller submits cold starts and drain cancellations without waiting for
the complete guest boot. An operation records the request before dispatch;
subsequent passes revisit its stable idempotency key. Pending starts retain
their lifecycle state and deadline across controller restarts. One runner
starts per worker at a time, while other workers continue. Failed automatic
starts wait five minutes before retry; explicit operator requests can retry
immediately. Native macOS reads have a bounded 90-second policy and one attempt,
with an 85-second socket deadline, instead of overlapping ten-second retries.
These settings do not change workflow job timeouts.

Linux runner containers use Docker restart policy `no`: the controller owns
recovery and verifies their loop-backed storage before starting them. This
prevents Docker from starting all runners before their owned filesystems are
mounted. Worker agents remain enabled services with automatic process recovery;
the controller and dashboard retain Docker's `unless-stopped` policy.

An absent GitHub ID is repaired only after a fresh complete organization list
and a healthy worker independently confirm that the owned unit is stopped.
API failure, unknown worker state and a different record with the same name
hold recovery. Windows uses the existing preserving recreate flow, including
its drain and rolling gates; its VHDX, workspace, cache and logs are retained.
Linux and macOS can register the existing stopped unit in place. The new ID
is recorded with a version check and audit entry before starting it. A lost
registration reply is held rather than compensated by deleting an established
runner's storage.

GitHub replacement also clears `.runner_migrated` and `.credentials_migrated`.
The macOS management agent handles older immutable guest templates as well;
it refuses replacement if a native `Runner.Worker` is present or its process
check fails. Ordinary existing registrations are preserved without replace.

## Keeping useful Linux build cache

The ordinary startup/completion cleanup keeps build cache within
`RUNNER_BUILD_CACHE_GC`, which already follows the runner's cache budget
(40 GiB by default). It uses Docker's `--keep-storage` option instead of
unconditionally emptying all unused build cache. Unused images are pruned
only after `RUNNER_CLEANUP_RETENTION_DAYS`, seven days by default. Explicit
operator cache-clear actions retain their existing semantics. See Docker's
[builder prune](https://docs.docker.com/reference/cli/docker/builder/prune/)
and [image prune](https://docs.docker.com/reference/cli/docker/image/prune/)
options.

On November 30 the live cleanup scripts and future Linux fleet image defaults
were updated together. The derived images retain the previous toolchains and
patched GitHub Worker; only `cleanup.py` and a cache-policy label changed.
Original images and protected code/configuration backups remain available.

Validation and live deployment evidence are recorded in
[the November 30 incident](incidents/2026-11-30-host-hang-and-runners.md).
The changes improve bounded recovery; they do not prove a cause for the original
host hang or eliminate the shared HDD array's capacity limit and observed
physical-link CRC errors. No physical-host, VM or healthy-runner restart was
used to test this deployment.

## SDK restoration and fresh availability during heavy I/O

The Linux agent prepares a private SDK recovery view inside each owned GitHub
container after creation/start. `agent/android_restore.py` is delivered from
the agent over standard input to isolated Python inside that container; no
job-provided executable runs as the host agent. It binds the original pristine
SDK to a private backing path and presents a small tree of links at the pristine
path. The existing guarded job hook restores those links instead of copying
1.38 GB of payload after a workflow deletes Android. Real directories preserve
recursive-delete behavior, and small launcher scripts remain real files so tools
derive the live SDK location. Already installed SDK files are preserved.

The view uses a bounded 64 MiB tmpfs, refuses unrelated mounts or path content,
and serializes preparation with a nonblocking lock. Its mounts disappear with
the container; preparation is repeated on start. Failure falls back to the
existing hook with a runtime warning. Neither the guarded hook nor origin
validation is modified. The real SDK was verified through repeated deletion and
restoration, `adb` and `sdkmanager` in an isolated container before live deployment.

Linux availability observations run independently of deep storage measurements.
The bulk CPU/memory query no longer calls `blkid` for every runner loop image:
those results were discarded by the light telemetry filter, and under disk load
the probes could exceed the measurement deadline and make healthy running units
appear offline. Deep measurements retain storage ownership and filesystem checks.
This avoids redundant probes without bypassing validation on start or storage
operations. Fresh readiness must still be checked; a healthy heartbeat alone is
insufficient.

## Shared HDD I/O budget

The Linux runner data VHDX has a persistent Hyper-V maximum of **4096 normalized
IOPS**, configured under `VMs.'rnr-linux-1'.DataMaximumIOPS` in
`infra/hyperv/settings.psd1`. For large requests, normalized 8 KiB I/O units
correspond to approximately 32 MiB/s combined reads/writes. This budget applies
only to the Linux data disk, not the Linux OS disk, controller, Windows or macOS.
New Linux VM provisioning attaches its data disk with the same configured budget.

`infra/hyperv/Set-RunnerStorageIoPolicy.ps1` checks the exact owned SCSI data disk,
rejects another existing policy, applies the setting live, and verifies the VM
remains running with unchanged uptime. It restores the previous setting if
verification fails. Hyper-V stores the setting in the VM configuration; no
watchdog, guest restart, host restart or login is needed to retain it.

Run elevated with `-CheckOnly` to inspect it. An explicit `-MaximumIOPS 0` removes
the budget; rerunning without that override restores the configured budget.
`-WhatIf` performs no mutation. The setting reduces disk-heavy build throughput
to keep capacity available for the host and other VMs. It cannot guarantee a
particular active-time percentage for every workload. Tune against physical
latency, queue length, runner readiness and job completion, not the graph alone.

The November 30 before/limited/restored experiment showed physical idle time
moving from 0% to 27-40% during two limited samples, then back to 0% when the
limit was removed. Read latency fell from 114 ms to 26-35 ms and write latency
from 13 ms to 1.8-2.5 ms. Builds continued during the experiment. These are
production samples with changing jobs, not a fixed benchmark; see the incident
record for the subsequent installed-policy measurements and limitations.
