#!/bin/bash
# 在专用 Linux 测试节点内，将恢复副本绑定到备份记录的运行路径。
set -euo pipefail
if [[ ${1:-} == --verify && $# == 2 ]]; then
  cf=(python3 -B "$2" --timeout 1200 --device linux-1)
  trap '"${cf[@]}" device stop' EXIT
  "${cf[@]}" device start
  marker=${CF_BACKUP_MARKER_PATH:-/data/local/tmp/cf-shared-backup-marker}
  "${cf[@]}" shell test -f "$marker"
  if [[ -n ${CF_BACKUP_MARKER_SHA256:-} ]]; then
    actual=$("${cf[@]}" shell sha256sum "$marker")
    [[ ${actual%% *} == "$CF_BACKUP_MARKER_SHA256" ]]
  fi
  "${cf[@]}" shell pm path dev.cuttlefish.cfctl.fixture | grep "^package:"
  exit 0
fi
if [[ -n ${CF_BACKUP_MARKER_SHA256:-} && ! $CF_BACKUP_MARKER_SHA256 =~ ^[a-f0-9]{64}$ ]]; then exit 2; fi
if [[ -n ${CF_BACKUP_MARKER_PATH:-} && ! $CF_BACKUP_MARKER_PATH =~ ^/data/local/tmp/cf-shared-drill\.[a-zA-Z0-9]+$ ]]; then exit 2; fi
if [[ $# != 3 ]]; then echo "用法: bash tests/shared_restore.sh MANIFEST RESTORED_DIR CFCTL" >&2; exit 2; fi
original=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["run"])' "$1")
restored=$(realpath "$2")
cli=$(realpath "$3")
[[ -d "$original" && "$restored" != "$original" && "$original" == /* ]]
disk=cuttlefish/instances/cvd-1/overlay.img
[[ -f "$restored/$disk" && -f "$original/$disk" && ! "$original/$disk" -ef "$restored/$disk" ]]
export CF_RUN="$original" PATH="$original/bin:$PATH"
python3 -B "$cli" --json --device linux-1 device status |
  python3 -c 'import json,sys; d=json.load(sys.stdin)["result"]; assert not any(d.get(k) for k in ("host_running","owns_port","conflict"))'
before=$(sha256sum "$original/$disk")
start=$SECONDS
sudo -n unshare --mount --propagation private bash -ec '
  mount --bind "$1" "$2"
  test "$1/cuttlefish" -ef "$2/cuttlefish"
  exec runuser -u "$3" -- env CF_BACKUP_MARKER_SHA256="$6" CF_BACKUP_MARKER_PATH="$7" CF_RUN="$2" PATH="$2/bin:$PATH" bash "$5" --verify "$4"
' bash "$restored" "$original" "$(id -un)" "$cli" "$(realpath "$0")" "${CF_BACKUP_MARKER_SHA256:-}" "${CF_BACKUP_MARKER_PATH:-}"
[[ "$(sha256sum "$original/$disk")" == "$before" ]]
echo "恢复副本通过标记与应用校验，原 overlay 摘要一致。启停和应用检查共 $((SECONDS-start)) 秒。"
