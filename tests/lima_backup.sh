#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
: "${CF_ADVERTISE_IP:?需要当前单客户端入口的媒体地址}"
export LIMA_HOME="$PWD/.local-cf/lima"
if [[ $# != 1 || ! $1 =~ ^[a-zA-Z0-9_-]+$ ]]; then echo "需要新的实验名称" >&2; exit 2; fi
name=$1
dest=.local-cf/parity/share/web-$name
report=.local-cf/lan-test/$name
[[ ! -e "$dest" && ! -e "$report" ]]
config=.local-cf/lima/cf-qa/ssh.config
remote(){ ssh -F "$config" lima-cf-qa "$@"; }
cli=/mnt/parity/web-project/cfctl.py
exporter=/mnt/parity/web-project/shared/cold_backup.py
run=$(remote 'realpath "$HOME/cvd-qa/web-crosvm-01"')
[[ "$run" == /home/*/cvd-qa/web-crosvm-01 && "$run" != *" "* ]]
guest(){ remote "CF_RUN='$run' PATH='$run/bin':\$PATH python3 -B $cli --timeout 600 --device linux-1 $*"; }
remote 'set -e
  data="$HOME/cvd-qa"
  run="$data/web-crosvm-01"
  read -r bytes rest < <(du -s -B1 "$run")
  userdata=$(stat -c %s "$run/userdata.img")
  # 根卷存放导出归档和数据卷的稀疏后端；组装还要为 userdata.img 保留空间。
  available_root=$(df --output=avail -B1 "$HOME" | tail -1)
  available_data=$(df --output=avail -B1 "$data" | tail -1)
  required_root=$((2 * bytes + 1073741824))
  required_data=$((bytes + userdata + 1073741824))
  if (( available_root < required_root || available_data < required_data )); then
    echo "备份未停机，字节数 root=$available_root/$required_root data=$available_data/$required_data（可用/需要）" >&2
    exit 1
  fi'
mkdir -p .local-cf/lan-test
mkdir -m 700 "$report" "$dest"
project=.local-cf/parity/share/web-project
cp shared/cold_backup.py "$project/shared/cold_backup.py.next"
mv "$project/shared/cold_backup.py.next" "$project/shared/cold_backup.py"
cp tests/shared_restore.sh "$project/shared_restore_timed.sh.next"
mv "$project/shared_restore_timed.sh.next" "$project/shared_restore_timed.sh"
marker_path=$(guest shell mktemp /data/local/tmp/cf-shared-drill.XXXXXXXX)
[[ $marker_path =~ ^/data/local/tmp/cf-shared-drill\.[a-zA-Z0-9]+$ ]]
remote "adb -s 127.0.0.1:6520 shell 'head -c 64 /dev/urandom > $marker_path'"
[[ $(guest shell stat -c %s "$marker_path") == 64 ]]
marker=$(guest shell sha256sum "$marker_path" | cut -d' ' -f1)
[[ $marker =~ ^[a-f0-9]{64}$ ]]
printf '%s %s\n' "$marker" "$marker_path" > "$report/marker.txt"
scratch=$(remote 'mktemp -d "$HOME/cf-timed-export.XXXXXXXX"')
[[ "$scratch" =~ ^/home/[a-zA-Z0-9._-]+/cf-timed-export\.[a-zA-Z0-9]+$ ]]
restored=$(remote 'mktemp -d "$HOME/cvd-qa/cf-timed-restore.XXXXXXXX"')
[[ "$restored" =~ ^/home/[a-zA-Z0-9._-]+/cvd-qa/cf-timed-restore\.[a-zA-Z0-9]+$ ]]
printf '%s\n' "$scratch" > "$report/export-path.txt"
printf '%s\n' "$restored" > "$report/restored-path.txt"
recover(){
 code=$?
 trap - EXIT
 if bash shared/lima-start.sh > "$report/source-restart.log" 2>&1; then
   echo "$((SECONDS-offline))" > "$report/gateway-ready-seconds.txt"
   guest shell sha256sum "$marker_path" > "$report/source-marker.txt" &&
     grep -Fqx "$marker  $marker_path" "$report/source-marker.txt" &&
     remote 'bash -s' < tests/lima_frame.sh > "$report/source-fixture.log" || code=1
   if [[ -n ${CF_WEB_URL:-} && -n ${CF_TEST_TOKEN:-} && -n ${CF_TLS_CERT:-} ]]; then
     node tests/shared_lan.cjs "$CF_WEB_URL" "$CF_TEST_TOKEN" "$CF_TLS_CERT" "$report/browser.json" "$CF_ADVERTISE_IP" || code=1
   fi
   echo "$((SECONDS-offline))" > "$report/outage-seconds.txt"
 else
   code=1
 fi
 exit "$code"
}
offline=$SECONDS
remote systemctl --user stop cf-shared.service
trap recover EXIT
guest device stop > "$report/stop.log"
echo "$((SECONDS-offline))" > "$report/stop-seconds.txt"
remote "CF_RUN='$run' PATH='$run/bin':\$PATH python3 -B $exporter export '$run' '$scratch/archive' --report '$scratch/export.json'"
start=$SECONDS
scp -q -F "$config" "lima-cf-qa:$scratch/archive/disk.tar.zst" "lima-cf-qa:$scratch/archive/manifest.json" "$dest/"
echo "$((SECONDS-start))" > "$report/transfer-seconds.txt"
scp -q -F "$config" "lima-cf-qa:$scratch/export.json" "$report/export.json"
remote "python3 -B $exporter restore /mnt/parity/web-$name '$restored/data' --report '$scratch/restore.json'"
scp -q -F "$config" "lima-cf-qa:$scratch/restore.json" "$report/restore.json"
.local-cf/parity/linux-tools/bin/limactl stop cf-qa > "$report/node-stop.log" 2>&1
bash tests/lima_restore_cold.sh "$name" "$restored/data" "$marker_path" "$marker" > "$report/restore-verify.log" 2>&1
