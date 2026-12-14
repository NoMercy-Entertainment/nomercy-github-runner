import pytest

from agent.__main__ import Declared
from agent.runtimes.linux_container import LinuxContainerRuntime
from agent.verbs import _spec, Refused
from .fake_docker import FakeDocker

RID = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
GIB = 2 ** 30


@pytest.mark.parametrize("swap", ["-1", "0", "1g"])
def test_swap_is_bounded_and_not_less_than_physical_limit(swap):
    with pytest.raises((Refused, ValueError)):
        _spec({"image": "unit:1", "memory": "2g", "memory_swap": swap})


def test_explicit_memory_swap_is_the_total_and_telemetry_reads_it_back():
    docker = FakeDocker()
    runtime = LinuxContainerRuntime(run=docker)
    spec = _spec({"image": "unit:1", "memory": "32g", "memory_swap": "64g"})
    runtime.create(RID, spec)
    run = next(call for call in docker.calls if call[0] == "run")
    assert run[run.index("--memory-swap") + 1] == "64g"
    assert runtime.telemetry_all([RID])[RID]["mem_swap_limit_bytes"] == 64 * GIB


def test_invalid_direct_runtime_request_creates_no_storage():
    docker = FakeDocker()
    runtime = LinuxContainerRuntime(run=docker)
    with pytest.raises(ValueError):
        runtime.create(RID, {"image": "unit:1", "memory": "32g", "memory_swap": "1g"})
    assert not docker.volumes and not docker.containers


def test_read_back_hard_limit_overrides_daemons_stale_ram_size():
    docker = FakeDocker()
    runtime = LinuxContainerRuntime(run=docker)
    runtime.create(RID, {"image": "unit:1", "memory": "16g", "memory_swap": "32g"})
    sample = runtime.telemetry_all([RID])[RID]
    assert sample["mem_limit_bytes"] == 16 * GIB
    assert sample["mem_swap_limit_bytes"] == 32 * GIB
    assert sample["mem_used_bytes"] == 100 * 1024**2


def test_worker_memory_is_measured_from_meminfo(tmp_path):
    path = tmp_path / "meminfo"
    path.write_text("MemTotal: 1000 kB\nMemFree: 300 kB\nSwapTotal: 2000 kB\n")
    assert LinuxContainerRuntime().memory_capacity(str(path)) == {
        "memory_bytes": 1000 * 1024, "swap_bytes": 2000 * 1024}


def test_commitment_requires_actual_swap_and_preserves_reserve():
    class Runtime:
        def capabilities(self):
            return {"kind": "linux-container"}
        def memory_capacity(self):
            return {"memory_bytes": 94 * GIB, "swap_bytes": 640 * GIB}
    declared = Declared(Runtime(), {"memory_bytes": 88 * GIB,
        "swap_bytes": 640 * GIB, "memory_commit_bytes": 728 * GIB,
        "memory_admission": "bounded-overcommit"})
    assert declared.capabilities()["capacity_valid"] is True
    assert declared.capabilities()["memory_bytes"] == 88 * GIB
    declared._runtime.memory_capacity = lambda: {"memory_bytes": 94 * GIB, "swap_bytes": 0}
    caps = declared.capabilities()
    assert caps["capacity_valid"] is False and caps["swap_bytes"] == 0


def test_declared_physical_ceiling_stands_in_for_a_dynamic_memory_measurement():
    """On Hyper-V dynamic memory MemTotal is the current assignment, not the
    VM's ceiling; `physical_bytes` declares the ceiling and the hardware
    facts follow it, so neither the budget nor a fleet limit is judged
    against the idle size."""
    class Runtime:
        def capabilities(self):
            return {"kind": "linux-container", "hardware": {"logical_cpus": 56, "memory_bytes": 16 * GIB}}
        def memory_capacity(self):
            return {"memory_bytes": 16 * GIB, "swap_bytes": 640 * GIB}
    caps = Declared(Runtime(), {"memory_bytes": 176 * GIB, "physical_bytes": 180 * GIB,
        "swap_bytes": 640 * GIB, "memory_commit_bytes": 816 * GIB,
        "memory_admission": "bounded-overcommit"}).capabilities()
    assert caps["capacity_valid"] is True
    assert caps["memory_bytes"] == 176 * GIB
    assert caps["memory_total_bytes"] == 180 * GIB
    assert caps["hardware"]["memory_bytes"] == 180 * GIB
    # without the declaration the idle measurement wins, as before
    caps = Declared(Runtime(), {"memory_bytes": 176 * GIB, "swap_bytes": 640 * GIB,
        "memory_commit_bytes": 816 * GIB, "memory_admission": "bounded-overcommit"}).capabilities()
    assert caps["capacity_valid"] is False and caps["memory_bytes"] == 16 * GIB


def test_without_explicit_commitment_only_physical_budget_is_declared():
    runtime = LinuxContainerRuntime()
    runtime.memory_capacity = lambda: {"memory_bytes": 94 * GIB, "swap_bytes": 640 * GIB}
    caps = Declared(runtime, {"memory_bytes": 88 * GIB}).capabilities()
    assert "memory_commit_bytes" not in caps
    assert caps["memory_bytes"] == 88 * GIB
