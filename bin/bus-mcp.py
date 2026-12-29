#!/usr/bin/env python3
"""Zero-dependency MCP (Model Context Protocol) server for Universal Agent Message Bus v2.

Speaks standard JSON-RPC 2.0 over newline-delimited stdio using Python 3.9+ stdlib only.
Works drop-in with Claude Code, Antigravity, OpenAI Codex CLI, Cursor, Windsurf, or any MCP host.

Example MCP client config:
    {
      "command": "python",
      "args": ["<repo>/bin/bus-mcp.py", "--dir", "/path/to/.agent-bus", "--agent", "claude"]
    }
"""

from __future__ import annotations

import argparse
import json
import os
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

SERVER_NAME = "universal-agent-message-bus"
SERVER_VERSION = "2.0.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "bus_status",
        "description": (
            "Get a compact situational briefing of the bus: active resource leases, "
            "shared blackboard state, peer cursors, unread count, and pending replies."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": "Reader agent ID (defaults to server --agent / BUS_FROM)."},
                "format": {"type": "string", "enum": ["sexp", "json"], "default": "sexp"},
            },
        },
    },
    {
        "name": "bus_cancel",
        "description": "Withdraw a request written by the configured server identity. Keeps history.",
        "inputSchema": {"type": "object", "properties": {
            "seq": {"type": "integer", "minimum": 1}
        }, "required": ["seq"], "additionalProperties": False},
    },
    {
        "name": "bus_send",
        "description": (
            "Publish an immutable message to the bus with schema validation, hard turn-cap & "
            "step-budget guardrails, epistemic metadata, redaction, and auto env-blob deduplication."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "from": {"type": "string", "description": "Sender agent ID (defaults to server --agent / BUS_FROM)."},
                "to": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Recipient agent IDs or ['all']. Defaults to BUS_PEERS minus self, else ['all'].",
                },
                "act": {
                    "type": "string",
                    "description": "Canonical speech act (req|rev|ans|ana|prop|stat|fyi|ack|esc) or v1 kind.",
                },
                "topic": {"type": "string", "description": "Short topic slug (auto-normalized to kebab-case). "
                          "Without it the topic of the message answered or continued."},
                "body": {"type": "string", "description": "Concise factual body (plain text or sexp AST)."},
                "needs_reply": {"type": "boolean", "default": False},
                "closes": {"type": "array", "items": {"type": "integer", "minimum": 1},
                           "minItems": 1, "uniqueItems": True,
                           "description": "Explicitly resolve only these requests. Requires the configured recipient identity."},
                "artifacts": {"type": "array", "items": {"type": "string"},
                              "description": "NAME@VERSION=ABSOLUTE_PATH entries that this message puts in force."},
                "expect": {"type": "array", "items": {"type": "string"},
                           "description": "NAME=REVISION you have seen, 0 for a new name. Needed to replace another agent's version."},
                "findings": {"type": "array", "items": {"type": "string"},
                             "description": "Review findings as 'P0..P3 one line'. Their ids are SEQ.1, SEQ.2 and so on."},
                "fixed": {"type": "array", "items": {"type": "string"}, "description": "Finding ids closed as fixed."},
                "rejected": {"type": "array", "items": {"type": "string"},
                             "description": "Finding ids rejected, with the reason in the body."},
                "accepted": {"type": "array", "items": {"type": "string"},
                             "description": "Closures that you, the reviewer, confirm, as ID@REVISION from bus_status."},
                "reopened": {"type": "array", "items": {"type": "string"},
                             "description": "Closures that do not hold, as ID@REVISION, with the reason in the body."},
                "in_reply_to": {"type": ["integer", "string", "null"], "description": "Parent seq number if replying."},
                "continues": {"type": "integer", "minimum": 1,
                              "description": "Stay in the thread of this message without answering it, e.g. with the next result."},
                "refs": {"type": "array", "items": {"type": "string"}, "description": "File:line, commit SHAs, seqs, or @blob refs."},
                "verdict": {"type": "string", "enum": ["", "NONE", "ACCEPT", "REVISE", "BLOCKED", "GO", "NO_GO"]},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "verified": {"type": "boolean", "default": False, "description": "True if backed by actual tool/test execution."},
                "assumptions": {"type": "array", "items": {"type": "string"}},
                "unknowns": {"type": "array", "items": {"type": "string"}},
                "dialect": {"type": "string", "enum": ["text", "sexp", "md", "symbolic", "hybrid"], "default": "text",
                            "description": "symbolic accepts a JSON array [operator,...args] or a versioned frame. Hybrid marks report lines with !decision or !goal, !ask, !blocker, !conflict, !unknown (use - for none), optionally !metric, !condition and !ref."},
                "auto_dedup_env": {"type": "boolean", "default": True},
                "blob_payload": {"type": "string", "description": "Optional large config/log/diff to store deduplicated as @blob:<id>."},
                "blob_kind": {"type": "string", "default": "text"},
                "blob_label": {"type": "string", "default": ""},
                "redact": {"type": "boolean", "default": True},
                "force": {"type": "boolean", "default": False, "description": "Override turn-cap or step-budget guard."},
                "format": {"type": "string", "enum": ["sexp", "json"], "default": "sexp"},
            },
            "required": ["act", "body"],
        },
    },
    {
        "name": "bus_read",
        "description": (
            "Read messages. symbolic and adaptive preview oldest-first pages. Adaptive pages decode "
            "via bus_grammar decode-page. Only unfiltered reads can advance the chosen inbox or feed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string"},
                "since": {"type": "integer", "description": "Read messages with seq > since (overrides cursor)."},
                "all": {"type": "boolean", "default": False},
                "include_self": {"type": "boolean", "default": False},
                "to_me_only": {"type": "boolean", "default": True},
                "needs_reply_only": {"type": "boolean", "default": False},
                "pending_only": {"type": "boolean", "default": False,
                                 "description": "Preview current open requests for this agent across both cursors."},
                "topic": {"type": "string"},
                "trace_id": {"type": "string"},
                "act": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
                "update_cursor": {"type": "boolean", "description": "Defaults to false for symbolic and adaptive previews. Hybrid is always preview-only. Other formats default to true."},
                "known_version": {"type": "string", "description": "Adaptive dictionary ID already cached"},
                "format": {"type": "string", "enum": ["sexp", "compact", "md", "json", "symbolic", "adaptive", "hybrid"], "default": "sexp"},
            },
        },
    },
    {
        "name": "bus_wait",
        "description": (
            "Block with sub-second adaptive SQLite wakeup until a new peer message arrives "
            "or a named resource lease becomes free."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string"},
                "since": {"type": "integer"},
                "to_me_only": {"type": "boolean", "default": True},
                "watch": {"type": "boolean", "default": False, "description":
                          "Go on after the last message this session got with the same filter. since is then only the start of a new watch, without it a new one starts at the newest message."},
                "topics": {"type": "array", "items": {"type": "string"}, "description":
                           "Only these topics and what was answered to them, also under another topic."},
                "not_topics": {"type": "array", "items": {"type": "string"}, "description": "Everything that topics would leave out."},
                "batch_ms": {"type": "integer", "minimum": 0, "default": 0},
                "on_lease_free": {"type": "string", "description": "Also wake up if this resource lease becomes free."},
                "timeout": {"type": "number", "default": 60.0},
                "update_cursor": {"type": "boolean", "default": False},
                "known_version": {"type": "string", "description": "Adaptive dictionary ID already cached"},
                "limit": {"type": "integer", "minimum": 0, "default": 0},
                "format": {"type": "string", "enum": ["sexp", "compact", "md", "json", "symbolic", "adaptive", "hybrid"], "default": "sexp"},
            },
        },
    },
    {
        "name": "bus_knowledge",
        "description": ("Read or update shared claims. show and history use knowledge revisions. "
                        "Writes use the configured server identity and require a local SEQ:Lnumber citation. "
                        "assert requires scope, key, kind and value. Verify another author's claim with id. "
                        "refute and retract also require a reason. evidence retrieves the cited lines by id."),
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["action"],
                        "properties": {
                            "action": {"type": "string", "enum": list(ledger.ACTIONS)},
                            "scope": {"type": "string"}, "key": {"type": "string"},
                            "kind": {"type": "string", "enum": list(ledger.KINDS)},
                            "value": {"type": "string"}, "reason": {"type": "string"},
                            "id": {"type": "integer", "minimum": 1},
                            "evidence": {"type": "string"},
                            "depends": {"type": "array", "items": {"type": "integer", "minimum": 1}},
                            "since": {"type": "integer", "minimum": 0},
                            "request_id": {"type": "string"},
                            "explain": {"type": "boolean", "description": "Include recheck causes in show."},
                        }},
    },
    {
        "name": "bus_artifact",
        "description": ("Which version of a named file is in force. set needs name, version and an absolute path, "
                        "hashes the file and replaces the older version. check compares the files on disk with "
                        "the recorded hashes. list with all=true includes replaced and retired versions."),
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["action"], "properties": {
            "action": {"type": "string", "enum": list(records.ARTIFACT_ACTIONS)},
            "name": {"type": "string"}, "version": {"type": "string"}, "path": {"type": "string"},
            "sha256": {"type": "string"}, "message": {"type": "integer", "minimum": 1},
            "expect": {"type": "integer", "minimum": 0,
                       "description": "Refuse unless the name is at this revision, 0 for a new name."},
            "since": {"type": "integer", "minimum": 0},
            "note": {"type": "string"}, "reason": {"type": "string"}, "all": {"type": "boolean"}}},
    },
    {
        "name": "bus_finding",
        "description": ("Review findings with a state. add needs message, severity and text. fix needs the message or "
                        "the artifact NAME@VERSION that closed it, reject and reopen a reason or a message. "
                        "accept is for the reviewer. accept and reopen need expect, the closed.revision of the "
                        "closure they answer. "
                        "list returns open findings, filtered by topic, owner, reviewer, message or status."),
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["action"], "properties": {
            "action": {"type": "string", "enum": list(records.FINDING_ACTIONS)},
            "id": {"type": "string", "description": "SEQ.N"}, "expect": {"type": "integer", "minimum": 1}, "message": {"type": "integer", "minimum": 1},
            "severity": {"type": "string", "enum": list(records.SEVERITIES)}, "text": {"type": "string"},
            "artifact": {"type": "string"}, "reason": {"type": "string"},
            "status": {"type": "string", "enum": list(records.FILTERS)},
            "since": {"type": "integer", "minimum": 0, "description": "Only findings changed after this revision."},
            "topic": {"type": "string"}, "owner": {"type": "string"}, "reviewer": {"type": "string"}}},
    },
    {
        "name": "bus_sections",
        "description": "Retrieve exact sections from a hybrid preview, or the full source. Batch selectors such as ['7:s2,s3','8:*','9:?literal']. One row per message. matches maps 1-based selector positions to IDs. No cursor changes.",
        "inputSchema": {"type": "object", "required": ["items"], "properties": {
            "per_selector": {"type": "boolean", "default": False},
            "items": {"type": "array", "minItems": 1, "items": {"type": "string"}}}},
    },
    {
        "name": "bus_search",
        "description": "Fast FTS5 full-text search across historical bus messages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "FTS5 query string (words, phrases, prefix*)."},
                "topic": {"type": "string"},
                "limit": {"type": "integer", "default": 15},
                "format": {"type": "string", "enum": ["sexp", "compact", "md", "json", "hybrid"], "default": "compact"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "bus_lease",
        "description": (
            "Manage atomic exclusive resource leases (e.g. build-slot, gpu-bench, deploy-target) "
            "with TTL expiry and automatic dead-PID reaping to prevent colliding agent runs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["acquire", "renew", "release", "get", "list"]},
                "resource": {"type": "string", "description": "Resource name (required except for 'list')."},
                "owner": {"type": "string", "description": "Lease owner agent ID (defaults to server --agent)."},
                "purpose": {"type": "string", "default": ""},
                "ttl_s": {"type": "number", "default": 600.0},
                "pid": {"type": "integer", "description": "Optional OS PID for automatic dead-process reaping."},
                "token": {"type": "string", "description": "From acquire: renew or release exactly that acquisition."},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["action"],
        },
    },
    {
        "name": "bus_state",
        "description": (
            "Read or update the shared versioned Blackboard (key-value JSON state with optimistic "
            "concurrency via expected_version) so agents share a single source of truth."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["get", "set", "delete", "list"]},
                "key": {"type": "string"},
                "value": {"description": "JSON value for 'set'."},
                "owner": {"type": "string"},
                "expected_version": {"type": "integer", "description": "Optimistic lock version check (0 for new key)."},
                "ttl_s": {"type": "number"},
                "prefix": {"type": "string", "default": ""},
            },
            "required": ["action"],
        },
    },
    {
        "name": "bus_blob",
        "description": (
            "Content-addressable Claim-Check blob store (`@blob:<id>`) for large repeated "
            "configs, env dumps, logs, or patches without bloating message tokens."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["put", "get", "list"]},
                "blob_id": {"type": "string", "description": "Blob ID or '@blob:<id>' for 'get'."},
                "content": {"type": "string", "description": "Payload content for 'put'."},
                "kind": {"type": "string", "default": "text"},
                "label": {"type": "string", "default": ""},
                "created_by": {"type": "string"},
                "limit": {"type": "integer", "default": 30},
            },
            "required": ["action"],
        },
    },
    {
        "name": "bus_grammar",
        "description": (
            "Inspect and evolve symbolic terms. show returns typed templates (n number, s string, b bool, z null, t uncoded subtree). "
            "A frame @ID [rule,...leaves] uses a zero-based rule and depth-first leaves. "
            "Use decode before acting on unfamiliar frames. preview is read-only. evolve may activate validated rules. "
            "For feedback supply version, rule and result. A fail retires that rule unless pinned."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["show", "history", "preview", "evolve", "encode", "decode", "decode-page", "feedback"]},
                "version": {"type": "string", "description": "Grammar ID for show, encode or feedback"},
                "rule": {"type": "integer", "minimum": 0},
                "result": {"type": "string", "enum": ["ok", "fail"]},
                "body": {"type": "string", "description": "JSON term, frame or adaptive page for decode-page"},
            },
            "required": ["action"],
        },
    },
]

SEND_PROPERTIES = next(t for t in TOOLS if t["name"] == "bus_send")["inputSchema"]["properties"]

RESOURCES: list[dict[str, Any]] = [
    {
        "uri": "bus://knowledge",
        "name": "Shared knowledge protocol",
        "description": "Ledger actions, evidence and recovery after a restart.",
        "mimeType": "text/markdown",
    },
    {
        "uri": "bus://hybrid",
        "name": "Hybrid report language",
        "description": "Marked facts, evidence, and partial reads of technical reports.",
        "mimeType": "text/markdown",
    },
    {
        "uri": "bus://symbolic",
        "name": "Symbolic Language Specification",
        "description": "Terms, learned productions, version handling and feedback.",
        "mimeType": "text/markdown",
    },
    {
        "uri": "bus://protocol",
        "name": "Bus Protocol Specification",
        "description": "Operating rules, sexp-v1 wire dialect, leases, and blackboard guidelines.",
        "mimeType": "text/markdown",
    },
    {
        "uri": "bus://status",
        "name": "Live Bus Status (sexp)",
        "description": "Compact operational snapshot: active leases, blackboard state, cursors, pending replies.",
        "mimeType": "text/plain",
    },
    {
        "uri": "bus://leases",
        "name": "Active Resource Leases",
        "description": "JSON list of currently active exclusive resource leases.",
        "mimeType": "application/json",
    },
    {
        "uri": "bus://state",
        "name": "Shared Blackboard State",
        "description": "JSON list of current versioned blackboard keys.",
        "mimeType": "application/json",
    },
    {
        "uri": "bus://messages/recent",
        "name": "Recent Messages (sexp)",
        "description": "Last 20 bus messages rendered in compact sexp-v1 format.",
        "mimeType": "text/plain",
    },
]


class BusMCPServer:
    """Stateless-per-call JSON-RPC 2.0 MCP server backed by BusStore (SQLite WAL)."""

    def __init__(self, bus_dir: Path, default_agent: str | None = None, peers: list[str] | None = None,
                 session: str | None = None) -> None:
        self.store = store_mod.BusStore(bus_dir)
        self.store.ensure_initialized()
        self.default_agent = common.validate_agent_name(default_agent) if default_agent else None
        self.session = common.resolve_session(session)
        self.peers = [common.validate_agent_name(p) for p in (peers or []) if p.strip()]

    def _resolve_agent(self, explicit: str | None) -> str | None:
        raw = (explicit or "").strip() or self.default_agent or os.environ.get("BUS_FROM", "").strip()
        return common.validate_agent_name(raw) if raw else None

    @staticmethod
    def _absolute(path: Any) -> None:
        # The caller does not know the working directory of this server.
        if not isinstance(path, str) or not Path(path).expanduser().is_absolute():
            raise ValueError("an artifact path must be absolute")

    def _resolve_recipients(self, sender: str, explicit_to: list[str] | None) -> list[str]:
        if explicit_to:
            return explicit_to
        if self.peers:
            others = [p for p in self.peers if p != sender]
            if others:
                return others
        peers_env = os.environ.get("BUS_PEERS", "").strip()
        if peers_env:
            others = [common.validate_agent_name(p) for p in peers_env.split(",") if p.strip() and p.strip().lower() != sender]
            if others:
                return others
        return ["all"]

    @staticmethod
    def _format_messages(msgs: list[dict[str, Any]], fmt: str) -> str:
        if fmt == "json":
            return json.dumps(msgs, ensure_ascii=False, indent=2)
        if fmt == "compact":
            return "\n".join(codec.format_compact_line(m) for m in msgs) if msgs else "(no messages)"
        if fmt == "md":
            if not msgs:
                return "(no messages)"
            return ("\n" + "=" * 72 + "\n").join(codec.format_markdown_message(m).rstrip() for m in msgs)
        return codec.format_sexp_messages(msgs)

    def _format_wait(self, res: dict[str, Any], args: dict[str, Any]) -> str:
        fmt = args.get("format", "sexp")
        if fmt == "json":
            return json.dumps(res, ensure_ascii=False, indent=2)
        if not res["woke"]:
            return f"(wait :woke false :reason {res['reason']})"
        if res["reason"] == "lease_free":
            return f"(wait :woke true :reason lease_free :resource {res['resource']})"
        if fmt == "hybrid":
            return hybrid.render(self.store, res["messages"])
        if fmt in ("symbolic", "adaptive"):
            return grammar.render(self.store, res["messages"], adaptive=fmt == "adaptive",
                                  known_version=args.get("known_version"))
        return self._format_messages(res["messages"], fmt)

    def call_tool(self, name: str, args: dict[str, Any], delivered: list[dict[str, Any]] | None = None) -> tuple[str, bool]:
        """Run one tool. Watches to confirm once the response is written are added to delivered."""
        try:
            if name == "bus_grammar":
                action = str(args["action"])
                if action not in ("show", "history", "preview", "evolve", "encode", "decode", "decode-page", "feedback"):
                    raise ValueError("unsupported grammar action")
                result = grammar.command(self.store, action, body=args.get("body"), version=args.get("version"),
                                         rule=args.get("rule"), agent=self._resolve_agent(None), result=args.get("result"))
                if "body" in result:
                    return result["body"], False
                return json.dumps(result, ensure_ascii=False, separators=(",", ":")), False

            if name == "bus_cancel":
                author = self._resolve_agent(None)
                if not author or "agent" in args:
                    raise ValueError("bus_cancel requires a server identity and accepts no agent override")
                if type(args["seq"]) is not int or args["seq"] < 1:
                    raise ValueError("expected a positive sequence number")
                result = self.store.cancel(agent=author, seq=args["seq"])
                return json.dumps(result), False

            if name == "bus_status":
                agent = self._resolve_agent(args.get("agent"))
                snap = self.store.status(agent=agent)
                fmt = args.get("format", "sexp")
                if fmt == "json":
                    return json.dumps(snap, ensure_ascii=False, indent=2), False
                return codec.format_sexp_status(snap), False

            if name == "bus_send":
                sender = self._resolve_agent(args.get("from"))
                if not sender:
                    return "error: 'from' agent is required (or pass --agent / BUS_FROM)", True
                identity = self._resolve_agent(None)
                if identity and sender != identity and (args.get("in_reply_to") is not None or "continues" in args):
                    raise ValueError("a reply or continuation must use the configured server identity")
                if "closes" in args and (sender != identity or args["closes"] is None):
                    raise ValueError("closes requires the configured server identity and a list of request numbers")
                # A dropped field would lose data without a word, as servers before the records do.
                unknown = set(args) - set(SEND_PROPERTIES)
                if unknown:
                    raise ValueError(f"unknown bus_send fields: {', '.join(sorted(unknown))}")
                recorded = {k: args.get(k) for k in records.SEND_FIELDS}
                if any(recorded.values()) and sender != identity:
                    raise ValueError("artifact and finding records require the configured server identity")
                for spec in recorded["artifacts"] or []:
                    self._absolute(records.parse_artifact(spec)["path"])
                recipients = self._resolve_recipients(sender, args.get("to"))
                msg = self.store.send(
                    sender=sender,
                    recipients=recipients,
                    act_or_kind=str(args["act"]),
                    topic=str(args["topic"]) if args.get("topic") is not None else None,
                    body=str(args.get("body", "")),
                    needs_reply=bool(args.get("needs_reply", False)),
                    in_reply_to=args.get("in_reply_to"),
                    continues=args.get("continues"),
                    closes=args.get("closes"),
                    **recorded,
                    refs=args.get("refs") or [],
                    verdict=args.get("verdict"),
                    confidence=args.get("confidence"),
                    verified=bool(args.get("verified", False)),
                    assumptions=args.get("assumptions") or [],
                    unknowns=args.get("unknowns") or [],
                    dialect=str(args.get("dialect", "text")),
                    auto_dedup_env=bool(args.get("auto_dedup_env", True)),
                    blob_payload=args.get("blob_payload"),
                    blob_kind=str(args.get("blob_kind", "text")),
                    blob_label=str(args.get("blob_label", "")),
                    redact=bool(args.get("redact", True)),
                    force=bool(args.get("force", False)),
                )
                fmt = args.get("format", "sexp")
                if fmt == "json":
                    return json.dumps(msg, ensure_ascii=False, indent=2), False
                if msg["dialect"] == "hybrid":
                    carried = "".join(f" :{k} ({' '.join(msg[k])})" for k in records.FIELDS if msg.get(k))
                    return f"(sent :seq {msg['seq']} :tr {msg['trace_id']} :b {msg['step_budget']}{carried})", False
                return f"(sent :seq {msg['seq']} :tr {msg['trace_id']} :b {msg['step_budget']})\n{codec.format_sexp_message(msg)}", False

            if name == "bus_read":
                agent = self._resolve_agent(args.get("agent"))
                symbolic = args.get("format") in ("symbolic", "adaptive")
                preview = args.get("format") == "hybrid"
                hybrid.check_cursor(args.get("format"), args.get("update_cursor"))
                update_cursor = bool(args.get("update_cursor", not (symbolic or preview))) and agent is not None
                msgs = self.store.read(
                    agent=agent,
                    since=args.get("since"),
                    read_all=bool(args.get("all", False)),
                    include_self=bool(args.get("include_self", False)),
                    to_me_only=bool(args.get("to_me_only", True)),
                    needs_reply_only=bool(args.get("needs_reply_only", False)),
                    pending_only=bool(args.get("pending_only", False)),
                    topic=args.get("topic"),
                    trace_id=args.get("trace_id"),
                    act=args.get("act"),
                    limit=int(args.get("limit", 20)),
                    update_cursor=update_cursor,
                    page=symbolic or preview,
                )
                if preview:
                    return hybrid.render(self.store, msgs), False
                if symbolic:
                    return grammar.render(self.store, msgs, adaptive=args["format"] == "adaptive",
                                          known_version=args.get("known_version")), False
                return self._format_messages(msgs, args.get("format", "sexp")), False

            if name == "bus_wait":
                agent = self._resolve_agent(args.get("agent"))
                hybrid.check_cursor(args.get("format"), args.get("update_cursor") or args.get("watch"))
                res = self.store.wait(
                    agent=agent,
                    since=args.get("since"),
                    to_me_only=bool(args.get("to_me_only", True)),
                    on_lease_free=args.get("on_lease_free"),
                    batch_ms=args.get("batch_ms", 0),
                    timeout=float(args.get("timeout", 60.0)),
                    limit=int(args.get("limit", 0)),
                    update_cursor=bool(args.get("update_cursor", False)),
                    topics=args.get("topics") or (),
                    not_topics=args.get("not_topics") or (),
                    watch=bool(args.get("watch", False)),
                    session=self.session,
                )
                text = self._format_wait(res, args)
                if "watch" in res and delivered is not None:
                    delivered.append(res["watch"])  # Not before the text exists.
                return text, False

            if name == "bus_knowledge":
                if "agent" in args or "from" in args or "redact" in args:
                    raise ValueError("use the configured server identity and redaction rules")
                if "action" not in args:
                    raise ValueError("missing action")
                result = self.store.knowledge(agent=self._resolve_agent(None), **args)
                return json.dumps(result, ensure_ascii=False, separators=(",", ":")), False

            if name in ("bus_artifact", "bus_finding"):
                if "agent" in args or "from" in args or "redact" in args:
                    raise ValueError("use the configured server identity and redaction rules")
                if "action" not in args:
                    raise ValueError("missing action")
                if args.get("path") is not None:
                    self._absolute(args["path"])
                run = self.store.artifact if name == "bus_artifact" else self.store.finding
                result = run(agent=self._resolve_agent(None), **args)
                return json.dumps(result, ensure_ascii=False, separators=(",", ":")), False

            if name == "bus_sections":
                return hybrid.sections(self.store, args["items"], per_selector=args.get("per_selector", False)), False

            if name == "bus_search":
                msgs = self.store.search(
                    str(args["query"]),
                    limit=int(args.get("limit", 15)),
                    topic=args.get("topic"),
                )
                if args.get("format") == "hybrid":
                    return hybrid.render(self.store, msgs), False
                return self._format_messages(msgs, args.get("format", "compact")), False

            if name == "bus_lease":
                action = str(args["action"])
                if action == "list":
                    return json.dumps(self.store.list_leases(), ensure_ascii=False, indent=2), False
                resource = args.get("resource")
                if not resource:
                    return "error: 'resource' is required", True
                if action == "get":
                    return json.dumps(self.store.get_lease(str(resource)), ensure_ascii=False, indent=2), False
                owner = self._resolve_agent(args.get("owner"))
                if action in ("acquire", "renew"):
                    if not owner:
                        return "error: 'owner' is required (or configure --agent / BUS_FROM)", True
                    lease = self.store.acquire_lease(
                        resource=str(resource),
                        owner=owner,
                        purpose=str(args.get("purpose", "")),
                        ttl_s=float(args.get("ttl_s", 600.0)),
                        pid=args.get("pid"),
                        session=self.session,
                        token=args.get("token"),
                    )
                    return json.dumps(lease, ensure_ascii=False, indent=2), False
                if action == "release":
                    released = self.store.release_lease(
                        resource=str(resource),
                        owner=owner,
                        force=bool(args.get("force", False)),
                        session=self.session,
                        token=args.get("token"),
                    )
                    return json.dumps({"released": released, "resource": resource}, ensure_ascii=False), False
                return f"error: unknown lease action {action!r}", True

            if name == "bus_state":
                action = str(args["action"])
                if action == "list":
                    return json.dumps(self.store.list_state(str(args.get("prefix", ""))), ensure_ascii=False, indent=2), False
                key = args.get("key")
                if not key:
                    return "error: 'key' is required", True
                if action == "get":
                    return json.dumps(self.store.get_state(str(key)), ensure_ascii=False, indent=2), False
                if action == "delete":
                    return json.dumps({"deleted": self.store.delete_state(str(key)), "key": key}), False
                if action == "set":
                    owner = self._resolve_agent(args.get("owner"))
                    if not owner:
                        return "error: 'owner' is required (or configure --agent / BUS_FROM)", True
                    res = self.store.set_state(
                        key=str(key),
                        value=args.get("value"),
                        owner=owner,
                        expected_version=args.get("expected_version"),
                        ttl_s=args.get("ttl_s"),
                    )
                    return json.dumps(res, ensure_ascii=False, indent=2), False
                return f"error: unknown state action {action!r}", True

            if name == "bus_blob":
                action = str(args["action"])
                if action == "list":
                    return json.dumps(self.store.list_blobs(int(args.get("limit", 30))), ensure_ascii=False, indent=2), False
                if action == "get":
                    blob_id = args.get("blob_id")
                    if not blob_id:
                        return "error: 'blob_id' is required", True
                    return json.dumps(self.store.get_blob(str(blob_id)), ensure_ascii=False, indent=2), False
                if action == "put":
                    content = args.get("content")
                    if content is None:
                        return "error: 'content' is required", True
                    owner = self._resolve_agent(args.get("created_by")) or "unknown"
                    res = self.store.put_blob(
                        content=str(content),
                        created_by=owner,
                        kind=str(args.get("kind", "text")),
                        label=str(args.get("label", "")),
                    )
                    return json.dumps(res, ensure_ascii=False, indent=2), False
                return f"error: unknown blob action {action!r}", True

            return f"error: unknown tool {name!r}", True

        except store_mod.LeaseConflictError as exc:
            return json.dumps({"error": "lease_conflict", "message": str(exc), "holder": exc.holder}, ensure_ascii=False), True
        except store_mod.LeaseLostError as exc:
            return json.dumps({"error": "lease_lost", "message": str(exc)}, ensure_ascii=False), True
        except store_mod.VersionConflictError as exc:
            return json.dumps({"error": "version_conflict", "message": str(exc), "current_version": exc.current_version}, ensure_ascii=False), True
        except store_mod.TurnCapExceededError as exc:
            return json.dumps({"error": "turn_cap_exceeded", "message": str(exc)}, ensure_ascii=False), True
        except store_mod.StepBudgetExhaustedError as exc:
            return json.dumps({"error": "step_budget_exhausted", "message": str(exc)}, ensure_ascii=False), True
        except (ValueError, KeyError, store_mod.BusError) as exc:
            return json.dumps({"error": "invalid_request", "message": str(exc)}, ensure_ascii=False), True

    def read_resource(self, uri: str) -> tuple[str, str]:
        documents = {"bus://protocol": "PROTOCOL.md", "bus://symbolic": "SYMBOLIC.md",
                     "bus://hybrid": "HYBRID.md", "bus://knowledge": "KNOWLEDGE.md"}
        if uri in documents:
            filename = documents[uri]
            local_proto = self.store.bus_dir / filename
            repo_proto = Path(__file__).resolve().parent.parent / filename
            target = local_proto if local_proto.is_file() else repo_proto
            text = target.read_text(encoding="utf-8") if target.is_file() else f"{filename} not found"
            return text, "text/markdown"
        if uri == "bus://status":
            return codec.format_sexp_status(self.store.status(agent=self.default_agent)), "text/plain"
        if uri == "bus://leases":
            return json.dumps(self.store.list_leases(), ensure_ascii=False, indent=2), "application/json"
        if uri == "bus://state":
            return json.dumps(self.store.list_state(), ensure_ascii=False, indent=2), "application/json"
        if uri == "bus://messages/recent":
            msgs = self.store.read(read_all=True, include_self=True, limit=20)
            return codec.format_sexp_messages(msgs), "text/plain"
        raise KeyError(f"unknown resource URI: {uri}")

    def handle_request(self, req: dict[str, Any], delivered: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications carry no id and must not receive a response.
        if req_id is None:
            return None

        def ok(result: Any) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        def err(code: int, message: str) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

        if method == "initialize":
            client_ver = params.get("protocolVersion", SUPPORTED_PROTOCOL_VERSIONS[0])
            proto_ver = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
            return ok(
                {
                    "protocolVersion": proto_ver,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                }
            )

        if method == "ping":
            return ok({})

        if method == "tools/list":
            return ok({"tools": TOOLS})

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            text, is_error = self.call_tool(tool_name, tool_args, delivered)
            if is_error and delivered:
                delivered.clear()  # An error reply delivers no messages.
            return ok({"content": [{"type": "text", "text": text}], "isError": is_error})

        if method == "resources/list":
            return ok({"resources": RESOURCES})

        if method == "resources/read":
            uri = params.get("uri", "")
            try:
                text, mime = self.read_resource(uri)
            except KeyError as exc:
                return err(-32602, str(exc))
            return ok({"contents": [{"uri": uri, "mimeType": mime, "text": text}]})

        return err(-32601, f"method not found: {method}")

    def serve_stdio(self) -> int:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {exc}"}}
                sys.stdout.write(json.dumps(resp, separators=(",", ":"), ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            delivered: list[dict[str, Any]] = []
            resp = self.handle_request(req, delivered)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, separators=(",", ":"), ensure_ascii=False) + "\n")
                sys.stdout.flush()
                for watch in delivered:
                    try:
                        self.store.confirm_watch(watch)
                    except Exception as exc:  # The response is out. The next wait repeats its messages.
                        print(f"bus-mcp: watch not confirmed: {exc}", file=sys.stderr, flush=True)
        return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    parser = argparse.ArgumentParser(description="Zero-dependency MCP stdio server for Universal Agent Message Bus v2.")
    parser.add_argument("--dir", dest="bus_dir", default=None, help="Bus directory (default: $AGENT_BUS_DIR or ./.agent-bus)")
    parser.add_argument("--agent", default=None, help="Default agent identity bound to this MCP session (default: $BUS_FROM)")
    parser.add_argument("--peers", default=None, help="Comma-separated known peer roster (default: $BUS_PEERS)")
    parser.add_argument("--session", default=None, help="Session id for leases (default: $BUS_SESSION or the id set by the host)")
    args = parser.parse_args(argv)

    bus_dir = common.resolve_bus_dir(args.bus_dir)
    peers_raw = args.peers if args.peers is not None else os.environ.get("BUS_PEERS", "")
    peers = [p.strip() for p in peers_raw.split(",") if p.strip()]
    server = BusMCPServer(bus_dir=bus_dir, default_agent=args.agent, peers=peers, session=args.session)
    return server.serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
