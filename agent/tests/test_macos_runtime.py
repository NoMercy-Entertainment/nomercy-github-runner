"""The macOS appliance runtime, against a guest that behaves like macOS.

What is particular to it, beyond the contract the suite already holds it to:
the vocabulary (CON-7 - a guest is never called a container), the two
recorded appliance failures it exists to absorb (the boot loop after a hard
stop, and a full root disk that reads as "offline"), a launchd job per
instance whose environment file only its user can read, and the fifth point
of design 10.6 - an instance says what template it was made from.
"""
import json
import os
import plistlib
import posixpath
import re

import pytest

from agent import naming
from agent.runtimes import macos_appliance
from agent.runtimes.macos_appliance import (KEPT_ON_RECREATE,
                                            MacApplianceRuntime,
                                            MacRegistrar)

from .fake_docker import Crash
from .fake_macos import TEMPLATE, TOOLS, FakeMac

RID = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
OTHER = "550e8400-e29b-41d4-a716-446655440000"
SECRET = "ghp_this-is-a-token-value-0123456789"
SPEC = {"image": TEMPLATE, "env": {"SOME_TOKEN": SECRET}}
PLAN = {"url": "https://git.nomercy.tv", "token": "AAAAREGISTRATIONTOKEN0123",
        "name": "mac-1", "labels": "macos:host"}


@pytest.fixture
def guest():
    return FakeMac()


@pytest.fixture
def runtime(guest):
    return MacApplianceRuntime(run=guest, fs=guest,
                               appliance=guest.appliance, tools=TOOLS)


@pytest.fixture
def registrar(guest):
    return MacRegistrar(run=guest, fs=guest)


def test_unknown_launchd_state_is_not_proof_of_quiescence(runtime, guest):
    runtime.create(RID, SPEC)
    guest.jobs[runtime.label(RID)].update(state="mystery", pid=None)
    assert runtime.status(RID)["running"] is None
    assert runtime.instances()[0]["state"] == "unknown"

def test_owned_guest_never_reads_or_accepts_legacy_adoption(guest, monkeypatch):
    runtime = MacApplianceRuntime(run=guest, fs=guest, tools=TOOLS,
                                  allow_adoption=False)

    def unexpected_read(path):
        raise AssertionError("owned appliance must not read legacy adoption markers")

    monkeypatch.setattr(guest, "read_text", unexpected_read)
    assert runtime.adopted(RID) is None
    assert runtime._target(RID).endswith(runtime.label(RID))
    with pytest.raises(ValueError, match="legacy adoption"):
        runtime.create(RID, {"adopt": {"label": "legacy"}})


def test_offline_registered_preparation_never_starts_listener(runtime, guest):
    paths = runtime.paths(RID)
    guest.makedirs(paths["reg"])
    credential = paths["reg"] + "/.runner"
    guest.write_text(credential, '{"id": "original-registration"}')
    runtime.create(RID, SPEC, start=False)
    assert guest.read_text(credential) == '{"id": "original-registration"}'
    assert not launchctl(guest, "enable")
    assert not launchctl(guest, "bootstrap")
    assert not launchctl(guest, "kickstart")
    assert launchctl(guest, "disable")
    runtime.start(RID)
    assert runtime.status(RID)["running"] is True


def test_offline_preparation_refuses_existing_listener_before_writes(runtime, guest):
    runtime.create(RID, SPEC)
    before = guest.read_text(runtime.paths(RID)["plist"])
    with pytest.raises(RuntimeError, match="loaded launchd"):
        runtime.create(RID, dict(SPEC, env={"changed": "yes"}), start=False)
    assert guest.read_text(runtime.paths(RID)["plist"]) == before
    assert runtime.status(RID)["running"] is True


def launchctl(guest, verb=None):
    return [c for c in guest.calls
            if c[0] == TOOLS["launchctl"] and (verb is None or c[1] == verb)]


def test_runner_profiles_do_not_share_dotnet_or_package_caches(runtime):
    runtime._tools["runner_user"] = "user"
    envs = [plistlib.loads(runtime._plist(rid, SPEC, runtime.paths(rid)).encode())["EnvironmentVariables"]
            for rid in (RID, OTHER)]
    for rid, env in zip((RID, OTHER), envs):
        paths = runtime.paths(rid)
        assert env["HOME"] == posixpath.join(paths["work"], ".home")
        assert env['GITHUB_ACTIONS_RUNNER_CHANNEL_TIMEOUT'] == '300'
        for key in ("CARGO_HOME", "DOTNET_CLI_HOME", "NUGET_PACKAGES", "NUGET_SCRATCH",
                    "NPM_CONFIG_CACHE", "GOCACHE", "XDG_DATA_HOME",
                    "RUNNER_TOOL_CACHE", "AGENT_TOOLSDIRECTORY"):
            assert posixpath.commonpath([env[key], paths["cache"]]) == paths["cache"]
        assert env["RUSTUP_HOME"] == "/Users/user/.rustup"
        assert env["ANDROID_HOME"] == "/Users/user/Library/Android/sdk"
    assert envs[0]["DOTNET_CLI_HOME"] != envs[1]["DOTNET_CLI_HOME"]


def test_every_runner_gets_the_tool_path(runtime):
    """launchd starts a job with /usr/bin:/bin:/usr/sbin:/sbin only. Node,
    PHP, the Rust proxies, adb and every Homebrew tool live in /usr/local, so
    a Forgejo macOS job found none of them (2026-10-27); GitHub's start script
    happened to add /usr/local/bin itself. The PATH belongs to the unit, for
    both forges."""
    runtime._tools["runner_user"] = "user"
    for spec in (SPEC, dict(SPEC, provider="forgejo")):
        p = runtime.paths(RID)
        env = plistlib.loads(runtime._plist(RID, spec, p).encode())["EnvironmentVariables"]
        parts = env["PATH"].split(":")
        for wanted in ("/usr/local/bin", "/usr/local/sbin", "/usr/bin", "/bin",
                       "/usr/sbin", "/sbin",
                       "/Users/user/Library/Android/sdk/platform-tools",
                       "/Users/user/Library/Android/sdk/cmdline-tools/latest/bin",
                       posixpath.join(env["CARGO_HOME"], "bin"),
                       posixpath.join(env["GOPATH"], "bin"),
                       posixpath.join(env["DOTNET_CLI_HOME"], ".dotnet", "tools")):
            assert wanted in parts, wanted
        assert parts.index("/usr/local/bin") < parts.index("/usr/bin")


def test_create_makes_the_job_home_and_the_tool_cache(runtime, guest):
    """HOME lives under work, which a recreate discards, and nothing made it
    again: adb failed on its .android on the first job after a recreate
    (2026-10-27)."""
    runtime.create(RID, SPEC, start=False)
    p = runtime.paths(RID)
    assert guest.exists(posixpath.join(p["work"], ".home"))
    assert guest.exists(posixpath.join(p["cache"], "toolcache"))


def test_both_tool_cache_variables_name_one_path(runtime):
    """setup.sh installs where AGENT_TOOLSDIRECTORY points and setup-python
    looks where RUNNER_TOOL_CACHE points: two paths and a version installed
    by one job is never found by the next."""
    runtime._tools["runner_user"] = "user"
    p = runtime.paths(RID)
    env = plistlib.loads(runtime._plist(RID, SPEC, p).encode())["EnvironmentVariables"]
    assert env["RUNNER_TOOL_CACHE"] == env["AGENT_TOOLSDIRECTORY"] == posixpath.join(p["cache"], "toolcache")


def test_a_named_tool_cache_is_the_one_jobs_get_and_create_makes(guest):
    """The python-versions packages python.org has no installer for are
    built for /Users/runner/hostedtoolcache and abort in dyld anywhere else
    (3.10.22, 2026-10-27). A guest holding one runner names that path."""
    hosted = "/Users/runner/hostedtoolcache"
    runtime = MacApplianceRuntime(run=guest, fs=guest, appliance=guest.appliance,
                                  tools=dict(TOOLS, toolcache=hosted, runner_user="user"))
    p = runtime.paths(RID)
    env = plistlib.loads(runtime._plist(RID, SPEC, p).encode())["EnvironmentVariables"]
    assert env["RUNNER_TOOL_CACHE"] == env["AGENT_TOOLSDIRECTORY"] == hosted
    runtime.create(RID, SPEC, start=False)
    assert guest.exists(hosted)


def test_a_spec_path_is_kept(runtime):
    runtime._tools["runner_user"] = "user"
    spec = dict(SPEC, env={"PATH": "/opt/x/bin:/usr/bin:/bin"})
    env = plistlib.loads(runtime._plist(RID, spec, runtime.paths(RID)).encode())["EnvironmentVariables"]
    assert env["PATH"] == "/opt/x/bin:/usr/bin:/bin"


class TestTheVocabulary:
    """CON-7: a VM or QEMU guest is never called a container. The one
    exception is the capability key `job_containers`, which is the protocol's
    name for whether *jobs* may run images - here, that they may not."""

    def test_the_module_never_calls_anything_a_container(self):
        source = open(macos_appliance.__file__, encoding="utf-8").read()
        found = [m.group(0) for m in re.finditer(r"(?i)\w*container\w*",
                                                  source)]
        assert found == ["job_containers"]

    def test_nor_says_docker(self):
        source = open(macos_appliance.__file__, encoding="utf-8").read()
        assert "docker" not in source.lower()

    def test_its_areas_are_namings_minus_the_engine(self):
        assert macos_appliance.AREAS == tuple(
            a for a, path in naming.names(RID, "macos").items() if path)


class TestTheAppliance:
    def test_a_hard_stop_is_recovered_by_clearing_the_leftover(self, runtime,
                                                               guest):
        """The recorded restart loop: after a hard stop the next boot loops
        until /var/tmp/opencore-image-ng.sh-* is removed. Start does it."""
        runtime.create(RID, SPEC)
        guest.appliance.hard_stop()
        runtime.start(RID)
        assert guest.appliance.power == "running"
        assert guest.appliance.leftovers == []

    def test_create_boots_a_guest_that_is_down(self, runtime, guest):
        guest.appliance.hard_stop()
        runtime.create(RID, SPEC)
        assert guest.appliance.boots == 1
        assert runtime.status(RID)["running"] is True

    def test_an_unknown_power_state_is_not_booted_blind(self, runtime,
                                                        guest):
        guest.appliance.power = "unknown"
        with pytest.raises(RuntimeError, match="unknown"):
            runtime.start(RID)
        assert guest.appliance.boots == 0

    def test_inside_the_guest_there_is_nothing_to_boot(self, guest):
        """With no hypervisor side attached, the agent answering is the proof
        the guest is up."""
        rt = MacApplianceRuntime(run=guest, fs=guest, tools=TOOLS)
        rt.create(RID, SPEC)
        assert rt.status(RID)["running"] is True

    def test_telemetry_reports_the_volume_the_runner_lives_on(self, runtime,
                                                              guest):
        """The other recorded failure: a full disk reads as the runner being
        offline while the hypervisor side looks fine. The disk that fills is
        the Data volume holding the runner's tree - `/` on APFS is the
        sealed system volume, whose figures say nothing about it."""
        runtime.create(RID, SPEC)
        guest.volume = (274 * 10 ** 9, 270 * 10 ** 9)
        t = runtime.telemetry(RID)
        assert t["storage_volume_total_bytes"] == 274 * 10 ** 9
        assert t["storage_volume_used_bytes"] == 270 * 10 ** 9
        assert guest.volume_reads == [runtime.paths(RID)["root"]]
        assert "root_disk_total_bytes" not in t

    def test_telemetry_reports_the_guests_cores_and_memory_in_one_call(
            self, runtime, guest):
        """No limit binds an appliance runner, so the guest itself is what
        its CPU and memory are shares of."""
        runtime.create(RID, SPEC)
        guest.calls.clear()
        t = runtime.telemetry(RID)
        assert t["host_cores"] == 6
        assert t["host_mem_bytes"] == 16 * 1024 ** 3
        assert len([c for c in guest.calls if c[0] == "/usr/sbin/sysctl"]) == 1

    @pytest.mark.parametrize("missing", ["hw.logicalcpu", "hw.memsize"])
    def test_one_figure_sysctl_cannot_read_does_not_lose_the_other(
            self, runtime, guest, missing):
        """sysctl answers the names it knows and fails the call for one it
        does not; the one it did answer is still the guest's."""
        runtime.create(RID, SPEC)
        del guest.sysctl[missing]
        t = runtime.telemetry(RID)
        assert (t["host_cores"] is None) == (missing == "hw.logicalcpu")
        assert (t["host_mem_bytes"] is None) == (missing == "hw.memsize")
        if missing == "hw.memsize":
            assert t["host_cores"] == 6
        else:
            assert t["host_mem_bytes"] == 16 * 1024 ** 3

    def test_a_guest_that_does_not_say_its_size_is_unknown(self, runtime,
                                                           guest):
        runtime.create(RID, SPEC)
        guest.sysctl = None
        guest.volume = None
        t = runtime.telemetry(RID)
        assert t["host_cores"] is None and t["host_mem_bytes"] is None
        assert t["storage_volume_total_bytes"] is None

    def test_telemetry_reports_the_instances_processes(self, runtime):
        runtime.create(RID, SPEC)
        t = runtime.telemetry(RID)
        assert t["cpu_percent"] == 2.5
        assert t["mem_used_bytes"] == 102400 * 1024

    def test_telemetry_reads_the_guest_in_parallel(self, guest):
        """Every guest call is its own SSH login; under load each took 3.4 s,
        six in a row took 20 s, and the heartbeat dropped every reading as
        stale, so both macOS cards showed CPU and memory unknown
        (2026-10-27). The reads do not depend on each other."""
        import threading
        import time as clock
        rt = MacApplianceRuntime(run=guest, fs=guest, appliance=guest.appliance,
                                 tools=TOOLS)
        rt.create(RID, SPEC)
        inner_call, inner_usage = guest.__call__, guest.disk_usage
        lock, active, peak = threading.Lock(), [0], [0]

        def slow(fn):
            def wrapped(*args, **kwargs):
                with lock:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                clock.sleep(0.2)
                try:
                    return fn(*args, **kwargs)
                finally:
                    with lock:
                        active[0] -= 1
            return wrapped

        rt._run = slow(inner_call)
        rt._fs = type("SlowFs", (), {"disk_usage": staticmethod(slow(inner_usage)),
                                     "__getattr__": lambda self, name: getattr(guest, name)})()
        started = clock.monotonic()
        t = rt.telemetry(RID)
        elapsed = clock.monotonic() - started
        assert t["cpu_percent"] == 2.5 and t["host_cores"] == 6
        assert t["storage_volume_total_bytes"] == 274 * 10 ** 9
        assert peak[0] >= 3
        assert elapsed < 0.6, elapsed

    def test_a_stopped_instance_has_no_process_figures(self, runtime):
        runtime.create(RID, SPEC)
        runtime.stop(RID)
        t = runtime.telemetry(RID)
        assert t["cpu_percent"] is None and t["mem_used_bytes"] is None


class TestTheLaunchdJob:
    def test_one_job_per_instance_named_from_its_runner_id(self, runtime,
                                                           guest):
        runtime.create(RID, SPEC)
        runtime.create(OTHER, SPEC)
        assert sorted(guest.jobs) == sorted([
            f"com.nomercy.rnr-{RID}", f"com.nomercy.rnr-{OTHER}"])

    def test_the_job_runs_the_templates_entry_point_in_its_own_tree(
            self, runtime, guest):
        runtime.create(RID, SPEC)
        p = runtime.paths(RID)
        job = plistlib.loads(guest.read_text(p["plist"]).encode())
        assert job["ProgramArguments"] == [p["reg"] + "/run"]
        assert job["WorkingDirectory"] == p["work"]
        assert job["EnvironmentVariables"]["TMPDIR"] == p["tmp"] + "/"
        assert job["EnvironmentVariables"]["RUNNER_CACHE_DIR"] == p["cache"]
        assert job["ExitTimeOut"] == 60

    def test_the_job_file_is_readable_by_its_user_alone(self, runtime, guest):
        """It carries the environment, and an environment can carry a
        token."""
        runtime.create(RID, SPEC)
        assert guest.modes[runtime.paths(RID)["plist"]] == 0o600

    def test_the_tree_is_private_to_its_user(self, runtime, guest):
        runtime.create(RID, SPEC)
        assert guest.modes[runtime.paths(RID)["root"]] == 0o700

    def test_no_environment_value_is_ever_on_a_command_line(self, runtime,
                                                           guest):
        runtime.create(RID, SPEC)
        runtime.restart(RID)
        assert not any(SECRET in " ".join(c) for c in guest.calls)

    def test_stop_unloads_so_launchd_does_not_restart_it(self, runtime,
                                                         guest):
        runtime.create(RID, SPEC)
        runtime.stop(RID)
        assert f"com.nomercy.rnr-{RID}" not in guest.jobs
        s = runtime.status(RID)
        assert (s["exists"], s["running"]) == (True, False)

    def test_start_after_stop_loads_it_again(self, runtime):
        runtime.create(RID, SPEC)
        runtime.stop(RID)
        runtime.start(RID)
        assert runtime.status(RID)["running"] is True

    def test_stopping_twice_is_fine(self, runtime):
        runtime.create(RID, SPEC)
        runtime.stop(RID)
        runtime.stop(RID)

    def test_restart_kills_and_starts_in_one_step(self, runtime, guest):
        runtime.create(RID, SPEC)
        before = guest.jobs[f"com.nomercy.rnr-{RID}"]["pid"]
        runtime.restart(RID)
        assert guest.jobs[f"com.nomercy.rnr-{RID}"]["pid"] != before
        assert ["-k"] == [a for a in launchctl(guest, "kickstart")[-1]
                          if a == "-k"]


class TestCreate:
    def test_an_unknown_template_is_refused_before_anything_is_made(
            self, runtime, guest):
        with pytest.raises(RuntimeError, match="no runner template"):
            runtime.create(RID, {"image": "nope"})
        assert guest.jobs == {}
        assert not guest.exists(runtime.paths(RID)["root"])

    def test_creating_twice_adopts(self, runtime, guest):
        runtime.create(RID, SPEC)
        runtime.create(RID, SPEC)
        assert len(launchctl(guest, "bootstrap")) == 1
        assert len(guest.jobs) == 1

    @pytest.mark.parametrize("step", ["bootstrap", "print"])
    def test_a_create_cut_off_anywhere_converges(self, runtime, guest, step):
        guest.crash_after = step
        with pytest.raises(Crash):
            runtime.create(RID, SPEC)
        runtime.create(RID, SPEC)
        assert runtime.status(RID)["running"] is True
        assert len(guest.jobs) == 1

    def test_an_instance_says_what_it_was_made_from(self, runtime):
        """Design 10.6, point 5."""
        runtime.create(RID, SPEC)
        assert runtime.status(RID)["runtime_template"] == TEMPLATE


class TestRemove:
    def test_keep_data_false_removes_the_whole_tree_and_the_job(self,
                                                                runtime,
                                                                guest):
        runtime.create(RID, SPEC)
        runtime.remove(RID, keep_data=False)
        assert guest.jobs == {}
        assert not guest.exists(runtime.paths(RID)["root"])
        assert not guest.exists(runtime.paths(RID)["plist"])

    def test_keep_data_true_keeps_the_cache_and_the_logs(self, runtime,
                                                         guest):
        runtime.create(RID, SPEC)
        p = runtime.paths(RID)
        for area in ("work", "cache", "logs"):
            guest.put(p[area] + "/x", 10)
        runtime.remove(RID, keep_data=True)
        assert KEPT_ON_RECREATE == ("cache", "logs")
        assert guest.exists(p["cache"] + "/x")
        assert guest.exists(p["logs"] + "/x")
        assert not guest.exists(p["work"])
        assert not guest.exists(p["reg"])

    def test_removing_what_is_gone_succeeds(self, runtime):
        runtime.remove(RID, keep_data=False)

    def test_storage_that_cannot_be_deleted_is_a_failure(self, runtime,
                                                         guest):
        runtime.create(RID, SPEC)
        held = runtime.paths(RID)["work"] + "/held"
        guest.put(held, 1)
        guest.locked.add(held)
        with pytest.raises(RuntimeError, match="storage left behind"):
            runtime.remove(RID, keep_data=False)


class TestObservation:
    def test_status_is_unknown_when_launchd_cannot_be_asked(self, guest):
        rt = MacApplianceRuntime(run=guest, fs=guest, tools=TOOLS)
        rt.create(RID, SPEC)

        def broken(args, input=None, timeout=None):
            return False, "", "launchctl: operation not permitted"
        rt._run = broken
        assert rt.status(RID)["exists"] is None

    def test_instances_lists_this_appliances_runners(self, runtime, guest):
        runtime.create(RID, SPEC)
        runtime.create(OTHER, SPEC)
        runtime.stop(OTHER)
        guest.put(TOOLS["launch_agents"] + "/com.example.other.plist", 1)
        assert sorted((i["runner_id"], i["state"])
                      for i in runtime.instances()) == sorted(
            [(RID, "running"), (OTHER, "stopped")])

    def test_probes(self, runtime, guest):
        runtime.create(RID, SPEC)
        guest.put(runtime.paths(RID)["cache"] + "/c", 700)
        assert runtime.probe(RID, "cache_size")["value"] == 700
        assert runtime.probe(RID, "job_state")["ok"] is False

    def test_storage_and_cache_report_the_volume_they_share(self, runtime,
                                                            guest):
        """An appliance runner has no disk of its own: its own bytes, and the
        Data volume it shares, used and total."""
        runtime.create(RID, SPEC)
        guest.volume = (274 * 10 ** 9, 120 * 10 ** 9)
        for probe in ("disk_usage", "cache_size"):
            got = runtime.probe(RID, probe)
            assert got["ok"] is True
            assert got["volume_total_bytes"] == 274 * 10 ** 9
            assert got["volume_used_bytes"] == 120 * 10 ** 9
            assert "total_bytes" not in got

    def test_logs(self, runtime, guest):
        runtime.create(RID, SPEC)
        guest.write_text(runtime.paths(RID)["logs"] + "/runner.log",
                         "boot\nready")
        assert runtime.logs(RID, 60, max_bytes=5) == "ready"


class TestClearCache:
    def test_derived_data_is_not_offered(self, runtime):
        """It lives in the user's Library, shared by every instance in the
        guest, so no instance can prove it owns it."""
        assert "derived-data" not in runtime.capabilities()["cache_scopes"]

    def test_the_default_clears_the_caches_and_leaves_the_workspace(
            self, runtime, guest):
        runtime.create(RID, SPEC)
        p = runtime.paths(RID)
        guest.put(p["cache"] + "/a", 5000)
        guest.put(p["work"] + "/repo", 900)
        result = runtime.clear_cache(RID, {})
        assert result["per_scope"]["toolcache"] == 5000
        assert guest.exists(p["work"] + "/repo")

    def test_a_cleared_workspace_has_the_jobs_home_again(self, runtime, guest):
        runtime.create(RID, SPEC)
        p = runtime.paths(RID)
        guest.put(p["work"] + "/repo/file", 900)
        guest.put(p["work"] + "/.home/.gitconfig", 10)
        result = runtime.clear_cache(RID, {"scopes": ["workspace", "temp"]})
        assert result["errors"] == {}
        assert not guest.exists(p["work"] + "/repo/file")
        assert not guest.exists(p["work"] + "/.home/.gitconfig")
        assert guest.exists(p["work"] + "/.home")

    def test_engine_scopes_are_errors_not_silence(self, runtime):
        runtime.create(RID, SPEC)
        result = runtime.clear_cache(RID, {"scopes": ["engine-images-unused"]})
        assert "engine-images-unused" in result["errors"]


class TestRegistrar:
    @pytest.mark.parametrize('replace', [False, True])
    def test_replacement_handles_migrated_state_in_older_guest_templates(
            self, runtime, registrar, guest, replace):
        runtime.create(RID, SPEC)
        root = runtime.paths(RID)['reg']
        guest.write_text(root + '/provider', 'github')
        guest.makedirs(root + '/agent')
        paths = [root + '/agent/' + name for name in ('.runner_migrated', '.credentials_migrated')]
        for path in paths:
            guest.write_text(path, 'old-test-state')
        original = registrar._run
        registrar._run = lambda args, **kwargs: ((True, '/sbin/launchd\n', '')
            if args == ['/bin/ps', '-axo', 'comm'] else original(args, **kwargs))
        registrar.register(RID, dict(PLAN, replace=replace))
        assert all(guest.exists(path) == (not replace) for path in paths)

    @pytest.mark.parametrize('answer', [(False, '', 'unreachable'),
        (True, '/Users/runner/agent/bin/Runner.Worker\n', '')])
    def test_replacement_preserves_migrated_files_when_worker_activity_is_uncertain(
            self, runtime, registrar, guest, answer):
        runtime.create(RID, SPEC)
        root = runtime.paths(RID)['reg']
        guest.write_text(root + '/provider', 'github')
        guest.makedirs(root + '/agent')
        path = root + '/agent/.runner_migrated'
        guest.write_text(path, 'old-test-state')
        registrar._run = lambda *args, **kwargs: answer
        with pytest.raises(RuntimeError, match='worker activity'):
            registrar.register(RID, dict(PLAN, replace=True))
        assert guest.exists(path)

    def test_the_plan_goes_on_stdin_and_never_in_argv(self, runtime,
                                                      registrar, guest):
        runtime.create(RID, SPEC)
        registrar.register(RID, PLAN)
        assert json.loads(guest.inputs[-1])["token"] == PLAN["token"]
        assert not any(PLAN["token"] in " ".join(c) for c in guest.calls)

    def test_it_runs_the_templates_own_entry_point(self, runtime, registrar,
                                                   guest):
        runtime.create(RID, SPEC)
        registrar.register(RID, PLAN)
        assert guest.calls[-1] == [runtime.paths(RID)["reg"] + "/register"]

    def test_deregistering_a_gone_instance_points_at_the_forge(self,
                                                               registrar):
        with pytest.raises(RuntimeError, match="removed at the forge"):
            registrar.deregister(RID)


class TestCapabilities:
    def test_they_say_what_the_appliance_cannot_do(self, runtime):
        caps = runtime.capabilities()
        assert caps["kind"] == "macos-appliance"
        assert caps["job_containers"] is False
        assert caps["nested_builds"] is False
        assert caps["supports_drain"] is True
        assert "no per-instance memory or CPU cap" in caps["notes"]


class TestAdoptingARunnerThatIsAlreadyThere:
    """MIG-4: the Forgejo runner that has been serving from this appliance
    for months becomes an ordinary managed instance without being rebuilt,
    re-registered or interrupted.

    It was installed by hand: its own launchd label, its own directory,
    neither of them the ones a runner_id derives. So `create` takes an
    `adopt` block naming what is already there, records it, and from then on
    every verb acts on that job. Nothing is copied, nothing is loaded, and
    the job is not touched - a runner with a job running must not notice
    that it has been adopted."""

    LEGACY = "org.forgejo.runner"
    ADOPT = {"adopt": {"label": LEGACY,
                       "template": "forgejo-runner-darwin-amd64-v12.0.1"}}
    PLIST = "/Library/LaunchDaemons/org.forgejo.runner.plist"

    @pytest.fixture
    def legacy(self, guest):
        guest.makedirs(posixpath.dirname(self.PLIST))
        guest.write_text(self.PLIST, plistlib.dumps({"Label": self.LEGACY,
            "KeepAlive": {"SuccessfulExit": False}, "RunAtLoad": True}).decode())
        guest.jobs[self.LEGACY] = {"state": "running", "pid": 270,
                                   "plist": self.PLIST,
                                   "job": {"Label": self.LEGACY}}
        return guest

    def test_it_does_not_touch_the_running_job(self, runtime, legacy):
        before = dict(legacy.jobs[self.LEGACY])
        runtime.create(RID, self.ADOPT)
        assert legacy.jobs[self.LEGACY] == before
        assert not [c for c in legacy.calls
                    if c[0] == TOOLS["launchctl"]
                    and c[1] in ("bootstrap", "kickstart", "bootout", "kill")]

    def test_it_writes_no_plist_and_copies_no_template(self, runtime, legacy):
        runtime.create(RID, self.ADOPT)
        assert not legacy.exists(runtime.paths(RID)["plist"])

    def test_afterwards_it_is_an_ordinary_running_instance(self, runtime,
                                                           legacy):
        runtime.create(RID, self.ADOPT)
        status = runtime.status(RID)
        assert status["exists"] is True
        assert status["running"] is True
        assert status["pid"] == 270

    def test_it_reports_what_it_was_adopted_from(self, runtime, legacy):
        runtime.create(RID, self.ADOPT)
        assert runtime.status(RID)["runtime_template"] == \
            self.ADOPT["adopt"]["template"]

    def test_adopting_twice_is_the_same_as_adopting_once(self, runtime,
                                                         legacy):
        first = runtime.create(RID, self.ADOPT)
        assert runtime.create(RID, self.ADOPT) == first
        assert runtime.status(RID)["running"] is True

    def test_adopting_what_is_not_there_is_refused(self, runtime, guest):
        with pytest.raises(RuntimeError, match="no launchd job"):
            runtime.create(RID, {"adopt": {"label": "org.absent.runner"}})

    def test_an_adopted_instance_drains_like_any_other(self, runtime, legacy):
        runtime.create(RID, self.ADOPT)
        runtime.drain(RID)
        assert legacy.jobs[self.LEGACY]["state"] != "running"

    def test_an_adopted_instance_stops_like_any_other(self, runtime, legacy):
        runtime.create(RID, self.ADOPT)
        runtime.stop(RID)
        assert self.LEGACY not in legacy.jobs

    def test_it_learns_where_the_job_lives_from_launchd(self, runtime,
                                                        legacy):
        """Not from the controller: a path is this worker's own answer, and
        without it a stopped runner could never be started again."""
        runtime.create(RID, self.ADOPT)
        assert runtime.adopted(RID)["plist"] == self.PLIST

    def test_adopted_job_name_comes_from_its_launchd_log(self, runtime,
                                                         legacy):
        log = "/usr/local/forgejo-runner/runner.err.log"
        legacy.makedirs(posixpath.dirname(log))
        legacy.write_text(self.PLIST, plistlib.dumps({
            "Label": self.LEGACY, "StandardErrorPath": log,
            "RunAtLoad": True}).decode())
        legacy.write_text(log, 'time="2026-09-25T02:00:00Z" '
                          'level=info msg="task 1272 repo is FiLL/app"\n')
        runtime.create(RID, self.ADOPT)
        assert runtime.jobs([RID])[RID] == "task 1272 - FiLL/app"
        assert "task 1272" in runtime.logs(RID, 86400)

    def test_a_stopped_adopted_instance_can_be_started_again(self, runtime,
                                                             legacy):
        runtime.create(RID, self.ADOPT)
        runtime.stop(RID)
        assert self.LEGACY not in legacy.jobs
        legacy.makedirs(posixpath.dirname(self.PLIST))
        legacy.write_text(self.PLIST, plistlib.dumps(
            {"Label": self.LEGACY, "RunAtLoad": True}).decode())
        runtime.start(RID)
        assert legacy.jobs[self.LEGACY]["state"] == "running"

    def test_removing_it_leaves_the_software_it_was_adopted_from(
            self, runtime, legacy):
        legacy.makedirs("/usr/local/forgejo-runner")
        legacy.write_text("/usr/local/forgejo-runner/forgejo-runner", "bin")
        runtime.create(RID, self.ADOPT)
        runtime.remove(RID, keep_data=False)
        assert legacy.exists("/usr/local/forgejo-runner/forgejo-runner"), \
            "what this runtime did not install, it does not delete"
        assert not legacy.exists(runtime.paths(RID)["root"])

    def test_telemetry_reads_the_adopted_process(self, runtime, legacy):
        runtime.create(RID, self.ADOPT)
        assert runtime.telemetry(RID)["storage_volume_total_bytes"]


class TestWhatTheHeartbeatSeesInTheAppliance:
    """An instance this runtime made has a plist it can find by name. An
    adopted one has the job it always had, under a name that says nothing
    about a runner_id - so the record written at adoption answers for it.
    Without this the runner is in no heartbeat and its card says nothing."""

    LEGACY = "org.forgejo.runner"

    @pytest.fixture
    def legacy(self, guest):
        guest.makedirs("/Library/LaunchDaemons")
        guest.write_text("/Library/LaunchDaemons/x.plist", plistlib.dumps(
            {"Label": self.LEGACY, "KeepAlive": False, "RunAtLoad": True}).decode())
        guest.jobs[self.LEGACY] = {"state": "running", "pid": 270,
                                   "plist": "/Library/LaunchDaemons/x.plist",
                                   "job": {"Label": self.LEGACY}}
        return guest

    def test_an_adopted_instance_is_one_of_this_appliance_s(self, runtime,
                                                            legacy):
        runtime.create(RID, {"adopt": {"label": self.LEGACY}})
        assert runtime.instances() == [{"runner_id": RID, "state": "running"}]

    def test_its_state_is_the_job_s(self, runtime, legacy):
        runtime.create(RID, {"adopt": {"label": self.LEGACY}})
        runtime.drain(RID)
        assert runtime.instances()[0]["state"] != "running"

    def test_an_instance_this_runtime_made_is_still_listed_once(
            self, runtime, legacy, guest):
        runtime.create(RID, {"adopt": {"label": self.LEGACY}})
        runtime.create(OTHER, SPEC)
        seen = [u["runner_id"] for u in runtime.instances()]
        assert sorted(seen) == sorted([RID, OTHER])
        assert len(seen) == len(set(seen))
