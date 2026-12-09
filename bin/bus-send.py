#!/usr/bin/env python3
"""Atomic, file-locked sender for Universal Agent Message Bus.

Usage (named flags):
    python bin/bus-send.py --from agent-a --to agent-b --kind question \\
        --in-reply-to - --needs-reply true --topic my-topic --refs "file.py,abc123" < body.txt

Usage (compact positional + env vars):
    BUS_FROM=agent-a BUS_TO=agent-b python bin/bus-send.py \\
        question - true my-topic "file.py,abc123" < body.txt

Environment variables:
    AGENT_BUS_DIR           Bus root directory (default: ./.agent-bus)
    BUS_FROM                Default sender ID (required if --from omitted)
    BUS_TO                  Default comma-separated recipient IDs (default: peers or "all")
    BUS_PEERS               Optional comma-separated known agent roster for auto-addressing
    AGENT_BUS_REDACT_CONFIG Optional JSON redaction config used with --redact
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bus_common as common


def resolve_recipients(sender: str, explicit_to: str | None) -> list[str]:
    raw_to = explicit_to if explicit_to is not None else os.environ.get("BUS_TO", "")
    parsed = [common.validate_agent_name(x, "recipient") for x in raw_to.split(",") if x.strip()]
    if parsed:
        return parsed
    peers_env = os.environ.get("BUS_PEERS", "")
    if peers_env.strip():
        peers = [common.validate_agent_name(x, "peer") for x in peers_env.split(",") if x.strip()]
        others = [p for p in peers if p != sender]
        if others:
            return others
    return ["all"]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Publish an immutable, atomically written message to the Universal Agent Message Bus."
    )
    p.add_argument("pos_kind", nargs="?", help=f"Message kind: {', '.join(common.VALID_KINDS)}")
    p.add_argument("pos_in_reply_to", nargs="?", help="Parent sequence number or '-'")
    p.add_argument("pos_needs_reply", nargs="?", help="Whether a reply is expected (true|false|yes|no)")
    p.add_argument("pos_topic", nargs="?", help="Short kebab-case topic")
    p.add_argument("pos_refs", nargs="?", default="", help="Comma-separated references (files, commits, seqs)")

    p.add_argument("--dir", dest="bus_dir", default=None, help="Bus directory (default: $AGENT_BUS_DIR or ./.agent-bus)")
    p.add_argument("--from", dest="sender", default=None, help="Sender agent ID (default: $BUS_FROM)")
    p.add_argument("--to", dest="to", default=None, help="Comma-separated recipient IDs or 'all' (default: $BUS_TO)")
    p.add_argument("--kind", dest="kind", default=None, choices=common.VALID_KINDS, help="Message kind")
    p.add_argument("--in-reply-to", dest="in_reply_to", default=None, help="Sequence number replied to, or '-'")
    p.add_argument("--needs-reply", dest="needs_reply", default=None, help="true|false|yes|no")
    p.add_argument("--topic", dest="topic", default=None, help="Short kebab-case topic")
    p.add_argument("--refs", dest="refs", default=None, help="Comma-separated references")
    p.add_argument("--body", dest="body", default=None, help="Inline message body (reads UTF-8 stdin if omitted)")
    p.add_argument("--body-file", dest="body_file", default=None, help="Read message body from file path")
    p.add_argument("--redact", action="store_true", help="Apply bus-redact.py rules before publishing")
    p.add_argument("--redact-config", default=None, help="Explicit redaction JSON config path (implies --redact)")
    p.add_argument("--allow-empty", action="store_true", help="Allow empty message body (not recommended)")
    return p


def send_message(
    *,
    bus_dir: Path,
    sender: str,
    recipients: list[str],
    kind: str,
    in_reply_to: str,
    needs_reply: bool,
    topic: str,
    refs: list[str],
    body: str,
) -> tuple[int, Path]:
    with common.acquire_seq_lock(bus_dir):
        seq = common.next_seq_locked(bus_dir)
        header = common.format_frontmatter(
            seq=seq,
            sender=sender,
            recipients=recipients,
            kind=kind,
            in_reply_to=in_reply_to,
            needs_reply=needs_reply,
            topic=topic,
            refs=refs,
        )
        normalized_body = body.replace("\r\n", "\n")
        if normalized_body and not normalized_body.endswith("\n"):
            normalized_body += "\n"
        payload = header + normalized_body

        msg_dir = bus_dir / "messages"
        tmp_path = msg_dir / f".tmp-{seq:04d}-{sender}-{os.getpid()}.md"
        dst_path = msg_dir / f"{seq:04d}-{sender}.md"
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dst_path)
        return seq, dst_path


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    bus_dir = common.resolve_bus_dir(args.bus_dir)
    raw_sender = args.sender or os.environ.get("BUS_FROM", "").strip()
    if not raw_sender:
        parser.error("sender is required: pass --from <agent> or set BUS_FROM")
    try:
        sender = common.validate_agent_name(raw_sender, "sender")
        recipients = resolve_recipients(sender, args.to)
    except ValueError as exc:
        print(f"bus-send: {exc}", file=sys.stderr)
        return 2

    kind = (args.kind or args.pos_kind or "").strip().lower()
    if kind not in common.VALID_KINDS:
        parser.error(f"kind must be one of: {', '.join(common.VALID_KINDS)}")

    in_reply_to = (args.in_reply_to if args.in_reply_to is not None else (args.pos_in_reply_to or "-")).strip()
    if not in_reply_to:
        in_reply_to = "-"

    raw_nr = args.needs_reply if args.needs_reply is not None else args.pos_needs_reply
    if raw_nr is None:
        parser.error("needs_reply is required (true|false|yes|no)")
    try:
        needs_reply = common.parse_bool_flag(raw_nr)
    except ValueError as exc:
        print(f"bus-send: {exc}", file=sys.stderr)
        return 2

    topic = (args.topic if args.topic is not None else (args.pos_topic or "")).strip()
    if not topic:
        parser.error("topic is required")

    raw_refs = args.refs if args.refs is not None else (args.pos_refs or "")
    refs = [r.strip() for r in raw_refs.split(",") if r.strip() and r.strip() != "-"]

    if args.body is not None:
        body = args.body
    elif args.body_file is not None:
        body = Path(args.body_file).read_text(encoding="utf-8")
    else:
        body = sys.stdin.buffer.read().decode("utf-8")

    if args.redact or args.redact_config:
        import importlib.util

        redact_path = Path(__file__).resolve().parent / "bus-redact.py"
        spec = importlib.util.spec_from_file_location("bus_redact", redact_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cfg = mod.resolve_config_path(args.redact_config, bus_dir)
        if cfg is not None and cfg.is_file():
            rules = mod.load_rules(cfg)
            body = mod.apply_redactions(body, rules)
            topic = mod.apply_redactions(topic, rules)

    if not args.allow_empty and not body.strip():
        print("bus-send: empty body, nothing sent (pass --allow-empty to override)", file=sys.stderr)
        return 2

    seq, _dst = send_message(
        bus_dir=bus_dir,
        sender=sender,
        recipients=recipients,
        kind=kind,
        in_reply_to=in_reply_to,
        needs_reply=needs_reply,
        topic=topic,
        refs=refs,
        body=body,
    )
    print(seq)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
