#!/bin/bash
# 在已准备的专用 cf-qa 节点上，测量三轮关机后启动和首次浏览器操作。
set -euo pipefail
cd "$(dirname "$0")/.."
: "${CF_ADVERTISE_IP:?}" "${CF_WEB_URL:?}" "${CF_TEST_TOKEN:?}" "${CF_TLS_CERT:?}"
if [[ $# != 1 ]]; then echo "需要新的报告目录" >&2; exit 2; fi
umask 077
mkdir "$1"
reports=$(cd "$1" && pwd)
export LIMA_HOME="$PWD/.local-cf/lima"
config="$LIMA_HOME/cf-qa/ssh.config"
remote(){ ssh -F "$config" lima-cf-qa "$@"; }
recover(){
  code=$?
  trap - EXIT
  if [[ $code != 0 ]]; then bash shared/lima-start.sh > "$reports/recovery.log" 2>&1 || exit 1; fi
  exit "$code"
}
trap recover EXIT
for round in 1 2 3; do
  remote 'set -e; export CF_RUN="$HOME/cvd-qa/web-crosvm-01" PATH="$HOME/cvd-qa/web-crosvm-01/bin:$PATH"; cd /mnt/parity/web-project; systemctl --user stop cf-shared.service; python3 -B cfctl.py --timeout 180 --device linux-1 device stop' > "$reports/stop-$round.log"
  .local-cf/parity/linux-tools/bin/limactl stop cf-qa >> "$reports/stop-$round.log" 2>&1
  CF_LIMA_TIMINGS="$reports/start-$round.json" bash shared/lima-start.sh > "$reports/start-$round.log" 2>&1
  remote "bash -s" < tests/lima_frame.sh > "$reports/fixture-$round.log"
  status=0
  node tests/shared_lan.cjs "$CF_WEB_URL" "$CF_TEST_TOKEN" "$CF_TLS_CERT" "$reports/browser-$round.json" "$CF_ADVERTISE_IP" || status=$?
  remote 'adb -s 127.0.0.1:6520 shell dumpsys window | grep -E "mCurrentFocus=|mDreamingLockscreen="; adb -s 127.0.0.1:6520 logcat -d -s CfWindowInput:I CfWindowAux:I' > "$reports/input-$round.log"
  if [[ $status != 0 ]]; then exit "$status"; fi
done
