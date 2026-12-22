"""Hybrid v1. The card is a projection of the report, never a second summary."""
from __future__ import annotations

import json
import re
from collections import defaultdict

import bus_records as records

# Section boundaries are part of v1. Keep them independent of reader preferences.
SECTION_BYTES = 1200
INLINE_BYTES = 1200
CARD_BYTES = 1600
EVIDENCE_BYTES = 600
FIELDS = {"goal", "decision", "ask", "metric", "condition", "blocker", "conflict", "unknown", "ref"}
REQUIRED = {"ask", "blocker", "conflict", "unknown"}
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+")
METRIC = re.compile(r"(\S+) +[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)? +\S+")
SIGNAL = re.compile(r"\b(?:P[01]|blocker|blocked|conflict|bloker|blokada|konflikt|no_go)\b", re.I)


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def scan(text):
    """Yield (section, physical line, raw text, inside fence), preserving even the last LF."""
    section = size = 0
    fence = ""
    blank = False
    for number, line in enumerate(text.splitlines(keepends=True), 1):
        mark = FENCE.match(line)
        opening = bool(not fence and mark)
        if size == 0 or (not fence and (HEADING.match(line) or (opening and size >= 400))) or (
            size >= SECTION_BYTES or (not fence and blank and size >= SECTION_BYTES // 2)
        ):
            section += 1
            size = 0
        size += len(line.encode("utf-8"))
        yield f"s{section}", number, line, bool(fence or opening)
        if opening:
            fence = mark[1]
        elif mark and mark[1].startswith(fence) and not mark[2].strip():
            fence = ""
        blank = not line.strip()


def card(rows, verdict, needs_reply=False):
    """Validate after redaction. Lines are cited in place, including negation and units."""
    fields = defaultdict(list)
    size = 0
    metrics = set()
    marked = False
    quotes = defaultdict(list)
    for sid, n, line, code in rows:
        if code or not line.startswith("!") or line.startswith("!["):
            if marked and line.strip() and not HEADING.match(line) and not code:
                raise ValueError(f"hybrid line {n}: use one fact per line, separate prose with a blank line")
            marked = False
            continue
        marked = True
        tag, _, value = line[1:].partition(" ")
        value = value.strip()
        if tag not in FIELDS or not value or (value == "-" and tag not in REQUIRED):
            raise ValueError(f"hybrid line {n}: invalid field or empty value {tag!r}")
        if fields[tag] and (tag in {"decision", "goal", "ask"} or value == "-" or "-" in fields[tag]):
            raise ValueError(f"hybrid line {n}: ambiguous !{tag}")
        if tag == "metric":
            match = METRIC.fullmatch(value)
            if not match:
                raise ValueError(f"hybrid line {n}: expected !metric NAME NUMBER UNIT")
            if match[1] in metrics:
                raise ValueError(f"hybrid line {n}: duplicate metric, use distinct names for baseline and trial")
            metrics.add(match[1])
        fields[tag].append(value)
        quotes[sid].append(line.removesuffix("\n"))
        size += len(line.encode("utf-8"))
        if size > CARD_BYTES:
            raise ValueError(f"hybrid marked lines exceed {CARD_BYTES} UTF-8 bytes")
    missing = REQUIRED.difference(fields)
    if not ("decision" in fields or "goal" in fields):
        missing.add("decision or !goal")
    if missing:
        raise ValueError("hybrid missing " + ", ".join("!" + k for k in sorted(missing)))
    if needs_reply and fields["ask"] == ["-"]:
        raise ValueError("hybrid needs_reply requires a concrete !ask")
    if verdict in ("ACCEPT", "GO") and any(fields[k] != ["-"] for k in ("blocker", "conflict")):
        raise ValueError(f"hybrid {verdict} contradicts an open blocker or conflict")
    return dict(quotes)


def index(rows):
    parts = defaultdict(list)
    for sid, _, line, _ in rows:
        parts[sid].append(line)
    return {k: "".join(v) for k, v in parts.items()}


def label(part, authored):
    title = part.lstrip().partition("\n")[0]
    # Do not echo the decision a second time as a section title.
    if authored and title.startswith("!"):
        title = title.partition(" ")[0]
    return [len(part.encode("utf-8")), title[:40] + ("…" if len(title) > 40 else "")]


def view(message, text):
    authored = message["dialect"] == "hybrid"
    meta = {k: message[k] for k in ("seq", "from", "to", "act", "topic", "dialect", "trace_id",
            "step_budget", "in_reply_to", "closes", "already_closed", *records.FIELDS, "needs_reply", "verdict", "verified", "confidence",
            "assumptions", "unknowns", "refs", "blob_refs")
            if message.get(k) not in (None, "", [])}
    full = {**meta, "partial": False, "body": text}
    if len(text.encode("utf-8")) <= INLINE_BYTES or message["dialect"] in ("symbolic", "sexp"):
        return full
    rows = list(scan(text))
    parts = index(rows)
    preview = {**meta, "partial": True}
    if authored:
        preview["card"] = card(rows, message["verdict"], message["needs_reply"])
    # These are locations for a reader to inspect, never inferred verdicts.
    signals = {}
    for sid, _, line, code in rows:
        if authored and not code and line.startswith("!") and not line.startswith("!["):
            continue
        if SIGNAL.search(line):
            signals.setdefault(sid, None)
    if signals:
        preview["check"] = list(signals)
        # Include whole short sections. A phrase like "P1" can be historical.
        # Keep all other pointers visible when evidence exceeds the allowance.
        budget = EVIDENCE_BYTES
        for sid in signals:
            size = len(parts[sid].encode("utf-8"))
            if size <= budget and sid not in preview.get("card", {}):
                preview.setdefault("evidence", {})[sid] = parts[sid]
                budget -= size
    preview["sections"] = {sid: label(part, authored) for sid, part in parts.items()}
    if len(dump(preview).encode("utf-8")) * 10 >= len(dump(full).encode("utf-8")) * 7:
        return full
    return preview


def check_cursor(fmt, update):
    if fmt == "hybrid" and update:
        raise ValueError("hybrid is a preview, use a full read to advance the cursor")


def render(store, messages):
    return dump({"hybrid": 1, "messages": [
        view(m, store.source(m["seq"]) if m["blob_refs"] else m["body"]) for m in messages
    ]})


def sections(store, items, *, per_selector=False):
    """Batch by source and deduplicate by section ID, never by body text."""
    if not isinstance(items, list) or not items or not isinstance(per_selector, bool):
        raise ValueError("expected one or more selectors, e.g. 7:s2,s3 9:*")
    groups = defaultdict(list)
    for position, item in enumerate(items, 1):
        if not isinstance(item, str) or not re.fullmatch(
                r"[1-9][0-9]{0,18}:(?:\*|s[1-9][0-9]*(?:,s[1-9][0-9]*)*|\?\S[^\n\r]*)", item):
            raise ValueError("invalid selector, expected SEQ:s1,s2, SEQ:?text or SEQ:*")
        number, selected = item.split(":", 1)
        seq = int(number)
        if seq > 2**63 - 1:
            raise ValueError("invalid seq")
        groups[seq].append((position, selected))

    out = []
    legacy = {}
    for seq, selectors in groups.items():
        body = store.source(seq)
        parts = index(scan(body)) if any(s != "*" for _, s in selectors) else {}
        matches = {}
        union = set()
        whole = False

        def result(full, ids):
            if full:
                return {"seq": seq, "partial": False, "body": body}
            return {"seq": seq, "partial": len(ids) != len(parts),
                    "sections": {key: value for key, value in parts.items() if key in ids}}

        for position, selected in selectors:
            if selected == "*":
                whole = True
                ids = set()
            elif selected.startswith("?"):
                term = selected[1:].casefold()
                ids = {k for k, v in parts.items() if term in v.casefold()}
            else:
                requested = selected.split(",")
                ids = set(requested)
                if ids - parts.keys() or (per_selector and len(ids) != len(requested)):
                    raise ValueError(f"duplicate or unknown section in {seq}:{selected}")
            if per_selector:
                legacy[position] = result(selected == "*", ids)
            else:
                union.update(ids)
                if len(selectors) > 1:
                    matches[str(position)] = "*" if selected == "*" else [k for k in parts if k in ids]
        if not per_selector:
            row = result(whole, union)
            if matches:
                row["matches"] = matches
            out.append(row)
    if per_selector:
        out = [legacy[n] for n in range(1, len(items) + 1)]
    return dump({"hybrid": 1, "messages": out})
