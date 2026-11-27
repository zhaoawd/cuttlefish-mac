#!/bin/bash
set -eu
volume="$HOME/cf-validation.btrfs"
target="$HOME/cvd-qa"
if ! mountpoint -q "$target"; then
  test -f "$volume" && test -d "$target" && test -z "$(ls -A "$target")" || exit 1
  sudo mount -o loop,compress-force=zstd:1 "$volume" "$target"
fi
test "$(findmnt -rn -o SOURCE --mountpoint "$target")" = "$(sudo losetup -j "$volume" -n -O NAME)"
python3 -c 'import os,fcntl; assert fcntl.ioctl(os.open("/dev/kvm",os.O_RDWR),0xae00)==12'
export CF_RUN="$target/web-crosvm-01" PATH="$target/web-crosvm-01/bin:$PATH"
test -x "$CF_RUN/bin/launch_cvd"
policy=/sys/kernel/mm/transparent_hugepage/shmem_enabled
grep -Fq '[force]' "$policy" || echo force | sudo tee "$policy"
if [[ ${2:-} == --prepare-only ]]; then exit 0; fi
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
