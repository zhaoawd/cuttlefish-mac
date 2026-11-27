#!/bin/bash
# 已关机的专用测试节点：在干净的外层节点上启动恢复目录，结束后保留源数据。
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 4 ]]; then echo "需要备份名、来宾恢复目录、标记路径和 SHA-256" >&2; exit 2; fi
name=$1
restored=$2
marker=$3
hash=$4
[[ "$name" =~ ^[a-zA-Z0-9_-]+$ && "$restored" =~ ^/home/[a-zA-Z0-9._-]+/cvd-qa/cf-timed-restore\.[a-zA-Z0-9]+/data$ ]]
[[ "$marker" =~ ^/data/local/tmp/cf-shared-drill\.[a-zA-Z0-9]+$ && "$hash" =~ ^[a-f0-9]{64}$ ]]
export LIMA_HOME="$PWD/.local-cf/lima"
lima=.local-cf/parity/linux-tools/bin/limactl
config="$LIMA_HOME/cf-qa/ssh.config"
project=.local-cf/parity/share/web-project
cp shared/lima-node.sh "$project/shared/lima-node.sh.next"
mv "$project/shared/lima-node.sh.next" "$project/shared/lima-node.sh"
# 调用端先停止源 Android 和外层节点。
state=$("$lima" list cf-qa --format '{{.Status}}')
[[ "$state" == Stopped ]] || { echo "需要已正常关机的 cf-qa，当前 $state" >&2; exit 1; }
"$lima" start --tty=false cf-qa
trap '"$lima" stop cf-qa' EXIT
"$lima" shell --workdir=/mnt/parity/web-project cf-qa -- bash /mnt/parity/web-project/shared/lima-node.sh '' --prepare-only
ssh -F "$config" lima-cf-qa "CF_BACKUP_MARKER_PATH='$marker' CF_BACKUP_MARKER_SHA256='$hash' bash /mnt/parity/web-project/shared_restore_timed.sh /mnt/parity/web-$name/manifest.json '$restored' /mnt/parity/web-project/cfctl.py"
