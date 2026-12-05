"""Keep a unit in its begin state between jobs, without a hook to rely on.

The GitHub completion hook runs inside the job's Worker, so it cannot remove
that job's own workspace, and a cancelled job whose Worker the listener had
to kill (five minute cancellation timeout) runs no hook at all: on 2026-12-05
that left six `docker buildx build` running for hours under runners the
dashboard showed as idle, and units at 86-97 % of their disk. A Forgejo unit
has no completion hook in the first place.

`cleanup` keeps one loop per unit alive that calls this once a minute:

- a job running: only the disk is watched; short of room, the build cache no
  build is using goes;
- GitHub, no job: what an earlier job left running is ended, and when a
  Worker wrote its log after the last finished cleanup, the whole cleanup
  runs with nothing held back;
- Forgejo, no job container: the engine is emptied of everything unused
  after each job (hourly at the least), and work directories go once they
  are five minutes old.

It reads no hook file and changes none: the job-started hook and `run` are
what the outside-code check compares against the image.
"""
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import time

HERE = Path(__file__).resolve().parent


def load_cleanup(path=None):
    spec = importlib.util.spec_from_file_location("unit_cleanup", path or HERE / "cleanup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def job_running(proc="/proc"):
    for entry in Path(proc).iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if b"Runner.Worker" in (entry / "cmdline").read_bytes():
                return True
        except OSError:
            continue
    return False


def _mtime(path):
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def pending(logs):
    """True when a Worker wrote its log after the last cleanup that ran to
    its end, or no cleanup ever did. The completion hook's own cleanup ends
    before its Worker does, so every job is followed by one pass here."""
    cleaned = _mtime(Path(logs) / ".cleaned")
    if cleaned is None:
        return True
    diagnostics = Path(logs) / "diagnostics"
    try:
        workers = [m for m in map(_mtime, diagnostics.glob("Worker_*.log")) if m is not None]
    except OSError:
        return False
    return bool(workers) and max(workers) > cleaned


def relieve(work, logs, env, cleanup, free_bytes=None, now=None):
    """While a job runs and the disk is short of room, drop the build cache
    no build is using. The job-started hook checks the disk once; a long job
    can fill it afterwards. Only unused cache goes - never an image, a
    workspace or anything the running job holds - and at most every ten
    minutes. True when it pruned."""
    try:
        free = (free_bytes or (lambda p: shutil.disk_usage(p).free))(work)
    except OSError:
        return False
    if free >= float(env.get("RUNNER_DISK_CLEAN_BELOW_GB", 15)) * 1000 ** 3:
        return False
    marker = Path(logs) / ".relieved"
    now = time.time() if now is None else now
    try:
        if marker.stat().st_mtime > now - 600:
            return False
    except OSError:
        pass
    cleanup.mark(logs, ".relieved")
    os.utime(marker, (now, now))
    print(f"job running with {free / 1000 ** 3:.0f} GB free: removing unused build cache")
    cleanup.attempt("builder", "prune", "-af")
    return True


def recover(env=None, proc=None, cleanup=None):
    env = os.environ if env is None else env
    proc = proc or env.get("RUNNER_PROC_DIR", "/proc")
    cleanup = cleanup or load_cleanup()
    work = Path(env.get("RUNNER_WORK_DIR", "/runner/work"))
    logs = Path(env.get("RUNNER_LOG_DIR", "/runner/logs"))
    if env.get("RUNNER_CLEANUP_ENABLED", "1") != "1":
        return "busy"
    if job_running(proc):
        # What a pass set aside before this job began is nobody's: it goes
        # now, not at the job's end.
        cleanup.empty_trash(work)
        relieve(work, logs, env, cleanup)
        return "busy"
    if cleanup.leftover_job_processes(proc):
        left = cleanup.end_leftover_job_processes(proc)
        print(f"idle unit: ended what an earlier job left running ({len(left)} would not end)")
    if not pending(logs):
        return "clean"
    # The loop may have been started from inside a job's hook: nothing of
    # that job's environment may make this pass hold anything back.
    idle = {k: v for k, v in env.items()
            if not k.startswith("GITHUB_") and k not in ("RUNNER_TRACKING_ID", "RUNNER_CLEANUP_SCOPES")}
    idle["RUNNER_PROC_DIR"] = str(proc)
    if not cleanup.cleanup(idle, busy=lambda: job_running(proc)):
        return "busy"
    return "recovered"


def keep_job_images(env, logs, images=None, start=None):
    """Hold every image the registration's labels name before anything
    unused is removed, and fetch one that is not here. job_images.py pins at
    the unit's start only: an image a later job pulled was held by nothing,
    and emptying the engine took a 15.7 GB job image from all three Forgejo
    units on 2026-12-05. Returns what is still missing."""
    script = HERE / "job_images.py"
    if images is None:
        if not script.is_file():
            return []
        spec = importlib.util.spec_from_file_location("unit_job_images", script)
        images = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(images)
    reg = Path(env.get("RUNNER_REG_DIR", "/runner/reg"))
    missing = images.sync(images.wanted(reg / ".runner"))
    if missing:
        # Not waited for: 20 GB from the worker's registry outlasts this
        # pass. One at a time; the pull pins what it fetched.
        (start or _start_pull)(script, Path(logs) / "job-images.log")
    return missing


def _start_pull(script, log):
    import subprocess
    with open(log, "ab") as out:
        subprocess.Popen(["flock", "-n", "/run/job-images.lock", sys.executable, "-I", "-B",
                          str(script), "pull"], stdin=subprocess.DEVNULL, stdout=out,
                         stderr=out, start_new_session=True)


def maintain(env=None, cleanup=None, now=None, free_bytes=None, keep=keep_job_images):
    env = os.environ if env is None else env
    cleanup = cleanup or load_cleanup()
    work = Path(env.get("RUNNER_WORK_DIR", "/runner/work"))
    logs = Path(env.get("RUNNER_LOG_DIR", "/runner/logs"))
    if env.get("RUNNER_CLEANUP_ENABLED", "1") != "1":
        return "busy"
    try:
        running = cleanup.docker("ps", "-q")
    except Exception:                   # noqa: BLE001 - no engine, no verdict
        return "busy"
    now = time.time() if now is None else now
    if running:
        cleanup.mark(logs, ".job-seen")
        os.utime(logs / ".job-seen", (now, now))
        relieve(work, logs, env, cleanup, free_bytes=free_bytes, now=now)
        return "busy"
    # forgejo-runner makes a job's directory before its container: one that
    # is minutes old belongs to no job when no container runs.
    cleanup.remove_old(work, 300, [work / ".unit-tmp", work / ".home"], now=now)
    cleanup.remove_old(work / ".unit-tmp", 300, now=now)
    done, seen = _mtime(logs / ".maintained"), _mtime(logs / ".job-seen")
    if done is not None and done > now - 3600 and (seen is None or seen <= done):
        return "clean"
    # Unused only, and the job images are pinned first: each is held by its
    # own stopped container. A job that starts meanwhile loses nothing it
    # uses. With one missing, images are left alone until it is back.
    try:
        missing = keep(env, logs)
    except Exception as error:          # noqa: BLE001 - then no image goes
        print(f"job images not checked: {type(error).__name__}: {error}")
        missing = ["?"]
    cleanup.attempt("builder", "prune", "-af")
    cleanup.attempt("builder", "prune", "-af")
    if not missing:
        cleanup.attempt("image", "prune", "-af")
    cleanup.attempt("volume", "prune", "-af")
    cleanup.remove_old(logs / "diagnostics",
                       max(1, int(env.get("RUNNER_CLEANUP_RETENTION_DAYS", "7"))) * 86400, now=now)
    cleanup.mark(logs, ".maintained")
    os.utime(logs / ".maintained", (now, now))
    return "maintained"


if __name__ == "__main__":
    try:
        maintain() if os.environ.get("RUNNER_KIND") == "forgejo" else recover()
    except Exception as error:          # noqa: BLE001 - the next minute retries
        print(f"idle recovery did not finish: {type(error).__name__}: {error}", file=sys.stderr)
