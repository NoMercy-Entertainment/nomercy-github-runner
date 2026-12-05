"""Cleanup operates only on old owned files between jobs, and is bounded."""
import importlib.util
import os
from pathlib import Path
import time

import pytest


SCRIPT = Path(__file__).parents[2] / "images/linux/unit/runner/cleanup.py"
spec = importlib.util.spec_from_file_location("unit_cleanup", SCRIPT)
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


def old(path, now=1000000):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("important data")
    os.utime(path, (now - 1000, now - 1000))
    return path


def test_cleanup_preserves_current_recent_and_foreign_trees(tmp_path):
    root = tmp_path / "work"
    outdated = old(root / "old" / "artifact")
    current = old(root / "current" / "source")
    recent = old(root / "recent" / "file", now=1001000)
    foreign = old(tmp_path / "other-runner" / "artifact")
    for directory in (outdated.parent, current.parent, recent.parent):
        os.utime(directory, (999000, 999000))
    cleanup.remove_old(root, 100, [current.parent], now=1000000)
    assert not outdated.exists()
    assert current.exists() and recent.exists() and foreign.exists()


def test_cleanup_does_not_traverse_links(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    foreign = old(tmp_path / "other-runner" / "artifact")
    try:
        (root / "link").symlink_to(foreign.parent, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    cleanup.remove_old(root, 100, now=1000000)
    assert foreign.exists() and (root / "link").is_symlink()


def test_old_tree_with_links_inside_is_removed_without_following_them(tmp_path):
    # Every node_modules has links; a tree that holds one is still an old tree.
    root = tmp_path / "work"
    foreign = old(tmp_path / "other-runner" / "artifact")
    kept = old(root / "repo" / "node_modules" / "pkg" / "index.js")
    bin_dir = root / "repo" / "node_modules" / ".bin"
    bin_dir.mkdir()
    try:
        (bin_dir / "pkg").symlink_to(kept)
        (bin_dir / "outside").symlink_to(foreign.parent, target_is_directory=True)
        (bin_dir / "dangling").symlink_to(tmp_path / "gone")
    except OSError:
        pytest.skip("symlink creation unavailable")
    cleanup.remove_old(root, 0, now=time.time() + 1)
    assert not (root / "repo").exists()
    assert foreign.exists()


def fake_proc(root, table):
    """table: pid -> (ppid, cmdline, tracked)"""
    for pid, (ppid, cmdline, tracked) in table.items():
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "stat").write_text(f"{pid} (a b) c) S {ppid} 0 0")
        (d / "cmdline").write_bytes(cmdline.encode().replace(b" ", b"\0"))
        (d / "environ").write_bytes(
            b"PATH=/bin\0" + (b"RUNNER_TRACKING_ID=github_x\0" if tracked else b""))
    (root / "self").mkdir()
    return root


def test_only_what_no_running_job_owns_is_left_over(tmp_path):
    proc = fake_proc(tmp_path / "proc", {
        1: (0, "bash /runner/run", False),
        10: (1, "dockerd", False),
        20: (1, "bin/Runner.Listener run", False),
        30: (20, "bin/Runner.Worker spawnclient", True),
        31: (30, "bash step.sh", True),
        32: (31, "docker buildx build .", True),       # the running job's build
        40: (1, "docker buildx build --file old", True),  # its Worker was killed
        41: (40, "docker-buildx buildx build", True),
        50: (1, "containerd-shim", False),
    })
    assert cleanup.leftover_job_processes(proc) == [40, 41]


def test_leftovers_are_asked_then_killed(tmp_path):
    import signal
    KILL = getattr(signal, "SIGKILL", 9)
    proc = fake_proc(tmp_path / "proc", {40: (1, "docker buildx build", True),
                                         41: (1, "stubborn", True)})
    sent = []
    def kill(pid, sig):
        sent.append((pid, sig))
        if pid == 40 or sig == KILL:
            import shutil
            shutil.rmtree(proc / str(pid))
    assert cleanup.end_leftover_job_processes(proc, kill=kill, wait=1) == []
    assert sent == [(40, signal.SIGTERM), (41, signal.SIGTERM), (41, KILL)]


ENGINE = [("builder", "prune", "-af"), ("builder", "prune", "-af"),
          ("image", "prune", "-af"), ("volume", "prune", "-af")]


def unit(tmp_path):
    """A unit after jobs: two workspaces, tools and packages a job fetched."""
    work, image, root = tmp_path / "work", tmp_path / "image-tools", tmp_path / "root"
    for path in (work / "current" / "current" / "file", work / "previous" / "previous" / "file",
                 work / "_actions" / "actions" / "checkout" / "v4",
                 work / "_temp" / "event.json", work / ".unit-tmp" / "left",
                 work / "_tool" / "node" / "24.1.0" / "x64" / "bin",
                 work / "_tool" / "node" / "18.0.0" / "x64" / "bin",
                 work / "_tool" / "ndk" / "r29" / "x64" / "big",
                 work / ".home" / ".rustup" / "toolchains" / "stable" / "rustc",
                 work / ".home" / ".rustup" / "toolchains" / "nightly" / "rustc",
                 work / ".home" / ".cargo" / "bin" / "cargo",
                 work / ".home" / ".cargo" / "registry" / "crate",
                 work / ".home" / ".local" / "share" / "NuGet" / "pkg",
                 work / ".home" / ".gitconfig",
                 image / "node" / "24.1.0" / "x64" / "bin", image / "node" / "24.1.0" / "x64.complete",
                 image / "go" / "1.23.12" / "x64" / "bin", image / "go" / "1.23.12" / "x64.complete",
                 root / ".rustup" / "toolchains" / "stable" / "rustc", root / ".cargo" / "bin" / "cargo"):
        old(path)
    env = {"RUNNER_WORK_DIR": str(work), "RUNNER_LOG_DIR": str(tmp_path / "logs"),
           "RUNNER_TOOL_SOURCE": str(image), "RUNNER_HOME_SOURCE": str(root)}
    return env, work


def names(path):
    return sorted(p.name for p in path.iterdir())


def test_an_idle_unit_goes_back_to_what_a_new_one_has(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cleanup, "docker", lambda *a: calls.append(a) or "")
    env, work = unit(tmp_path)
    assert cleanup.cleanup(env) is True
    assert names(work) == [".home", ".unit-tmp", "_temp", "_tool"]
    assert names(work / "_temp") == [] and names(work / ".unit-tmp") == []
    assert names(work / "_tool") == ["go", "node"]
    assert names(work / "_tool" / "node") == ["24.1.0"] and names(work / "_tool" / "go") == ["1.23.12"]
    assert names(work / ".home") == [".cargo", ".rustup"]
    assert names(work / ".home" / ".rustup" / "toolchains") == ["stable"]
    assert names(work / ".home" / ".cargo") == ["bin"]
    assert calls == [("ps", "-aq"), ("ps", "-q"), *ENGINE]
    assert (tmp_path / "logs" / ".cleaned").exists()


def test_two_units_with_different_histories_end_the_same(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "docker", lambda *a: "")
    trees = []
    for name in ("a", "b"):
        env, work = unit(tmp_path / name)
        if name == "b":
            old(work / "another-repo" / "another-repo" / "f")
            old(work / "_tool" / "emsdk" / "6.0.10" / "x64" / "f")
            old(work / ".home" / ".m2" / "repository" / "jar")
        cleanup.cleanup(env)
        trees.append(sorted(str(p.relative_to(work)) for p in work.rglob("*")))
    assert trees[0] == trees[1]


def test_the_completion_hook_keeps_what_its_own_job_still_uses(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cleanup, "docker", lambda *a: calls.append(a) or "")
    env, work = unit(tmp_path)
    env["GITHUB_WORKSPACE"] = str(work / "current" / "current")
    assert cleanup.cleanup(env) is True
    assert (work / "current" / "current" / "file").exists() and (work / "_actions").exists()
    assert not (work / "previous").exists()
    assert names(work / "_tool" / "node") == ["24.1.0"] and names(work / ".home") == [".cargo", ".rustup"]
    assert ("ps", "-aq") not in calls and ("rm", "-f", "-v") not in [c[:3] for c in calls]


def test_an_idle_github_unit_loses_the_containers_a_killed_job_left(tmp_path, monkeypatch):
    calls = []
    def docker(*a):
        calls.append(a)
        return "aaa\nbbb" if a == ("ps", "-aq") else ""
    monkeypatch.setattr(cleanup, "docker", docker)
    env, work = unit(tmp_path)
    cleanup.cleanup(env)
    assert ("rm", "-f", "-v", "aaa", "bbb") in calls
    calls.clear()
    cleanup.cleanup({**env, "RUNNER_KIND": "forgejo"})       # its stopped container pins the job images
    assert ("ps", "-aq") not in calls


def test_live_nested_container_preserves_files_but_prunes_unused_engine_data(tmp_path, monkeypatch):
    calls = []
    def docker(*args):
        calls.append(args)
        return "container-still-running" if args == ("ps", "-q") else ""
    monkeypatch.setattr(cleanup, "docker", docker)
    env, work = unit(tmp_path)
    env["GITHUB_WORKSPACE"] = str(work / "current" / "current")
    cleanup.cleanup(env)
    assert (work / "previous" / "previous" / "file").exists() and (work / ".home" / ".gitconfig").exists()
    assert calls[1:] == ENGINE


def test_scopes_and_the_switch_are_respected(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cleanup, "docker", lambda *a: calls.append(a) or "")
    env, work = unit(tmp_path)
    cleanup.cleanup({**env, "RUNNER_CLEANUP_SCOPES": "workspace,engine-build-cache",
                     "GITHUB_WORKSPACE": str(work / "current" / "current")})
    assert not (work / "previous").exists() and (work / "_tool" / "ndk").exists()
    assert (work / ".home" / ".gitconfig").exists() and (work / "_temp" / "event.json").exists()
    assert calls == [("ps", "-q"), ("builder", "prune", "-af"), ("builder", "prune", "-af")]
    calls.clear()
    assert cleanup.cleanup({**env, "RUNNER_CLEANUP_ENABLED": "0"}) is None
    assert calls == []


def test_a_job_that_begins_meanwhile_stops_the_idle_cleanup(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cleanup, "docker", lambda *a: calls.append(a) or "")
    env, work = unit(tmp_path)
    asked = []
    def busy():
        asked.append(1)
        return len(asked) > 1
    assert cleanup.cleanup(env, busy=busy) is False
    assert not list(work.glob(".trash-*"))
    assert (work / ".home" / ".gitconfig").exists()          # not reached
    assert ("builder", "prune", "-af") not in calls
    assert not (tmp_path / "logs" / ".cleaned").exists()


def test_a_unit_without_an_image_tool_cache_keeps_its_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "docker", lambda *a: "")
    env, work = unit(tmp_path)
    env["RUNNER_TOOL_SOURCE"] = str(tmp_path / "absent")
    cleanup.cleanup(env)
    assert (work / "_tool" / "ndk" / "r29").exists()


def test_a_failing_engine_call_does_not_cost_the_rest(tmp_path, monkeypatch):
    import subprocess
    def docker(*args):
        if args[0] == "builder":
            raise subprocess.TimeoutExpired("docker", 120)
        return ""
    monkeypatch.setattr(cleanup, "docker", docker)
    env, work = unit(tmp_path)
    assert cleanup.cleanup(env) is True
    assert not (work / "previous").exists()


def test_trash_a_cut_short_cleanup_left_is_removed_by_the_next(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "docker", lambda *a: "")
    env, work = unit(tmp_path)
    old(work / ".trash-1" / "0-repo" / "file")
    cleanup.cleanup({**env, "RUNNER_CLEANUP_SCOPES": "diagnostics"})
    assert not list(work.glob(".trash-*"))


def test_a_tool_version_a_job_installed_into_is_replaced_by_the_images(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "docker", lambda *a: "")
    env, work = unit(tmp_path)
    image = tmp_path / "image-tools"
    for root in (image, work / "_tool"):
        old(root / "Python" / "3.12.16" / "x64" / "lib" / "python3.12" / "site-packages" / "pip" / "x")
        old(root / "Python" / "3.12.16" / "x64" / "bin" / "python")
        old(root / "Python" / "3.12.16" / "x64.complete")
        old(root / "Python" / "3.13.1" / "x64" / "bin" / "python")
        old(root / "Python" / "3.13.1" / "x64.complete")
    mine = work / "_tool" / "Python" / "3.12.16" / "x64"
    old(mine / "lib" / "python3.12" / "site-packages" / "requests" / "x")
    old(mine / "bin" / "poetry")
    untouched = work / "_tool" / "Python" / "3.13.1" / "x64" / "bin" / "python"
    stamp = untouched.stat().st_ino
    cleanup.cleanup(env)
    assert names(mine / "lib" / "python3.12" / "site-packages") == ["pip"]
    assert names(mine / "bin") == ["python"]
    assert untouched.stat().st_ino == stamp                  # an unchanged version is not copied again


def test_a_changed_or_incomplete_rust_toolchain_is_replaced_by_the_images(tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "docker", lambda *a: "")
    env, work = unit(tmp_path)
    root = tmp_path / "root"
    old(root / ".rustup" / "toolchains" / "stable" / "share" / "man" / "rustc.1")
    old(work / ".home" / ".rustup" / "toolchains" / "stable" / "lib" / "rustlib" / "wasm32" / "x")
    mine = work / ".home" / ".rustup" / "toolchains" / "stable"
    cleanup.cleanup(env)
    assert (mine / "share" / "man" / "rustc.1").exists() and not (mine / "lib").exists()
    assert (mine / "rustc").exists()
    inode = (mine / "rustc").stat().st_ino
    cleanup.cleanup(env)
    assert (mine / "rustc").stat().st_ino == inode          # whole: not copied again
