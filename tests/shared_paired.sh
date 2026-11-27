#!/bin/bash
# 两个网页入口共用同一媒体地址，按交替顺序各执行三轮。
set -euo pipefail
if [[ $# != 5 ]]; then
  echo "用法: bash tests/shared_paired.sh 回环URL HTTPS地址 测试账号JSON 证书 新报告目录" >&2
  exit 2
fi
cd "$(dirname "$0")/.."
local_url=$1
https_url=$2
accounts=$3
cert=$4
reports=$5
mkdir -m 700 "$reports"
export CF_BENCH_ROUNDS=1
failed=0
for trial in local1 https1 https2 local2 local3 https3; do
  if [[ $trial == local* ]]; then
    node tests/shared_benchmark.cjs "$local_url" "$accounts" "$reports/$trial.json" || failed=1
  else
    node tests/shared_benchmark.cjs "$https_url" "$accounts" "$reports/$trial.json" "$cert" || failed=1
  fi
done
exit "$failed"
