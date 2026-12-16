#!/usr/bin/env python3
"""Read unread or recent messages from Universal Agent Message Bus.

Tracks per-agent read state using BOTH cursors/<agent>.txt (max seq) and
cursors/<agent>-seen.txt (exact filenames) so no message is missed even if an
external writer ever collided on a sequence number.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bus_common as common


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read messages from Universal Agent Message Bus.")
    parser.add_argument("--dir", dest="bus_dir", default=None, help="Bus directory (default: $AGENT_BUS_DIR or ./.agent-bus)")
    parser.add_argument("--agent", default=None, help="Reader agent ID (default: $BUS_FROM)")
    parser.add_argument("--since", type=int, default=None, help="Read messages with seq > SINCE (overrides cursor)")
    parser.add_argument("--all", action="store_true", help="List all messages in the bus regardless of cursor")
    parser.add_argument("--include-self", action="store_true", help="Include messages authored by --agent")
    parser.add_argument("--to-me-only", action="store_true", help="Only show messages addressed to --agent or 'all'")
    parser.add_argument("--limit", type=int, default=0, help="Show only the last N matching messages (0 = all)")
    parser.add_argument("--summary", action="store_true", help="Print one-line summaries instead of full bodies")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output messages as JSON array")
    parser.add_argument("--update-cursor", action="store_true", help="Advance cursors/<agent>.txt and <agent>-seen.txt")
    args = parser.parse_args(argv)

    bus_dir = common.resolve_bus_dir(args.bus_dir)
    raw_agent = args.agent or os.environ.get("BUS_FROM", "").strip()
    agent = common.validate_agent_name(raw_agent, "agent") if raw_agent else None

    if args.update_cursor and not agent:
        parser.error("--update-cursor requires --agent <name> or BUS_FROM")

    all_files = common.list_message_files(bus_dir)
    seen = common.load_seen_files(bus_dir, agent) if (agent and not args.all and args.since is None) else set()
    cursor_seq = common.load_cursor_seq(bus_dir, agent) if (agent and not args.all and args.since is None) else 0

    matched = []
    max_seq = cursor_seq
    new_seen = set(seen)

    for seq, sender, path in all_files:
        max_seq = max(max_seq, seq)
        if not args.all:
            if args.since is not None:
                if seq <= args.since:
                    continue
            else:
                if path.name in seen:
                    continue
                if not seen and seq <= cursor_seq:
                    continue
        if agent and not args.include_self and sender == agent:
            new_seen.add(path.name)
            continue
        meta = common.parse_message(path)
        if agent and args.to_me_only and not common.is_addressed_to(meta, agent):
            new_seen.add(path.name)
            continue
        matched.append(meta)
        new_seen.add(path.name)

    if args.limit > 0 and len(matched) > args.limit:
        dropped = matched[: -args.limit]
        matched = matched[-args.limit :]
        for dm in dropped:
            new_seen.discard(dm["filename"])

    if args.update_cursor and agent:
        if args.limit > 0:
            # Advance cursor only to the highest seq actually delivered or intentionally filtered out.
            delivered_max = max((int(m["seq"]) for m in matched), default=cursor_seq)
            common.save_cursor(bus_dir, agent, max(cursor_seq, delivered_max), new_seen)
        else:
            for _s, _sender, path in all_files:
                new_seen.add(path.name)
            common.save_cursor(bus_dir, agent, max_seq, new_seen)

    if args.as_json:
        print(json.dumps(matched, indent=2, ensure_ascii=False))
        return 0

    if not matched:
        return 0

    if args.summary:
        for m in matched:
            nr = "yes" if m["needs_reply"] else "no"
            to_str = ",".join(m["to"])
            print(
                f"{m['filename']} | from={m['from']} to=[{to_str}] "
                f"kind={m['kind']} irt={m['in_reply_to']} needs_reply={nr} topic={m['topic']}"
            )
    else:
        for idx, m in enumerate(matched):
            if idx > 0:
                print("\n" + "=" * 72 + "\n")
            print(Path(m["path"]).read_text(encoding="utf-8").rstrip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
