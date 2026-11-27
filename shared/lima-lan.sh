#!/bin/bash
# 在当前 macOS 登录会话中托管单客户端转发器。配置保存在仓库实验目录。
set -euo pipefail
cd "$(dirname "$0")/.."
lab="$PWD/.local-cf/lan-test"
label=dev.cuttlefish.cf-qa.lan-relay
domain="gui/$(id -u)"
plist="$lab/$label.plist"
case "${1:-}" in
  stop) launchctl bootout "$domain/$label"; exit ;;
  status) launchctl print "$domain/$label"; exit ;;
  start) ;;
  *) echo "用法: bash shared/lima-lan.sh start|status|stop" >&2; exit 2 ;;
esac
: "${CF_ADVERTISE_IP:?}" "${CF_CLIENT_IP:?}"
umask 077
python3 - "$plist" "$label" "$lab" "$CF_ADVERTISE_IP" "$CF_CLIENT_IP" <<'PY'
import ipaddress, os, pathlib, plistlib, sys, tempfile
dest, label, lab, host, client = sys.argv[1:]
for value in (host, client):
    ip = ipaddress.IPv4Address(value)
    if not any(ip in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise SystemExit("需要单个内网 IPv4 地址")
base = pathlib.Path(lab)
for name in ("lan-relay", "tls.crt", "tls.key"):
    if not (base / name).is_file():
        raise SystemExit("缺少 " + name)
args = [str(base/"lan-relay"), "-bind", host, "-client", client,
        "-cert", str(base/"tls.crt"), "-key", str(base/"tls.key")]
config = plistlib.dumps(dict(Label=label, ProgramArguments=args, RunAtLoad=True, KeepAlive=True,
                             ThrottleInterval=10, StandardErrorPath=str(base/"lan-relay-service.log")))
path = pathlib.Path(dest)
if path.exists() and path.read_bytes() != config:
    raise SystemExit("现有配置不同。先停止旧服务并移走旧 plist，再切换客户端")
if not path.exists():
    with tempfile.NamedTemporaryFile(dir=base, delete=False) as f:
        f.write(config)
    os.replace(f.name, path)
PY
if ! launchctl print "$domain/$label" >/dev/null 2>&1; then
  launchctl bootstrap "$domain" "$plist"
fi
for attempt in {1..15}; do
  pid=$(launchctl print "$domain/$label" | awk '$1 == "pid" {print $3}')
  if [[ $pid =~ ^[0-9]+$ ]] &&
      lsof -nP -a -p "$pid" -iTCP@"$CF_ADVERTISE_IP:9443" -sTCP:LISTEN >/dev/null &&
      lsof -nP -a -p "$pid" -iTCP@"$CF_ADVERTISE_IP:8791" -sTCP:LISTEN >/dev/null; then
    echo "HTTPS 和媒体端口已监听，允许的客户端为 $CF_CLIENT_IP"
    exit 0
  fi
  sleep 1
done
echo "转发器尚未绑定两个端口，查看 $lab/lan-relay-service.log" >&2
exit 1
