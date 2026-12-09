#!/usr/bin/env bash
# bus-post.sh <kind> <in_reply_to> <needs_reply> <topic> [refs_comma_separated] < body
# Redacts stdin via bus-redact.py (if configured), rejects empty bodies, and publishes via bus-send.py.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
command -v "$PYTHON_BIN" >/dev/null 2>&1 || PYTHON_BIN="python"

body="$("$PYTHON_BIN" -I "$SCRIPT_DIR/bus-redact.py" -)"
if [ -z "$(printf '%s' "$body" | tr -d '[:space:]')" ]; then
  echo "bus-post: empty body, nothing sent" >&2
  exit 2
fi
printf '%s\n' "$body" | "$PYTHON_BIN" -I "$SCRIPT_DIR/bus-send.py" "$@"
