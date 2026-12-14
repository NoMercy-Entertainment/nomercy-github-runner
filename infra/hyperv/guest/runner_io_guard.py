"""Leave headroom on the HDD array even when individual I/Os are fast.

The kernel already responds to latency. A stream of 6 ms reads can still keep
the whole disk busy. Adjust only the upper bound of the installed cost policy
using five-second samples from the Linux worker's dedicated data device.
"""
import os
from pathlib import Path
import signal
import socket
import threading
import time


DATA = Path("/var/lib/runner-data")
QOS = Path("/sys/fs/cgroup/io.cost.qos")
OWNED = Path("/run/runner-io-guard/limit")
MAXIMUM = 50
FLOOR = 40
STEP = 5
INTERVAL = 5


class Budget:
    def __init__(self):
        self.limit = MAXIMUM
        self.quiet = 0

    def sample(self, busy):
        if busy >= 85:
            self.limit = max(FLOOR, self.limit - STEP)
            self.quiet = 0
        elif busy < 60:
            self.quiet += 1
            if self.quiet >= 3:
                self.limit = min(MAXIMUM, self.limit + STEP)
                self.quiet = 0
        else:
            self.quiet = 0
        return self.limit


def busy_percent(previous, current):
    elapsed = current[0] - previous[0]
    ticks = current[1] - previous[1]
    if elapsed <= 0 or ticks < 0:
        raise ValueError("disk statistics reset")
    # Field 10 of /sys/dev/block/<major>:<minor>/stat is milliseconds busy.
    return min(100, ticks / (elapsed * 10))


def sample(device):
    fields = (device / "stat").read_text().split()
    return time.monotonic(), int(fields[9])


def policy(devno, limit):
    return (f"{devno} enable=1 ctrl=user rpct=95.00 rlat=50000 wpct=95.00 "
            f"wlat=75000 min=30.00 max={limit}.00")


def change(devno, old, new, qos=QOS, owned=OWNED):
    # Leave an external adjustment or disabled controller alone.
    if policy(devno, old) not in qos.read_text().splitlines():
        return False
    owned.write_text(policy(devno, new))
    qos.write_text(policy(devno, new) + "\n")
    if policy(devno, new) not in qos.read_text().splitlines():
        raise RuntimeError("cost controller did not accept the requested rate")
    return True


def current_limit(devno, qos=QOS, owned=OWNED):
    lines = qos.read_text().splitlines()
    if policy(devno, MAXIMUM) in lines:
        return MAXIMUM
    # A process killed between polls may have left its lower bound behind.
    # Only resume a limit recorded by this boot's guard.
    if owned.is_file():
        recorded = owned.read_text()
        for value in range(FLOOR, MAXIMUM, STEP):
            if recorded == policy(devno, value) and recorded in lines:
                return value
    return None


def run(stop):
    if socket.gethostname().split(".")[0] != "rnr-linux-1" or not DATA.is_mount():
        raise RuntimeError("expected the dedicated Linux runner data mount")
    number = DATA.stat().st_dev
    devno = f"{os.major(number)}:{os.minor(number)}"
    device = Path("/sys/dev/block") / devno
    if (device / "partition").exists():
        raise RuntimeError("expected a whole disk")
    budget = Budget()
    applied = current_limit(devno)
    if applied is None:
        print("unexpected I/O policy, leaving it in place", flush=True)
        return
    budget.limit = applied
    previous = sample(device)
    try:
        while not stop.wait(INTERVAL):
            if DATA.stat().st_dev != number:
                raise RuntimeError("runner data mount changed")
            current = sample(device)
            busy = busy_percent(previous, current)
            previous = current
            target = budget.sample(busy)
            if target == applied:
                continue
            if not change(devno, applied, target):
                print("external I/O policy change, leaving it in place", flush=True)
                applied = MAXIMUM  # Do not restore our old limit on exit.
                return
            applied = target
            print(f"data={devno} busy={busy:.1f}% cost_max={applied}%", flush=True)
    finally:
        if applied != MAXIMUM and DATA.stat().st_dev == number:
            change(devno, applied, MAXIMUM)


if __name__ == "__main__":
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    run(stopped)
