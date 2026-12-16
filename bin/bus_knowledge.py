"""Optional shared knowledge. The immutable log is authoritative, views are derived."""
from __future__ import annotations

from collections import defaultdict
import datetime
import hashlib
import json
import re

import bus_common as common

KINDS = ("observed", "inferred", "planned", "not_run", "decided", "unknown")
WRITES = ("assert", "verify", "refute", "retract")
ACTIONS = WRITES + ("show", "history", "evidence")
RETIRED = ("refuted", "retracted")
SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_events (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    request_key TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE (actor, request_key)
)
"""


def _number(value, name, minimum=1):
    if type(value) is not int or not minimum <= value < 2**63:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _label(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_./:@+-]{0,127}", value):
        raise ValueError(f"{name} requires a short lowercase identifier")
    return value


def _anchor(value):
    match = re.fullmatch(r"([1-9][0-9]{0,18}):L?([1-9][0-9]{0,18})", value) if isinstance(value, str) else None
    if not match:
        raise ValueError("evidence must be SEQ:LNUMBER, e.g. 7:L3")
    seq = _number(int(match[1]), "seq")
    line = _number(int(match[2]), "line")
    return f"{seq}:L{line}"


def _quote(store, conn, anchor):
    seq, line = (int(x) for x in anchor.split(":L"))
    lines = store._source(conn, seq).split("\n")
    if line > len(lines) or not lines[line - 1].strip():
        raise ValueError(f"missing or blank evidence at {anchor}")
    return lines[line - 1]


def _events(conn):
    records = conn.execute("SELECT revision,created_at,actor,payload FROM knowledge_events ORDER BY revision")
    return [dict(json.loads(payload), revision=rev, at=ts, by=actor)
            for rev, ts, actor, payload in records]


def _fold(events):
    # Edges always point to earlier assertions. A single forward pass after
    # resolving conflicts suffices, including for chains that cross scopes.
    claims = {}
    retired = defaultdict(list)
    for e in events:
        action = e["action"]
        if action == "assert":
            n = e["revision"]
            claims[n] = {"id": n, "status": "active", **{
                k: e[k] for k in ("scope", "key", "kind", "value", "by", "evidence", "depends") if k in e}}
            continue
        row = claims[e["id"]]
        if action == "verify":
            row.setdefault("verified_by", {})[e["by"]] = e["evidence"]
            if e["evidence"] == row["evidence"]:
                row.setdefault("same_evidence", []).append(e["by"])
        else:
            row["status"] = "refuted" if action == "refute" else "retracted"
            row["retired_by"] = e["by"]
            row["retired_at"] = e["revision"]
            row["reason"] = e["reason"]
            row["counterevidence"] = e["evidence"]
            retired[row["evidence"]].append((e["revision"], row["id"]))

    variants = defaultdict(set)
    for row in claims.values():
        if row["status"] not in RETIRED:
            variants[row["scope"], row["key"]].add((row["kind"], row["value"]))
    for n, row in claims.items():
        if row["status"] in RETIRED:
            continue
        bad = {p for p in row.get("depends", []) if claims[p]["status"] != "active"}
        # A non-observation using exactly the same evidence may have omitted
        # an edge. Flag for review only. Preserve independently observed data.
        if row["kind"] != "observed":
            bad.update(parent for rev, parent in retired.get(row["evidence"], ()) if rev > n)
        if bad:
            row["recheck"] = sorted(bad)
            row["status"] = "recheck"
        if len(variants[row["scope"], row["key"]]) > 1:
            row["status"] = "contested"
    return claims


def _explain(state, rows):
    """Include just the missing context for recheck references, once per ID."""
    seen = {row["id"] for row in rows}
    pending = [parent for row in rows for parent in row.get("recheck", ())]
    causes = {}
    while pending:
        parent = pending.pop()
        if parent in seen:
            continue
        seen.add(parent)
        row = state[parent]
        causes[str(parent)] = {k: row[k] for k in ("status", "reason", "counterevidence", "recheck",
                                                  "scope", "key") if k in row}
        pending.extend(row.get("recheck", ()))
    return causes


def _view(store, conn, action, scope=None, id=None, since=None, explain=False):
    if not isinstance(explain, bool) or (explain and action != "show"):
        raise ValueError("explain is a boolean for show only")
    if scope is not None:
        _label(scope, "scope")
    if id is not None:
        _number(id, "id")
    events = _events(conn)
    revision = events[-1]["revision"] if events else 0
    if since is not None and _number(since, "since", 0) > revision:
        raise ValueError("since is ahead of this ledger")
    state = _fold(events)
    if id is not None and id not in state:
        raise ValueError("unknown claim")
    selected = {n: row for n, row in state.items() if (id is None or n == id)
                and (scope is None or row["scope"] == scope)}
    if action == "history":
        changes = [e for e in events if e["revision"] > (since or 0)
                   and e.get("id", e["revision"]) in selected]
        return {"revision": revision, "events": changes}
    if action == "evidence":
        if id is None or id not in selected or since is not None:
            raise ValueError("evidence requires a matching claim id and no since")
        refs = dict.fromkeys(e["evidence"] for e in events if e.get("id", e["revision"]) == id)
        return {"revision": revision, "id": id, "lines": {a: _quote(store, conn, a) for a in refs}}
    if since is None:
        rows = [r for r in selected.values() if id is not None or r["status"] not in RETIRED]
    else:
        previous = _fold([e for e in events if e["revision"] <= since])
        rows = [r for n, r in selected.items() if previous.get(n) != r]
    result = {"revision": revision, "claims": rows}
    if explain:
        result["causes"] = _explain(state, rows)
    return result


def _prepare(action, args, redact):
    def nonempty(name):
        value = args.get(name)
        if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 1024:
            raise ValueError(f"{name} requires 1..1024 UTF-8 bytes")
        return redact(value.strip())

    allowed = {"evidence"}
    data = {"action": action, "evidence": _anchor(args.get("evidence"))}
    if action == "assert":
        allowed.update(("scope", "key", "kind", "value", "depends"))
        kind = args.get("kind")
        if kind not in KINDS:
            raise ValueError("invalid kind, expected " + ", ".join(KINDS))
        data.update(scope=_label(args.get("scope"), "scope"), key=_label(args.get("key"), "key"),
                    kind=kind, value=nonempty("value"))
        parents = args.get("depends", [])
        if not isinstance(parents, list) or len(parents) > 64:
            raise ValueError("depends must be a list of up to 64 claim IDs")
        if parents:
            data["depends"] = sorted({_number(n, "dependency") for n in parents})
    else:
        allowed.add("id")
        data["id"] = _number(args.get("id"), "id")
        if action in ("retract", "refute"):
            allowed.add("reason")
            data["reason"] = nonempty("reason")
    if set(args) - allowed:
        raise ValueError(f"unexpected fields for {action}: {sorted(set(args) - allowed)}")
    return data


def _validate(data, agent, claims):
    for n in data.get("depends", ()):
        if n not in claims or claims[n]["status"] != "active":
            raise ValueError(f"dependency {n} is missing or not active")
    if data["action"] == "assert":
        return
    row = claims.get(data["id"])
    if not row or row["status"] in RETIRED:
        raise ValueError("unknown or retired claim")
    owner = row["by"] == agent
    if data["action"] == "retract":
        if not owner:
            raise ValueError("only the author can retract a claim")
    elif owner:
        raise ValueError("verification and refutation require another agent")
    elif data["action"] == "verify":
        if row["status"] != "active" or row["kind"] == "unknown":
            raise ValueError("resolve uncertainty or conflict before verification")
        if agent in row.get("verified_by", {}):
            raise ValueError("agent already verified this claim")


def command(store, action, *, agent=None, request_id=None, redact=str, **args):
    if action not in ACTIONS:
        raise ValueError("unknown knowledge action")
    store.ensure_initialized()
    if action not in WRITES:
        if request_id is not None or set(args) - {"scope", "id", "since", "explain"}:
            raise ValueError("unexpected knowledge read fields")
        with store._read_conn() as conn:
            conn.execute("BEGIN")
            return _view(store, conn, action, **args)
    if not isinstance(agent, str):
        raise ValueError("knowledge writes require an agent identity")
    agent = common.validate_agent_name(agent)
    data = _prepare(action, args, redact)
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    request_key = ("named:" + _label(request_id, "request_id") if request_id is not None else
                   "hash:" + hashlib.sha256(encoded.encode()).hexdigest())
    with store._write_tx() as conn:
        old = conn.execute("SELECT revision,payload FROM knowledge_events WHERE actor=? AND request_key=?",
                           (agent, request_key)).fetchone()
        if old:
            if old["payload"] != encoded:
                raise ValueError("request_id reused with different content")
            revision = old["revision"]
        else:
            _quote(store, conn, data["evidence"])
            _validate(data, agent, _fold(_events(conn)))
            ts = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            revision = conn.execute(
                "INSERT INTO knowledge_events(created_at,actor,request_key,payload) VALUES (?,?,?,?)",
                (ts, agent, request_key, encoded)).lastrowid
    return {"revision": revision, "id": data.get("id", revision), "duplicate": old is not None}
