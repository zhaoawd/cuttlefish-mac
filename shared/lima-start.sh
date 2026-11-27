#!/bin/bash
# 启动仓库已配置的 cf-qa 单设备实验环境，保留已有写入层。
set -euo pipefail
cd "$(dirname "$0")/.."
export LIMA_HOME="$PWD/.local-cf/lima"
lima=.local-cf/parity/linux-tools/bin/limactl
sshconfig="$LIMA_HOME/cf-qa/ssh.config"
share=.local-cf/parity/share
advertise=${CF_ADVERTISE_IP:-}
timings=${CF_LIMA_TIMINGS:-}
if [[ -n "$timings" && -e "$timings" ]]; then echo "需要新的启动报告路径" >&2; exit 1; fi
started=$SECONDS
if [[ -n "$advertise" ]]; then
  python3 -c 'import ipaddress,sys; a=ipaddress.IPv4Address(sys.argv[1]); assert a.is_private and not a.is_unspecified and not a.is_multicast' "$advertise"
fi
mkdir -p "$share/web-project/shared"
for module in cfctl.py cvd_host.py cvd_snapshot.py instance_store.py phone.py prepare_phone.py cf_api.py; do
  staged="$share/web-project/$module"
  if ! cmp -s "$module" "$staged"; then cp "$module" "$staged.next" && mv "$staged.next" "$staged"; fi
done
for asset in shared/lima-node.sh shared/node_report.py shared/retention.py shared/deploy/cf-*; do
  staged="$share/web-project/shared/${asset##*/}"
  if ! cmp -s "$asset" "$staged"; then cp "$asset" "$staged.next" && mv "$staged.next" "$staged"; fi
done
[[ -x "$lima" && -f "$share/web-lan-alpha.json" && -x "$share/cf-shared-handoff" ]] || {
  echo "缺少实验节点、普通测试账号清单或网关构建。见 shared/README.md" >&2; exit 1;
}
"$lima" start --tty=false cf-qa
lima_ready=$SECONDS
"$lima" shell --workdir=/mnt/parity/web-project cf-qa -- bash /mnt/parity/web-project/shared/lima-node.sh "$advertise"
node_ready=$SECONDS
master=$(ssh -F "$sshconfig" -O check lima-cf-qa 2>&1 | sed -n 's/.*pid=\([0-9]*\).*/\1/p')
test -n "$master"
agent=$(cat "$LIMA_HOME/cf-qa/ha.pid")
[[ $agent =~ ^[0-9]+$ ]]
owns_listener() {
  lsof -nP -a -p "$master,$agent" -iTCP@"127.0.0.1:$1" -sTCP:LISTEN >/dev/null
}
for port in 8790 8791; do
  if ! owns_listener "$port"; then
    # Lima hostagent may create its own listener between the check and SSH forwarding.
    ssh -F "$sshconfig" -O forward -L "127.0.0.1:$port:127.0.0.1:$port" lima-cf-qa || owns_listener "$port"
  fi
done
curl --noproxy '*' --fail --silent --retry 8 --retry-all-errors --max-time 5 --retry-max-time 30 http://127.0.0.1:8790/auth-mode >/dev/null
if [[ -n "$timings" ]]; then
  python3 - "$timings" "$((lima_ready-started))" "$((node_ready-lima_ready))" "$((SECONDS-started))" <<'PYREPORT'
import json, sys
keys = ("lima_ready_seconds", "android_and_services_seconds", "web_ready_seconds")
with open(sys.argv[1], "x") as out:
    json.dump(dict(zip(keys, map(int, sys.argv[2:]))), out)
    out.write("\n")
PYREPORT
fi
echo "共享手机已启动 http://127.0.0.1:8790/"
