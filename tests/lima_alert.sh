#!/bin/bash
# 在已配置的专用节点上制造阈值告警，使用独立的瞬时单元与报告。
set -euo pipefail
cd "$(dirname "$0")/.."
staged=$(mktemp -d .local-cf/parity/share/alert-drill.XXXXXX)
trap 'rm -f "$staged/alert_webhook.py" "$staged/alert-webhook.conf"; rmdir "$staged"' EXIT
cp shared/alert_webhook.py shared/deploy/alert-webhook.conf "$staged/"
ssh -T -F .local-cf/lima/cf-qa/ssh.config lima-cf-qa "bash -s -- /mnt/parity/${staged##*/}" <<'REMOTE'
set -euo pipefail
work=$(mktemp -d)
unit="cf-report-drill-${work##*.}.service"
target="cf-node-alert@$unit.service"
run="$HOME/cvd-qa/web-crosvm-01"
dropin="$XDG_RUNTIME_DIR/systemd/user/$target.d"
mkdir -m 700 "$dropin"
receiver=
cleanup(){
  if [[ -n "$receiver" ]]; then kill "$receiver" 2>/dev/null || true; wait "$receiver" 2>/dev/null || true; fi
  systemctl --user reset-failed "$unit" "$target" 2>/dev/null || true
  rm -f "$dropin/10-webhook.conf" "$dropin/20-test.conf"
  rmdir "$dropin"
  systemctl --user daemon-reload
  rm -f "$work/report" "$work/endpoint" "$work/env" "$work/event"
  rmdir "$work"
}
trap cleanup EXIT
python3 - "$work" <<'PY' &
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json, sys
work = Path(sys.argv[1])
events = []
class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path == "/events" and self.headers["Content-Type"] == "application/json"
        events.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        if len(events) == 2:
            (work / "event").write_text(json.dumps(events))
        self.send_response(503 if len(events) == 1 else 204)
        self.end_headers()
    def log_message(self, *args):
        pass
server = HTTPServer(("127.0.0.1", 0), Receiver)
(work / "endpoint").write_text(f"http://127.0.0.1:{server.server_port}/events")
while len(events) < 2:
    server.handle_request()
PY
receiver=$!
for n in {1..50}; do [[ -s "$work/endpoint" ]] && break; sleep .1; done
printf 'CF_ALERT_SENDER=%s/alert_webhook.py\nCF_ALERT_URL=%s\n' "$1" "$(cat "$work/endpoint")" > "$work/env"
cp "$1/alert-webhook.conf" "$dropin/10-webhook.conf"
printf '[Service]\nEnvironmentFile=\nEnvironmentFile=%s/env\n' "$work" > "$dropin/20-test.conf"
systemctl --user daemon-reload
systemd-run --user --unit="$unit" --property="OnFailure=$target" \
  --setenv="PATH=$run/bin:$PATH" /usr/bin/python3 -B /mnt/parity/web-project/shared/node_report.py \
  --run "$run" --cfctl /mnt/parity/web-project/cfctl.py --minimum-gib 1048576 --output "$work/report"
for n in {1..60}; do
  msg=$(journalctl --user -t cf-node-alert -p err --since '2 minutes ago' -o cat --no-pager | grep -F "unit=$unit " || true)
  if [[ $msg == *"result=exit-code"*"status=2"* && -s "$work/event" ]]; then
    id=$(systemctl --user show "$unit" -p InvocationID --value)
    [[ $id =~ ^[[:xdigit:]]{32}$ && $msg == *"invocation=$id" ]]
    python3 - "$work/report" "$work/event" "$unit" "$id" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert not r.get("error") and any(v["below_minimum"] for v in r["storage"].values())
events = json.load(open(sys.argv[2]))
assert events == [dict(unit=sys.argv[3], result="exit-code", exit_code="exited", status="2", invocation=sys.argv[4])] * 2
print(json.dumps({"receiver": "loopback", "http_statuses": [503, 204], "event": events[-1]}))
PY
    echo "$msg"
    exit 0
  fi
  sleep 1
done
exit 1
REMOTE
