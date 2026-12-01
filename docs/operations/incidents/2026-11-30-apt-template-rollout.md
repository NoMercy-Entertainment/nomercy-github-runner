# 2026-11-30: PHP from sury, gcloud, and two templates that undid fixes

## Why

The ondrej/php PPA froze on 2026-11-20 and relabelled itself
'PPA for PHP (deprecated)'. A unit whose root had read the old label failed
every later `apt-get update` with exit 100 (GitHub #59). Its packages, PHP
8.5 among them, are published at packages.sury.org since. nomercy-app-kmp#31
needed `gcloud` on beast-unit, which GitHub's own ubuntu-24.04 image has.

Source: `images/linux/unit/apt/` and `Dockerfile.apt` (commits 7aa69c7,
da3082d).

## What was found before rolling out

The Linux fleets' templates were `cache-20261130` derivatives, documented as
keeping each fleet's previous image. They did not:

| Fleet | Template | Live units had (in place) | Template had |
| --- | --- | --- | --- |
| GitHub Linux | `runner-unit-github:cache-20261130` (`c98841a0`) | patched `Runner.Worker.dll` `8a68a267…` (20261116-startup1), no PPA | original DLL `5b70067b…`, the frozen PPA |
| Forgejo Linux | `runner-unit-forgejo:cache-20261130` (`ae06361c`) | `nomercy-forgejo-runner` admission.2 `0b3f4aca…` | admission.1 `9afb5c27…` |

Both were built on `20261029` / `20261027.2` alone, so any recreate would
have dropped the Worker startup fix or the admission.2 runner. The live
units had been patched in place and were fine.

Four of the ten live GitHub units (github-linux-x64 `ecca3d18`, `fa7b0913`,
`df926c7a`, `6547f47d`) had no `php` binary at all: the package was still
registered, `/usr/bin/php8.5` and the alternative were gone.

## What runs now

Built on rnr-linux-1 from layers that already existed there:

| Image | ID | Made of |
| --- | --- | --- |
| `nomercy/runner-unit-github:apt-20261130` | `sha256:2da078aa…` | `20261116-startup1` + `cleanup.py` of `cache-20261130` + `Dockerfile.apt` (superseded by apt2 below) |
| `nomercy/runner-unit-github:apt2-20261130` | `sha256:ea10c8d3…` | the same, with `Dockerfile.apt`'s package restore |
| `nomercy/runner-unit-forgejo:admission-cache-20261130` | `sha256:849c7d9b…` | `20261117-schedule2` + `cleanup.py` of `cache-20261130` |
| `nomercy/github-runner-base:tools-20261130` | `sha256:9b7851d0…` | `tools-20261027.2` + `Dockerfile.apt`; in the job-image registry |

Checked in each image before use: the Worker DLL and its manifest, the
admission binary and its link, `cleanup.py` equal to the cache template's,
every `/runner` file equal to the live units', PHP 8.5.13 from sury, Google
Cloud SDK 594.0.1, a plain `apt-get update` passing, entrypoint and labels
unchanged.

Fleet `unit_template`: GitHub `c98841a0…` → `2da078aa…` → `ea10c8d3…`,
Forgejo `ae06361c…` → `849c7d9b…`. Forgejo labels name `tools-20261130` in the fleet,
`controller.env` and `dashboard.env` (backups in
`/etc/runner-platform/maintenance/apt-20261130/`). Runners are recreated one
at a time, only while idle, by `/tmp/rollout-*-20261130.py` in the dashboard
container (logs beside them).

## The recreate that failed

forgejo-linux-x64-3's first recreate failed at 14:58Z with
`provision: create_unit: The read operation timed out` and the runner went
offline; the provisioning compensation removed the half-made unit and kept
its storage. A second recreate at 15:13Z succeeded (registration #80) and it
came back on the new template.

At the time the worker's data disk (`sdb`, every runner's loop disk) was at
100 % utilisation with about one second per write and ~32 MB/s, the ceiling
of the `DataMaximumIOPS = 4096` limit set on that VHDX the same day; IO
pressure "full" was 87 % and the load 123, with all ten GitHub runners busy.
The controller allows 10 s for the agent to accept an asynchronous verb
(`AgentClient.call_and_wait`, first `call`), and a timeout there is not
retried, although the same Idempotency-Key would make asking again safe.
Building and pushing the images on the worker shortly before ran on the root
disk (`sda`), which was quiet when measured.

The rollout loops now retry a failed recreate after two minutes, at most
three times per runner, and stop otherwise.

forgejo-linux-x64-1's first recreate failed at 15:22Z in the drain:
`cannot kill container: ... is not running`. The idle runner had taken the
previous pass's SIGTERM and exited with status 0 between this pass's status
read and its own SIGTERM, and the engine refused to signal a stopped
container. The retry at 15:24Z succeeded. `LinuxContainerRuntime.drain` now
takes that refusal as drained; any other refusal is still an error. The fix
went onto rnr-linux-1 on 2026-12-01 at 01:18Z, with no operation open.

github-linux-x64-8's first recreate (registration 2916) failed at 15:43Z
with `GitHub did not confirm runner membership in the closed drain group`.
The move had happened: a minute later GitHub listed 2916 in `drain`
(selected, no repositories) and `drain_group_closed("drain", "2916")`
returned true. `ForgeView.drain` reads membership once, straight after the
move. Between the idle reading and the move the runner had also taken a job,
which it kept running in the drain group. The loop was stopped before its
retry (15:44:40Z) so the job could not be cut short, and now waits until
GitHub no longer reports a runner busy before asking again.

Since 713f80c `LiveForges.drain` reads the membership again for up to 20 s
before it refuses.

github-linux-x64-8 then failed twice more on the saturated disk: the remove
step's `find .../mnt/reg -xdev -mindepth 1 -delete` ran past its 120 s, and
once the start ran past `verify_online`'s 600 s. The same `find` run by hand
on the worker, without a timeout, took 60 s; the recreate after it
succeeded at 17:36Z (registration 2930, PHP 8.5.13, gcloud, the patched
Worker, `beast-unit`).

## What the jobs had removed

Comparing each live GitHub unit's installed packages with the image's
(934) showed six units missing 101 to 122 of them: llvm/clang, every php
package, mysql, azure-cli, chrome, firefox. Their apt history names the
jobs: on 2026-11-22 11:09Z nomercy-whisper-models' `build-model` ran
jlumbroso/free-disk-space with its default `large-packages: true`
(`apt-get remove ^llvm-.* php.* ^mysql-.* azure-cli google-chrome-stable
firefox ... google-cloud-cli`, then `autoremove`), and on 2026-11-14 the
media server's `build_packages` purged `libenchant-2-2` and the
dictionaries. A unit's root outlives its jobs, so every later job ran
without them; recreating would only have lasted until the next such job,
and that list includes the `gcloud` app-kmp#31 needs.

`/runner/cleanup`, after every job and at start, now installs whatever of
the image's recorded packages (`/opt/nomercy/image-packages`) is missing
(`runner/restore_packages.py`, commit f539661). Blocking the removals
instead would have failed the media server's release job. Proven in a
throwaway unit: the free-disk-space removals took 935 packages to 845, the
restore put all 935 back in 225 s, a second run took 0 s.

Rolled out without recreating anything: the GitHub template is now
`nomercy/runner-unit-github:apt2-20261130` (`sha256:ea10c8d3…`, the
apt-20261130 layers plus the restore), and the three files (hook wrapper,
restore script, package list) were written into all ten live GitHub units
atomically, after checking each unit's wrapper was the previous repository
version. Each unit restores at the end of its next job: six of them 102-123
packages, three only `google-cloud-cli`, github-linux-x64-8 nothing.

By 19:55Z every unit had its packages back except `google-cloud-cli`, which
the old units could not install: they had no Google source. Adding it in
place (`apt/google-cloud-cli.sh`, source and key only) let the next job end
install it.

The restore leaves what jobs added alone, and eight units still warned on
every `php` call: an `enchant.so` no package owned, loaded by
`20-enchant.ini` in all six SAPIs, whose `libenchant-2.so.2` the media
server's purge had taken. The image has no enchant. In each unit, an
extension that no package owns and that cannot load was removed with the ini
files that load it (copies in `/var/backups/php-unloadable-20261130/`); all
ten units then started php without a warning.

An orchestration script I had stopped with the tool's task stop kept
running and asked for a recreate of github-linux-x64-2 at 19:07Z, as it
picked up a job; the drain let that job finish, the drain-group confirmation
race failed the recreate, and the reconciler's own `cancel_drain` put the
runner back at 19:42Z (online 19:52Z, restored in place, no recreate).

## The data-disk ceiling

github-linux-x64-9 was reported unhealthy at 20:45Z: buildkitd missed
buildx's 60 s boot (media server `package (amd)`, 19:55Z) and a `dotnet test`
stalled into hang detection (16:57Z run). Its own loop disk was at 99.9 %
utilisation (41 % full, no kernel I/O errors) while a `git clean -ffdx` left
by a kmp job cancelled at 19:42Z walked that job's Gradle workspace; it
ended by itself at 20:53Z and the disk went quiet.

Underneath, every runner was waiting on the data VHDX's 4096-IOPS ceiling
set at 03:02Z: inside the VM `sdb` sat at 100 % while the physical array on
the host was 64-91 % idle at 9 ms reads, delivering exactly the ceiling's
32 MB/s. A bounded trial at 21:02Z (`scratchpad/elevated-queue/
005-iops-trial-8192.ps1`, reverting to 4096 on any failure, idle below 20 %
or reads above 30 ms) raised it to 8192 and measured three 30 s samples:
47 %, 47 % and 57 % idle, 9.3, 2.4 and 6.0 ms reads, 64-65 MB/s. 8192 was
kept, and `DataMaximumIOPS` in `settings.psd1` says so. In the VM the disk
went from about 70 to about 220 operations a second and IO pressure from
about 90 % to about 50 %; demand still exceeds what three HDDs give.

## Result

All 17 runners online. Forgejo `all-runners.yml` runs 163 and 164 green on
Linux, macOS and Windows; GitHub `all-runners.yml` runs 46500514195 and
46502795323 green on all three.

Since 713f80c `call_and_wait` treats a timeout on the first submission of
an asynchronous verb like a lost reply and asks again with the same key
within the deadline; an unreachable agent still fails at once.

## Deployed 2026-12-01

After the two jobs running at 00:38Z had finished (00:47Z) and with no
operation open:

- Controller and dashboard: `nomercy/runner-dashboard:fixes-f3cbab7`, built on
  rnr-control from the working tree at f3cbab7 and checked file by file
  against it (71 files); `compose.yml` backed up under
  `/etc/runner-platform/maintenance/fixes-20261201/`; both services up at
  01:16Z, `/health/ready` 17/17. `recovery-20261130` stays for rollback.
  The live image had been the working tree of that morning, uncommitted;
  everything in it is committed since (dd8dbee..f3cbab7).
- Agent on rnr-linux-1: the five files that differed from master
  (android_restore.py, federation-started.js, linux_container.py,
  macos_appliance.py, macos_forgejo_admission.py) installed atomically,
  originals in `/var/lib/runner-agent/maintenance/fixes-20261201/`, agent
  restarted at 01:18Z; all 15 containers kept their start times, the worker
  reported healthy with `controller_recovers_exits`. The Windows and macOS
  agents were not touched: nothing in these changes is theirs. The macOS
  host runs agent 1b58f9e, which lacks only `physical_bytes` (unused there)
  and the ARM64 removal.
- Seven 4 GB test tmpfs mounts left in `_temp` on five units by CI jobs
  that were killed before their cleanup step were released.

The Tests workflow was red on every commit since at least 2026-10-29:
federation-started.js walked up to 64 parents and killed the first
Runner.Worker, and its own test, whose fake worker newer Node renames
node-MainThread, made it find the CI job's worker (f3cbab7). First green
run: 46550605817 (agent 1433, dashboard 2614).
