"""Bring a unit back to the state a new one has: at its start, in the
GitHub completion hook, and from idle_recover.py between jobs.

Every unit must be the same before a job, whatever ran on it before: no
earlier workspace, no tool or package a job downloaded, no image, volume or
build cache. All file removal stays in this unit's work/log roots, without
following links.
"""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time


def remove_old(root, age_seconds, protected=(), now=None):
    """Remove only complete old trees, never links, mountpoints or protected paths."""
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        return
    cutoff = (time.time() if now is None else now) - age_seconds
    protected = [Path(p).resolve() for p in protected if p]
    for child in root.iterdir():
        resolved = child.resolve()
        if child.is_symlink() or child.is_mount() or any(
                resolved == p or resolved in p.parents or p in resolved.parents
                for p in protected):
            continue
        try:
            if child.stat().st_mtime >= cutoff:
                continue
            if child.is_dir():
                eligible = True
                for base, dirs, files in os.walk(child, followlinks=False):
                    entries = [Path(base) / item for item in dirs + files]
                    # A link inside the tree is removed as a link, never
                    # followed, so it is judged by its own age like a file.
                    if any((not p.is_symlink() and p.is_mount()) or
                           p.lstat().st_mtime >= cutoff for p in entries):
                        eligible = False
                        break
                if eligible:
                    shutil.rmtree(child)
            elif child.is_file():
                child.unlink()
        except FileNotFoundError:
            continue


#: What the GitHub runner puts in the environment of everything a job starts;
#: its own end-of-job sweep finds a job's processes by it.
TRACKING = b"RUNNER_TRACKING_ID="


def leftover_job_processes(proc="/proc"):
    """Pids a job started that no running job owns any more.

    A cancelled job whose Worker the listener had to kill never reaches the
    runner's own sweep, and its `docker buildx build` went on for hours beside
    the next jobs (2026-12-05). A process counts as left over when it carries
    the runner's tracking id and no live Runner.Worker is among its ancestors.
    """
    parents, tracked, workers = {}, set(), set()
    for entry in Path(proc).iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat = (entry / "stat").read_text(errors="replace")
            parents[pid] = int(stat.rsplit(")", 1)[1].split()[1])
            if b"Runner.Worker" in (entry / "cmdline").read_bytes():
                workers.add(pid)
            environ = (entry / "environ").read_bytes()
        except (OSError, ValueError, IndexError):
            continue
        if any(item.startswith(TRACKING) for item in environ.split(b"\0")):
            tracked.add(pid)

    def owned(pid):
        seen = set()
        while pid and pid not in seen:
            if pid in workers:
                return True
            seen.add(pid)
            pid = parents.get(pid)
        return False

    return sorted(pid for pid in tracked if not owned(pid))


def end_leftover_job_processes(proc="/proc", kill=os.kill, wait=10):
    """End them: asked first, so a build can stop its engine work, then killed."""
    pids = leftover_job_processes(proc)
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", 9)):
        for pid in pids:
            try:
                kill(pid, sig)
            except OSError:
                pass
        deadline = time.time() + wait
        while time.time() < deadline and any((Path(proc) / str(p)).exists() for p in pids):
            time.sleep(0.5)
        pids = [p for p in pids if (Path(proc) / str(p)).exists()]
        if not pids:
            break
    return pids


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=120, check=True).stdout.strip()


def mark(logs, name):
    try:
        Path(logs).mkdir(parents=True, exist_ok=True)
        (Path(logs) / name).touch()
        os.utime(Path(logs) / name, None)
    except OSError:
        pass


def attempt(*args):
    """One engine call; a slow or failing one does not cost the steps after it."""
    try:
        return docker(*args)
    except (subprocess.SubprocessError, OSError) as error:
        print(f"docker {' '.join(args[:2])} did not finish: {type(error).__name__}")
        return ""


DEFAULT_SCOPES = ("workspace,temp,diagnostics,engine-build-cache,"
                  "engine-images-unused,tools,home")

#: The tool cache the image carries; `run` copies it into <work>/_tool.
TOOL_SOURCE = "/opt/hostedtoolcache"
#: Where the image keeps the Rust toolchain `run` copies into the home.
HOME_SOURCE = "/root"
#: What a unit's home holds when it is new, and nothing else is kept.
HOME_KEPT = (".rustup", ".cargo")
#: The directories of <work> that are the unit's own layout.
WORK_LAYOUT = ("_tool", "_temp", ".unit-tmp", ".home")
#: What the runner keeps there for the job it is running.
JOB_STATE = ("_actions", "_PipelineMapping", "_update")


class Busy(Exception):
    """A job began while an idle unit was being cleaned."""


class Trash:
    """Things are renamed out of the way first and deleted afterwards: a
    rename is instant and whole, so a job never meets a half-removed tree,
    and the hook's bounded time is not spent before everything is aside."""

    def __init__(self, work, busy=None):
        self.dir = Path(work) / f".trash-{time.time_ns()}"
        self.busy = busy or (lambda: False)
        self.taken = 0

    def take(self, path):
        path = Path(path)
        if not path.is_symlink() and path.is_mount():
            return False
        if self.busy():
            raise Busy()
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            path.rename(self.dir / f"{self.taken}-{path.name}")
        except OSError:
            return False
        self.taken += 1
        return True


def empty_trash(work):
    work = Path(work)
    if not work.is_dir():
        return
    for trash in work.glob(".trash-*"):
        if trash.is_symlink() or not trash.is_dir():
            trash.unlink(missing_ok=True)
        else:
            shutil.rmtree(trash, ignore_errors=True)


def clear_workspaces(work, trash, current=None):
    """Every workspace but the running job's. With no job, also what the
    runner kept for the last one (downloaded actions, the workspace map)."""
    work = Path(work)
    if not work.is_dir() or work.is_symlink():
        return
    keep = set(WORK_LAYOUT) | (set(JOB_STATE) if current else set())
    mine = Path(current).resolve() if current else None
    for child in sorted(work.iterdir()):
        if child.name in keep or child.name.startswith(".trash-"):
            continue
        if mine is not None and not child.is_symlink():
            resolved = child.resolve()
            if resolved == mine or resolved in mine.parents:
                continue
        trash.take(child)


def clear_temp(work, trash):
    for name in (".unit-tmp", "_temp"):
        path = Path(work) / name
        if path.is_dir() and not path.is_symlink():
            for child in sorted(path.iterdir()):
                trash.take(child)


def _only(directory, origin, trash):
    """Leave in `directory` only the names `origin` has."""
    directory, origin = Path(directory), Path(origin)
    if not directory.is_dir() or directory.is_symlink() or not origin.is_dir():
        return
    for child in sorted(directory.iterdir()):
        if not (origin / child.name).exists():
            trash.take(child)


#: Where a job installs into a tool version it did not download: pip into the
#: cached Python, `npm -g` into the cached Node.
INSTALL_DIRS = ("x64/bin", "x64/lib/node_modules", "x64/lib/python*/site-packages")


def _names(directory):
    try:
        return sorted(os.listdir(directory))
    except OSError:
        return None


def _installed_into(version, origin):
    """True when a job added to or removed from this version: the names in
    the directories installers write to differ from the image's."""
    for pattern in INSTALL_DIRS:
        for there in sorted(Path(origin).glob(pattern)):
            if _names(there) != _names(Path(version) / there.relative_to(origin)):
                return True
    return False


def baseline_tools(tool_dir, source, trash, later=None):
    """The tool cache as the image carries it: every tool and version a job
    downloaded goes, every version the image has and this unit lacks comes
    back. Nothing is touched when the image carries no tool cache."""
    tool_dir, source = Path(tool_dir), Path(source)
    if not source.is_dir() or not tool_dir.is_dir() or tool_dir.is_symlink():
        return
    _only(tool_dir, source, trash)
    for tool in sorted(tool_dir.iterdir()):
        if tool.is_symlink() or not tool.is_dir():
            trash.take(tool)
        else:
            _only(tool, source / tool.name, trash)
            # A version a job installed into is not the image's any more;
            # it goes, and the copy below puts the image's back.
            for version in sorted(tool.iterdir()):
                origin = source / tool.name / version.name
                if origin.is_dir() and not version.is_symlink() and _installed_into(version, origin):
                    trash.take(version)
    seeder = Path(__file__).resolve().parent / "toolcache.py"

    def seed():
        if seeder.is_file():
            import importlib.util
            spec = importlib.util.spec_from_file_location("unit_toolcache", seeder)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.seed(source, tool_dir)
    (later.append if later is not None else (lambda f: f()))(seed)


def _outline(directory, depth=3):
    """The names in a tree down to `depth`: cheap, and enough to tell a
    toolchain that gained a target or lost its documentation."""
    directory, found = Path(directory), []
    if not directory.is_dir() or directory.is_symlink():
        return None
    def walk(path, left):
        for name in _names(path) or []:
            child = path / name
            found.append(str(child.relative_to(directory)))
            if left > 1 and child.is_dir() and not child.is_symlink():
                walk(child, left - 1)
    walk(directory, depth)
    return sorted(found)


def baseline_home(home, trash, source=HOME_SOURCE, later=None):
    """The runner's home as a new unit has it: the Rust toolchain the image
    carries and nothing a job left - package caches, logins, git identity,
    SDKs. 23 GB of package caches in one unit on 2026-12-05, and no two
    units alike."""
    home, source = Path(home), Path(source)
    if not home.is_dir() or home.is_symlink():
        return
    for child in sorted(home.iterdir()):
        if child.name not in HOME_KEPT:
            trash.take(child)
    for part in (".rustup", ".rustup/toolchains", ".cargo"):
        _only(home / part, source / part, trash)
    # A toolchain a job added a target to or removed a component from, or a
    # copy that never was whole (one unit held 862 MB of the image's 1527),
    # is replaced by the image's.
    chains = source / ".rustup" / "toolchains"
    wanted = [(chain, home / ".rustup" / "toolchains" / chain.name)
              for chain in (sorted(chains.iterdir()) if chains.is_dir() else [])]
    for origin, mine in [*wanted, (source / ".cargo", home / ".cargo")]:
        if not origin.is_dir() or origin.is_symlink() or _outline(origin) == _outline(mine):
            continue
        if mine.exists() or mine.is_symlink():
            trash.take(mine)

        def copy(origin=origin, mine=mine):
            if mine.exists():
                return
            mine.parent.mkdir(parents=True, exist_ok=True)
            # Through another name: a copy cut short is never taken for whole.
            staging = mine.parent / f".{mine.name}.copying"
            shutil.rmtree(staging, ignore_errors=True)
            shutil.copytree(origin, staging, symlinks=True)
            staging.rename(mine)
        (later.append if later is not None else (lambda f: f()))(copy)


def cleanup(env=None, busy=None):
    """Back to the state a new unit has. With GITHUB_WORKSPACE set this is a
    hook inside a job: that job's workspace and what the runner holds for it
    stay. Without it nothing runs here (unit start, or idle_recover.py, which
    passes `busy` and is told False when a job began meanwhile). True when it
    ran to its end."""
    env = os.environ if env is None else env
    if env.get("RUNNER_CLEANUP_ENABLED", "1") != "1":
        return None
    # First, and whatever the scopes: what an ended job left running would
    # otherwise keep the disk and the cores busy under an idle runner.
    try:
        ended = leftover_job_processes(env.get("RUNNER_PROC_DIR", "/proc"))
        if ended:
            print(f"ending {len(ended)} processes an earlier job left running")
            end_leftover_job_processes(env.get("RUNNER_PROC_DIR", "/proc"))
    except OSError as error:
        print(f"leftover job processes not checked: {error}")
    scopes = set(env.get("RUNNER_CLEANUP_SCOPES", DEFAULT_SCOPES).split(","))
    days = max(1, int(env.get("RUNNER_CLEANUP_RETENTION_DAYS", "7")))
    work = Path(env.get("RUNNER_WORK_DIR", "/runner/work"))
    logs = Path(env.get("RUNNER_LOG_DIR", "/runner/logs"))
    current = env.get("GITHUB_WORKSPACE")
    github = env.get("RUNNER_KIND", "github") == "github"
    trash = Trash(work, busy)
    later = []      # what has to be copied back from the image: after the removals
    try:
        if not current and github:
            # No job, so no container is anyone's: a killed job's service
            # containers and its buildx builders would hold images, volumes
            # and files. (A Forgejo unit's stopped container pins its job
            # images and stays.)
            left = attempt("ps", "-aq").split()
            if left:
                if trash.busy():
                    raise Busy()
                attempt("rm", "-f", "-v", *left)
        # Containers that outlived a job's steps may still own workspace
        # files; the files wait for the pass that finds none.
        live_containers = bool(attempt("ps", "-q"))
        # Files first: moving them aside is instant, the engine can be slow
        # and the hook's time is bounded.
        if not live_containers:
            if "workspace" in scopes:
                clear_workspaces(work, trash, current)
            if "temp" in scopes:
                if current:
                    for path in (work / ".unit-tmp", work / "_temp"):
                        remove_old(path, 0, [current])
                else:
                    clear_temp(work, trash)
            if "tools" in scopes:
                baseline_tools(work / "_tool", env.get("RUNNER_TOOL_SOURCE", TOOL_SOURCE), trash, later)
            if "home" in scopes:
                baseline_home(work / ".home", trash, env.get("RUNNER_HOME_SOURCE", HOME_SOURCE), later)
    except Busy:
        empty_trash(work)
        return False
    # Everything unused, twice for the build cache: the layers of a pulled
    # base image are reported as 0B and only become unused once the first
    # pass has removed what was built on them. A budget (--keep-storage,
    # 2026-12-01) never saw them: 18 GB in a unit that read "within budget".
    if "engine-build-cache" in scopes:
        attempt("builder", "prune", "-af")
        attempt("builder", "prune", "-af")
    if "engine-images-unused" in scopes:
        attempt("image", "prune", "-af")
        attempt("volume", "prune", "-af")
    if "diagnostics" in scopes:
        remove_old(logs / "diagnostics", days * 86400)
    empty_trash(work)
    # Last, what the image has and this unit lacks: copying gigabytes may
    # outlast the hook's time, and nothing before it should wait for that.
    # A copy goes through another name, so one cut short is never used; the
    # next pass, which has no such limit, makes it whole.
    for restore in later:
        restore()
    # Reached only when nothing above was cut short: idle_recover.py compares
    # this with the last Worker's log to find a job not yet cleaned up after.
    mark(logs, ".cleaned")
    return True


if __name__ == "__main__":
    cleanup()
