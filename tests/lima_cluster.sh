#!/bin/bash
set -euo pipefail
exec python3 -B "$(dirname "$0")/lima/run.py" cluster "$@"
