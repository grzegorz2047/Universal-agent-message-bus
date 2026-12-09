#!/usr/bin/env python3
"""Initialize a Universal Agent Message Bus directory.

Creates messages/, cursors/, locks/, and copies PROTOCOL.md into the bus root so any
participating agent can read the operating rules directly from the bus directory.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bus_common as common


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Initialize a local Universal Agent Message Bus directory.")
    parser.add_argument(
        "--dir",
        dest="bus_dir",
        default=None,
        help="Bus directory path (default: $AGENT_BUS_DIR or ./.agent-bus)",
    )
    parser.add_argument(
        "--agents",
        default="",
        help="Optional comma-separated agent names to pre-initialize cursors for (e.g. claude,antigravity,codex)",
    )
    parser.add_argument(
        "--force-protocol",
        action="store_true",
        help="Overwrite existing PROTOCOL.md in the bus directory",
    )
    args = parser.parse_args(argv)

    bus_dir = common.resolve_bus_dir(args.bus_dir)
    common.ensure_bus_dirs(bus_dir)

    repo_protocol = Path(__file__).resolve().parent.parent / "PROTOCOL.md"
    dst_protocol = bus_dir / "PROTOCOL.md"
    if repo_protocol.is_file() and (args.force_protocol or not dst_protocol.exists()):
        shutil.copy2(repo_protocol, dst_protocol)

    agents = [common.validate_agent_name(a) for a in args.agents.split(",") if a.strip()]
    for agent in agents:
        cursor_path = bus_dir / "cursors" / f"{agent}.txt"
        if not cursor_path.exists():
            common.save_cursor(bus_dir, agent, 0, set())

    print(f"Initialized agent bus at: {bus_dir}")
    if agents:
        print(f"Initialized cursors for: {', '.join(agents)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
