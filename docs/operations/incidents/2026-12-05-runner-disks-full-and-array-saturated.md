# 2026-12-05: runner disks at 86-97 %, the array at 100 % under idle runners

## What was seen

- Host `D:` (the array every VM disk is on) at 100 % active time, reads of
  200-450 ms, queue 17-30; ssh into `rnr-linux-1` took two minutes.
- All ten GitHub Linux units at 86-97 % of their 100 GiB (Forgejo Linux 21 %).
- Runner cards "idle / no active job" with 8 of 8 cores in use.

The array is healthy: Adaptec 6805T, RAID 0 of three Toshiba HDWD130, no
rebuild or verify, write-back cache on, ZMM optimal. No swap in use, no
Hyper-V merge, no defragmentation.

## Causes, each measured

**1. Builds left behind by killed jobs.** A cancelled `nomercy-ffmpeg` job
whose Worker did not exit within the runner's five-minute cancellation
timeout is killed by the listener (`Runner_*.log`: "worker process ... haven't
exit within cancellation timout, kill running worker"). The runner's own
end-of-job sweep never runs then, and the job's `docker buildx build` stays
with parent 1. Six of them were running in four units, for 1 to 3.3 hours,
two stacked in one unit, beside the next jobs.

**2. Build cache the budget cannot see.** Since 0a4cf12 (2026-12-01) routine
cleanup keeps build cache within `RUNNER_BUILD_CACHE_GC` instead of removing
all of it. BuildKit reports the layers of a base image a build pulled as 0B
("pulled from docker.io/.../ffmpeg-base:<sha>"), so they never count: a unit
whose cache read 0B of 40 GB held 19.5 GB of them. `docker builder prune -af`
printed `Total: 0B` and freed 18 GB, and needs two passes, because those
layers only become unused once the first pass removed what was built on them.

**3. Workspaces with a link inside were never removed.** `remove_old` in
`cleanup.py` skipped any tree that contained a symlink (since e2b9887,
2026-09-22). Every `node_modules` has one, so earlier checkouts stayed, the
oldest from 2026-11-15.

**4. Package caches under the runner's home.** `work/.home` is not a
workspace: `.yarn` 8.7 GB, `.nuget` 6.1 GB, `.cache` 3.2 GB, `.npm` 1.3 GB,
23 GB in one unit, with nothing bounding them.

**5. The array is small and the runners shared it without a policy.** From
the worker with an idle fleet (fio, direct I/O): about 170 random reads/s,
280 random writes/s, 64 MiB/s sequential (the virtual disk's ceiling). At
60-90 reads/s plus 200 writes/s from the VM the array was at 0 % idle; the
dynamic VHDX turns one guest write into 1.5-2 on the array. One runner wrote
58 MiB/s while the others got ten operations a second.

`sar` on the worker (kept nine days) shows this is not the normal state:
2026-11-27..29 and 12-01..03 had the data disk above 90 % busy in 0-6 % of
samples; 11-30 in 85 %, 12-05 in 67 %.

## What was changed

In the unit (`images/linux/unit/runner/`), delivered into all thirteen live
Linux units in place (the replaced files kept beside them as
`*.prev-20261205`):

- `cleanup.py` brings a unit back to the state a new one has, instead of
  keeping caches within a budget: no earlier workspace; the tool cache as the
  image carries it; the home with the image's Rust toolchain and nothing a
  job left; nothing unused in the nested engine (build cache pruned twice,
  images, volumes; in an idle GitHub unit also every container). It first
  ends processes that carry `RUNNER_TRACKING_ID` and have no live
  `Runner.Worker` among their ancestors. Things are renamed aside and deleted
  afterwards; a slow engine call does not cost the rest; a finished cleanup
  is recorded in `logs/.cleaned`.
- `idle_recover.py` (new), once a minute. A job running: under 15 GB free the
  unused build cache goes. GitHub with no job: leftovers are ended, and when
  a Worker wrote its log after the last finished cleanup the whole cleanup
  runs, now with that job's own workspace. Forgejo, which has no completion
  hook: with no job container running the engine is emptied after each job
  and work directories go after five minutes.
  It pins the images the registration's labels name before it removes any
  image, and removes none while one is missing: its first version emptied
  the engine without that and took the 15.7 GB `github-runner-base` job
  image, which nothing had pinned, from all three Forgejo units. It was
  pulled back from the worker's registry the same hour.
- `cleanup`: starts that loop (one per unit, its own session), at every unit
  start and every job end; the hook's cleanup is bounded at 180 s (was 300).

A first version of this changed `run` and `job_started.py` in the live units.
Those are two of the four files the outside-code check compares with the
unit's image, so for about two hours the dashboard reported all ten GitHub
Linux runners as missing the check (red). Both files were put back as the
image has them and nothing in them is changed any more.

Images, built on the worker from the same files: GitHub
`nomercy/runner-unit-github:begin5-20261205` (`sha256:ac358008…`,
`Dockerfile.hooks` on `apt2-20261130`), Forgejo
`nomercy/runner-unit-forgejo:begin5-20261205` (`sha256:f2c1b975…`, on
`admission-cache-20261130`, with `job_images.py` allowing a pull four hours
instead of one). Fleet `unit_template` was `ea10c8d3…` (GitHub) and
`849c7d9b…` (Forgejo) before the day; database backups of every step are in
`/data/maintenance/hooks*-20261205/` and `begin*-20261205/`. No runner was
recreated.

Agent, `agent/runtimes/linux_container.py`: Clear cache runs the build-cache
prune twice. One file installed on `rnr-linux-1` (previous copy in
`/opt/runner-agent/backup-20261205/`), `runner-agent` restarted with no
operation open.

Worker, `infra/hyperv/guest/configure-runner-io-cost.sh --apply`: the kernel's
I/O cost controller on the data disk, with the measured model, every unit the
same weight, at most 60 % of the model, less when latency passes 250 ms.
Installed as `runner-io-cost.service` for every boot;
`/usr/local/sbin/configure-runner-io-cost.sh --off` removes it at once.

Windows and macOS runners have no unit that resets itself, and Forgejo has
no job hooks there. What jobs left stayed until the disk was short: four old
workspaces and a full temp directory on the GitHub Windows runner, dozens of
job directories on the Forgejo one. They now go back to their begin state
after every job by the flow the platform already had for a cache over its
budget - drain, clear, resume:

- Controller (`dashboard/control/reconciler.py`, `_queue_after_job`): a
  fleet whose cache policy says `after_job` has each of its Windows or macOS
  runners cleared once it is seen idle after it was seen busy, or after a
  finished job its worker reported, and once after the controller starts.
  Never under a job: the clear drains first and is skipped when idle cannot
  be confirmed. `dashboard/store/fleets.py` accepts the new key.
- The four fleets' policy, and their runners' (a runner carries its own
  copy): `{"enabled": true, "max_bytes": 42949672960, "scopes":
  ["workspace", "toolcache", "temp"], "on_clear": "skip-if-busy",
  "after_job": true}`; before, `toolcache` and `temp` only, and only above
  40 GiB. Database backups in `/data/maintenance/begin-state-policy-20261205/`.
- Agent, macOS only (`agent/runtimes/macos_appliance.py`): a cleared
  workspace gets the job's `.home` back, and a clear mounts the runner's
  recorded volume first as a start does - the first after-job clear of the
  GitHub macOS runner was refused "not mounted at its owned root" seconds
  after its guest's boot. One file installed on `macos-appliance-1`
  (previous copies in `/var/lib/runner-agent/maintenance/begin-state-20261205/`).
  The Windows agent was not changed: a start after a drain already puts the
  tool cache's baseline back.
- Controller and dashboard: `nomercy/runner-dashboard:begin-20261205-32c46c9`
  first, `begin-20261205-4f46835` since (was `fixes-f3cbab7`; compose backups
  in `/etc/runner-platform/maintenance/begin-state*-20261205/`).

No hook file was changed, so the outside-code check is untouched.

### The controller's database, 13:07 UTC

Half an hour after the after-job resets went live a drain failed with
"database disk image is malformed": the controller's own `control.db`. A
backup taken at 12:35 was sound, one page chain of the `workers` table (three
rows, rewritten at every heartbeat) was unreadable at 13:07, every other
table read in full. Why is not known: no kernel or filesystem error on
`rnr-control`, the disk 8 % used. In that half hour the controller ran more
operations than on a normal day, and scripts of this session read and wrote
the database from the dashboard container through the stores.

What the damaged file shows: of its 12119 pages exactly one, page 2332, is
all zeroes, with an empty freelist, so a page that held data; the rows of
`rnr-linux-1` and `rnr-windows-1` could not be read, that of
`macos-appliance-1` could. A page of zeroes inside a database is a write
that never arrived - below SQLite, in the VM's virtual disk on the array
that was saturated that day, or a WAL frame that did not reach the file. It
is not what a bad statement or a killed process leaves. Which of the two it
was cannot be told from the file.

Repair, with the controller and dashboard stopped for four minutes (runners
kept serving): the damaged file kept as
`/data/maintenance/malformed-20261205/control.db`; a new database built from
it table by table, `workers` from the 12:35 backup, same schema, the same row
count in all 22 tables, `integrity_check` ok; installed, services started,
workers healthy within a minute. Nothing was lost but the three workers'
last heartbeat, which the next one replaced.

The failed drain left two runners drained with no operation to bring them
back. They were resumed by hand, and the controller now does that itself
(`_queue_after_job`: a runner left draining or drained by a failed automatic
clear is resumed, and its reset is owed again). Controller and dashboard run
`nomercy/runner-dashboard:begin-20261205-4f46835`; the stop before that
deploy was given 90 s and the controller exited by itself. A verified backup
of the rebuilt database is in `/data/maintenance/after-rebuild-20261205/`.

## Proof

- Begin state, measured with `df` on each unit's own disk at 09:01 UTC after
  a morning of real jobs: the nine idle GitHub units held 4634-4825 MB
  (10-22 GiB before, 86-97 GiB at the start of the day), their work
  directory only `_tool`, `_temp`, `.home`, `.unit-tmp`, their engine no
  image, container or cache. What is left of the spread is each unit's own
  logs. The three Forgejo units held 20.2 GB each: the two job images their
  labels name, both pinned.
- Real jobs under the new cleanup and the I/O policy, 06:30-09:00 UTC: at least
  nineteen (`nomercy-media-server`, `nomercy-app-web`, `nomercy-packages`,
  `nomercy-player-kmp`) ended `Succeeded`, one `Canceled`; up to nine ran at
  once. Every unit was back at its begin state within minutes of its job.
- The outside-code check: 10 of 10 GitHub Linux runners proven, as the
  dashboard counts them, after the two files were put back.
- Idle recovery after a killed job, on idle `github-linux-x64-1` with a
  stand-in (a process carrying the tracking id, a workspace with a link):
  within 30 s the process was ended, the workspace gone, the listener still
  up.
- Host `D:` with eight real jobs running at once (10:00 UTC, two minutes of
  ten-second samples): 78-93 % idle at 35-39 MB/s, queue 0.1-0.3, reads
  3-56 ms; the worker saw its data disk 19-21 % busy. With two real jobs and
  a 15.7 GB image pull running: 49-73 % idle at 32 MB/s. From cgroups of their own on the worker (no runner
  involved): four generators of mixed random I/O without the policy 0-16 %
  idle, reads 0.1-1.1 s; with it 30-59 % idle, reads under 50 ms, equal
  shares.
- A live restart, `github-linux-x64-10` through the controller at 14:01
  UTC with a directory left in its work directory on purpose: back idle in
  under two minutes, the loop running again in a session of its own, the
  directory gone, the cleanup recorded eleven seconds after the unit's
  start, its cpuset and the four guarded files unchanged, and a real job
  taken within the next two minutes.
- The worker's own record (`sar`, ten-minute means) of the data disk from
  06:30 to 09:00 UTC, with up to nine real jobs at once and the image pulls:
  mean 33 % busy, highest 61 %, no sample above 90 % (22 of the 36 samples
  between midnight and 06:00 the same day were above 90 %).
- A unit's start, in containers of both template images started the way
  `run` starts (`/runner/cleanup` once, then a foreground process): the loop
  was up after the call, and what a job without a hook left afterwards was
  gone and the unit recorded clean by the loop's next pass.
- Windows and macOS, each runner taken through drain, clear and resume by
  the controller without an error: Forgejo Windows freed 1.58 GB (work 262
  MB, cache 1.31 GB) and was left with an empty work and temp directory and
  the baseline tool cache; GitHub Windows 0.77 GB; Forgejo macOS 0.15 GB;
  GitHub macOS 0.07 GB.
- `all-runners.yml` green twice in a row on both forges with everything
  above in place: GitHub 47502146427, 47502533234 and Forgejo 173, 174;
  again with the final files: GitHub 47505229592, 47505624588 and Forgejo
  175, 176 (the Linux job of 176 took 13 minutes: the first job on the
  third unit after its job image came back);
  and with the Windows and macOS resets live: GitHub 47521708098,
  47523002139 and Forgejo 177, 178, then on the final controller GitHub
  47525682567, 47526389878 and Forgejo 179, 180. After each of those jobs
  the controller reset the runner by itself (twelve clears between 13:27
  and 13:52 UTC, eleven succeeded; one was skipped because the runner had
  already taken the next job, and ran after it). `integrity_check` of the
  controller's database was ok at 13:58.

## What this costs, and what stays

- With many runners building at once each gets its share of 60 % of the
  array, so builds take longer at peaks than they did while the array was
  saturated for one of them. The limit is the array: three hard disks.
- A unit's own 100 GiB can still be filled by one job that itself writes
  and holds that much; unused build cache is given back while it runs, the
  job fails alone, and the unit is cleaned at its end or within a minute of
  it.
- A job downloads again what the image does not carry (an Android NDK,
  emsdk, a JDK, NuGet and npm packages, base images of its builds): that is
  what makes every unit the same. What every job needs belongs in the image.
- A 15.7 GB job image took over an hour to come back into a Forgejo unit
  while nine jobs were building: each unit gets its share of the disk.
- GitHub and Forgejo Linux units do not hold the same amount: a Forgejo job
  runs in a job image inside the unit's own engine, so each Forgejo unit
  carries the two job images its labels name (19.6 GB, pinned), where a
  GitHub unit has the same tools in its unit image on the worker. Within a
  fleet the units are the same.
- The Windows and macOS runners were not changed; they held 0.2-1.8 GB of
  their 100 GB all day and their health jobs passed.
- A Windows or macOS runner is out of service after each job while it is
  reset: about 1.5 minutes for GitHub Windows, 2 for Forgejo macOS, 5 to 6
  for Forgejo Windows (its tool cache is copied back) and for GitHub macOS
  (its guest powers off when drained and is booted twice). Each of those
  fleets has one runner, so its next job waits that long.
- Why the GitHub macOS guest powers off when its runner is drained, and the
  Forgejo one does not, was not investigated.
- Why `docker buildx build` outlives the runner's cancellation was not
  investigated; the unit now ends it within a minute of the Worker's death.
