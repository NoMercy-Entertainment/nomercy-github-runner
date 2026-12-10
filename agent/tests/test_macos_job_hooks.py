"""The macOS runner's job hooks: room for the job before it starts, and what
only grows cleared after it ends (GitHub #7).

The same rule as the Linux unit's hook: under 15 GB free on the Data volume
holding the runner's work directory the hook clears what is rebuildable,
under 10 GB it warns, and under 3 GB it refuses the job with an `::error`.
Only that refusal fails a job; a fault in the hook never does.

Plain bash, as macOS ships it (3.2), so the agent can put the scripts into a
guest that has nothing else of its own. Run here under a `df` that answers
what each test needs: the macOS one reads 1024-byte blocks, available in the
fourth column of `df -Pk`.
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from . import origin_cases

HOOKS = Path(__file__).parents[1] / "hooks" / "macos"
GIB_KIB = 1000 ** 3 // 1024


def _bash():
    found = shutil.which("bash")
    if sys.platform == "win32":
        # System32's bash.exe is WSL's launcher: never run a hook in a distro.
        if not found or "system32" in found.lower():
            found = next((p for p in (r"C:\Program Files\Git\bin\bash.exe",
                                      r"C:\Program Files\Git\usr\bin\bash.exe")
                          if os.path.exists(p)), None)
    return found


BASH = _bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="no bash here")
#: The runner's bundled node stands in for itself here: any node reads JSON.
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="no node here")


def posix(path):
    return Path(path).as_posix()


def _command(script, env):
    args = [BASH, "--noprofile", "--norc", "-e", "-o", "pipefail"]
    if sys.platform == "win32":
        # Git Bash prepends /usr/bin at startup. Restore the fixture PATH
        # inside the shell so the fake df is used rather than the host disk.
        return [*args, "-c", 'PATH="$1"; export PATH; . "$2"',
                "test-hook", env["PATH"], posix(script)]
    return [*args, posix(script)]


class Guest:
    """A runner's tree, a home with Xcode's DerivedData, a Gradle home, and a
    `df` that reports one free figure after another."""

    def __init__(self, tmp_path):
        self.root = tmp_path
        self.work = tmp_path / "runners" / "rid" / "work"
        self.home = tmp_path / "Users" / "runner"
        self.gradle = tmp_path / "runners" / "rid" / "cache" / "gradle"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name in ("_tool/node", "_actions/actions/checkout", "_temp/_github_workflow",
                     "_temp/_runner_file_commands", ".home/Library", "app/app/src",
                     "lib/lib/src", "old/old/bin"):
            (self.work / name).mkdir(parents=True)
        for name in ("app/app/src/main.swift", "lib/lib/src/lib.swift", "old/old/bin/big",
                     "_tool/node/node", "_actions/actions/checkout/action.yml",
                     "_temp/_github_workflow/event.json", "_temp/build.log",
                     "_temp/_runner_file_commands/set_env_1", ".home/.gitconfig"):
            (self.work / name).write_text(name)
        derived = self.home / "Library" / "Developer" / "Xcode" / "DerivedData"
        old = time.time() - 5 * 86400
        for name, age_days in (("Old-abc", 5), ("Recent-def", 0), ("Live-ghi", 5)):
            objects = derived / name / "Build" / "Intermediates.noindex"
            objects.mkdir(parents=True)
            (derived / name / "info.plist").write_text(name)
            (objects / "main.o").write_text(name)
            stamp = time.time() - age_days * 86400
            for path in (objects / "main.o", objects, objects.parent,
                         derived / name / "info.plist", derived / name):
                os.utime(path, (stamp, stamp))
        # Another runner's incremental build, under the same account, is
        # writing deep inside an entry whose own directory has not changed
        # for days: the entry is in use.
        live = derived / "Live-ghi" / "Build" / "Intermediates.noindex"
        (live / "fresh.o").write_text("being built")
        os.utime(live, (old, old))
        os.utime(live.parent, (old, old))
        os.utime(derived / "Live-ghi", (old, old))
        self.derived = derived
        (self.gradle / "caches" / "build-cache-1").mkdir(parents=True)
        (self.gradle / "caches" / "build-cache-1" / "entry").write_text("cached")
        (self.gradle / "caches" / "modules-2").mkdir()
        self.cache = self.gradle.parent
        self.tmp = self.cache.parent / "tmp"
        for name in ("pip/wheels", "npm/_cacache"):
            (self.cache / name).mkdir(parents=True)
            (self.cache / name / "entry").write_text(name)
        (self.tmp / "build-1").mkdir(parents=True)
        (self.tmp / "build-1" / "out.o").write_text("left by a job")
        (self.tmp / "note.txt").write_text("left by a job")
        self.free([80])

    def free(self, gigabytes):
        """What `df` answers, call after call; the last one repeats."""
        (self.bin / "free").write_text("\n".join(str(int(g * GIB_KIB)) for g in gigabytes) + "\n")
        df = self.bin / "df"
        df.write_text(
            "#!/bin/bash\n"
            "here=$(dirname \"$0\")\n"
            "value=$(head -n 1 \"$here/free\")\n"
            "if [ \"$(wc -l < \"$here/free\")\" -gt 1 ]; then\n"
            "  tail -n +2 \"$here/free\" > \"$here/free.next\" && mv \"$here/free.next\" \"$here/free\"\n"
            "fi\n"
            "echo \"$*\" >> \"$here/df.calls\"\n"
            "echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
            "echo \"/dev/disk3s5 1000000000 1 $value 50% /System/Volumes/Data\"\n")
        df.chmod(0o755)

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("GITHUB_") and k != "RUNNER_TRUSTED_OWNERS"}
        # Every job has an event; a push is what the disk tests run under.
        push = origin_cases.write_event(origin_cases.by_id("push"), self.root)
        env.update(GITHUB_EVENT_NAME="push", GITHUB_EVENT_PATH=posix(push))
        if NODE:
            env["RUNNER_HOOK_NODE"] = posix(NODE)
        env.update({"PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
                    "RUNNER_WORK_DIR": posix(self.work),
                    "GITHUB_WORKSPACE": posix(self.work / "app" / "app"),
                    "HOME": posix(self.work / ".home"),
                    "RUNNER_HOOK_USER_HOME": posix(self.home),
                    "RUNNER_CACHE_DIR": posix(self.cache),
                    "TMPDIR": posix(self.tmp) + "/",
                    "GRADLE_USER_HOME": posix(self.gradle)})
        if sys.platform == "win32":
            env["PATH"] = _msys(self.bin) + ":/usr/bin:/bin"
        env.update(extra)
        return env

    def run(self, name, **extra):
        # As the runner does it: bash with -e and pipefail on.
        env = self.env(**extra)
        return subprocess.run(_command(HOOKS / name, env), env=env,
                              capture_output=True, text=True, timeout=120)


@pytest.fixture
def guest(tmp_path):
    return Guest(tmp_path)


def test_every_hook_is_a_script_the_runner_accepts():
    for name in ("job-started.sh", "job-completed.sh"):
        assert (HOOKS / name).is_file()


class TestBeforeTheJob:
    @needs_node
    def test_plenty_of_room_says_so_and_frees_nothing_for_it(self, guest):
        result = guest.run("job-started.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Disk free before the job: 80 GB" in result.stdout
        assert "::" not in result.stdout
        assert result.stdout.startswith("Origin: push from ")
        assert "clearing" not in result.stdout and (guest.derived / "Old-abc").exists()

    def test_what_a_killed_job_left_goes_before_the_next_one(self, guest):
        """A job whose Worker was killed ran no completion hook: the next
        job's first step finds what it left, and starts from the same state
        all the same. The new job's own workspace and event are not touched."""
        result = guest.run("job-started.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        work = guest.work
        assert sorted(p.name for p in work.iterdir() if p.name[0] not in "_.") == ["app"]
        assert (work / "app/app/src/main.swift").exists()
        assert (work / "_temp/_github_workflow/event.json").exists()
        assert list((work / ".home").iterdir()) == []
        assert list(guest.cache.iterdir()) == [] and list(guest.tmp.iterdir()) == []

    def test_the_volume_measured_is_the_one_holding_the_work_directory(self, guest):
        guest.run("job-started.sh")
        assert posix(guest.work) in (guest.bin / "df.calls").read_text()

    def test_under_fifteen_cleans_first_and_carries_on(self, guest):
        guest.free([14, 40])
        result = guest.run("job-started.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Under 15 GB: clearing" in result.stdout
        assert "Disk free after cleanup: 40 GB" in result.stdout
        assert "::warning" not in result.stdout

    def test_the_cleanup_takes_only_what_is_rebuildable(self, guest):
        guest.free([14, 40])
        guest.run("job-started.sh")
        work = guest.work
        assert not (work / "lib").exists() and not (work / "old").exists()
        assert (work / "app/app/src/main.swift").exists()
        for kept in ("_tool/node/node", "_actions/actions/checkout/action.yml",
                     "_temp/_github_workflow/event.json", ".home"):
            assert (work / kept).exists(), kept
        assert not (guest.derived / "Old-abc").exists()
        assert (guest.derived / "Recent-def").exists()
        assert (guest.derived / "Live-ghi" / "Build" / "Intermediates.noindex" / "main.o").exists()
        assert not (guest.gradle / "caches" / "build-cache-1").exists()

    def test_under_ten_after_cleaning_warns(self, guest):
        guest.free([9, 8])
        result = guest.run("job-started.sh")
        assert result.returncode == 0
        assert "::warning title=Runner disk low::only 8 GB free on this runner." in result.stdout

    def test_under_three_after_cleaning_refuses_the_job(self, guest):
        guest.free([2, 2])
        result = guest.run("job-started.sh")
        assert result.returncode == 1
        assert "::error title=Runner disk full::only 2.0 GB free on this runner" in result.stdout

    def test_thresholds_come_from_the_environment(self, guest):
        guest.free([50])
        result = guest.run("job-started.sh", RUNNER_DISK_CLEAN_BELOW_GB="60",
                           RUNNER_DISK_FAIL_BELOW_GB="55")
        assert result.returncode == 1 and not (guest.work / "lib").exists()

    def test_fractional_thresholds_are_read(self, guest):
        guest.free([0.4])
        result = guest.run("job-started.sh", RUNNER_DISK_CLEAN_BELOW_GB="0.1",
                           RUNNER_DISK_WARN_BELOW_GB="0.1", RUNNER_DISK_FAIL_BELOW_GB="0.5")
        assert result.returncode == 1

    def test_a_df_that_answers_nothing_lets_the_job_run(self, guest):
        (guest.bin / "df").write_text("#!/bin/bash\nexit 1\n")
        result = guest.run("job-started.sh")
        assert result.returncode == 0 and "::error" not in result.stdout

    @pytest.mark.parametrize("spelling", ["APP/app", "App/app"])
    def test_the_current_workspace_is_kept_however_its_name_is_cased(self, guest, spelling):
        """APFS is case-insensitive: GITHUB_WORKSPACE spelled with other
        capitals is still the current job's directory."""
        guest.free([14, 40])
        result = guest.run("job-started.sh",
                           GITHUB_WORKSPACE=posix(guest.work) + "/" + spelling)
        assert result.returncode == 0, result.stdout + result.stderr
        assert (guest.work / "app/app/src/main.swift").exists()
        assert not (guest.work / "lib").exists()

    def test_without_a_current_workspace_no_workspace_is_removed(self, guest):
        guest.free([14, 40])
        result = guest.run("job-started.sh", GITHUB_WORKSPACE="")
        assert result.returncode == 0
        assert (guest.work / "lib").exists() and (guest.work / "old").exists()
        assert (guest.work / ".home/.gitconfig").exists()
        assert (guest.cache / "pip/wheels/entry").exists() and (guest.tmp / "note.txt").exists()

    def test_a_link_is_removed_not_followed(self, guest, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "precious").write_text("keep")
        link = guest.work / "lib" / "lib" / "node_modules"
        top = guest.work / "linked"
        try:
            link.symlink_to(outside, target_is_directory=True)
            top.symlink_to(outside, target_is_directory=True)
        except OSError:
            if sys.platform != "win32":
                raise
            # No symlink privilege: a junction, which Git's bash reads as a
            # link too.
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
            _winapi.CreateJunction(str(outside), str(top))
        guest.free([14, 40])
        guest.run("job-started.sh")
        assert not (guest.work / "lib").exists()
        assert os.path.lexists(top)
        assert (outside / "precious").read_text() == "keep"

    def test_a_fault_in_the_hook_never_fails_the_job(self, guest):
        (guest.bin / "df").write_text("#!/bin/bash\necho 'Filesystem'\necho 'garbage line'\n")
        result = guest.run("job-started.sh", RUNNER_WORK_DIR="/nonexistent/work")
        assert result.returncode == 0, result.stdout + result.stderr

    def test_a_missing_library_never_fails_the_job(self, guest, tmp_path):
        lone = tmp_path / "lone"
        lone.mkdir()
        shutil.copy(HOOKS / "job-started.sh", lone / "job-started.sh")
        result = subprocess.run([BASH, "--noprofile", "--norc", "-e", "-o", "pipefail",
                                 posix(lone / "job-started.sh")], env=guest.env(),
                                capture_output=True, text=True, timeout=120)
        assert result.returncode == 0
        assert "::warning title=Runner hook::" in result.stdout


class TestAfterTheJob:
    def test_the_runner_temp_and_stale_derived_data_are_cleared(self, guest):
        result = guest.run("job-completed.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        temp = guest.work / "_temp"
        assert sorted(p.name for p in temp.iterdir()) == ["_runner_file_commands"]
        assert not (guest.derived / "Old-abc").exists()
        assert (guest.derived / "Recent-def").exists()
        assert (guest.derived / "Live-ghi" / "Build" / "Intermediates.noindex" / "main.o").exists()

    def test_nothing_of_the_job_is_left(self, guest):
        """The runner is busy for as long as its hook runs, so this is where
        it goes back to what a new runner has: until 2026-12-10 the
        controller drained it after every job for that, minutes offline."""
        result = guest.run("job-completed.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        work = guest.work
        # every workspace is gone; the job's own directory stays, empty: the
        # hook runs in it
        assert sorted(p.name for p in work.iterdir() if p.name[0] not in "_.") == ["app"]
        assert list((work / "app" / "app").iterdir()) == []
        # the job's HOME, its caches and its temp: emptied, never removed
        assert list((work / ".home").iterdir()) == []
        assert list(guest.cache.iterdir()) == [] and list(guest.tmp.iterdir()) == []
        # what the runner keeps for itself
        for kept in ("_tool/node/node", "_actions/actions/checkout/action.yml",
                     "_temp/_runner_file_commands/set_env_1"):
            assert (work / kept).exists(), kept

    def test_a_cache_or_temp_that_is_not_the_runners_own_is_left_alone(self, guest, tmp_path):
        """Only what stands beside the work directory, as the agent lays a
        runner out: never the account's or the machine's."""
        elsewhere = tmp_path / "private" / "var" / "folders"
        elsewhere.mkdir(parents=True)
        (elsewhere / "theirs").write_text("keep")
        result = guest.run("job-completed.sh", TMPDIR=posix(elsewhere) + "/",
                           RUNNER_CACHE_DIR=posix(elsewhere))
        assert result.returncode == 0, result.stdout + result.stderr
        assert (elsewhere / "theirs").read_text() == "keep"
        assert (guest.cache / "pip/wheels/entry").exists() and (guest.tmp / "note.txt").exists()

    def test_a_link_left_by_the_job_is_removed_not_followed(self, guest, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "precious").write_text("keep")
        links = [guest.cache / "linked", guest.work / "app" / "app" / "node_modules",
                 guest.work / ".home" / "linked", guest.tmp / "linked"]
        for link in links:
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError:
                if sys.platform != "win32":
                    raise
                import _winapi
                _winapi.CreateJunction(str(outside), str(link))
        result = guest.run("job-completed.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        assert not any(os.path.lexists(link) for link in links)
        assert (outside / "precious").read_text() == "keep"

    def test_without_a_current_workspace_nothing_is_guessed(self, guest):
        result = guest.run("job-completed.sh", GITHUB_WORKSPACE="")
        assert result.returncode == 0, result.stdout + result.stderr
        assert (guest.work / "lib").exists() and (guest.work / ".home/.gitconfig").exists()
        assert (guest.cache / "pip/wheels/entry").exists() and (guest.tmp / "note.txt").exists()

    def test_a_fault_never_fails_the_job(self, guest):
        result = guest.run("job-completed.sh", RUNNER_WORK_DIR="/nonexistent/work",
                           RUNNER_HOOK_USER_HOME="/nonexistent/home")
        assert result.returncode == 0, result.stdout + result.stderr


# ---- whose code: origin_check in lib.sh, before the disk -------------------

def _msys(path):
    """A Windows path as the bash of Git for Windows puts it in PATH."""
    text = Path(path).as_posix()
    if sys.platform == "win32" and len(text) > 1 and text[1] == ":":
        return "/" + text[0].lower() + text[2:]
    return text


def _run(script, env):
    result = subprocess.run(_command(script, env), env=env,
                            capture_output=True, timeout=120)
    return result.returncode, result.stdout.decode("utf-8") + result.stderr.decode("utf-8")


@needs_node
@pytest.mark.parametrize("case", origin_cases.CASES, ids=lambda c: c["id"])
def test_every_case(guest, tmp_path, case):
    """The same answer and the same words as runner_guard.py, for every case."""
    events = tmp_path / "events"
    events.mkdir()
    env = guest.env()
    for key in ("GITHUB_EVENT_NAME", "GITHUB_EVENT_PATH"):
        env.pop(key)
    env.update({k: posix(v) if k == "GITHUB_EVENT_PATH" else v
                for k, v in origin_cases.hook_env(case, events).items()})
    env["RUNNER_LOG_DIR"] = posix(tmp_path / "logs")
    (tmp_path / "logs").mkdir()
    code, out = _run(HOOKS / "job-started.sh", env)
    assert code == (0 if case["allowed"] else 1), out
    last = origin_cases.read_last(tmp_path / "logs")
    assert last and last["result"] == origin_cases.last_result(case), out
    assert last["version"] >= 1
    for line in case["out"]:
        assert line in out, out
    for line in case["absent"]:
        assert line not in out, out
    assert ("Disk free before the job" in out) == case["allowed"]
    if not case["allowed"]:
        assert not (guest.bin / "df.calls").exists(), "a refused job is not measured"


def _hooks_in_a_runner(tmp_path):
    """The hooks where a create puts them: reg/hooks, beside the runner's
    own software, whose externals/ hold the node it runs JavaScript with."""
    hooks = tmp_path / "reg" / "hooks"
    shutil.copytree(HOOKS, hooks)
    return hooks


def _fake_node(path, body):
    path.parent.mkdir(parents=True)
    path.write_text("#!/bin/bash\n" + body + "\n", newline="\n")
    path.chmod(0o755)


@needs_node
def test_the_runners_own_newest_node_reads_the_event(guest, tmp_path):
    hooks = _hooks_in_a_runner(tmp_path)
    externals = tmp_path / "reg" / "externals"
    _fake_node(externals / "node20" / "bin" / "node", "exit 99")
    _fake_node(externals / "node24" / "bin" / "node", 'exec "' + posix(NODE) + '" "$@"')
    env = guest.env()
    env.pop("RUNNER_HOOK_NODE")
    env["PATH"] = _msys(guest.bin) + ":/usr/bin:/bin"
    code, out = _run(hooks / "job-started.sh", env)
    assert code == 0, out
    assert out.startswith("Origin: push from "), out


def _system_path_without_node(tmp_path):
    """/usr/bin and /bin as the hooks see them, minus any node in them. A
    Linux machine with node installed (a CI runner) would otherwise give the
    hook the very node this test says is absent."""
    dirs = ["/usr/bin", "/bin"]
    if not any(os.path.exists(os.path.join(d, n)) for d in dirs for n in ("node", "nodejs")):
        return ":".join(dirs)
    clean = tmp_path / "system-bin-without-node"
    clean.mkdir()
    for d in dirs:
        for name in os.listdir(d):
            if name in ("node", "nodejs") or (clean / name).exists():
                continue
            os.symlink(os.path.join(d, name), clean / name)
    return str(clean)


def test_no_node_anywhere_lets_the_job_run_and_says_so(guest, tmp_path):
    hooks = _hooks_in_a_runner(tmp_path)
    env = guest.env()
    env.pop("RUNNER_HOOK_NODE", None)
    env["PATH"] = _msys(guest.bin) + ":" + _system_path_without_node(tmp_path)
    code, out = _run(hooks / "job-started.sh", env)
    assert code == 0, out
    assert "::warning title=Runner guard::" in out and "origin not checked" in out
    assert "Disk free before the job" in out


def test_the_version_is_runner_guards():
    """What the agent reports for a macOS runner (runner_guard.js) and what
    it reads from runner_guard.py elsewhere are one number."""
    import re
    lib = (HOOKS / "runner_guard.js").read_text(encoding="utf-8")
    guard = (Path(__file__).parents[2] / "images/linux/unit/runner/runner_guard.py"
             ).read_text(encoding="utf-8")
    ours = re.search(r"^const GUARD_VERSION = (\d+);$", lib, re.M)
    theirs = re.search(r"^GUARD_VERSION = (\d+)$", guard, re.M)
    assert ours and theirs and ours.group(1) == theirs.group(1)


def test_lib_parses_as_bash():
    subprocess.run([BASH, "-n", posix(HOOKS / "lib.sh")], check=True)


def test_the_node_guard_needs_nothing_but_node_and_is_ascii():
    import re
    text = (HOOKS / "runner_guard.js").read_bytes().decode("ascii")
    assert set(re.findall(r'require\("([^"]+)"\)', text)) <= {"fs", "path", "child_process"}


# ---- a refusal ends the job -------------------------------------------------
#
# Under a `ps` that answers from a table, as macOS's does (comm a path, args
# the command line): the hook's own shell is `*`, and each "process" above it
# is a real one, a sleep the test started, so `kill -9` has something to end.

FAKE_PS = r"""#!/bin/bash
here=$(dirname "$0")
field=""; pid=""
while [ $# -gt 0 ]; do
  case "$1" in -o) field=${2%=}; shift 2 ;; -p) pid=$2; shift 2 ;; *) shift ;; esac
done
line=$(awk -v p="$pid" '$1 == p' "$here/ps.table")
[ -n "$line" ] || line=$(awk '$1 == "*"' "$here/ps.table")
case "$field" in
  ppid) echo "$line" | awk '{ print $2 }' ;;
  comm) echo "$line" | awk '{ print $3 }' ;;
  args) echo "$line" | cut -d' ' -f4- ;;
esac
"""


class Sleeper:
    """A real process, in bash's own numbering, and how it ended."""

    def __init__(self, directory, name):
        self.status = directory / f"{name}.status"
        pid = directory / f"{name}.pid"
        self.proc = subprocess.Popen([BASH, "--noprofile", "--norc", "-c",
                                      f'sleep 60 & echo $! > "{posix(pid)}"; wait $!; '
                                      f'echo $? > "{posix(self.status)}"'])
        for _ in range(200):
            if pid.exists() and pid.read_text().strip():
                break
            time.sleep(0.05)
        self.pid = pid.read_text().strip()

    def ended(self):
        self.proc.wait(timeout=30)
        return self.status.read_text().strip()

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()


def _refuse_under(guest, tmp_path, rows):
    (guest.bin / "ps").write_text(FAKE_PS, newline="\n")
    (guest.bin / "ps").chmod(0o755)
    (guest.bin / "ps.table").write_text("\n".join(rows) + "\n", newline="\n")
    events = tmp_path / "events"
    events.mkdir()
    env = guest.env()
    env.update({k: posix(v) if k == "GITHUB_EVENT_PATH" else v for k, v in
                origin_cases.hook_env(origin_cases.by_id("fork-by-outsider"), events).items()})
    env["RUNNER_GUARD_KILL_DELAY"] = "0"
    return _run(HOOKS / "job-started.sh", env)


@needs_node
def test_a_refusal_kills_the_runner_worker_that_started_the_hook(guest, tmp_path):
    worker = Sleeper(tmp_path, "worker")
    try:
        code, out = _refuse_under(guest, tmp_path, [
            f"* {worker.pid} bash /bin/bash -e /reg/hooks/job-started.sh",
            f"{worker.pid} 1 /Users/runner/actions-runner/bin/Runner.Worker "
            "/Users/runner/actions-runner/bin/Runner.Worker spawnclient 3 4"])
        assert code == 1 and origin_cases.REFUSED in out, out
        assert worker.ended() == "137", "Runner.Worker was not killed"
        assert "could not be ended" not in out
    finally:
        worker.stop()


@needs_node
def test_through_the_runners_macos_run_invoker(guest, tmp_path):
    worker, invoker = Sleeper(tmp_path, "worker"), Sleeper(tmp_path, "invoker")
    try:
        _refuse_under(guest, tmp_path, [
            f"* {invoker.pid} bash /bin/bash -e /reg/hooks/job-started.sh",
            f"{invoker.pid} {worker.pid} /reg/externals/node20/bin/node "
            "/reg/externals/node20/bin/node /reg/bin/macos-run-invoker.js /bin/bash",
            f"{worker.pid} 1 /reg/bin/Runner.Worker /reg/bin/Runner.Worker spawnclient 3 4"])
        assert worker.ended() == "137"
        assert invoker.proc.poll() is None, "only Runner.Worker is killed"
    finally:
        worker.stop()
        invoker.stop()


@needs_node
@pytest.mark.parametrize("parent", ["/reg/bin/Runner.Listener", "/usr/bin/python3",
                                    "/reg/bin/Runner.Worker.dll"])
def test_nothing_but_a_runner_worker_parent_is_killed(guest, tmp_path, parent):
    other = Sleeper(tmp_path, "other")
    try:
        code, out = _refuse_under(guest, tmp_path, [
            f"* {other.pid} bash /bin/bash -e /reg/hooks/job-started.sh",
            f"{other.pid} 1 {parent} {parent}"])
        assert code == 1, out
        assert "::warning title=Runner guard::the job could not be ended" in out
        assert other.proc.poll() is None, f"{parent} was killed"
    finally:
        other.stop()
