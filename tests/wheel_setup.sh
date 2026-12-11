#!/bin/bash
# 从独立虚拟环境运行 wheel 的命令行入口。
set -euo pipefail
wheel=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
unset PYTHONPATH
export HOME="$work" CF_DATA_HOME="$work/data"
python3 -m venv venv
venv/bin/python -m pip install --no-index --no-deps "$wheel"
venv/bin/cfctl --json setup --check-only > report.json
venv/bin/python - <<'PY'
import json
import os
from pathlib import Path

report = json.loads(Path("report.json").read_text())
assert report["ok"], report
assert Path(report["result"]["data_home"]) == Path(os.environ["CF_DATA_HOME"]).resolve()
PY
