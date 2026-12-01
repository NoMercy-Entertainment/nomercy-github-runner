# Host update restart and runner recovery, 2026-11-18

All times here are Europe/Amsterdam (CET). The physical host must never be
restarted by an agent. No host reboot was performed during this investigation
or during validation.

## Evidence and immediate recovery

BEAST-UNIT's System log records Windows Update requesting a restart at
02:59:05 (User32 1074, svchost, planned operating-system service pack).
Windows shut down at 03:07 and booted at 03:08. TrustedInstaller requested
another planned update restart at 03:10:04. Windows Update and Servicing
record KB5131096 successfully installed at approximately 03:13-03:14.

All four Hyper-V VMs returned automatically. However, the existing dashboard
portproxy rule was present without a listener on 192.168.178.19:9200.
The dashboard in rnr-control returned HTTP 200 directly on 10.77.0.10:9200.
Refreshing the rule alone did not restore the listener. Restarting only
Windows IP Helper restored both LAN and public dashboard access.

The controller waited for cold macOS guests before reaching the stopped
Forgejo runners. Both macOS guests exceeded their 600-second readiness
deadline. Console and SSH checks showed the guests eventually booting, with
APFS I/O delays visible during startup. The Linux Forgejo containers also
spent several minutes initializing their nested Docker daemons before their
existing runner registrations declared successfully. No registration was
replaced, and work/cache storage was retained.

Stopped Forgejo units were started through the existing authenticated agent
protocol after checking that they were stopped. The controller then resumed
normal reconciliation. GitHub and Forgejo subsequently reported all 17
managed runners online. The dashboard snapshot agreed: total 17, online 17,
attention 0. Running CI jobs were not stopped.

## Persistent startup correction

`infra/hyperv/Install-RunnerPlatformStartup.ps1` installs the SYSTEM task
**NoMercy Runner Platform Startup**. It runs 45 seconds after a host boot,
without requiring an interactive user session. It retries a failed run up
to three times, one minute apart. An individual run waits at most 15 minutes;
Task Scheduler limits execution to 20 minutes and prevents overlapping runs.

The installed script is in
`C:\ProgramData\NoMercy\RunnerStartup\Ensure-RunnerPlatformStartup.ps1`,
with an ACL granting access to SYSTEM and Administrators. Its log is
`C:\ProgramData\NoMercy\RunnerStartup\startup.log`.

The task:

- starts VMMS and IP Helper if they are stopped;
- checks the four existing runner VMs and starts only Off/Saved VMs,
  retaining the platform's 20 GiB host commit reserve;
- waits for the host LAN address and the guest dashboard to be ready;
- restores the dashboard rule and refreshes IP Helper only when its LAN
  listener is missing;
- succeeds only when all four VMs run and the guest and LAN dashboard
  both return HTTP 200, otherwise reports failure for a bounded retry.

All four VMs retain native Hyper-V automatic start. On the Linux and macOS
workers, Docker and runner-agent are enabled in systemd. The controller and
dashboard use Docker's `unless-stopped` restart policy. Runners continue to
be started by their controller's desired state; deliberately stopped units
are not blindly enabled through a Docker restart policy.

The controller now processes other platforms before macOS, preserving order
within those groups. Cold QEMU readiness waits consequently no longer delay
the first start of Linux and Windows units in the same pass. macOS still
needs time to boot; guest readiness and actual forge connectivity remain
separate from the container's running state.

Docker Desktop already has AutoStart enabled, and the host already has
automatic sign-in configured. These existing settings were retained.
The host's Forgejo containers already use `unless-stopped`.
Docker Desktop's documented auto-start is tied to sign-in; it is not a
replacement for a Windows boot service. See the [Docker Desktop settings](https://docs.docker.com/desktop/settings-and-maintenance/settings/).

Task retry behavior follows [Microsoft's ScheduledTasks settings](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset).

## Validation and limits

- Four PowerShell regression checks cover a healthy no-op, the missing
  listener, an unavailable guest, and refusal to exhaust the host reserve.
- The reconciler suite passed 72 tests, including a cold macOS start failure
  while a Linux runner recovers first.
- PowerShell parsing checks passed.
- The installed SYSTEM task completed successfully (LastTaskResult 0). Its
  live log records all four VMs running and both dashboard checks passing.
- The controller-only derivative image
  `nomercy/runner-dashboard:startup-20261118` is deployed. It inherits the
  existing production image and changes only the reconciler source and its
  compiled bytecode. The dashboard and runner units were not restarted.
- At 04:06 CET after deployment, the dashboard snapshot showed 17 total,
  17 online, 10 busy and 0 needing attention; all three workers were healthy.

The previous controller image remains `nomercy/runner-dashboard:platform`.
The original compose file is retained at
`/etc/runner-platform/maintenance/startup-20261118T030431Z/compose.before.yml`,
and the consistent database backup is
`/data/maintenance/host-startup-20261118/control.before-controller-rollout.db`.

The boot task is also run immediately after installation to exercise its
SYSTEM identity on the live, healthy deployment. A physical host reboot is
prohibited and was not used as a test. This verifies the task configuration,
current execution and recovery logic; it does not claim an end-to-end reboot
test or eliminate the storage delays observed during this cold start.
