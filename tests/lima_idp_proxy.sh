#!/bin/bash
# 在本机 Lima + Playwright Chrome 上执行团队 IdP (OIDC + PKCE)、实时后台撤权与边界隔离端到端回归。
set -euo pipefail
[[ $# == 1 ]] || { echo "用法: $0 NEW_REPORT_JSON" >&2; exit 2; }
report="$1"
[[ ! -e "$report" ]] || { echo "报告路径已存在: $report" >&2; exit 2; }
mkdir -p "$(dirname "$report")"
cd "$(dirname "$0")/.."
sshconfig="$PWD/.local-cf/lima/cf-qa/ssh.config"

cleanup() {
  for port in 8943 8910 8791; do
    /usr/bin/ssh -F "$sshconfig" -O cancel -L "127.0.0.1:$port:127.0.0.1:$port" lima-cf-qa >/dev/null 2>&1 || true
  done
  /usr/bin/ssh -F "$sshconfig" lima-cf-qa bash /mnt/parity/web-project/run_idp_daemon.sh stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

/usr/bin/ssh -F "$sshconfig" lima-cf-qa bash /mnt/parity/web-project/run_idp_daemon.sh start
for port in 8943 8910 8791; do
  /usr/bin/ssh -F "$sshconfig" -O forward -L "127.0.0.1:$port:127.0.0.1:$port" lima-cf-qa 2>/dev/null || true
done

if node -e 'require.resolve("playwright")' >/dev/null 2>&1; then
  node tests/shared_idp.cjs "http://127.0.0.1:8943" "idp-revoke-secret-01" "$report"
else
  /usr/bin/python3 -B tests/shared_idp_browser.py "http://127.0.0.1:8943" "idp-revoke-secret-01" "$report"
fi
cat "$report"
