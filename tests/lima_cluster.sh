#!/bin/bash
# 从宿主触发 cf-qa 上的 cf-cluster 双节点注册、配额放置与节点失联恢复实机回归。
set -euo pipefail
[[ $# == 1 ]] || { echo "用法: $0 NEW_REPORT_JSON" >&2; exit 2; }
report="$1"
[[ ! -e "$report" ]] || { echo "报告路径已存在: $report" >&2; exit 2; }
mkdir -p "$(dirname "$report")"
cd "$(dirname "$0")/.."
sshconfig="$PWD/.local-cf/lima/cf-qa/ssh.config"
/usr/bin/ssh -F "$sshconfig" lima-cf-qa bash /mnt/parity/web-project/run_cluster_check.sh > "$report.tmp"
mv "$report.tmp" "$report"
cat "$report"
