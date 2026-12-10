"""The Windows runner's job hooks: refuse code from outside the org and make
sure there is room for a job before it starts, and clear the runner's temp
once it has ended.

First, whose code it is: runner_guard.py, beside this file and the Linux
unit's own byte for byte, refuses a pull request whose code comes from a
repository owned by anyone but the org or a trusted owner, and ends the job,
before the disk is looked at.

A full disk crashed a runner mid-release with nothing useful in its log
(GitHub #7). Before each job this measures the volume under the runner's work
directory: under a threshold it clears earlier workspaces, lower down it
warns, and lower still it refuses the job, with a line that says why, before
the build can take the runner down with it. The thresholds and the wording
are the Linux unit's (images/linux/unit/runner/job_started.py).

Run by `job-started.js` and `job-completed.js`, which are what GitHub runs,
under its own node: it runs nothing but `.js`, `.sh` and `.ps1` hooks, and
a guest's execution policy may refuse a `.ps1`. They start this with the
agent's own Python, as `runner_disk.py started` or `runner_disk.py completed`.
Standard library only, and nothing from the agent: it runs as the runner's
account.

Nothing here follows a link. The runner's work folder is reached through a
short junction alias (agent/windows_workspace.py) and pnpm fills node_modules
with junctions; a link is removed as a link, never walked into.

Exit status: 0 to let the job run, REFUSE to fail it on purpose. A fault in
this hook itself is reported as a warning and never fails a job.
"""
import importlib.util
import os
import shutil
import stat
import sys

REFUSE = 75
GB = 1000 ** 3

#: Entries of the work directory that are the runner's own and stay: its
#: tool cache, its downloaded actions, the job's temp and its bookkeeping all
#: start with an underscore. HOME is the work directory, so a dot entry is the
#: runner account's profile.
KEPT_PREFIXES = ("_", ".")

#: Kept in _temp: the completion hook is a step, and the runner reads the
#: step's file commands once the hook has finished.
KEPT_IN_TEMP = ("_runner_file_commands",)

_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

#: The machine's tool cache, which the agent seeds every runner's own from
#: (windows_process.py, `toolcache_seed`); RUNNER_TOOLCACHE_SEED names
#: another. A version carries `<arch>.complete` once it is whole.
TOOLCACHE_SEED = r"C:\ProgramData\nomercy\toolcache"
COMPLETE = ".complete"

#: Where a job installs into a tool version it did not download, below the
#: version's `<arch>`: npm -g beside node.exe and into node_modules, pip into
#: Scripts and site-packages.
INSTALL_DIRS = ("", "Scripts", os.path.join("Lib", "site-packages"), "node_modules")

#: Loaded by path: the hook runs Python with -I, which leaves this file's own
#: directory off sys.path.
GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runner_guard.py")


def _free_bytes(path):
    # GetDiskFreeSpaceEx on the path itself: the runner's own disk is mounted
    # at its folder, which a drive letter would not find.
    return shutil.disk_usage(path).free


def is_link(path):
    """A symlink, a junction or a mount point: anything that leads elsewhere."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def _writable_and_retry(func, path, *_):
    """git leaves .git/objects read-only, and Windows will not delete a
    read-only file: clear the bit and try once more."""
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    func(path)


def _remove(path):
    """One entry, without following it if it is a link."""
    if is_link(path):
        try:
            os.unlink(path)
        except (IsADirectoryError, PermissionError):
            os.rmdir(path)
    elif os.path.isdir(path):
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=_writable_and_retry)
        else:                                   # pragma: no cover
            shutil.rmtree(path, onerror=_writable_and_retry)
    else:
        try:
            os.unlink(path)
        except PermissionError:
            _writable_and_retry(os.unlink, path)


def _work(env):
    work = env.get("RUNNER_WORK_DIR")
    if not work or is_link(work) or not os.path.isdir(work):
        return None
    return work


def _under(path, root):
    """The first part of `path` below `root`, or None when it is not below."""
    if not path or not root:
        return None
    path = os.path.normcase(os.path.normpath(path))
    root = os.path.normcase(os.path.normpath(root))
    if not path.startswith(root.rstrip("\\/") + os.sep):
        return None
    return path[len(root.rstrip("\\/")) + 1:].split(os.sep)[0]


def remove_earlier_workspaces(env):
    """Every earlier job's workspace, never the current one. Returns how many
    went. Nothing is removed while it cannot tell which one is current."""
    work = _work(env)
    if not work:
        return 0
    current = env.get("GITHUB_WORKSPACE")
    keep = None
    for root in (work, env.get("RUNNER_JOB_WORK_DIR")):
        keep = keep or _under(current, root)
    if not keep:
        print("The job's workspace is not under the runner's work directory; "
              "earlier workspaces were left alone")
        return 0
    removed = 0
    for name in os.listdir(work):
        path = os.path.join(work, name)
        if (name.startswith(KEPT_PREFIXES) or os.path.normcase(name) == keep
                or is_link(path) or not os.path.isdir(path)):
            continue
        try:
            _remove(path)
            removed += 1
        except OSError as error:
            print(f"{name} could not be removed: {error}")
    return removed


def clear_temp(env):
    """What the runner left in _temp, except the hook step's own file
    commands. Returns how many entries went; one in use is skipped."""
    work = _work(env)
    temp = work and os.path.join(work, "_temp")
    if not temp or is_link(temp) or not os.path.isdir(temp):
        return 0
    removed = 0
    for name in os.listdir(temp):
        if name in KEPT_IN_TEMP:
            continue
        try:
            _remove(os.path.join(temp, name))
            removed += 1
        except OSError:
            continue
    return removed


def _directory(path):
    """A directory that is there and is not a link to somewhere else."""
    return bool(path) and not is_link(path) and os.path.isdir(path)


def _empty(directory, keep=()):
    """What is inside `directory`, never the directory. Returns how many
    entries went; one in use is skipped."""
    removed = 0
    for name in os.listdir(directory):
        if name in keep:
            continue
        try:
            _remove(os.path.join(directory, name))
            removed += 1
        except OSError:
            continue
    return removed


def _current(env):
    """The running job's workspace when it is inside the runner's work
    directory (or its short alias), else None."""
    current = env.get("GITHUB_WORKSPACE")
    for root in (_work(env), env.get("RUNNER_JOB_WORK_DIR")):
        if _under(current, root):
            return current
    return None


def empty_current_workspace(env):
    """What the job that is ending left in its own workspace. The directory
    stays: the hook runs in it."""
    current = _current(env)
    return _empty(current) if _directory(current) else 0


def clear_profile(env):
    """What a job wrote into the runner account's profile. HOME and
    USERPROFILE are the work directory, so its dot entries (.gitconfig, .ssh,
    .cache) and the plain files a job left beside the workspaces; a directory
    there is a workspace, and remove_earlier_workspaces' to judge."""
    work = _work(env)
    if not work:
        return 0
    removed = 0
    for name in os.listdir(work):
        path = os.path.join(work, name)
        if name.startswith("_") or is_link(path):
            continue
        if not name.startswith(".") and os.path.isdir(path):
            continue
        try:
            _remove(path)
            removed += 1
        except OSError:
            continue
    return removed


def _toolcache(env):
    """The runner's tool cache when it is inside its own cache directory."""
    cache, tools = env.get("RUNNER_CACHE_DIR"), env.get("RUNNER_TOOL_CACHE")
    if not _directory(cache) or not _under(tools, cache) or not _directory(tools):
        return None
    return tools


def clear_job_caches(env):
    """Everything jobs filled in the runner's cache directory (pip, npm,
    NuGet, Gradle, Cargo, Go, the account's AppData) except the tool cache,
    which goes back to the machine's instead."""
    cache = env.get("RUNNER_CACHE_DIR")
    if not _directory(cache):
        return 0
    tools = _under(env.get("RUNNER_TOOL_CACHE"), cache)
    return _empty(cache, keep=[n for n in os.listdir(cache) if os.path.normcase(n) == tools])


def clear_job_temp(env):
    """The runner's own TEMP: only when it stands beside the work directory,
    as the agent lays a runner out, never a machine-wide one."""
    work, temp = _work(env), env.get("TEMP")
    if not work or not _directory(temp):
        return 0
    beside = lambda path: os.path.normcase(os.path.dirname(os.path.normpath(path)))  # noqa: E731
    return _empty(temp) if beside(temp) == beside(work) else 0


def _names(directory):
    try:
        return sorted(n for n in os.listdir(directory) if n != "__pycache__")
    except OSError:
        return None


def _installed_into(version, origin):
    """True when a job added to or removed from this version: the names
    where installers write differ from the machine's."""
    for arch in os.listdir(origin):
        if not os.path.isdir(os.path.join(origin, arch)):
            continue
        for where in INSTALL_DIRS:
            if _names(os.path.join(origin, arch, where)) != _names(os.path.join(version, arch, where)):
                return True
    return False


def _drop_version(version):
    """The markers first: a version cut off half-way is then never taken for
    a whole one."""
    try:
        for name in os.listdir(version):
            if name.endswith(COMPLETE):
                os.unlink(os.path.join(version, name))
        _remove(version)
    except OSError as error:
        print(f"{os.path.basename(version)} could not be removed whole: {error}")


def baseline_toolcache(env):
    """The tool cache as every runner starts with it: a tool or version a
    job downloaded goes, a version a job installed into is replaced by the
    machine's. Nothing is touched without the machine's copy to compare with."""
    tools, seed = _toolcache(env), env.get("RUNNER_TOOLCACHE_SEED") or TOOLCACHE_SEED
    if not tools or not _directory(seed):
        return
    for tool in os.listdir(tools):
        mine, origin = os.path.join(tools, tool), os.path.join(seed, tool)
        if not _directory(mine) or not _directory(origin):
            try:
                _remove(mine)
            except OSError as error:
                print(f"{tool} could not be removed: {error}")
            continue
        for version in os.listdir(mine):
            held, source = os.path.join(mine, version), os.path.join(origin, version)
            if not _directory(held) or not _directory(source) or _installed_into(held, source):
                _drop_version(held)
    # What the machine has whole and this runner lacks: files first, the
    # marker last, as the agent seeds it.
    for tool in os.listdir(seed):
        for version in (os.listdir(os.path.join(seed, tool)) if _directory(os.path.join(seed, tool)) else ()):
            source, target = os.path.join(seed, tool, version), os.path.join(tools, tool, version)
            if not _directory(source):
                continue
            for marker in os.listdir(source):
                arch = marker[:-len(COMPLETE)]
                if (not marker.endswith(COMPLETE) or not arch or not _directory(os.path.join(source, arch))
                        or os.path.exists(os.path.join(target, marker))):
                    continue
                try:
                    shutil.copytree(os.path.join(source, arch), os.path.join(target, arch),
                                    symlinks=True, dirs_exist_ok=True)
                    with open(os.path.join(target, marker), "w", encoding="utf-8"):
                        pass
                except OSError as error:
                    print(f"{tool} {version} could not be put back: {error}")


def begin_state(env, finished):
    """Back to what a new runner has, while the runner is busy with the job
    whose hook this is, so it never leaves service for it. `finished`: the
    job has ended and its own workspace goes too; otherwise this is the next
    job's first step, finding what a job that ran no completion hook left.
    Nothing is removed while it cannot tell which workspace is current."""
    if not _current(env):
        return False
    if finished:
        empty_current_workspace(env)
    remove_earlier_workspaces(env)
    clear_profile(env)
    clear_job_caches(env)
    baseline_toolcache(env)
    clear_job_temp(env)
    return True


def check_disk(paths, env, free_bytes=_free_bytes, cleanup=lambda: None,
               clearing="earlier workspaces"):
    """0, or REFUSE when even after cleaning there is less than the floor."""
    def threshold(name, default):
        return float(env.get(name, default)) * GB

    clean_below = threshold("RUNNER_DISK_CLEAN_BELOW_GB", 15)
    warn_below = threshold("RUNNER_DISK_WARN_BELOW_GB", 10)
    fail_below = threshold("RUNNER_DISK_FAIL_BELOW_GB", 3)

    def lowest():
        seen = []
        for path in paths:
            try:
                seen.append(free_bytes(path))
            except OSError:
                continue
        return min(seen) if seen else None

    free = lowest()
    if free is None:
        return 0
    print(f"Disk free before the job: {free / GB:.0f} GB (lowest of {', '.join(paths)})")
    if free < clean_below:
        print(f"Under {clean_below / GB:.0f} GB: clearing {clearing}")
        try:
            cleanup()
        except Exception as error:      # noqa: BLE001 - the check still decides
            print(f"cleanup did not finish: {error}")
        free = lowest() or free
        print(f"Disk free after cleanup: {free / GB:.0f} GB")
    if free < fail_below:
        print(f"::error title=Runner disk full::only {free / GB:.1f} GB free on this runner "
              f"(needs {fail_below / GB:.0f} GB). The job was stopped before it could crash "
              f"the runner; re-run it, it will land elsewhere or after a cleanup.")
        return REFUSE
    if free < warn_below:
        print(f"::warning title=Runner disk low::only {free / GB:.0f} GB free on this runner.")
    return 0


def check_origin(env, guard=None):
    """runner_guard.check: 0 or REFUSE. A guard that cannot be loaded lets
    the job run, with a warning."""
    try:
        spec = importlib.util.spec_from_file_location("runner_guard", guard or GUARD)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.check(env)
    except Exception as error:          # noqa: BLE001 - never fail a job on our fault
        print(f"::warning title=Runner guard::the origin check could not be loaded "
              f"({type(error).__name__}); origin not checked")
        return 0


def started(env):
    if check_origin(env) == REFUSE:
        return REFUSE
    work = env.get("RUNNER_WORK_DIR")
    if not work:
        return 0
    # _temp is left to the runner here: it empties it itself when a job
    # starts, and what is in it now is this job's event payload.
    try:
        begin_state(env, finished=False)
    except Exception as error:          # noqa: BLE001 - the disk is still measured
        print(f"::warning title=Runner hook::cleanup before the job failed: {error}")
    return check_disk([work], env, cleanup=lambda: remove_earlier_workspaces(env))


def completed(env):
    clear_temp(env)
    begin_state(env, finished=True)
    return 0


def main(argv=None, env=None):
    argv = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    stage = argv[0] if argv else ""
    if stage in ("started", "completed"):
        try:
            spec = importlib.util.spec_from_file_location("job_event", os.path.join(os.path.dirname(__file__), "job_event.py"))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.emit("started" if stage == "started" else "finished", env)
        except Exception:
            print("::warning title=Runner events::local job observation could not be stored")
    try:
        if stage == "started":
            return started(env)
        if stage == "completed":
            return completed(env)
        print(f"::warning title=Runner hook::unknown hook stage {stage!r}")
    except Exception as error:          # noqa: BLE001 - never fail a job on our fault
        what = "disk check" if stage == "started" else "cleanup"
        print(f"::warning title=Runner hook::{what} failed: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
