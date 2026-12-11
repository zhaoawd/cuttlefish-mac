#!/bin/bash
# 在 Lima cf-qa 节点实测 linux-1 与 linux-2 双 crosvm/KVM 实例独立启停、数据隔离及重启互不影响。
set -euo pipefail
[[ $# == 1 ]] || { echo "用法: $0 NEW_REPORT_JSON" >&2; exit 2; }
report="$1"
[[ ! -e "$report" ]] || { echo "报告路径已存在: $report" >&2; exit 2; }
mkdir -p "$(dirname "$report")"

cd "$(dirname "$0")/.."
export LIMA_HOME="$PWD/.local-cf/lima"
sshconfig="$LIMA_HOME/cf-qa/ssh.config"
share="$PWD/.local-cf/parity/share"

mkdir -p "$share/web-project/shared"
for module in cfctl.py cvd_host.py cvd_snapshot.py instance_store.py phone.py prepare_phone.py cf_api.py cf_paths.py; do
  cp "$module" "$share/web-project/$module.next" && mv "$share/web-project/$module.next" "$share/web-project/$module"
done
for asset in shared/node_report.py shared/cold_backup.py shared/retention.py; do
  base="${asset##*/}"
  cp "$asset" "$share/web-project/shared/$base.next" && mv "$share/web-project/shared/$base.next" "$share/web-project/shared/$base"
done
(cd shared && CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -o "$share/cf-shared-multi" .)

cat > "$share/web-project/run_multi_check.sh" <<'REMOTE'
#!/bin/bash
set -euo pipefail
volume="$HOME/cf-validation.btrfs"
target="$HOME/cvd-qa"
if [[ $(stat -c '%s' "$volume") -lt $((54 << 30)) ]]; then
  truncate -s 54G "$volume"
fi
if ! mountpoint -q "$target"; then
  sudo mount -o loop,compress-force=zstd:1 "$volume" "$target"
fi
sudo losetup -c "$(sudo losetup -j "$volume" -n -O NAME)"
sudo btrfs filesystem resize max "$target" >/dev/null
python3 -c 'import os,fcntl; assert fcntl.ioctl(os.open("/dev/kvm",os.O_RDWR),0xae00)==12'
policy=/sys/kernel/mm/transparent_hugepage/shmem_enabled
grep -Fq '[force]' "$policy" || echo force | sudo tee "$policy" >/dev/null

run1="$target/web-crosvm-01"
run2="$target/web-crosvm-02"

# Stop any pre-existing systemd cf-shared so we have clean lock ownership during test
systemctl --user stop cf-shared.service cf-node-report.timer >/dev/null 2>&1 || true

if [[ ! -d "$run2/bin" ]]; then
  rm -rf "$run2.tmp"
  mkdir -m 700 "$run2.tmp"
  for item in bin etc lib64 usr android-info.txt fastboot-info.txt boot.img init_boot.img super.img vendor_boot.img vbmeta.img vbmeta_system.img vbmeta_system_dlkm.img vbmeta_vendor_dlkm.img; do
    cp -a --reflink=auto "$run1/$item" "$run2.tmp/$item"
  done
  unzip -q /mnt/parity/guest.zip userdata.img -d "$run2.tmp"
  mv "$run2.tmp" "$run2"
fi

cd /mnt/parity/web-project
export CF_RUN="$run1" CF_RUN_2="$run2"
export CF_LINUX_VM_MANAGER=crosvm CF_LINUX_ACCEL=kvm

cleanup() {
  if [[ -n "${gw1_pid:-}" ]]; then kill "$gw1_pid" >/dev/null 2>&1 || true; wait "$gw1_pid" 2>/dev/null || true; fi
  if [[ -n "${gw2_pid:-}" ]]; then kill "$gw2_pid" >/dev/null 2>&1 || true; wait "$gw2_pid" 2>/dev/null || true; fi
  PATH="$run2/bin:$PATH" python3 -B cfctl.py --timeout 180 --device linux-2 device stop >/dev/null 2>&1 || true
  PATH="$run1/bin:$PATH" python3 -B cfctl.py --timeout 180 --device linux-1 device stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

t0=$SECONDS
PATH="$run1/bin:$PATH" python3 -B cfctl.py --json --timeout 600 --device linux-1 device start >/tmp/multi-start-1.json
t1=$SECONDS
PATH="$run2/bin:$PATH" python3 -B cfctl.py --json --timeout 600 --device linux-2 device start >/tmp/multi-start-2.json
t2=$SECONDS

PATH="$run1/bin:$PATH" python3 -B cfctl.py --json --timeout 30 device list >/tmp/multi-list-both.json

# Launch two independent cf-shared gateways bound to linux-1 (8790/8791) and linux-2 (8890/8891)
PATH="$run1/bin:$PATH" /mnt/parity/cf-shared-multi -run "$run1" -cfctl "$PWD/cfctl.py" \
  -accounts /mnt/parity/web-accounts.json -port 8790 -media-port 8791 >/tmp/gw1.log 2>&1 &
gw1_pid=$!
PATH="$run2/bin:$PATH" /mnt/parity/cf-shared-multi -run "$run2" -cfctl "$PWD/cfctl.py" \
  -accounts /mnt/parity/web-accounts.json -port 8890 -media-port 8891 >/tmp/gw2.log 2>&1 &
gw2_pid=$!

for port in 8790 8890; do
  curl --noproxy '*' --fail --silent --retry 15 --retry-delay 1 --retry-all-errors "http://127.0.0.1:$port/auth-mode" >/dev/null
done

python3 - "$run1" "$run2" "$((t1-t0))" "$((t2-t1))" <<'PY'
import json, os, pathlib, subprocess, sys, time, uuid

run1, run2 = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
start1_s, start2_s = int(sys.argv[3]), int(sys.argv[4])

def cfctl(dev, *args, run_dir):
    env = dict(os.environ, CF_RUN=str(run1), CF_RUN_2=str(run2), PATH=f"{run_dir}/bin:" + os.environ["PATH"])
    out = subprocess.check_output(["python3", "-B", "cfctl.py", "--json", "--timeout", "180", "--device", dev, *args],
                                  env=env, text=True)
    payload = json.loads(out)
    assert payload["ok"], payload
    return payload["result"]

def crosvm_pid(run_dir, num):
    cfg = json.loads((run_dir / "cuttlefish/assembly/cuttlefish_config.json").read_text())
    sock = f"{cfg['instances_uds_dir']}/cvd-{num}/internal/crosvm_control.sock".encode()
    for entry in pathlib.Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if cmd and cmd[0].endswith(b"crosvm") and b"run" in cmd and (b"--socket=" + sock) in cmd:
            return int(entry.name), cfg["instances"][str(num)]
    raise RuntimeError(f"missing crosvm process for cvd-{num}")

pid1_before, cfg1 = crosvm_pid(run1, 1)
pid2_before, cfg2 = crosvm_pid(run2, 2)

boot1_before = cfctl("linux-1", "shell", "cat", "/proc/sys/kernel/random/boot_id", run_dir=run1).strip()
boot2_before = cfctl("linux-2", "shell", "cat", "/proc/sys/kernel/random/boot_id", run_dir=run2).strip()

m1 = "m1-" + uuid.uuid4().hex
m2 = "m2-" + uuid.uuid4().hex
cfctl("linux-1", "shell", "sh", "-c", f"printf '%s' {m1} > /data/local/tmp/multi_isolation_marker", run_dir=run1)
cfctl("linux-2", "shell", "sh", "-c", f"printf '%s' {m2} > /data/local/tmp/multi_isolation_marker", run_dir=run2)

assert cfctl("linux-1", "shell", "cat", "/data/local/tmp/multi_isolation_marker", run_dir=run1) == m1
assert cfctl("linux-2", "shell", "cat", "/data/local/tmp/multi_isolation_marker", run_dir=run2) == m2

# Node reports for both instances
rep1 = json.loads(subprocess.check_output(
    ["python3", "-B", "shared/node_report.py", "--run", str(run1), "--cfctl", "cfctl.py", "--minimum-gib", "1"],
    env=dict(os.environ, PATH=f"{run1}/bin:" + os.environ["PATH"]), text=True))
rep2 = json.loads(subprocess.check_output(
    ["python3", "-B", "shared/node_report.py", "--run", str(run2), "--cfctl", "cfctl.py", "--minimum-gib", "1"],
    env=dict(os.environ, PATH=f"{run2}/bin:" + os.environ["PATH"]), text=True))
assert rep1["device"] == "linux-1" and rep2["device"] == "linux-2"

# Restart linux-1 while linux-2 stays running
t_stop = time.monotonic()
stop1 = cfctl("linux-1", "device", "stop", run_dir=run1)
stop1_elapsed = round(time.monotonic() - t_stop, 2)

status1_mid = cfctl("linux-1", "device", "status", run_dir=run1)
status2_mid = cfctl("linux-2", "device", "status", run_dir=run2)
pid2_mid, _ = crosvm_pid(run2, 2)
boot2_mid = cfctl("linux-2", "shell", "cat", "/proc/sys/kernel/random/boot_id", run_dir=run2).strip()
marker2_mid = cfctl("linux-2", "shell", "cat", "/data/local/tmp/multi_isolation_marker", run_dir=run2)

assert not status1_mid["host_running"] and not status1_mid["boot_completed"]
assert status2_mid["boot_completed"] and not status2_mid["conflict"]
assert pid2_mid == pid2_before and boot2_mid == boot2_before and marker2_mid == m2

t_restart = time.monotonic()
cfctl("linux-1", "device", "start", run_dir=run1)
restart1_elapsed = round(time.monotonic() - t_restart, 2)

pid1_after, _ = crosvm_pid(run1, 1)
pid2_after, _ = crosvm_pid(run2, 2)
boot1_after = cfctl("linux-1", "shell", "cat", "/proc/sys/kernel/random/boot_id", run_dir=run1).strip()
boot2_after = cfctl("linux-2", "shell", "cat", "/proc/sys/kernel/random/boot_id", run_dir=run2).strip()
marker1_after = cfctl("linux-1", "shell", "cat", "/data/local/tmp/multi_isolation_marker", run_dir=run1)
marker2_after = cfctl("linux-2", "shell", "cat", "/data/local/tmp/multi_isolation_marker", run_dir=run2)

assert boot1_after != boot1_before and pid1_after != pid1_before
assert marker1_after == m1
assert boot2_after == boot2_before and pid2_after == pid2_before and marker2_after == m2

cfctl("linux-1", "shell", "rm", "-f", "/data/local/tmp/multi_isolation_marker", run_dir=run1)
cfctl("linux-2", "shell", "rm", "-f", "/data/local/tmp/multi_isolation_marker", run_dir=run2)

listed = json.loads(pathlib.Path("/tmp/multi-list-both.json").read_text())["result"]
summary = {
    "ok": True,
    "instances": {
        "linux-1": {
            "adb_host_port": cfg1["adb_host_port"],
            "vsock_guest_cid": cfg1["vsock_guest_cid"],
            "webrtc_device_id": cfg1["webrtc_device_id"],
            "webrtc_sig_port": 8443,
            "boot_seconds": start1_s,
            "stop_seconds": stop1_elapsed,
            "restart_seconds": restart1_elapsed,
            "pid_before": pid1_before,
            "pid_after": pid1_after,
            "boot_id_changed": boot1_after != boot1_before,
            "persistent_marker_preserved": marker1_after == m1,
        },
        "linux-2": {
            "adb_host_port": cfg2["adb_host_port"],
            "vsock_guest_cid": cfg2["vsock_guest_cid"],
            "webrtc_device_id": cfg2["webrtc_device_id"],
            "webrtc_sig_port": 8444,
            "boot_seconds": start2_s,
            "pid_before": pid2_before,
            "pid_during_peer_stop": pid2_mid,
            "pid_after_peer_restart": pid2_after,
            "uninterrupted_across_peer_restart": (
                pid2_before == pid2_mid == pid2_after and boot2_before == boot2_mid == boot2_after
            ),
            "isolated_marker_preserved": marker2_after == m2,
        },
    },
    "device_list_names": [item["name"] for item in listed],
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
PY
REMOTE

/usr/bin/ssh -F "$sshconfig" lima-cf-qa bash /mnt/parity/web-project/run_multi_check.sh > "$report.tmp"
mv "$report.tmp" "$report"
cat "$report"
