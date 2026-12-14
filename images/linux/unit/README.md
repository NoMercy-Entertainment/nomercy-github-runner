# Linux runner units

The images the agent's Linux runtime makes units from (design 15.1). Each is
the image the fleet runs today, with three entry points added on top:

| Entry point | Run by | Does |
| --- | --- | --- |
| `/runner/run` | the engine, as the unit's `ENTRYPOINT` | starts the nested engine, waits for the registration, starts the forge's runner, and on SIGTERM passes the signal on and **waits for the runner, with no limit** |
| `/runner/register` | the agent, `docker exec -i` | registers with the plan on standard input and prints `{"registration_id", "registration_uuid"}` |
| `/runner/deregister` | the agent, `docker exec` | says it cannot, and exits 3, because a unit holds no credential that can remove its runner; the controller then deletes the record at the forge by its id |

`RUNNER_KIND` (`github` or `forgejo`) is set by each Dockerfile. Everything
that differs between the two forges sits in one `case` on it.

## Build

Beside the running images, under a tag of their own, so nothing that runs
changes until a unit is made from one:

```sh
docker build -f images/linux/unit/Dockerfile.forgejo \
  --build-arg BASE=ghcr.io/nomercy-entertainment/nomercy-forgejo-runner:latest \
  -t nomercy/runner-unit-forgejo:<version> images/linux/unit
docker build -f images/linux/unit/Dockerfile.github \
  --build-arg BASE=ghcr.io/nomercy-entertainment/nomercy-github-runner:latest \
  -t nomercy/runner-unit-github:<version> images/linux/unit
```

PHP comes from packages.sury.org. The ondrej/php PPA froze on 2026-11-20 and
relabelled itself 'PPA for PHP (deprecated)', and every later `apt-get update`
on a unit that had read the old label failed with exit 100 (GitHub #59).
`apt/php-repository.sh` removes the PPA and adds sury, signed by its keyring
file alone once its fingerprint matches the pinned one; the root `dockerfile`,
`Dockerfile.tools` and `Dockerfile.github` all run it before their first
`apt-get update`, and `Dockerfile.tools` brings the base's PHP packages up to
sury's (`apt/php-upgrade.sh`). The same layer installs `gcloud` from Google's
repository (`apt/google-cloud-cli.sh`, key pinned the same way), which GitHub's
own ubuntu-24.04 has and nomercy-app-kmp's play-inspect.yml needs
(nomercy-app-kmp#31).

`Dockerfile.apt` adds only that layer to an image that has everything else,
so a running unit or job image gets it without rebuilding its toolchains or
losing the derivatives made on the worker since:

```sh
docker build -f images/linux/unit/Dockerfile.apt \
  --build-arg BASE=nomercy/runner-unit-github:cache-20261130 \
  -t nomercy/runner-unit-github:apt-20261130 images/linux/unit
```

The controller is told which image a cell's units use by
`RUNNER_UNIT_IMAGE_<PROVIDER>_<PLATFORM>`, for example
`RUNNER_UNIT_IMAGE_FORGEJO_LINUX=nomercy/runner-unit-forgejo:<version>`.

### .NET SDKs

The GitHub unit and both Forgejo job images include the .NET 11 SDK.
`install-dotnet11.sh` verifies the Linux x64 archive against the SHA-512
from [Microsoft's release metadata](https://builds.dotnet.microsoft.com/dotnet/release-metadata/11.0/releases.json)
and installs it alongside existing SDKs. The full image also ships SDKs
8, 9 and 10. Use `dotnet --list-sdks` to check a unit and a project's
`global.json` to select an older SDK.

To extend an existing GitHub unit without rebuilding the Worker, apply the
SDK layer followed by the cleanup hook. At startup and job completion the
hook restores SDK 11 if a disk cleanup step removed it.

```sh
docker build -f images/linux/unit/Dockerfile.dotnet \
  --build-arg BASE=nomercy/runner-unit-github:begin5-20261205 \
  -t nomercy/runner-unit-github:dotnet11-20261215 images/linux/unit
docker build -f images/linux/unit/Dockerfile.hooks \
  --build-arg BASE=nomercy/runner-unit-github:dotnet11-20261215 \
  -t nomercy/runner-unit-github:dotnet11-restore-20261215 images/linux/unit
```

For Forgejo, apply only `Dockerfile.dotnet` to each job image. The
2026-12-15 builds use `nomercy/github-runner-base:tools-20261130` and
`nomercy/job-ubuntu-22.04:20261027` as their bases. Publish both builds
to the worker registry as described below.

New registrations use `tools-20261215` and `20261215`. The three existing
Forgejo units kept their labels and registrations. Their nested engines pin
the new images under the old label names. The worker registry serves those
names as aliases too, so another pull gets the same SDK. The original
manifests remain available under `tools-20261130-before-dotnet11` and
`20261027-before-dotnet11`. The previous Linux fleet settings are in
`/data/maintenance/dotnet11-20261215/previous-defaults.json` on the controller.

## Cleanup

Every unit is the same before a job, whatever ran on it before. `/runner/cleanup`
(`cleanup.py`) brings a unit back to the state a new one has:

- no earlier workspace, and with no job running none at all, nor the actions
  and workspace map the runner kept for the last job;
- the tool cache (`<work>/_tool`) as the image carries it in
  `/opt/hostedtoolcache`: tools and versions a job downloaded go, a version
  the unit lacks is copied back;
- the runner's home with the image's Rust toolchain and nothing a job left:
  package caches, logins, git identity, SDKs;
- the nested engine with nothing unused: build cache (pruned twice, because
  the layers of a pulled base image are reported as 0B and only become unused
  after the first pass), images, volumes; in a GitHub unit with no job also
  every container, which can only be a killed job's.

Things are renamed aside first and deleted afterwards, so a job never meets a
half-removed tree. The price is that a job downloads again what the image
does not carry; what every job needs belongs in the image.

It runs at the unit's start, in the GitHub completion hook (bounded at
180 s; there the running job's own workspace stays), and from
`idle_recover.py`, which one loop per unit calls once a minute. The loop is
started by `/runner/cleanup` itself, at every start and every job end, in its
own session:

- a job running: only the disk is watched; under `RUNNER_DISK_CLEAN_BELOW_GB`
  (15) free the build cache no build is using goes, at most every ten minutes;
- GitHub, no job: processes an earlier job left running are ended (they carry
  `RUNNER_TRACKING_ID` and have no live `Runner.Worker` ancestor - a
  cancelled job whose Worker the listener killed never reaches the runner's
  own sweep, nor its hook), and when a Worker wrote its log after the last
  finished cleanup (`logs/.cleaned`) the whole cleanup runs, now with that
  job's workspace too;
- Forgejo, which has no completion hook: with no job container running the
  engine is emptied of everything unused after each job (hourly at the
  least; the job images are held by their own stopped container), and work
  directories go once they are five minutes old.

None of this may live in `run`, `job-started.sh`, `job_started.py` or
`runner_guard.py`: the outside-code check compares those four with the unit's
image, and a unit whose copy differs is reported as missing the check.
`Dockerfile.hooks` puts `cleanup`, `cleanup.py` and `idle_recover.py` on top of
an existing unit image, the same files a live unit receives in place.

How the runners share the worker's data disk is not set in the unit:
`infra/hyperv/guest/configure-runner-io-cost.sh` gives every unit the same
weight on that disk and keeps their total under what the array delivers.

It then puts back any image package a job removed (`restore_packages.py`).
The image records its installed packages last in its build
(`/opt/nomercy/image-packages`); whatever of them is no longer installed is
installed again from the same repositories. A unit's root outlives its jobs,
and `free-disk-space`'s default `large-packages` removed clang, php, mysql,
chrome, firefox, azure-cli and gcloud from six units on 2026-11-22. When
nothing is missing this is one `dpkg-query`; a failure never fails the job.

Before each job, `/runner/job-started.sh` runs `job_started.py`, which does four
things:

1. **Refuses outside code.** First, before anything else, `runner_guard.py`
   reads the job's event: a pull request whose head repository is owned by
   anyone but the org or an account in `RUNNER_TRUSTED_OWNERS` is
   failed with `::error title=Outside code refused::`, and the job ended. Every other job gets
   one `Origin: ... allowed` line. An event it cannot read lets the job run
   with a warning. See `docs/operations/runner-job-hooks.md`, "Outside code".
2. **Restores the Android SDK.** It copies back any file missing from
   `/usr/local/lib/android` out of `/opt/nomercy/android-sdk.pristine`, a
   real copy made when the image is built. It never overwrites or deletes.
   A unit's root is writable and outlives its jobs, so a workflow that runs
   `free-disk-space` with `android: true` used to take the SDK away from
   every later job on that runner (GitHub #13). The job is told with a
   `::warning`. A complete restore formerly copied 45,938 files containing
   1.38 GB of SDK payload, including before jobs that do not use Android.
   On managed GitHub Linux units the agent now prepares a private SDK view
   using `agent/android_restore.py` after container creation/start. The guarded
   hook is unchanged: it restores links to the existing image payload instead
   of copying that payload. Directories remain real, so recursively deleting
   the live SDK cannot recursively delete the backing files. Small executable
   scripts remain real files so SDK tools resolve the live install location.
   Existing live SDK files are preserved. The view uses a bounded 64 MiB tmpfs
   in the container's private mount namespace and is recreated after a stop.
   If preparation is unavailable, the runtime reports a warning and the
   original restoration behavior remains available.
3. **Puts the PHP alternatives back.** A job that asks setup-php for another
   PHP installs it into the unit's root and points `php`, `phar`,
   `phar.phar`, `php-config` and `phpize` at it; every later job on that
   unit inherited it (nomercy-tv's `ci` left 8.4 on github-linux-x64-6,
   2026-10-28). Before each job the hook points them at the fleet's series
   again (`RUNNER_PHP_SERIES`, default 8.5) and tells the job with a
   `::warning`. A link nobody registered, or a series whose binary is
   missing, is left alone.
4. **Guards the disk.** It checks the lowest free space of `/runner/work` and
   `/`:
   - under `RUNNER_DISK_CLEAN_BELOW_GB` (15) it runs `/runner/cleanup`;
   - under `RUNNER_DISK_WARN_BELOW_GB` (10) it prints a `::warning`;
   - under `RUNNER_DISK_FAIL_BELOW_GB` (3) it fails the job with an
     `::error`, before a full disk can take the runner down (GitHub #7).

Only those deliberate refusals fail a job. A fault in the hook itself is
reported as a warning.

The November 30 fleet defaults use the local `cache-20261130` derivatives of
the previous images, retaining their toolchains and patched GitHub Worker.
Existing healthy containers were updated in place without recreation; their
original image identities remain recorded. Forgejo has no job
hooks: it runs the cleanup only at unit startup. Windows and macOS GitHub
runners get the same disk guard from the agent itself:
`docs/operations/runner-job-hooks.md`.

## Forgejo job images and the hosted tool cache

Forgejo Linux jobs run in the image each `FORGEJO_RUNNER_LABELS` label names,
inside the unit's nested engine:

| Labels | Image | Dockerfile |
| --- | --- | --- |
| `ubuntu-latest`, `ubuntu-24.04`, `ubuntu-24.04-full` | `nomercy/github-runner-base:tools-<version>` | `Dockerfile.tools` (every tool the GitHub unit has) |
| `ubuntu-22.04`, `ubuntu-22.04-full` | `nomercy/job-ubuntu-22.04:<version>` | `Dockerfile.jammy` (the act 22.04 image, pinned, so a build keeps 22.04's glibc) |

No public registry has them. Each worker serves them from its **job-image
registry** (`infra/hyperv/guest/job-image-registry.sh`): read-only on the
docker0 gateway `172.17.0.1:5000`, which the labels name, and writable only on
the worker's own `127.0.0.1:5001`. The Forgejo unit lets its nested engine pull
from the gateway (`RUNNER_JOB_IMAGE_REGISTRY`, `insecure-registries` in the
engine's daemon.json), and `/runner/job_images.py`:

- before the startup prune, pins every image the registration's labels name
  with a stopped container, so neither `docker image prune -a` at startup nor
  the dashboard's "unused images" clear removes it, and drops pins for images
  no label names any more;
- once the runner is up, pulls any of those images the engine does not have
  (a new unit, a fresh engine volume) and pins it.

Before this, the image was `docker load`ed into each engine by hand, and the
startup prune or a recreate lost it: "pull access denied" (2026-10-27).

Both job images carry the hosted tool cache in `/opt/hostedtoolcache`
(`toolcache/install.sh`, versions and hashes in `toolcache/versions.txt`):
Python 3.10-3.14 and Node 20/22/24/26, the very builds setup-python and
setup-node download, so they find them instead. Forgejo sets
`RUNNER_TOOL_CACHE=/opt/hostedtoolcache` in docker jobs. The GitHub unit's tool
cache is `/runner/work/_tool` on its work volume; `/runner/toolcache.py` copies
each version it lacks there at start, and never touches one a job completed.

Publishing a new build, on the worker after `docker load`:

```sh
sudo bash job-image-registry.sh push nomercy/github-runner-base:tools-<v> nomercy/job-ubuntu-22.04:<v>
```

then name the new tags in `FORGEJO_RUNNER_LABELS` (controller.env) as
`172.17.0.1:5000/<image>` and recreate the Forgejo runners: labels are fixed
at registration.

## Why the entry points are written the way they are

- **The runner is waited for.** `/runner/run` is PID 1, and PID 1 exiting
  ends every process in the unit. The start scripts the fleet runs today stop
  waiting for their runner two seconds after a SIGTERM. A drain through one of
  them would cancel the job the drain exists to let finish.
- **forgejo-runner gets a `shutdown_timeout`.** When it is unset or zero, the
  runner cancels its jobs the moment it is signalled. Its own
  `config.example.yaml` says so, and its poller's `Shutdown` does exactly that.
  The unit uses `2562047h47m16s`, Go's largest whole-second duration, for
  both job execution and graceful draining. Forgejo has no unlimited
  duration: zero restores its three-hour job default or cancels draining
  jobs immediately. The server's `actions.ENDLESS_TASK_TIMEOUT` must use
  the same maximum. Workflows must omit shorter `timeout-minutes` values.
  `scripts/start-forgejo.sh` passes none, so a SIGTERM to the Forgejo
  containers running today cancels their job.
- **The GitHub token is never on a command line.** `config.sh` reads each of
  its arguments from an `ACTIONS_RUNNER_INPUT_<NAME>` variable, and the token
  goes that way. forgejo-runner has no such input. Its token is on
  `register`'s command line while that command runs, as it always has been in
  `start-forgejo.sh`.
- **The GitHub runner is passed the signal.** `RUNNER_MANUALLY_TRAP_SIG=1` makes
  `run.sh` forward it to the listener, instead of dying and leaving the listener
  to be killed with the unit.
- **Registration lives in `/runner/reg` only.** For GitHub, the files
  `config.sh` writes are links into that volume. A unit made again on the same
  volume is the same runner. A recreate drops the volume, so the runner is new.

## Proven

On 2026-09-18, in throwaway units on the WSL engine, recorded in
`docs/superpowers/plans/2026-09-17-uniform-evidence.md`:

- `register` answered with the forge's ids, and a second call registered
  nothing.
- A drain, done exactly as the agent does it (`docker update --restart=no`,
  then SIGTERM, then SIGTERM again), kept the unit up while a stand-in job
  finished. The unit then exited 0 and stayed down. A start put it back in
  service.
- A GitHub registration passed the token to `config.sh` in the environment
  only; it was on no argument list.

`agent/tests/test_unit_image.py` pins each of these in the scripts.
