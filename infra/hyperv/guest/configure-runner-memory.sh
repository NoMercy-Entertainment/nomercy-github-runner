#!/usr/bin/env bash
# Only for the dedicated Linux runner VM. Never cycle the swap device:
# faulting several GiB back in at once can starve every listener.
set -euo pipefail

action=${1:---check}
case "$action" in
  --check|--apply|--boot) ;;
  *) echo 'usage: configure-runner-memory.sh [--check|--apply|--boot]' >&2; exit 2 ;;
esac
[[ "$(hostname -s)" == rnr-linux-1 ]] || { echo 'Expected rnr-linux-1' >&2; exit 1; }
data=/var/lib/runner-data
[[ "$(findmnt -rn -M "$data" -o FSTYPE)" == ext4 && -f "$data/swapfile" ]]
z=/sys/module/zswap/parameters
cg=/sys/fs/cgroup/system.slice
[[ -r "$z/enabled" && -r "$cg/memory.low" ]]
installed=/usr/local/sbin/configure-runner-memory.sh
unit=runner-memory.service

show() {
  echo "zswap=$(cat "$z/enabled") pool=$(cat "$z/zpool") cap=$(cat "$z/max_pool_percent")% swappiness=$(sysctl -n vm.swappiness)"
  grep -E '^(MemAvailable|SwapTotal|SwapFree|Zswap|Zswapped):' /proc/meminfo
  for group in "$cg" "$cg/runner-agent.service" "$cg/docker.service"; do
    if [[ -r "$group/memory.low" ]]; then echo "$group low=$(cat "$group/memory.low")"; fi
  done
}

if [[ "$action" == --check ]]; then show; exit 0; fi
[[ $EUID == 0 ]] || { echo 'Needs root on the worker' >&2; exit 1; }
if [[ "$action" == --apply ]]; then
  grep -q "^$data/swapfile " /proc/swaps || { echo 'Runner swap is not active' >&2; exit 1; }
  # 13 x 512 MiB soft reservations, plus the agent and the outer daemon.
  # Protection must extend up the cgroup tree. No RAM is preallocated.
  for group in system.slice runner-agent.service docker.service; do
    file="/etc/systemd/system/$group.d/90-runner-memory.conf"
    section=Service; low=512M
    if [[ "$group" == system.slice ]]; then section=Slice; low=8G; fi
    install -d -m 0755 "/etc/systemd/system/$group.d"
    printf '[%s]\nMemoryLow=%s\n' "$section" "$low" > "$file"
  done
  [[ "$(readlink -f "$0")" == "$installed" ]] || install -m 0755 "$0" "$installed"
  cat > "/etc/systemd/system/$unit" <<UNIT
[Unit]
Description=Bounded compressed swap for Linux runners
RequiresMountsFor=$data
After=systemd-sysctl.service
Before=docker.service runner-agent.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$installed --boot

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable "$unit"
fi

# Charge new swap to a bounded, dynamically sized compressed pool first.
# Swap on disk remains available for incompressible pages and overflow.
echo 8 > "$z/max_pool_percent"
if [[ "$(cat "$z/zpool")" != zsmalloc ]]; then echo zsmalloc > "$z/zpool"; fi
echo 1 > "$z/enabled"
sysctl -q -w vm.swappiness=1
[[ "$(cat "$z/enabled")" == Y && "$(cat "$z/zpool")" == zsmalloc ]]
[[ "$(cat "$z/max_pool_percent")" == 8 && "$(sysctl -n vm.swappiness)" == 1 ]]
show
