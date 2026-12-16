"""Lossless adaptive message pages for CLI and MCP. No per-reader cache on the server."""
from __future__ import annotations

import json
from typing import Callable

import bus_language as lang


def encode(messages: list[dict], grammar: lang.Grammar, known_version: str | None = None,
           cost: Callable = lang.estimate) -> str:
    """Compare complete payloads, charging for the dictionary on a cache miss."""
    raw = lang.dump(messages)
    if not messages:
        return raw
    first = messages[0]
    # Python equality conflates true, 1 and 1.0, including in nested metadata.
    common = {}
    for key, value in first.items():
        if key != "body":
            serialized = lang.dump(value)
            if all(lang.dump(msg[key]) == serialized for msg in messages[1:]):
                common[key] = value
    fields = [k for k in first if k not in common]
    rows = []
    page = {"page": 1, "common": common, "fields": fields, "rows": rows}
    body = fields.index("body")
    for msg in messages:
        row = [msg[k] for k in fields]
        if msg["dialect"] == "symbolic":
            row[body] = lang.parse(msg["body"])
        rows.append(row)
    choices = [raw, lang.dump(page)]
    if grammar.rules:
        cached = known_version == grammar.version
        framed = []
        changed = False
        for msg, row in zip(messages, rows):
            framed.append(msg)
            if msg["dialect"] != "symbolic":
                continue
            packed = grammar.pack(row[body])
            if packed == row[body]:
                continue
            frame = f"@{grammar.version} {lang.dump(packed)}"
            if len(frame.encode()) > lang.MAX_BYTES:
                continue
            if cached and cost(frame) < cost(msg["body"]):
                framed[-1] = dict(msg, body=frame)
            # The page pays for the ID once, not once per row.
            cell = {"f": packed}
            if cost(lang.dump(cell)) < cost(msg["body"]):
                row[body] = cell
                changed = True
        if cached:
            choices.append(lang.dump(framed))
        if changed:
            page["grammar"] = grammar.version
            if not cached:
                page["rules"] = grammar.rules
            choices.append(lang.dump(page))
    return min(choices, key=cost)


def decode(text: str, lookup: Callable | None = None) -> list[dict]:
    """A cold page is self-contained. Only explicitly advertised cache hits need lookup."""
    try:
        page = json.loads(text)
    except (TypeError, RecursionError, ValueError) as exc:
        raise ValueError("invalid adaptive JSON") from exc
    if isinstance(page, list):
        if not all(isinstance(m, dict) and isinstance(m.get("body"), str) for m in page):
            raise ValueError("expected message array")
        grammar = None
        for msg in page:
            body = msg["body"]
            if msg.get("dialect") == "symbolic" and body.startswith("@"):
                if lookup is None:
                    raise ValueError("missing cached dictionary")
                if grammar is None:
                    grammar = lookup(body.partition(" ")[0][1:])
                msg["body"] = lang.dump(grammar.decode(body))
        return page
    if not isinstance(page, dict) or type(page.get("page")) is not int or page["page"] != 1:
        raise ValueError("unknown adaptive page")
    common, fields, rows = (page.get(k) for k in ("common", "fields", "rows"))
    if (not isinstance(common, dict) or not isinstance(fields, list) or not isinstance(rows, list)
            or not all(isinstance(k, str) for k in fields) or len(set(fields)) != len(fields)
            or set(fields).intersection(common) or "body" not in fields):
        raise ValueError("invalid page columns")
    version = page.get("grammar")
    grammar = None
    if "rules" in page:
        grammar = lang.Grammar(page["rules"])
    elif version is not None:
        if lookup is None or not isinstance(version, str):
            raise ValueError("missing cached dictionary")
        grammar = lookup(version)
    if grammar is not None and grammar.version != version:
        raise ValueError("page dictionary checksum mismatch")
    out = []
    for row in rows:
        if not isinstance(row, list) or len(row) != len(fields):
            raise ValueError("invalid page row")
        msg = {**common, **dict(zip(fields, row))}
        value = msg["body"]
        if msg.get("dialect") == "symbolic":
            if isinstance(value, dict):
                if grammar is None or set(value) != {"f"}:
                    raise ValueError("invalid page frame")
                value = grammar.decode(f"@{version} {lang.dump(value['f'])}")
            else:
                value = lang.parse(lang.dump(value))
            msg["body"] = lang.dump(value)
        elif not isinstance(value, str):
            raise ValueError("invalid message body")
        out.append(msg)
    return out
