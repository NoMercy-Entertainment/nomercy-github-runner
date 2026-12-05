#!/usr/bin/env bash
# Share the worker data disk fairly between runners and keep their total below
# what the array behind it can deliver.
#
# Every runner's storage is a loop image on one data disk, and that disk is a
# Hyper-V virtual disk on a RAID 0 of three hard disks. Measured from this VM
# with an idle fleet (2026-12-05, fio, direct I/O): about 170 random reads/s,
# 280 random writes/s, 64 MiB/s sequential (the virtual disk's ceiling).
# Ten building runners ask for more than that; without a policy the array sat
# at 0 % idle with 200-450 ms reads, one runner writing 58 MiB/s while the
# others got ten operations a second, and the control VM starved with them.
#
# The kernel's I/O cost controller (blk-iocost) charges each cgroup for what
# it does in terms of that model, gives every runner unit the same weight, and
# never issues more than `max` percent of the modelled capacity; when the
# device's latency passes the targets it issues less, down to `min` percent.
# Loop I/O is charged to the unit that caused it (io.stat of the unit's cgroup
# shows the data disk), so no per-unit setting is needed.
#
# Run on the Linux worker, never on the physical Hyper-V host. No restart of
# anything; --off returns to no policy at once.
set -euo pipefail

action="${1:---check}"
case "$action" in --check|--apply|--off) ;; *)
  echo 'usage: configure-runner-io-cost.sh [--check|--apply|--off]' >&2; exit 2 ;; esac

# The model, per second: what one second of the array is worth. Random
# operations are the measured ones. Sequential I/O does not seek and is not
# what saturates the array, so its figures are chosen to put `MAX` percent of
# them at the virtual disk's own ceiling (64 MiB/s, 8192 normalized IOPS).
# Change these only from a new measurement.
RBPS=111848106; RSEQIOPS=13653; RRANDIOPS=170
WBPS=111848106; WSEQIOPS=13653; WRANDIOPS=280
# Latency targets in microseconds, and the share of the model that may be
# used. With four generators of mixed random I/O in cgroups of their own
# (2026-12-05): no policy or MAX=85 left the array at 0-16 % idle with reads
# of 0.1-1.1 s; MAX=60 left it 30-59 % idle with reads under 50 ms, each
# generator getting exactly the same share.
RLAT=250000; WLAT=250000; MIN=30.00; MAX=60.00

mountpoint=/var/lib/runner-data
unit=/etc/systemd/system/runner-io-cost.service
installed=/usr/local/sbin/configure-runner-io-cost.sh
qos=/sys/fs/cgroup/io.cost.qos
model=/sys/fs/cgroup/io.cost.model

read -r device filesystem < <(findmnt -rn -M "$mountpoint" -o SOURCE,FSTYPE)
device="$(readlink -f "$device")"
[[ "$filesystem" == ext4 && "$device" =~ ^/dev/(sd[a-z]+|nvme[0-9]+n[0-9]+)$ ]] || {
  echo "Expected the runner data filesystem on a whole disk, found $device ($filesystem)" >&2; exit 1; }
[[ -w "$qos" || "$action" == --check ]] || { echo 'Needs root, and a kernel with blk-iocost' >&2; exit 1; }
[[ -e "$qos" && -e "$model" ]] || { echo 'This kernel has no I/O cost controller' >&2; exit 1; }
devno="$(lsblk -dno MAJ:MIN "$device" | tr -d ' ')"

show() {
  echo "data=$device ($devno)"
  echo "qos:   $(grep "^$devno " "$qos" || echo none)"
  echo "model: $(grep "^$devno " "$model" || echo none)"
  echo "boot:  $(systemctl is-enabled runner-io-cost.service 2>/dev/null || echo not-installed)"
}

case "$action" in
  --check) show ;;
  --off)
    echo "$devno enable=0" > "$qos"
    systemctl disable runner-io-cost.service >/dev/null 2>&1 || true
    rm -f "$unit"; systemctl daemon-reload
    show ;;
  --apply)
    echo "$devno ctrl=user model=linear rbps=$RBPS rseqiops=$RSEQIOPS rrandiops=$RRANDIOPS wbps=$WBPS wseqiops=$WSEQIOPS wrandiops=$WRANDIOPS" > "$model"
    echo "$devno enable=1 ctrl=user rpct=95.00 rlat=$RLAT wpct=95.00 wlat=$WLAT min=$MIN max=$MAX" > "$qos"
    grep -q "^$devno enable=1 " "$qos" || { echo 'The policy did not take' >&2; exit 1; }
    # These files are runtime state: the same call is made at every boot,
    # after the data disk is mounted.
    # Started by that boot unit: the policy is set, nothing is installed.
    if [[ -n "${INVOCATION_ID:-}" ]]; then show; exit 0; fi
    self="$(readlink -f "$0")"
    [[ "$self" == "$installed" ]] || install -m 0755 "$self" "$installed"
    cat > "$unit" <<UNIT
[Unit]
Description=Fair, bounded I/O for runners on the worker data disk
RequiresMountsFor=$mountpoint
Before=docker.service runner-agent.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$installed --apply

[Install]
WantedBy=multi-user.target
UNIT
    systemctl daemon-reload
    systemctl enable runner-io-cost.service >/dev/null 2>&1
    show ;;
esac
