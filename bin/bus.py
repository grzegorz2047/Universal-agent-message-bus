#!/usr/bin/env python3
"""Unified CLI for Universal Agent Message Bus v2 (SQLite WAL + S-exp + Leases + Blackboard + MCP).

Zero external dependencies (Python 3.9+ stdlib only).

Subcommands:
    init       Initialize a v2 SQLite WAL bus directory and copy PROTOCOL.md
    send       Publish a validated message (hard turn-cap, step-budget, epistemic fields, blob dedup)
    read       Read unread/filtered messages in sexp|compact|md|json with atomic cursor updates
    wait       Low-latency adaptive SQLite watcher (wakes on messages or resource lease release)
    knowledge  Record, inspect and verify evidence-backed claims
    artifact   Set, list or check the version in force of a named file
    finding    Record review findings and list the open ones
    sections   Retrieve exact sections or full source by message ID
    search     Fast FTS5 full-text search across historical messages
    lease      Acquire, renew, release, get, or list atomic TTL+PID-checked resource leases
    state      Get, set, delete, or list versioned Blackboard entries (optimistic concurrency)
    blob       Put, get, or list content-addressable Claim-Check blobs (@blob:<id>)
    status     Compact operational briefing (leases, blackboard, cursors, unread/pending replies)
    migrate    Import a v1 filesystem bus (messages/*.md + cursors/*.txt) into SQLite WAL
    export-md  Export SQLite messages to human-readable Markdown files
    grammar    Inspect, evolve and use symbolic term grammars
    mcp        Start the zero-dependency JSON-RPC 2.0 MCP stdio server
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bus_codec as codec
import bus_common as common
import bus_grammar as grammar
import bus_hybrid as hybrid
import bus_knowledge as ledger
import bus_records as records
import bus_store as store_mod


def _split_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [x.strip() for x in raw.split(",") if x.strip() and x.strip() != "-"]


def _resolve_recipients(sender: str, explicit_to: str | None) -> list[str]:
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


def _print_messages(msgs: list[dict[str, Any]], fmt: str) -> None:
    if fmt == "json":
        print(json.dumps(msgs, indent=2, ensure_ascii=False))
    elif fmt == "compact":
        for m in msgs:
            print(codec.format_compact_line(m))
    elif fmt == "md":
        for idx, m in enumerate(msgs):
            if idx > 0:
                print("\n" + "=" * 72 + "\n")
            print(codec.format_markdown_message(m).rstrip())
    else:
        print(codec.format_sexp_messages(msgs))


def cmd_init(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    agents = _split_csv(args.agents)
    store = store_mod.BusStore(bus_dir)
    store.init(
        agents=agents,
        mirror_md=args.mirror_md,
        default_max_turns=args.max_turns,
        default_step_budget=args.step_budget,
    )

    for _, source, copy in store.guides():
        if args.force_protocol or not copy.exists():
            shutil.copy2(source, copy)
    stale = store.stale_guides()
    if stale:
        print(f"bus init: {', '.join(stale)} in {bus_dir} differ from this program's version. "
              "--force-protocol replaces them.", file=sys.stderr)

    print(f"Initialized v2 agent bus (SQLite WAL) at: {bus_dir}")
    if agents:
        print(f"Initialized cursors for: {', '.join(agents)}")
    if args.mirror_md:
        print("Markdown mirroring: enabled (messages/*.md)")
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    raw_sender = args.sender or os.environ.get("BUS_FROM", "").strip()
    if not raw_sender:
        print("bus send: --from or BUS_FROM is required", file=sys.stderr)
        return 2

    if args.body is not None:
        body = args.body
    elif args.body_file is not None:
        body = Path(args.body_file).read_text(encoding="utf-8")
    elif not sys.stdin.isatty():
        body = sys.stdin.buffer.read().decode("utf-8")
    else:
        body = ""

    blob_payload = None
    if args.blob_file:
        blob_payload = Path(args.blob_file).read_text(encoding="utf-8")

    needs_reply = common.parse_bool_flag(args.needs_reply) if args.needs_reply is not None else False
    store = store_mod.BusStore(bus_dir)
    try:
        sender = common.validate_agent_name(raw_sender, "sender")
        recipients = _resolve_recipients(sender, args.to)
        msg = store.send(
            sender=sender,
            recipients=recipients,
            act_or_kind=args.act,
            topic=args.topic,
            body=body,
            needs_reply=needs_reply,
            in_reply_to=args.in_reply_to,
            continues=args.continues,
            closes=[int(n) for n in args.closes.split(",")] if args.closes is not None else None,
            artifacts=args.artifact,
            findings=args.finding,
            expect=args.expect,
            fixed=_split_csv(",".join(args.fixed or [])),
            rejected=_split_csv(",".join(args.rejected or [])),
            accepted=_split_csv(",".join(args.accepted or [])),
            reopened=_split_csv(",".join(args.reopened or [])),
            refs=_split_csv(args.refs),
            verdict=args.verdict,
            confidence=args.confidence,
            verified=args.verified,
            assumptions=args.assumption or [],
            unknowns=args.unknown or [],
            dialect=args.dialect,
            trace_id=args.trace_id,
            step_budget=args.step_budget,
            blob_payload=blob_payload,
            blob_kind=args.blob_kind,
            blob_label=args.blob_label,
            auto_dedup_env=not args.no_auto_dedup,
            redact=args.redact or bool(args.redact_config),
            redact_config=args.redact_config,
            max_turns=args.max_turns,
            force=args.force,
            allow_empty=args.allow_empty,
            mirror_md=True if args.mirror_md else None,
        )
    except (store_mod.TurnCapExceededError, store_mod.StepBudgetExhaustedError) as exc:
        print(f"bus send: GUARDRAIL BLOCKED: {exc}", file=sys.stderr)
        return 4
    except (ValueError, store_mod.BusError) as exc:
        print(f"bus send: {exc}", file=sys.stderr)
        return 2

    if args.format == "seq":
        print(msg["seq"])
        # stdout stays the bare number that scripts read.
        carried = [f"{key} {','.join(msg[key])}" for key in records.FIELDS if msg.get(key)]
        if carried:
            print("records: " + "; ".join(carried), file=sys.stderr)
    elif args.format == "json":
        print(json.dumps(msg, indent=2, ensure_ascii=False))
    else:
        print(codec.format_sexp_message(msg))

    if msg["in_reply_to"] is None and args.continues is None and not args.trace_id:
        # The message is sent and its receipt is out. Nothing here may look like a failed send.
        try:
            sys.stdout.flush()
            cited = store.cited_message(msg["refs"], msg["seq"])
            if cited is not None:
                print(f"bus send: #{msg['seq']} starts a new thread, although it cites #{cited}. If it belongs there, use "
                      f"--in-reply-to {cited} for an answer or --continues {cited} next time", file=sys.stderr)
        except Exception:
            sys.stderr = None  # Python would flush it again at exit and end with code 120.
    return 0


def cmd_cancel(args: argparse.Namespace) -> int:
    store = store_mod.BusStore(common.resolve_bus_dir(args.bus_dir))
    try:
        print(json.dumps(store.cancel(agent=args.agent or os.environ.get("BUS_FROM", ""), seq=args.seq)))
    except ValueError as exc:
        print(f"bus cancel: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_knowledge(args: argparse.Namespace) -> int:
    store = store_mod.BusStore(common.resolve_bus_dir(args.bus_dir))
    fields = ("scope", "key", "kind", "value", "evidence", "reason", "id", "request_id", "since", "explain")
    params = {name: getattr(args, name) for name in fields if getattr(args, name) is not None}
    try:
        if args.depends is not None:
            params["depends"] = [int(n) for n in args.depends.split(",")]
        result = store.knowledge(args.action, agent=args.agent or os.environ.get("BUS_FROM"), **params)
    except ValueError as exc:
        print(f"bus knowledge: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    """artifact and finding: the options given on the command line are the fields."""
    store = store_mod.BusStore(common.resolve_bus_dir(args.bus_dir))
    params = {name: getattr(args, name) for name in args.fields if getattr(args, name) is not None}
    try:
        run = store.artifact if args.command == "artifact" else store.finding
        result = run(args.action, agent=args.agent or os.environ.get("BUS_FROM") or None, **params)
    except ValueError as exc:
        print(f"bus {args.command}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 1 if result.get("ok") is False else 0


def cmd_sections(args: argparse.Namespace) -> int:
    store = store_mod.BusStore(common.resolve_bus_dir(args.bus_dir))
    try:
        print(hybrid.sections(store, args.items, per_selector=args.per_selector))
    except ValueError as exc:
        print(f"bus sections: {exc}", file=sys.stderr)
        return 2
    return 0


def _print_page(store, msgs, args):
    if args.format == "hybrid":
        print(hybrid.render(store, msgs))
    elif args.format in ("symbolic", "adaptive"):
        print(grammar.render(store, msgs, adaptive=args.format == "adaptive", known_version=args.known_version))
    elif msgs or args.format in ("json", "sexp"):
        _print_messages(msgs, args.format)


def cmd_read(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    agent = args.agent or os.environ.get("BUS_FROM", "").strip() or None
    store = store_mod.BusStore(bus_dir)
    try:
        hybrid.check_cursor(args.format, args.update_cursor)
        seqs = None
        if args.seqs is not None:
            raw_parts = [p.strip() for p in args.seqs.split(",") if p.strip()]
            try:
                seqs = [int(p.lstrip("#")) for p in raw_parts]
            except ValueError as exc:
                raise ValueError(f"invalid --seqs value: {args.seqs!r}") from exc
        msgs = store.read(
            agent=agent,
            since=args.since,
            read_all=args.read_all,
            include_self=args.include_self,
            to_me_only=args.to_me_only,
            needs_reply_only=args.needs_reply_only,
            pending_only=args.pending_only,
            topic=args.topic,
            trace_id=args.trace_id,
            act=args.act,
            limit=args.limit,
            update_cursor=args.update_cursor,
            page=args.format in ("symbolic", "adaptive", "hybrid"),
            seqs=seqs,
            oldest=args.oldest,
        )
    except ValueError as exc:
        print(f"bus read: {exc}", file=sys.stderr)
        return 2
    _print_page(store, msgs, args)
    return 0


def cmd_wait(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    agent = args.agent or os.environ.get("BUS_FROM", "").strip() or None
    store = store_mod.BusStore(bus_dir)
    try:
        hybrid.check_cursor(args.format, args.update_cursor or args.watch)
        res = store.wait(
            agent=agent,
            since=args.since,
            to_me_only=args.to_me_only,
            on_lease_free=args.on_lease_free,
            min_interval=args.min_interval,
            max_interval=args.max_interval,
            timeout=args.timeout,
            update_cursor=args.update_cursor,
            parent_pid=args.parent_pid,
            batch_ms=args.batch_ms,
            limit=args.limit,
            topics=args.topic or (),
            not_topics=args.not_topic or (),
            watch=args.watch,
            session=common.resolve_session(args.session) if args.watch else None,
            on_open=None if args.since is not None else lambda seq: print(
                f"bus wait: new watch, it starts after message {seq}. For earlier ones: read --since SEQ",
                file=sys.stderr, flush=True),
        )
    except ValueError as exc:
        print(f"bus wait: {exc}", file=sys.stderr)
        return 2
    if not res["woke"]:
        if res["reason"] == "timeout":
            print("no new message", flush=True)
            return 124
        return 0
    if res["reason"] == "lease_free":
        print(f"lease_free: {res['resource']}", flush=True)
        return 0
    _print_page(store, res["messages"], args)
    if "watch" in res:
        sys.stdout.flush()  # Only delivered messages count as seen.
        store.confirm_watch(res["watch"])
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    store = store_mod.BusStore(bus_dir)
    msgs = store.search(args.query, limit=args.limit, topic=args.topic)
    _print_page(store, msgs, args)
    return 0


def cmd_lease(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    store = store_mod.BusStore(bus_dir)
    owner = args.owner or os.environ.get("BUS_FROM", "").strip() or None
    try:
        session = common.resolve_session(args.session)
        if args.action == "list":
            print(json.dumps(store.list_leases(), indent=2, ensure_ascii=False))
            return 0
        if not args.resource:
            print("bus lease: --resource is required", file=sys.stderr)
            return 2
        if args.action == "get":
            print(json.dumps(store.get_lease(args.resource), indent=2, ensure_ascii=False))
            return 0
        if args.action in ("acquire", "renew"):
            if not owner:
                print("bus lease: --owner or BUS_FROM is required", file=sys.stderr)
                return 2
            if args.wait is not None and args.action != "acquire":
                print("bus lease: --wait is only valid for acquire", file=sys.stderr)
                return 2
            lease = store.acquire_lease(
                resource=args.resource,
                owner=owner,
                purpose=args.purpose or "",
                ttl_s=args.ttl,
                pid=args.pid,
                session=session,
                token=args.token,
                wait_s=args.wait,
            )
            print(json.dumps(lease, indent=2, ensure_ascii=False))
            return 0
        if args.action == "release":
            released = store.release_lease(resource=args.resource, owner=owner, force=args.force,
                                           session=session, token=args.token)
            print(json.dumps({"released": released, "resource": args.resource}))
            return 0
    except store_mod.LeaseConflictError as exc:
        print(json.dumps({"error": "lease_conflict", "message": str(exc), "holder": exc.holder}), file=sys.stderr)
        return 3
    except store_mod.LeaseLostError as exc:
        print(json.dumps({"error": "lease_lost", "message": str(exc)}), file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"bus lease: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_state(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    store = store_mod.BusStore(bus_dir)
    owner = args.owner or os.environ.get("BUS_FROM", "").strip() or None
    try:
        if args.action == "list":
            print(json.dumps(store.list_state(args.prefix or ""), indent=2, ensure_ascii=False))
            return 0
        if not args.key:
            print("bus state: --key is required", file=sys.stderr)
            return 2
        if args.action == "get":
            print(json.dumps(store.get_state(args.key), indent=2, ensure_ascii=False))
            return 0
        if args.action == "delete":
            print(json.dumps({"deleted": store.delete_state(args.key), "key": args.key}))
            return 0
        if args.action == "set":
            if not owner:
                print("bus state: --owner or BUS_FROM is required", file=sys.stderr)
                return 2
            raw_val = args.value if args.value is not None else sys.stdin.read()
            try:
                parsed_val = json.loads(raw_val)
            except json.JSONDecodeError:
                parsed_val = raw_val.strip()
            res = store.set_state(
                key=args.key,
                value=parsed_val,
                owner=owner,
                expected_version=args.expected_version,
                ttl_s=args.ttl,
            )
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0
    except store_mod.VersionConflictError as exc:
        print(json.dumps({"error": "version_conflict", "message": str(exc), "current_version": exc.current_version}), file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"bus state: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_blob(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    store = store_mod.BusStore(bus_dir)
    if args.action == "list":
        print(json.dumps(store.list_blobs(args.limit), indent=2, ensure_ascii=False))
        return 0
    if args.action == "get":
        if not args.blob_id:
            print("bus blob: --id is required", file=sys.stderr)
            return 2
        blob = store.get_blob(args.blob_id)
        if not blob:
            print(f"bus blob: not found: {args.blob_id}", file=sys.stderr)
            return 1
        if args.raw:
            sys.stdout.buffer.write(blob["content"].encode("utf-8"))
            sys.stdout.buffer.flush()
        else:
            print(json.dumps(blob, indent=2, ensure_ascii=False))
        return 0
    if args.action == "put":
        owner = args.owner or os.environ.get("BUS_FROM", "").strip() or "cli"
        content = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.buffer.read().decode("utf-8")
        res = store.put_blob(content=content, created_by=owner, kind=args.kind, label=args.label)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0
    return 2


def cmd_status(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    agent = args.agent or os.environ.get("BUS_FROM", "").strip() or None
    store = store_mod.BusStore(bus_dir)
    snap = store.status(agent=agent)
    if args.format == "json":
        print(json.dumps(snap, indent=2, ensure_ascii=False))
    else:
        print(codec.format_sexp_status(snap))
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    store = store_mod.BusStore(bus_dir)
    report = store.migrate_v1_dir(args.source_dir, dedup_env=not args.no_dedup_env)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def cmd_export_md(args: argparse.Namespace) -> int:
    bus_dir = common.resolve_bus_dir(args.bus_dir)
    store = store_mod.BusStore(bus_dir)
    out_dir = Path(args.out_dir) if args.out_dir else None
    count = store.export_markdown(out_dir=out_dir, since=args.since)
    print(f"Exported {count} messages to Markdown.")
    return 0


def cmd_grammar(args: argparse.Namespace) -> int:
    store = store_mod.BusStore(common.resolve_bus_dir(args.bus_dir))
    body = args.body
    try:
        if args.action in ("encode", "decode", "decode-page") and body is None and not sys.stdin.isatty():
            body = sys.stdin.buffer.read().decode("utf-8")
        result = grammar.command(store, args.action, body=body, version=args.version,
                                 rule=args.rule, agent=args.agent or os.environ.get("BUS_FROM"), result=args.result)
    except ValueError as exc:
        print(f"bus grammar: {exc}", file=sys.stderr)
        return 2
    print(result["body"] if "body" in result else json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    import importlib.util

    mcp_path = Path(__file__).resolve().parent / "bus-mcp.py"
    spec = importlib.util.spec_from_file_location("bus_mcp", mcp_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mcp_argv: list[str] = []
    if args.bus_dir:
        mcp_argv += ["--dir", args.bus_dir]
    if args.agent:
        mcp_argv += ["--agent", args.agent]
    if args.peers:
        mcp_argv += ["--peers", args.peers]
    return int(mod.main(mcp_argv))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="bus.py",
        description="Universal Agent Message Bus v2 (SQLite WAL + S-exp + Leases + Blackboard + MCP).",
    )
    p.add_argument("--dir", dest="bus_dir", default=None, help="Bus directory (default: $AGENT_BUS_DIR or ./.agent-bus)")
    sub = p.add_subparsers(dest="command", required=True)

    # init
    sp = sub.add_parser("init", help="Initialize a v2 SQLite WAL bus directory")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--agents", default="", help="Comma-separated agent names")
    sp.add_argument("--mirror-md", action="store_true", help="Also mirror messages to messages/*.md")
    sp.add_argument("--max-turns", type=int, default=4, help="Default hard turn cap per topic without new refs")
    sp.add_argument("--step-budget", type=int, default=8, help="Default hop budget per reply chain")
    sp.add_argument("--force-protocol", action="store_true")
    sp.set_defaults(func=cmd_init)

    # send
    sp = sub.add_parser("send", help="Publish a validated message")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--from", dest="sender", default=None)
    sp.add_argument("--to", default=None)
    sp.add_argument("--act", "--kind", dest="act", required=True, help="req|rev|ans|ana|prop|stat|fyi|ack|esc (or v1 kind)")
    sp.add_argument("--topic", help="Required for a new thread. Otherwise the topic of the message answered or continued")
    sp.add_argument("--in-reply-to", default=None)
    sp.add_argument("--continues", type=int, metavar="SEQ",
                    help="Stay in the thread of this message without answering it, for example with the next result")
    sp.add_argument("--closes", help="Exact comma-separated request numbers to resolve instead of inferring from parent")
    sp.add_argument("--artifact", action="append", metavar="NAME@VERSION=PATH",
                    help="Put this file version in force with the message (repeatable)")
    sp.add_argument("--expect", action="append", metavar="NAME=REVISION",
                    help="Revision of that artifact name you have seen, 0 for a new one. Needed to replace another agent's version")
    sp.add_argument("--finding", action="append", metavar="'P0..P3 TEXT'",
                    help="Record one review finding, its id is SEQ.N (repeatable)")
    sp.add_argument("--fixed", action="append", help="Comma-separated finding ids that this message closes as fixed (repeatable, like the next three)")
    sp.add_argument("--rejected", action="append", help="Comma-separated finding ids that this message rejects, with the reason in the body")
    sp.add_argument("--accepted", action="append", metavar="ID@REVISION,...",
                    help="Closures that you, the reviewer, confirm, as listed by status and finding list --status unchecked")
    sp.add_argument("--reopened", action="append", metavar="ID@REVISION,...",
                    help="Closures that do not hold, with the reason in the body")
    sp.add_argument("--needs-reply", default="false")
    sp.add_argument("--refs", default="")
    sp.add_argument("--verdict", default=None, help="ACCEPT|REVISE|BLOCKED|GO|NO_GO|NONE")
    sp.add_argument("--confidence", type=float, default=None)
    sp.add_argument("--verified", action="store_true", help="Mark as empirically verified by tool/test")
    sp.add_argument("--assumption", action="append", default=[])
    sp.add_argument("--unknown", action="append", default=[])
    sp.add_argument("--dialect", default="text", choices=store_mod.VALID_DIALECTS)
    sp.add_argument("--trace-id", default=None)
    sp.add_argument("--step-budget", type=int, default=None)
    sp.add_argument("--body", default=None)
    sp.add_argument("--body-file", default=None)
    sp.add_argument("--blob-file", default=None, help="Attach a large file as content-addressed @blob:<id>")
    sp.add_argument("--blob-kind", default="text")
    sp.add_argument("--blob-label", default="")
    sp.add_argument("--no-auto-dedup", action="store_true")
    sp.add_argument("--redact", action="store_true")
    sp.add_argument("--redact-config", default=None)
    sp.add_argument("--max-turns", type=int, default=None)
    sp.add_argument("--force", action="store_true", help="Override turn-cap or step-budget guardrail")
    sp.add_argument("--allow-empty", action="store_true")
    sp.add_argument("--mirror-md", action="store_true")
    sp.add_argument("--format", default="seq", choices=["seq", "sexp", "json"])
    sp.set_defaults(func=cmd_send)

    sp = sub.add_parser("cancel", help="Withdraw a request as its original author")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--agent", default=None)
    sp.add_argument("--seq", type=int, required=True)
    sp.set_defaults(func=cmd_cancel)

    # read
    sp = sub.add_parser("read", help="Read unread or filtered messages")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--agent", default=None)
    sp.add_argument("--since", type=int, default=None)
    sp.add_argument("--seqs", default=None, help="Read exact comma-separated message sequence numbers (ignores cursor/since)")
    sp.add_argument("--oldest", action="store_true", help="With --limit, return the oldest matching messages instead of newest")
    sp.add_argument("--all", dest="read_all", action="store_true", help="Ignore cursor, honor --since")
    sp.add_argument("--include-self", action="store_true")
    sp.add_argument("--to-me-only", action="store_true")
    sp.add_argument("--needs-reply-only", action="store_true", help="Filter on the original needs_reply flag")
    sp.add_argument("--pending-only", action="store_true", help="Show open requests for this agent independently of cursors")
    sp.add_argument("--topic", default=None)
    sp.add_argument("--trace-id", default=None)
    sp.add_argument("--act", default=None)
    sp.add_argument("--limit", type=int, default=0)
    sp.add_argument("--update-cursor", action="store_true")
    sp.add_argument("--known-version", help="Adaptive page dictionary already cached by this reader")
    sp.add_argument("--format", default="sexp", choices=["sexp", "compact", "md", "json", "symbolic", "adaptive", "hybrid"])
    sp.set_defaults(func=cmd_read)

    # wait
    sp = sub.add_parser("wait", help="Adaptive low-latency SQLite watcher")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--agent", default=None)
    sp.add_argument("--since", type=int, default=None, help="Look after this message. With --watch: only where a new watch starts")
    sp.add_argument("--to-me-only", action="store_true")
    sp.add_argument("--watch", action="store_true",
                    help="Go on after the last message that this session got with the same filter (first time: from now on)")
    sp.add_argument("--session", help="Whose watch (default: BUS_SESSION or the id set by the host)")
    sp.add_argument("--topic", action="append", help="Only this topic and what was answered to it, also under another topic (repeatable)")
    sp.add_argument("--not-topic", action="append", help="Everything that --topic would leave out (repeatable)")
    sp.add_argument("--batch-ms", type=int, default=0, help="Optional collection window for non-urgent messages")
    sp.add_argument("--on-lease-free", default=None, help="Also wake when this resource lease is released")
    sp.add_argument("--min-interval", type=float, default=0.2)
    sp.add_argument("--max-interval", type=float, default=2.0)
    sp.add_argument("--timeout", type=float, default=600.0)
    sp.add_argument("--update-cursor", action="store_true")
    sp.add_argument("--parent-pid", type=int, default=None)
    sp.add_argument("--limit", type=int, default=0)
    sp.add_argument("--known-version", help="Adaptive page dictionary already cached by this reader")
    sp.add_argument("--format", default="sexp", choices=["sexp", "compact", "md", "json", "symbolic", "adaptive", "hybrid"])
    sp.set_defaults(func=cmd_wait)

    sp = sub.add_parser("knowledge", help="Evidence-backed shared claims and revision deltas")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("action", choices=ledger.ACTIONS)
    sp.add_argument("--agent", help="Writer identity (or BUS_FROM)")
    sp.add_argument("--scope", help="Context such as a build and scenario")
    sp.add_argument("--key", help="Stable fact name within the scope")
    sp.add_argument("--kind", choices=ledger.KINDS)
    sp.add_argument("--value")
    sp.add_argument("--evidence", help="Local message and 1-based line, e.g. 7:L3")
    sp.add_argument("--depends", help="Comma-separated active claim IDs")
    sp.add_argument("--id", type=int, help="Claim ID")
    sp.add_argument("--reason", help="Reason for refutation or retraction")
    sp.add_argument("--request-id", help="Optional retry key scoped to this writer")
    sp.add_argument("--since", type=int, help="Exclusive knowledge revision")
    sp.add_argument("--explain", action="store_true", default=None, help="Include reasons behind rechecks in show")
    sp.set_defaults(func=cmd_knowledge)

    sp = sub.add_parser("artifact", help="Which version of a named file is in force")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("action", choices=records.ARTIFACT_ACTIONS)
    sp.add_argument("--agent", help="Writer identity (or BUS_FROM)")
    sp.add_argument("--name", help="Stable name without the version, e.g. page-views-ucl")
    sp.add_argument("--version", help="Label of this content, e.g. v3")
    sp.add_argument("--path")
    sp.add_argument("--sha256", help="Refuse the file unless it has this hash")
    sp.add_argument("--message", type=int, help="Message that announced the version")
    sp.add_argument("--expect", type=int, help="set, retire: refuse unless the name is at this revision (0 for a new name)")
    sp.add_argument("--since", type=int, help="list: only rows changed after this log revision")
    sp.add_argument("--note")
    sp.add_argument("--reason", help="Why a retired artifact is no longer in force")
    sp.add_argument("--all", action="store_true", default=None, help="List replaced and retired versions as well")
    sp.set_defaults(func=cmd_record, fields=("name", "version", "path", "sha256", "message", "expect",
                                             "since", "note", "reason", "all"))

    sp = sub.add_parser("finding", help="Review findings and their state")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("action", choices=records.FINDING_ACTIONS)
    sp.add_argument("--agent", help="Writer identity (or BUS_FROM)")
    sp.add_argument("--id", help="Finding id SEQ.N")
    sp.add_argument("--expect", type=int, help="accept, reopen: revision of the closure you have checked (closed.revision)")
    sp.add_argument("--message", type=int, help="add: the review. list: filter. Otherwise the message that says so")
    sp.add_argument("--severity", help="P0, P1, P2 or P3")
    sp.add_argument("--text", help="One line, the details stay in the message")
    sp.add_argument("--artifact", help="NAME@VERSION that carries the fix")
    sp.add_argument("--reason")
    sp.add_argument("--status", choices=records.FILTERS,
                    help="list: default open. unchecked: closed, but not accepted by the reviewer")
    sp.add_argument("--since", type=int, help="list: only findings changed after this log revision, in any status")
    sp.add_argument("--topic")
    sp.add_argument("--owner", help="Who has to act. list also returns findings without an owner")
    sp.add_argument("--reviewer")
    sp.set_defaults(func=cmd_record, fields=("id", "message", "severity", "text", "artifact", "reason",
                                             "status", "topic", "owner", "reviewer", "since", "expect"))

    sp = sub.add_parser("sections", help="Fetch exact text without advancing a cursor")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--per-selector", action="store_true", help="Return one row per selector, including repeats")
    sp.add_argument("items", metavar="SEQ:s1,s2|SEQ:?text|SEQ:*", nargs="+")
    sp.set_defaults(func=cmd_sections)

    # search
    sp = sub.add_parser("search", help="FTS5 full-text search across bus history")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("query")
    sp.add_argument("--topic", default=None)
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--format", default="compact", choices=["sexp", "compact", "md", "json", "hybrid"])
    sp.set_defaults(func=cmd_search)

    # lease
    sp = sub.add_parser("lease", help="Manage atomic TTL+PID resource leases")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("action", choices=["acquire", "renew", "release", "get", "list"])
    sp.add_argument("--resource", "-r", default=None)
    sp.add_argument("--owner", default=None)
    sp.add_argument("--purpose", default="")
    sp.add_argument("--ttl", type=float, default=600.0)
    sp.add_argument("--wait", type=float, default=None, help="acquire: wait up to SECONDS in a FIFO queue")
    sp.add_argument("--pid", type=int, default=None)
    sp.add_argument("--session", help="Which session of the owner is asking (default: BUS_SESSION or the id set by the host)")
    sp.add_argument("--token", help="Token printed by acquire: renew or release exactly that acquisition")
    sp.add_argument("--force", action="store_true", help="release: also a lease of somebody else")
    sp.set_defaults(func=cmd_lease)

    # state
    sp = sub.add_parser("state", help="Manage versioned shared Blackboard state")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("action", choices=["get", "set", "delete", "list"])
    sp.add_argument("--key", "-k", default=None)
    sp.add_argument("--value", "-v", default=None)
    sp.add_argument("--owner", default=None)
    sp.add_argument("--expected-version", type=int, default=None)
    sp.add_argument("--ttl", type=float, default=None)
    sp.add_argument("--prefix", default="")
    sp.set_defaults(func=cmd_state)

    # blob
    sp = sub.add_parser("blob", help="Content-addressable Claim-Check blob store")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("action", choices=["put", "get", "list"])
    sp.add_argument("--id", dest="blob_id", default=None)
    sp.add_argument("--file", default=None)
    sp.add_argument("--kind", default="text")
    sp.add_argument("--label", default="")
    sp.add_argument("--owner", default=None)
    sp.add_argument("--raw", action="store_true")
    sp.add_argument("--limit", type=int, default=30)
    sp.set_defaults(func=cmd_blob)

    # status
    sp = sub.add_parser("status", help="Compact operational snapshot")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--agent", default=None)
    sp.add_argument("--format", default="sexp", choices=["sexp", "json"])
    sp.set_defaults(func=cmd_status)

    # migrate
    sp = sub.add_parser("migrate", help="Import a v1 filesystem bus into SQLite WAL")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("source_dir", help="Path to existing v1 bus directory containing messages/")
    sp.add_argument("--no-dedup-env", action="store_true")
    sp.set_defaults(func=cmd_migrate)

    # export-md
    sp = sub.add_parser("export-md", help="Export SQLite messages to Markdown files")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--out", dest="out_dir", default=None)
    sp.add_argument("--since", type=int, default=0)
    sp.set_defaults(func=cmd_export_md)

    sp = sub.add_parser("grammar", help="Learn versioned symbolic rules, or encode/decode one term")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("action", choices=["show", "history", "preview", "evolve", "pin", "resume", "encode", "decode", "decode-page", "feedback"])
    sp.add_argument("--body", help="Term, frame or page (defaults to stdin)")
    sp.add_argument("--version", help="Grammar ID for show, encode, feedback or pin (base for no rules)")
    sp.add_argument("--rule", type=int, help="Zero-based rule index for feedback")
    sp.add_argument("--agent", help="Agent submitting feedback (default: BUS_FROM)")
    sp.add_argument("--result", choices=["ok", "fail"], help="Whether the rule was understood correctly")
    sp.set_defaults(func=cmd_grammar)

    # mcp
    sp = sub.add_parser("mcp", help="Run zero-dependency MCP stdio server")
    sp.add_argument("--dir", dest="bus_dir", default=argparse.SUPPRESS)
    sp.add_argument("--agent", default=None)
    sp.add_argument("--peers", default=None)
    sp.set_defaults(func=cmd_mcp)

    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
