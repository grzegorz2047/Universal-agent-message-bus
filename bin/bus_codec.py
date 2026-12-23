"""Dense inter-model wire codecs for Universal Agent Message Bus v2.

Provides four lossless/tunable projections over the same structured SQLite message record:
  - `sexp`    : Ultra-dense S-expression AST wire format (optimal for LLM-to-LLM token efficiency,
                100% in-distribution across Claude, Gemini, GPT, and open-weight coding models).
  - `compact` : Single-line dense summary for rapid inbox triage.
  - `md`      : Human-readable Markdown + YAML frontmatter.
  - `json`    : Exact machine-readable JSON representation.
"""

from __future__ import annotations

import datetime
import json
from typing import Any

import bus_common as common
import bus_records as records

# Lists that only some messages carry: resolved requests, and artifact or finding records.
OPTIONAL_LISTS = ("closes", "already_closed", *records.FIELDS)


def _sexp_str(text: str) -> str:
    """Encode a string as a compact double-quoted S-expression literal."""
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r\n", "\n")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _sexp_atom(token: str) -> str:
    """Emit bare atom when safe for S-expression readers, else quote."""
    cleaned = token.strip()
    if not cleaned:
        return '""'
    if any(ch.isspace() or ch in '()"\\\n\r\t;' for ch in cleaned):
        return _sexp_str(cleaned)
    return cleaned


def _format_confidence(val: Any) -> str:
    if val is None:
        return ""
    try:
        f = float(val)
    except (TypeError, ValueError):
        return ""
    s = f"{f:.2f}".rstrip("0").rstrip(".")
    if s.startswith("0."):
        s = s[1:]
    return s


def _looks_like_sexp(body: str) -> bool:
    s = body.strip()
    if not (s.startswith("(") and s.endswith(")")):
        return False
    depth = 0
    in_str = False
    esc = False
    for idx, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
            if depth == 0 and idx != len(s) - 1:
                # Multiple top-level forms — valid as list of forms
                pass
    return depth == 0 and not in_str


def format_sexp_message(msg: dict[str, Any]) -> str:
    """Render a message record into the ultra-dense `sexp-v1` inter-model dialect."""
    seq = msg["seq"]
    act = msg.get("act") or "fyi"
    sender = _sexp_atom(str(msg.get("from", "")))
    to_list = msg.get("to") or ["all"]
    to_str = "*" if to_list == ["all"] else ",".join(_sexp_atom(str(x)) for x in to_list)

    parts: list[str] = [f"({act}#{seq} {sender}>{to_str}"]

    irt = msg.get("in_reply_to")
    if irt is not None and str(irt) not in ("", "-"):
        parts.append(f":re {irt}")

    for key in OPTIONAL_LISTS:
        if msg.get(key):
            parts.append(f":{key} (" + " ".join(map(str, msg[key])) + ")")
    parts.append(":r+" if msg.get("needs_reply") else ":r-")

    topic = msg.get("topic") or ""
    if topic:
        parts.append(f":t {_sexp_atom(topic)}")

    trace_id = msg.get("trace_id") or ""
    if trace_id:
        parts.append(f":tr {_sexp_atom(trace_id)}")

    budget = msg.get("step_budget")
    if budget is not None:
        parts.append(f":b {budget}")

    verdict = (msg.get("verdict") or "").strip().upper()
    if verdict and verdict != "NONE":
        parts.append(f":v {_sexp_atom(verdict)}")

    if msg.get("verified"):
        parts.append(":ver!")

    conf = _format_confidence(msg.get("confidence"))
    if conf:
        parts.append(f":c {conf}")

    header = " ".join(parts)

    subforms: list[str] = []
    refs = msg.get("refs") or []
    if refs:
        subforms.append("(@ " + " ".join(_sexp_atom(str(r)) for r in refs) + ")")

    blob_refs = msg.get("blob_refs") or []
    if blob_refs:
        subforms.append("(blobs " + " ".join(_sexp_atom(str(b)) for b in blob_refs) + ")")

    assumptions = msg.get("assumptions") or []
    if assumptions:
        subforms.append("(asm " + " ".join(_sexp_str(str(a)) for a in assumptions) + ")")

    unknowns = msg.get("unknowns") or []
    if unknowns:
        subforms.append("(unk " + " ".join(_sexp_str(str(u)) for u in unknowns) + ")")

    body = msg.get("body") or ""
    dialect = (msg.get("dialect") or "text").lower()
    if body:
        if dialect == "sexp" and _looks_like_sexp(body):
            subforms.append(body)
        else:
            subforms.append(_sexp_str(body))

    if not subforms:
        return header + ")"
    if len(subforms) == 1 and len(header) + len(subforms[0]) < 110 and "\n" not in subforms[0]:
        return f"{header} {subforms[0]})"
    joined = "\n  ".join(subforms)
    return f"{header}\n  {joined})"


def format_sexp_messages(messages: list[dict[str, Any]]) -> str:
    if not messages:
        return "(msgs)"
    return "\n".join(format_sexp_message(m) for m in messages)


def format_compact_line(msg: dict[str, Any]) -> str:
    to_list = msg.get("to") or ["all"]
    to_str = "*" if to_list == ["all"] else ",".join(str(x) for x in to_list)
    nr = "r+" if msg.get("needs_reply") else "r-"
    irt = msg.get("in_reply_to")
    irt_part = f" re:{irt}" if irt is not None and str(irt) not in ("", "-") else ""
    for key in OPTIONAL_LISTS:
        if msg.get(key):
            irt_part += f" {key}:" + ",".join(map(str, msg[key]))
    verdict = (msg.get("verdict") or "").strip().upper()
    v_part = f" [{verdict}]" if verdict and verdict != "NONE" else ""
    ver_part = " ver!" if msg.get("verified") else ""
    first_line = (msg.get("body") or "").strip().splitlines()[0] if (msg.get("body") or "").strip() else ""
    if len(first_line) > 100:
        first_line = first_line[:97] + "..."
    return (
        f"#{msg['seq']} {msg['act']} {msg['from']}>{to_str} {nr}{irt_part}{v_part}{ver_part} "
        f"t={msg.get('topic', '')} | {first_line}"
    )


def format_markdown_message(msg: dict[str, Any]) -> str:
    """Render a structured SQLite message as human-readable Markdown + YAML frontmatter."""
    irt = msg.get("in_reply_to")
    irt_str = "-" if irt is None or str(irt) == "" else str(irt)
    header = common.format_frontmatter(
        seq=int(msg["seq"]),
        sender=str(msg["from"]),
        recipients=[str(r) for r in (msg.get("to") or ["all"])],
        kind=str(msg.get("kind") or msg.get("act") or "fyi"),
        in_reply_to=irt_str,
        needs_reply=bool(msg.get("needs_reply")),
        topic=str(msg.get("topic") or ""),
        refs=[str(r) for r in (msg.get("refs") or [])],
        timestamp=str(msg.get("timestamp") or msg.get("created_at") or ""),
    )
    extra_lines: list[str] = []
    for key in OPTIONAL_LISTS:
        if msg.get(key):
            extra_lines.append(f"{key}: {json.dumps(msg[key])}")
    if msg.get("act"):
        extra_lines.append(f"act: {msg['act']}")
    if msg.get("trace_id"):
        extra_lines.append(f"trace_id: {msg['trace_id']}")
    if msg.get("step_budget") is not None:
        extra_lines.append(f"step_budget: {msg['step_budget']}")
    if msg.get("verdict"):
        extra_lines.append(f"verdict: {msg['verdict']}")
    if msg.get("verified"):
        extra_lines.append("verified: true")
    if msg.get("confidence") is not None:
        extra_lines.append(f"confidence: {msg['confidence']}")
    if msg.get("blob_refs"):
        extra_lines.append("blobs: [" + ", ".join(str(b) for b in msg["blob_refs"]) + "]")
    if extra_lines:
        # Insert extra v2 metadata lines right before closing '---\n'
        header = header[:-4] + "\n".join(extra_lines) + "\n---\n"
    body = (msg.get("body") or "").replace("\r\n", "\n")
    if body and not body.endswith("\n"):
        body += "\n"
    return header + body


def _age_s(timestamp: str, now: datetime.datetime) -> int | None:
    """Seconds since then, or None if an imported timestamp cannot be read."""
    try:
        then = datetime.datetime.fromisoformat(timestamp)
        return max(0, int((now - then.astimezone(datetime.timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _short_age(seconds: int) -> str:
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def format_sexp_status(snapshot: dict[str, Any]) -> str:
    """Render a complete bus operational snapshot into a tiny S-expression (~100-200 tokens)."""
    lines: list[str] = [
        f"(bus-status :latest {snapshot['latest_seq']} :total {snapshot['total_messages']} "
        f":blobs {snapshot['total_blobs']}"
    ]
    if snapshot.get("agent"):
        lines[0] += (
            f" :agent {_sexp_atom(snapshot['agent'])} "
            f":unread {snapshot.get('unread_count', 0)} "
            f":pending-reply {snapshot.get('pending_reply_count', 0)}"
        )
    leases = snapshot.get("leases") or []
    if leases:
        lease_items = " ".join(
            f"({_sexp_atom(l['resource'])} :by {_sexp_atom(l['owner'])}"
            + (f" :session {_sexp_atom(l['session'])}" if l.get("session") else "")
            + f" :ttl {int(l['ttl_remaining_s'])}s"
            + (f" :why {_sexp_str(l['purpose'])}" if l.get("purpose") else "")
            + ")"
            for l in leases
        )
        lines.append(f"  (leases {lease_items})")
    else:
        lines.append("  (leases)")

    state_items = snapshot.get("state") or []
    if state_items:
        st_strs = []
        for st in state_items:
            val_compact = json.dumps(st["value"], ensure_ascii=False, separators=(",", ":"))
            if len(val_compact) > 120:
                val_compact = val_compact[:117] + "..."
            st_strs.append(
                f"({_sexp_atom(st['key'])} :v{st['version']} :by {_sexp_atom(st['owner'])} {_sexp_str(val_compact)})"
            )
        lines.append("  (state " + "\n    ".join(st_strs) + ")")
    else:
        lines.append("  (state)")

    cursors = snapshot.get("cursors") or []
    if cursors:
        now = datetime.datetime.now(datetime.timezone.utc)
        cur_items = " ".join(
            f"({_sexp_atom(c['agent'])} :seq {c['last_seq']} :inbox {c.get('inbox_seq', c['last_seq'])} :st {_sexp_atom(c['status'])}"
            + (f" :unseen {c['unseen']}" if c.get("unseen") else "")
            + (f" :ago {_short_age(age)}" if age is not None else "") + ")"
            for c, age in ((c, _age_s(c.get("updated_at"), now)) for c in cursors)
        )
        lines.append(f"  (agents {cur_items})")

    pending = snapshot.get("pending_replies") or []
    if pending:
        pend_items = " ".join(
            f"(#{p['seq']} {p['from']} :t {_sexp_atom(p['topic'])})"
            for p in pending[:8]
        )
        lines.append(f"  (pending {pend_items})")

    awaiting = snapshot.get("awaiting_replies") or []
    if awaiting:
        state = {None: "", True: " :seen", False: " :unseen"}
        items = " ".join(f"(#{a['seq']} {a['from']}{state[a['seen']]})" for a in awaiting[-8:])
        lines.append(f"  (awaiting :n {len(awaiting)} {items})")

    # Old stores and unused features cost nothing in the briefing.
    stale = snapshot.get("stale_guides") or []
    if stale:
        lines.append(f"  (stale-guides {' '.join(stale)} :fix \"bus.py init --force-protocol\")")
    named = snapshot.get("artifacts") or []
    if named:
        rest = f" :more {len(named) - 12}" if len(named) > 12 else ""
        lines.append("  (artifacts " + " ".join(_sexp_atom(a) for a in named[:12]) + rest + ")")
    findings = snapshot.get("open_findings") or []
    if findings:
        items = " ".join(f"({f['id']} {f['severity']} :t {_sexp_atom(f['topic'])})" for f in findings[:8])
        lines.append(f"  (open-findings :n {len(findings)} {items})")
    unchecked = snapshot.get("findings_to_check") or []
    if unchecked:
        lines.append(f"  (findings-to-check :n {len(unchecked)} {' '.join(unchecked[:8])})")

    lines[-1] += ")"
    return "\n".join(lines)
