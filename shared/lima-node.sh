#!/bin/bash
set -eu
volume="$HOME/cf-validation.btrfs"
target="$HOME/cvd-qa"
if ! mountpoint -q "$target"; then
  test -f "$volume" && test -d "$target" && test -z "$(ls -A "$target")" || exit 1
  loop_dev=$(sudo losetup --find --show --direct-io=on "$volume")
  if ! sudo mount -o compress-force=zstd:1 "$loop_dev" "$target"; then
    sudo losetup -d "$loop_dev" || true
    exit 1
  fi
  sudo losetup -d "$loop_dev"
fi
test "$(findmnt -rn -o SOURCE --mountpoint "$target")" = "$(sudo losetup -j "$volume" -n -O NAME)"
python3 -c 'import os,fcntl; assert fcntl.ioctl(os.open("/dev/kvm",os.O_RDWR),0xae00)==12'
export CF_RUN="$target/web-crosvm-01" PATH="$target/web-crosvm-01/bin:$PATH"
test -x "$CF_RUN/bin/launch_cvd"
policy=/sys/kernel/mm/transparent_hugepage/shmem_enabled
grep -Fq '[force]' "$policy" || echo force | sudo tee "$policy"
if [[ ${2:-} == --prepare-only ]]; then exit 0; fi
if [[ -r /proc/meminfo && -r /proc/buddyinfo ]]; then
  swap_total=$(awk '/^SwapTotal:/ {print $2; exit}' /proc/meminfo)
  free_mib=$(awk '/^MemFree:/ {print int($2 / 1024); exit}' /proc/meminfo)
  if [[ ${swap_total:-1} == 0 && -e /sys/fs/cgroup/memory.reclaim ]] && (( ${free_mib:-0} < 3584 )); then
    printf '%s\n' "$(( (3584 - free_mib) * 1024 * 1024 ))" | sudo -n tee /sys/fs/cgroup/memory.reclaim >/dev/null || true
  fi
  ord9_mib=$(awk 'NF >= 15 {w=2; for (i=14; i<=NF; i++) {mib+=$i*w; w*=2}} END {print int(mib+0)}' /proc/buddyinfo)
  if [[ -e /proc/sys/vm/compact_memory ]] && (( ord9_mib < 3200 )); then
    printf '1\n' | sudo -n tee /proc/sys/vm/compact_memory >/dev/null || true
  fi
fi
python3 -B cfctl.py --device linux-1 --timeout 1200 device start
root=/mnt/parity/web-project
if ! systemctl --user cat cf-shared.service >/dev/null 2>&1; then
  envfile="$XDG_RUNTIME_DIR/cf-recovery.env"
  umask 077
  cat > "$envfile" <<CFG
CF_RUN=$CF_RUN
CF_GATEWAY=/mnt/parity/cf-shared-handoff
CF_CLI=$root/cfctl.py
CF_ACCOUNTS=/mnt/parity/web-lan-alpha.json
CF_REPORT=$root/shared/node_report.py
CF_GATEWAY_ARGS=-source-grace 20s${1:+ -advertise-ip $1}
CF_MINIMUM_GIB=2
PATH=$PATH
CFG
  units="$XDG_RUNTIME_DIR/systemd/user"
  for unit in cf-shared.service cf-node-report.service; do
    mkdir -p "$units/$unit.d"
    printf '[Service]\nEnvironmentFile=\nEnvironmentFile=%%t/cf-recovery.env\n' > "$units/$unit.d/recovery.conf"
  done
  systemctl --user link --runtime "$root/shared/cf-shared.service" "$root/shared/cf-node-report.service" "$root/shared/cf-node-report.timer"
fi
systemctl --user link --runtime "$root/shared/cf-node-alert@.service"
systemctl --user daemon-reload
systemctl --user start cf-shared.service cf-node-report.timer
systemctl --user is-active --quiet cf-shared.service
systemctl --user is-active --quiet cf-node-report.timer
