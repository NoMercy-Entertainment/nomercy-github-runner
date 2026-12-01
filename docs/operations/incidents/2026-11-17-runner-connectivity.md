# Runner connectivity and scheduled admission, 2026-11-17

Times below are UTC. BEAST-UNIT was never restarted. Its measured boot time
remains 2026-10-14 16:35:08 UTC. No VM was restarted. The operator deferred
physical cable changes; no cable, switch port or NIC setting was changed by
this software repair.

## Confirmed repairs

Forgejo 16.0.6 supplies scheduled jobs with the event payload
`{"action":"schedule"}`. The previous admission guard required repository
identity inside that payload and refused legitimate scheduled work before any
steps. This was reproduced from the failed macOS health task of November 16.
The server independently supplies repository and owner identity in its task
context, including for reusable workflows invoked by a schedule.

Revision `v13.1.0-nomercy-admission.2` accepts this minimal scheduled payload
only with consistent canonical positive repository/owner IDs, matching names,
the protected instance URL and the existing owner allowlist. Present malformed
or conflicting repository metadata still fails admission. PR origin checks and
the immutable policy remain in force. The reviewed server sources are
[GenerateGiteaContext](https://codeberg.org/forgejo/forgejo/src/tag/v16.0.6/services/actions/context.go)
and [schedule creation](https://codeberg.org/forgejo/forgejo/src/tag/v16.0.6/services/actions/notifier_helper.go).

All five managed Forgejo runners now execute the measured revision-2 binary.
Linux fleet defaults, the Windows template, the macOS protected artifact and
agent hash pin, deployment settings and artifact descriptors were updated.
The original five Forgejo registrations and all 17 runner UUIDs were preserved.
Binary hashes and the reviewed source commit are in
[PROVENANCE.json](../../../images/forgejo-admission/PROVENANCE.json).
Old binaries and deployment settings remain in protected maintenance backups.

The final checks also found that GitHub no longer held Windows registration
`2391`, although its local listener kept trying to establish a session. The
cause of that server-side deletion is unproven: the token could not read the
organization audit endpoint, and the local audit showed no preceding removal.
The dashboard correctly reported this runner as requiring attention.

The existing recreate path was blocked because a deleted registration cannot
join GitHub's closed drain group. The provisioning flow now accepts a confirmed
missing registration as drained only when a fresh worker answer independently
confirms its unit is stopped. A missing record alone never stops a running
unit; an unreadable forge never proves absence. Regression tests cover these
conditions. The changed controller image is deployed with a rollback tag.

After checking both GitHub's complete runner list and the absence of a local
`Runner.Worker` process, only the affected runnerservice was stopped. The
ordinary recreate operation then succeeded, retaining the runner UUID, work
and cache. Its new GitHub registration is `2921`. No other registration changed.

The ten Linux GitHub runners retain the previously tested Worker startup fix
and 300-second channel timeout. An upstream runner upgrade was not substituted
for that fix.

## Execution and dashboard evidence

- [GitHub health run after Windows restoration](https://github.com/NoMercy-Entertainment/nomercy-runner-health-check/actions/runs/44096551833)
  completed successfully on Linux, Windows and macOS. It exercises checkout,
  workspace writes, verified HTTPS, installed tools, compilation and tool-cache
  setup. Earlier run `44083764181` also passed on all three platforms.
- [Forgejo health run 156](https://forgejo.phillippepelzer.me/FiLL/forgejo-runners-health-check/actions/runs/156)
  passed all three platforms and reusable-workflow wrappers.
- A private temporary repository under the already allowed FiLL owner exercised
  real cron scheduling and nested `workflow_call`. Runs `1154`, `1155` and `1156`
  each passed six execution jobs plus their wrapper. Initial run `1153` was
  cancelled; it is not counted as a successful proof. After evidence capture,
  Actions was disabled and only this task-owned repository, ID `112`, was
  deleted with identity and nonce checks. No recurring proof job remains.
- Browser verification at approximately 13:50 showed **17 runners, 17 online,
  3 busy and 0 requiring attention**. Rendered counts matched the API; live
  WebSocket updates, resource figures, job history and automatic reconnection
  after a browser-only simulated disconnect passed. There were no unexpected
  page/HTTP errors or GitHub state mismatches.
- All three workers reported healthy. Runner operations completed with no
  remaining runner errors. Alarm monitoring reported no offline runners.
- All 95 Go admission test/subtest results passed with the build helper's network
  disconnected. The controller drain and partial-failure tests passed **59/59**;
  related drain-group, forge-health and controller-process tests passed **58/58**.
  Earlier agent/admission/dashboard checks also passed after correcting a local
  test environment that selected an unavailable WSL Bash shim.
- The temporary isolated build helper was stopped and removed. Rollback
  artifacts and protected database backups were retained.

Detailed reports are retained under the ignored
`scratchpad/software-audit-20261117/` workspace directory and the private
controller maintenance directory `/data/maintenance/software-audit-20261117/`.
No credentials or session cookies are included in the public reports.

## Remaining evidence and limits

This establishes current availability and the repaired scheduled-admission and
registration-recovery behavior. It does **not** establish that future network
failures are impossible.

The physical adapter's receive error/discard counts still increased, reaching
450 at 13:50 while the link remained at 1 Gbps. Earlier NDIS measurements
classified the errors as CRC errors. The operator's switch-port samples stayed
at FCS 894 / total RX errors 939 during their measurement intervals; these
observe the opposite receive direction and do not clear the host-side errors.
Cable, connector, port and NIC causes have not been isolated. The new Realtek
driver did not eliminate these errors.

A controller diagnostic had one temporary DNS lookup failure for Forgejo.
Subsequent lookups and twelve verified HTTPS requests to GitHub/Forgejo passed;
no persistent DNS fault was reproduced or claimed repaired.

[Media-server job 134045502749](https://github.com/NoMercy-Entertainment/nomercy-media-server/actions/runs/44079974873/job/134045502749)
failed in `Build Launcher` with `Upload progress stalled` at 12:54:20. Upload
progress paused after approximately 92 MB at 12:44:30 and resumed at 13:01:20;
the action still concluded failure. Its relation to the known storage pressure,
the physical receive errors or the remote service is unproven. This upload
failure is **not claimed fixed** by the successful health checks.

The original GitHub TLS EOF and later transport interruptions therefore remain
distinct from the proven admission defect. Storage I/O pressure remains outside
this repair's scope as requested. No alert suppression, TLS bypass or timeout
increase was used to declare these unresolved symptoms healthy.
