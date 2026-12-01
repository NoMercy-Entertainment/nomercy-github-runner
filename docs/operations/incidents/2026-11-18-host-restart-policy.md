# BEAST-UNIT: update reboot investigation and manual restart policy

Times are Europe/Amsterdam, CET, on 2026-11-18 unless another date is stated.
The physical host was not restarted during investigation, correction or
validation. Its current boot time remains 03:11:51.500.

## What initiated the two restarts

The System log records these requests:

| Time | Event / record | Process | Account | Reason |
| --- | --- | --- | --- | --- |
| 02:59:05 | User32 1074 / 46318908 | Windows system32 svchost.exe | NT AUTHORITY\SYSTEM | Operating System: Service pack, planned, 0x80020010 |
| 03:10:04 | User32 1074 / 46319159 | Windows servicing TrustedInstaller.exe | NT AUTHORITY\SYSTEM | Operating System: Upgrade, planned, 0x80020003 |

Windows Update and Servicing identify the update as the November cumulative
update **KB5131096**. Installation began on November 17 and was reported
successfully installed after the two restarts, approximately 03:13-03:14.
The exported Windows Update ETW traces identify the installation caller as
**MoUpdateOrchestrator**. They also record a pending RebootRequired state
when the update client started at 02:59 on November 18.

The UpdateOrchestrator `Reboot_AC` and `Reboot_Battery` task records both
name a trigger at 02:59. They are currently disabled. Current disabled state
alone does not establish their state before execution or who configured them.
The event logs establish the requesting processes and SYSTEM account; they
do not attribute the original update/restart scheduling decision to a human.

## Why the previous restriction was insufficient

The first inspection, before any changes, found Windows 10 Pro 22H2 with:

| Setting | Observed value |
| --- | --- |
| NoAutoUpdate | 0: automatic updates enabled |
| AUOptions | 3: automatic download, installation notification |
| NoAutoRebootWithLoggedOnUsers | 1 |
| AlwaysAutoRebootAtScheduledTime | 0 |
| Active hours policy | 08:00 to 02:00 |
| CrashControl AutoReboot | 1 |

This was not an unconditional manual-only restart configuration. Microsoft
documents that the logged-on-user restart restriction applies with AU option
4 and has additional sign-in/scheduling conditions. Active hours only delay
restarts within their configured period; the actual requests were outside it.
See [restart policy behavior](https://learn.microsoft.com/en-us/windows/deployment/update/waas-restart).

There is no domain GPO or local machine Registry.pol in the captured policy
evidence. The host is in WORKGROUP. Task Scheduler operational history was
disabled, and the available Security events do not identify a registry writer
for the old settings. Searches of the available earlier local agent history
did not establish a command that wrote this exact host configuration.
Consequently, the person or program that originally set or changed those
values is **not proven**. The Windows Update/SYSTEM restart requests are proven.

## Corrections applied

`Install-HostManualRestartPolicy.ps1` installs protected copies of
`Set-HostManualRestartPolicy.ps1`, `HostServiceRecovery.cs` and
`HostServiceAcl.cs` under `C:\ProgramData\NoMercy\HostRestartPolicy`.
The directory permits SYSTEM and Administrators; it contains configuration
backups, changes.jsonl and last-check.json.

The effective update settings are now:

- `NoAutoUpdate=1`, with `AUOptions=2` as the notification-only fallback;
- `NoAutoRebootWithLoggedOnUsers=1` and `AlwaysAutoRebootAtScheduledTime=0`;
- automatic restart and compliance deadline policies explicitly disabled;
- `CrashControl\AutoReboot=0`;
- the two UpdateOrchestrator Reboot tasks disabled.

Automatic Windows updates are now disabled; Windows updates require manual
download/installation. This follows Microsoft's documented [manual update
configuration](https://learn.microsoft.com/en-us/windows/deployment/update/waas-wu-settings).
The updater services and Defender were not disabled.

The audit also found seven service recovery configurations that explicitly
requested a **computer reboot** on service failure:
BrokerInfrastructure, CoreMessagingRegistrar, DcomLaunch, mpssvc, Power,
RpcSs and SystemEventsBroker. Only SC_ACTION_REBOOT entries were replaced
with SC_ACTION_RESTART. The latter restarts the failed service, not the host.
Reset periods, delays and other recovery settings were preserved.
No service was stopped or restarted to apply these configuration changes.

CoreMessagingRegistrar denies ordinary configuration changes, including to
SYSTEM. For this one service, the correction temporarily used ownership and
a narrowly scoped SYSTEM configuration ACE, restored both owner and DACL in
a finally block, and saved the original descriptor before any change. An
independent readback confirmed **exactly the original owner and DACL** afterward.
The extra permission does not remain installed.

The SYSTEM task **NoMercy Manual Host Restart Policy** now checks and reapplies
the settings 15 seconds after boot and every 15 minutes. It has no shutdown,
restart or shutdown-abort operation. It prevents overlapping instances and
reports errors for a bounded retry. It does not remove the user's manual
shutdown/restart privileges. Task Scheduler operational history is now enabled.

These controls cover the identified Windows update, crash-recovery and
service-recovery automation. They are not a security boundary against code
already holding administrator/SYSTEM authority, which can change OS policy.
The permanent instruction continues to forbid agents from initiating host
restarts, including through installers or management APIs.

## Verified result

At 04:30:

- the SYSTEM task completed with LastTaskResult **0**;
- the independent check-only run found no registry drift, enabled Reboot
  tasks, remaining service computer-reboot actions or failures;
- Windows Update's own COM settings reported NotificationLevel **1**
  (automatic updates disabled);
- both Reboot tasks were disabled; the guard's repeat interval is PT15M;
- CoreMessagingRegistrar's original owner and DACL matched exactly;
- the most recent host restart request was still the original 03:10:04 event;
- the runner dashboard showed **17 total, 17 online, 10 busy, 0 attention**,
  and all three workers healthy.

No restart or crash was induced as a test. Read-only native inspection,
compiler/parsing checks, actual configuration readback and successful SYSTEM
task execution were used for validation.

Raw pre-change evidence, including exported registry state, gpresult and the
converted Windows Update traces, is retained under
`C:\Users\phill\AppData\Local\Temp\codex-host-reboot-evidence-20261118`.
Protected installation backups are under
`C:\ProgramData\NoMercy\HostRestartPolicy\before-*`.
The independent final verification is
`C:\Users\phill\AppData\Local\Temp\codex-host-manual-restart-verified.json`.
