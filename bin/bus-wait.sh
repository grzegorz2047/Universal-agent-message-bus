#!/usr/bin/env bash
# bus-wait.sh [extra bus-wait.py args...]
# Fast waiter (20s poll interval by default) that exits cleanly when a peer posts or parent shell ends.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
command -v "$PYTHON_BIN" >/dev/null 2>&1 || PYTHON_BIN="python"
exec "$PYTHON_BIN" -I "$SCRIPT_DIR/bus-wait.py" --interval 20 --parent-pid "$PPID" "$@"
