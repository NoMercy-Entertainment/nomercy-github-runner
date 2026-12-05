"""An idle unit recovers from a job that ended without its completion hook."""
import importlib.util
import os
from pathlib import Path

RUNNER = Path(__file__).parents[2] / "images/linux/unit/runner"


def load(name):
    spec = importlib.util.spec_from_file_location(name, RUNNER / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


idle, cleanup = load("idle_recover"), load("cleanup")


def proc(root, table):
    for pid, (ppid, cmdline, tracked) in table.items():
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "stat").write_text(f"{pid} (x) S {ppid} 0 0")
        (d / "cmdline").write_bytes(cmdline.encode().replace(b" ", b"\0"))
        (d / "environ").write_bytes(b"RUNNER_TRACKING_ID=github_x\0" if tracked else b"A=1\0")
    return root


def unit(tmp_path, worker=None, cleaned=None):
    work, logs = tmp_path / "work", tmp_path / "logs"
    for d in (work / "repo" / "repo", work / "_tool", work / ".home", logs / "diagnostics"):
        d.mkdir(parents=True)
    (work / "repo" / "repo" / "file").write_text("x")
    for path, at in ((logs / "diagnostics" / "Worker_1.log", worker), (logs / ".cleaned", cleaned)):
        if at is not None:
            path.touch()
            os.utime(path, (at, at))
    return {"RUNNER_WORK_DIR": str(work), "RUNNER_LOG_DIR": str(logs),
            "RUNNER_TOOL_SOURCE": str(tmp_path / "none")}, work, logs


def quiet(monkeypatch, calls=None):
    monkeypatch.setattr(cleanup, "docker", lambda *a: (calls.append(a) if calls is not None else None) or "")


def test_nothing_is_touched_while_a_job_runs(tmp_path, monkeypatch):
    quiet(monkeypatch)
    env, work, _ = unit(tmp_path, worker=200, cleaned=100)
    p = proc(tmp_path / "proc", {30: (1, "bin/Runner.Worker spawnclient", True)})
    (work / ".trash-1" / "0-old").mkdir(parents=True)
    assert idle.recover(env, proc=p, cleanup=cleanup) == "busy"
    assert (work / "repo" / "repo" / "file").exists()
    assert not (work / ".trash-1").exists()             # set aside before this job: nobody's


def test_a_unit_cleaned_after_its_last_job_is_left_alone(tmp_path, monkeypatch):
    calls = []
    quiet(monkeypatch, calls)
    env, work, _ = unit(tmp_path, worker=100, cleaned=200)
    p = proc(tmp_path / "proc", {20: (1, "bin/Runner.Listener run", False)})
    assert idle.recover(env, proc=p, cleanup=cleanup) == "clean"
    assert calls == [] and (work / "repo").exists()


def test_every_job_is_followed_by_a_whole_cleanup(tmp_path, monkeypatch):
    """The hook's cleanup ends before its Worker does, and a killed Worker
    ran none: either way the Worker's log is newer than the last cleanup."""
    calls = []
    quiet(monkeypatch, calls)
    env, work, logs = unit(tmp_path, worker=200, cleaned=100)
    p = proc(tmp_path / "proc", {20: (1, "bin/Runner.Listener run", False)})
    # the hook's job environment must not make the idle pass keep that job's workspace
    env["GITHUB_WORKSPACE"] = str(work / "repo" / "repo")
    assert idle.recover(env, proc=p, cleanup=cleanup) == "recovered"
    assert not (work / "repo").exists() and (work / "_tool").exists() and (work / ".home").exists()
    assert ("builder", "prune", "-af") in calls and ("image", "prune", "-af") in calls
    assert not idle.pending(logs)
    calls.clear()
    assert idle.recover(env, proc=p, cleanup=cleanup) == "clean"


def test_a_unit_never_cleaned_is_cleaned(tmp_path, monkeypatch):
    quiet(monkeypatch)
    env, work, logs = unit(tmp_path)
    assert idle.recover(env, proc=proc(tmp_path / "proc", {20: (1, "bin/Runner.Listener run", False)}), cleanup=cleanup) == "recovered"
    assert not (work / "repo").exists() and (logs / ".cleaned").exists()


def test_a_job_that_starts_meanwhile_keeps_its_workspace(tmp_path, monkeypatch):
    quiet(monkeypatch)
    env, work, logs = unit(tmp_path, worker=200, cleaned=100)
    states = iter([False, False, True])
    monkeypatch.setattr(idle, "job_running", lambda proc: next(states, True))
    (work / "a-first").mkdir()
    assert idle.recover(env, proc=proc(tmp_path / "proc", {20: (1, "bin/Runner.Listener run", False)}), cleanup=cleanup) == "busy"
    assert (work / "repo" / "repo" / "file").exists()
    assert idle.pending(logs)


def test_a_running_job_short_of_room_loses_only_unused_build_cache(tmp_path, monkeypatch):
    calls = []
    quiet(monkeypatch, calls)
    env, work, logs = unit(tmp_path, worker=200, cleaned=100)
    low, plenty = (lambda p: 5 * 1000 ** 3), (lambda p: 50 * 1000 ** 3)
    assert idle.relieve(work, logs, env, cleanup, free_bytes=plenty, now=1000) is False
    assert idle.relieve(work, logs, env, cleanup, free_bytes=low, now=1000) is True
    assert calls == [("builder", "prune", "-af")]
    assert (work / "repo" / "repo" / "file").exists()
    assert idle.relieve(work, logs, env, cleanup, free_bytes=low, now=1300) is False   # ten minutes apart
    assert idle.relieve(work, logs, env, cleanup, free_bytes=low, now=1700) is True
    assert len(calls) == 2


def forgejo(monkeypatch, calls, running=""):
    def docker(*a):
        calls.append(a)
        return running if a == ("ps", "-q") else ""
    monkeypatch.setattr(cleanup, "docker", docker)


ENGINE = [("builder", "prune", "-af"), ("builder", "prune", "-af"),
          ("image", "prune", "-af"), ("volume", "prune", "-af")]


def test_an_idle_forgejo_unit_is_emptied_after_each_job(tmp_path, monkeypatch):
    calls = []
    forgejo(monkeypatch, calls)
    env, work, logs = unit(tmp_path)
    old, new = work / "0a", work / "0b"
    now = 100000
    for d, at in ((old, now - 400), (new, now - 60), (work / "repo" / "repo", now - 400)):
        d.mkdir(exist_ok=True)
        (d / "f").write_text("x")
        for p in (d / "f", *( [d / "file"] if (d / "file").exists() else []), d, d.parent if d.name == "repo" else d):
            os.utime(p, (at, at))
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=now) == "maintained"
    assert calls == [("ps", "-q"), *ENGINE]
    assert not old.exists() and not (work / "repo").exists() and new.exists() and (work / ".home").exists()
    calls.clear()
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=now + 300) == "clean"      # the engine is left alone,
    assert calls == [("ps", "-q")] and not new.exists()                        # the directory has aged
    forgejo(monkeypatch, calls, running="abc")
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=now + 400, free_bytes=lambda p: 50 * 1000 ** 3) == "busy"
    forgejo(monkeypatch, calls)
    calls.clear()
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=now + 500) == "maintained"   # a job ran since
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=now + 600) == "clean"
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=now + 600 + 3700) == "maintained"   # hourly at the least


def test_a_forgejo_unit_with_a_job_container_is_left_alone(tmp_path, monkeypatch):
    calls = []
    forgejo(monkeypatch, calls, running="abc123")
    env, work, _ = unit(tmp_path)
    plenty, low = (lambda p: 50 * 1000 ** 3), (lambda p: 5 * 1000 ** 3)
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=5000, free_bytes=plenty) == "busy"
    assert calls == [("ps", "-q")] and (work / "repo" / "repo" / "file").exists()
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=5000, free_bytes=low) == "busy"
    assert calls[-1] == ("builder", "prune", "-af")


def test_a_forgejo_unit_without_an_engine_is_left_alone(tmp_path, monkeypatch):
    def docker(*a):
        raise OSError("no engine")
    monkeypatch.setattr(cleanup, "docker", docker)
    env, work, _ = unit(tmp_path)
    assert idle.maintain(env, cleanup=cleanup, keep=lambda e, l: [], now=5000) == "busy"
    assert (work / "repo").exists()


def test_forgejo_job_images_are_pinned_before_anything_unused_goes(tmp_path, monkeypatch):
    calls, order = [], []
    forgejo(monkeypatch, calls)
    env, work, logs = unit(tmp_path)
    def keep(e, l):
        order.append(len(calls))
        return []
    assert idle.maintain(env, cleanup=cleanup, keep=keep, now=100000) == "maintained"
    assert order == [1] and calls.index(("image", "prune", "-af")) > 0


def test_with_a_job_image_missing_no_image_is_removed_and_it_is_fetched(tmp_path, monkeypatch):
    calls, started = [], []
    forgejo(monkeypatch, calls)
    env, work, logs = unit(tmp_path)
    class Images:
        wanted = staticmethod(lambda runner: ["reg/base:1", "reg/jammy:1"])
        sync = staticmethod(lambda refs: ["reg/base:1"])
    keep = lambda e, l: idle.keep_job_images(e, l, images=Images, start=lambda script, log: started.append(log))
    assert idle.maintain(env, cleanup=cleanup, keep=keep, now=100000) == "maintained"
    assert ("image", "prune", "-af") not in calls and ("builder", "prune", "-af") in calls
    assert started == [logs / "job-images.log"]
    def broken(e, l):
        raise OSError("engine")
    calls.clear()
    assert idle.maintain(env, cleanup=cleanup, keep=broken, now=200000) == "maintained"
    assert ("image", "prune", "-af") not in calls
