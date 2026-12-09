#!/usr/bin/env python3
"""Cross-platform message watcher for Universal Agent Message Bus.

Two modes:
1. One-shot (default): polls every --interval seconds until at least one unseen peer message
   arrives (prints summary lines and exits 0), or until --timeout seconds elapse (exits 124).
2. Continuous stream (--stream): prints one line per new peer message as it arrives until
   --timeout seconds (or --hours) elapse, persisting progress in --state if provided.

Exits cleanly on its own if --parent-pid (or the launching shell process) terminates so
expired monitors never leak background pollers.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bus_common as common


def format_line(meta: dict) -> str:
    nr = "true" if meta["needs_reply"] else "false"
    return (
        f"new bus message {meta['filename']} "
        f"(kind: {meta['kind']}, topic: {meta['topic']}, needs_reply: {nr})"
    )


def read_state_file(state_path: Path, default_seq: int, default_until: float) -> tuple[int, float]:
    if state_path.is_file():
        parts = state_path.read_text(encoding="utf-8").strip().split()
        if len(parts) >= 2:
            try:
                return int(parts[0]), float(parts[1])
            except ValueError:
                pass
    return default_seq, default_until


def write_state_file(state_path: Path, last_seq: int, until_epoch: float) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.parent / f".tmp-{state_path.name}.{os.getpid()}"
    tmp.write_text(f"{last_seq} {int(until_epoch)}\n", encoding="utf-8")
    os.replace(tmp, state_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Wait for new peer messages on Universal Agent Message Bus.")
    parser.add_argument("--dir", dest="bus_dir", default=None, help="Bus directory (default: $AGENT_BUS_DIR or ./.agent-bus)")
    parser.add_argument("--agent", default=None, help="Listening agent ID (default: $BUS_FROM)")
    parser.add_argument("--since", type=int, default=None, help="Ignore messages with seq <= SINCE")
    parser.add_argument("--interval", type=float, default=15.0, help="Poll interval in seconds (default: 15)")
    parser.add_argument("--timeout", type=float, default=1800.0, help="Max wait time in seconds (default: 1800)")
    parser.add_argument("--hours", type=float, default=None, help="Alternative to --timeout in hours")
    parser.add_argument("--stream", action="store_true", help="Keep printing new messages until timeout instead of exiting on first batch")
    parser.add_argument("--state", default=None, help="Optional state file storing '<last_seq> <until_epoch>' across restarts")
    parser.add_argument("--to-me-only", action="store_true", help="Only trigger on messages addressed to --agent or 'all'")
    parser.add_argument("--update-cursor", action="store_true", help="Update cursors/<agent>-seen.txt when reporting messages")
    parser.add_argument("--parent-pid", type=int, default=None, help="Exit cleanly if this parent PID dies")
    args = parser.parse_args(argv)

    bus_dir = common.resolve_bus_dir(args.bus_dir)
    common.ensure_bus_dirs(bus_dir)

    raw_agent = args.agent or os.environ.get("BUS_FROM", "").strip()
    agent = common.validate_agent_name(raw_agent, "agent") if raw_agent else None

    duration = (args.hours * 3600.0) if args.hours is not None else args.timeout
    now_epoch = time.time()
    until_epoch = now_epoch + max(duration, 0.0)

    seen_files: set[str] = set()
    last_seq = 0
    if args.since is not None:
        last_seq = args.since
    elif agent:
        seen_files = common.load_seen_files(bus_dir, agent)
        last_seq = common.load_cursor_seq(bus_dir, agent)
        if not seen_files and last_seq == 0:
            existing = common.list_message_files(bus_dir)
            if existing:
                last_seq = existing[-1][0]
                seen_files = {p.name for _, _, p in existing}
    else:
        existing = common.list_message_files(bus_dir)
        if existing:
            last_seq = existing[-1][0]
            seen_files = {p.name for _, _, p in existing}

    state_path = Path(args.state).expanduser().resolve() if args.state else None
    if state_path is not None:
        last_seq, until_epoch = read_state_file(state_path, last_seq, until_epoch)
        write_state_file(state_path, last_seq, until_epoch)

    interval = max(args.interval, 0.05)

    while True:
        if args.parent_pid is not None and not common.pid_alive(args.parent_pid):
            return 0

        files = common.list_message_files(bus_dir)
        found = []
        for seq, sender, path in files:
            if path.name in seen_files:
                continue
            if seq <= last_seq and (args.since is not None or state_path is not None or not seen_files):
                continue
            if agent and sender == agent:
                seen_files.add(path.name)
                last_seq = max(last_seq, seq)
                continue
            meta = common.parse_message(path)
            if agent and args.to_me_only and not common.is_addressed_to(meta, agent):
                seen_files.add(path.name)
                last_seq = max(last_seq, seq)
                continue
            found.append((seq, path.name, meta))

        if found:
            for seq, fname, meta in found:
                print(format_line(meta), flush=True)
                seen_files.add(fname)
                last_seq = max(last_seq, seq)
            if state_path is not None:
                write_state_file(state_path, last_seq, until_epoch)
            if args.update_cursor and agent:
                common.save_cursor(bus_dir, agent, last_seq, seen_files)
            if not args.stream:
                return 0

        remaining = until_epoch - time.time()
        if remaining <= 0:
            if not args.stream:
                print("no new message", flush=True)
                return 124
            print("bus watch: time window elapsed", flush=True)
            return 0
        time.sleep(min(interval, remaining))


if __name__ == "__main__":
    raise SystemExit(main())
