import importlib.util
from pathlib import Path

import pytest

GUEST = Path(__file__).resolve().parents[1] / "guest"
spec = importlib.util.spec_from_file_location("runner_io_guard", GUEST / "runner_io_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def test_disk_time_uses_real_elapsed_time_and_never_wraps(tmp_path):
    (tmp_path / "stat").write_text("1 2 3 4 5 6 7 8 9 4250 9999")
    _, ticks = guard.sample(tmp_path)
    assert guard.busy_percent((10, 0), (15, ticks)) == 85
    assert guard.busy_percent((10, 0), (20, ticks)) == 42.5
    assert guard.busy_percent((10, 0), (11, ticks)) == 100
    with pytest.raises(ValueError):
        guard.busy_percent((10, 5), (11, 0))


def test_fast_backoff_bounded_floor_and_slow_recovery():
    budget = guard.Budget()
    samples = [84, 85, 100, 100, 0, 0, 60, 59, 0, 0, 0, 0, 0, 0]
    assert [budget.sample(i) for i in samples] == [
        50, 45, 40, 40, 40, 40, 40, 40, 40, 45, 45, 45, 50, 50]


def test_only_change_our_device_and_our_exact_policy(tmp_path):
    qos, owned = tmp_path / "qos", tmp_path / "limit"
    dev = "8:16"
    other = guard.policy("8:0", 50)
    qos.write_text(other)
    assert not guard.change(dev, 50, 45, qos, owned)
    assert qos.read_text() == other
    qos.write_text(other + "\n" + guard.policy(dev, 50) + "\n")
    assert guard.current_limit(dev, qos, owned) == 50
    assert guard.change(dev, 50, 45, qos, owned)
    assert qos.read_text().strip() == guard.policy(dev, 45)
    assert guard.current_limit(dev, qos, owned) == 45
    assert not guard.change(dev, 50, 40, qos, owned)
    qos.write_text(guard.policy(dev, 40))
    assert guard.current_limit(dev, qos, owned) is None
    qos.write_text(guard.policy(dev, 45).replace("enable=1", "enable=0"))
    assert not guard.change(dev, 45, 50, qos, owned)


def test_service_and_installer_use_the_same_cost_parameters():
    script = (GUEST / "configure-runner-io-cost.sh").read_text()
    assert "RLAT=50000; WLAT=75000; MIN=30.00; MAX=50.00" in script
    assert guard.policy("8:16", guard.MAXIMUM) == (
        "8:16 enable=1 ctrl=user rpct=95.00 rlat=50000 wpct=95.00 wlat=75000 min=30.00 max=50.00")
