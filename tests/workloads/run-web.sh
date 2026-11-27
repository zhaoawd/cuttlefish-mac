#!/bin/bash
# 在指定实验实例采集固定场景，最后恢复触摸测试页。
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${CF_WORKLOAD_APK:?}" "${CF_WEB_URL:?}" "${CF_TEST_TOKEN:?}" "${CF_TLS_CERT:?}" "${CF_REPORT_DIR:?}"
modes=(video 3d)
extra=()
if [[ ${1:-} == --buffer-trial && $# == 1 ]]; then
 modes=(video)
 extra=(--buffer-trial)
elif [[ ${1:-} == --video-only && $# == 1 ]]; then
 modes=(video)
elif (( $# )); then
 echo "未知实验参数" >&2
 exit 2
fi
config=.local-cf/lima/cf-qa/ssh.config
remote(){ ssh -F "$config" lima-cf-qa "$@"; }
adb(){ remote "adb -s 127.0.0.1:6520 $*"; }
run='$HOME/cvd-qa/web-crosvm-01'
remote "cd /mnt/parity/web-project && CF_RUN=$run python3 -B cfctl.py --device linux-1 --json device status" |
 python3 -c 'import json,sys; s=json.load(sys.stdin)["result"]; assert s["owns_port"] and s["serial_matches"] and s["boot_completed"]'
if adb shell pm path dev.cuttlefish.benchmark | grep -q '^package:'; then
 echo "专用负载包已存在" >&2; exit 1
fi
mkdir -m 700 "$CF_REPORT_DIR"
remote_tmp=$(remote 'mktemp /tmp/cf-workload-XXXXXXXX.apk')
[[ $remote_tmp == /tmp/cf-workload-*.apk ]]
installed=0
resource_pid=
stop_sampler(){
  if [[ -n "$resource_pid" ]]; then
    kill "$resource_pid" 2>/dev/null || true
    wait "$resource_pid" 2>/dev/null || true
    resource_pid=
  fi
}
cleanup(){
  code=$?
  trap - EXIT
  stop_sampler
  if [[ $installed == 1 ]]; then
    adb uninstall dev.cuttlefish.benchmark || code=1
    remote "bash -s" < tests/lima_frame.sh || code=1
  fi
  remote "unlink '$remote_tmp'" || code=1
  exit "$code"
}
trap cleanup EXIT
scp -q -F "$config" "$CF_WORKLOAD_APK" "lima-cf-qa:$remote_tmp"
adb install "$remote_tmp" | grep -Fx Success
installed=1
{
  git rev-parse HEAD
  git status --short
  uname -smr
  sysctl -n hw.model
  sw_vers
  remote 'uname -smr; nproc; cat /sys/kernel/mm/transparent_hugepage/shmem_enabled'
  adb shell wm size
  adb shell dumpsys SurfaceFlinger | grep 'GLES:'
  shasum -a 256 shared/media.go shared/main.go shared/ui/app.js tests/shared_frames.cjs
} > "$CF_REPORT_DIR/environment.txt"
shasum -a 256 "$CF_WORKLOAD_APK" > "$CF_REPORT_DIR/apk.sha256"
adb shell getprop ro.build.fingerprint > "$CF_REPORT_DIR/fingerprint.txt"
for mode in "${modes[@]}"; do
 adb shell am start -S -W -n dev.cuttlefish.benchmark/.Player --es mode "$mode" | grep -F 'Status: ok'
 ssh -T -F "$config" lima-cf-qa "python3 -B - $run /mnt/parity/cf-shared-handoff" \
   < tests/workloads/node_usage.py > "$CF_REPORT_DIR/$mode-node.jsonl" &
 resource_pid=$!
 node tests/shared_frames.cjs "$CF_WEB_URL" "$CF_TEST_TOKEN" "$CF_TLS_CERT" "$mode" "$CF_REPORT_DIR/$mode.json" ${extra[@]+"${extra[@]}"}
 stop_sampler
 adb logcat -d -t 4000 -s CfWorkload:I > "$CF_REPORT_DIR/$mode.log"
done
