#!/usr/bin/env bash
# bus-poll.sh [extra bus-wait.py args...]
# Poll the bus every 120s (override with --interval) until an unseen peer message arrives.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
command -v "$PYTHON_BIN" >/dev/null 2>&1 || PYTHON_BIN="python"
exec "$PYTHON_BIN" -I "$SCRIPT_DIR/bus-wait.py" --interval 120 --parent-pid "$PPID" "$@"
