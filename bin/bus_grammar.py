"""SQLite-backed grammar registry shared by the bus CLI and MCP server."""
from __future__ import annotations

import json
import re
from typing import Any

import bus_common as common
import bus_language as lang
import bus_pages

INTERVAL = 32
WINDOW = 128
ACTIVE = "symbolic.active"
PIN = "symbolic.pinned"
COUNT = "symbolic.count"
LAST = "symbolic.last"
FEEDBACK = "symbolic.feedback"
PREFIX = "symbolic.version."


def _get(conn, key: str, default: str) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def _set(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)", (key, value))


def load(conn, version: str | None = None) -> lang.Grammar:
    if version is None:
        version = _get(conn, ACTIVE, "base")
    if version == "base":
        return lang.Grammar([])
    if not isinstance(version, str) or not re.fullmatch(r"[a-f0-9]{16}", version):
        raise ValueError("invalid grammar ID")
    entry = _get(conn, PREFIX + version, "")
    if not entry:
        raise ValueError(f"unknown grammar {version}, request canonical JSON")
    grammar = lang.Grammar(json.loads(entry)["rules"])
    if grammar.version != version:
        raise ValueError("grammar checksum mismatch")
    return grammar


def decode(conn, body: str) -> list:
    if not isinstance(body, str):
        raise ValueError("a symbolic body is required")
    body = body.strip()
    if not body.startswith("@"):
        return lang.parse(body)
    return load(conn, body.partition(" ")[0][1:]).decode(body)


def _activate(conn, grammar: lang.Grammar, seq: int) -> None:
    if grammar.rules:
        entry = {"rules": grammar.rules, "first_seq": seq}
        conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES (?,?)",
                     (PREFIX + grammar.version, lang.dump(entry)))
        if load(conn, grammar.version).rules != grammar.rules:
            raise ValueError("grammar ID collision")
    _set(conn, ACTIVE, grammar.version)


def _blocked(conn) -> frozenset[str]:
    votes = json.loads(_get(conn, FEEDBACK, "{}"))
    return frozenset(shape for shape, agents in votes.items() if "fail" in agents.values())


def _retire(conn) -> None:
    active = load(conn)
    blocked = _blocked(conn)
    kept = [rule for rule in active.rules if lang.dump(rule) not in blocked]
    if len(kept) != len(active.rules):
        seq = conn.execute("SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]
        _activate(conn, lang.Grammar(kept), seq)


def _feedback(conn, version, rule, agent, result) -> dict:
    if not version or not isinstance(agent, str):
        raise ValueError("feedback needs version, rule, agent and result")
    agent = common.validate_agent_name(agent)
    rules = load(conn, version).rules
    if type(rule) is not int or not 0 <= rule < len(rules) or result not in ("ok", "fail"):
        raise ValueError("expected an existing rule index and result ok or fail")
    # Identify the production by its structure even after the dictionary is reordered.
    votes = json.loads(_get(conn, FEEDBACK, "{}"))
    shape = lang.dump(rules[rule])
    votes.setdefault(shape, {})[agent] = result
    _set(conn, FEEDBACK, lang.dump(votes))
    pinned = _get(conn, PIN, "0") == "1"
    if not pinned:
        _retire(conn)
    return {"active": load(conn).version, "blocked": shape in _blocked(conn), "pinned": pinned}


def evolving_state(conn):
    return (load(conn), _blocked(conn), _get(conn, PIN, "0") == "1",
            json.loads(_get(conn, LAST, "{}")).get("through_seq", 0))


def evolve(store, *, preview: bool = False, through_seq: int | None = None) -> dict:
    """Learn outside the writer transaction. Never publish over a pin, veto or newer result."""
    for _ in range(2):
        with store._read_conn() as conn:
            conn.execute("BEGIN")
            active, blocked, pinned, last_seq = evolving_state(conn)
            if pinned and not preview:
                if through_seq is not None:
                    return {"reason": "pinned"}
                raise ValueError("grammar is pinned, use grammar resume in the CLI")
            rows = conn.execute(
                "SELECT seq,body FROM messages WHERE dialect='symbolic' AND seq<=? ORDER BY seq DESC LIMIT ?",
                (through_seq if through_seq is not None else 2**63 - 1, WINDOW),
            ).fetchall()
        boundary = rows[0][0] if rows else 0
        if not preview and last_seq > boundary:
            return {"reason": "superseded"}
        samples = [lang.parse(row[1]) for row in reversed(rows)]
        winner, report = lang.evolve(samples, active, blocked=blocked)
        report.update(blocked=len(blocked), metric="lexical_proxy", through_seq=boundary,
                      rules=len(winner.rules), preview=preview)
        if preview:
            return dict(report, proposal=winner.describe())

        with store._write_tx() as conn:
            current, vetoes, pinned, latest = evolving_state(conn)
            if latest > boundary:
                return {"reason": "superseded"}
            if pinned or current.version != active.version or vetoes != blocked:
                continue
            if winner.version != active.version:
                _activate(conn, winner, boundary)
            _set(conn, LAST, lang.dump(report))
            return report
    return {"reason": "concurrent_change"}


def observe(conn) -> bool:
    """Count in the send transaction. Train on the committed prefix afterwards."""
    count = int(_get(conn, COUNT, "0")) + 1
    _set(conn, COUNT, str(count))
    if count == 1:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_symbolic_seq ON messages(seq) WHERE dialect='symbolic'")
    return count % INTERVAL == 0 and _get(conn, PIN, "0") != "1"


def command(store, action: str, *, body: str | None = None, version: str | None = None,
            rule: int | None = None, agent: str | None = None, result: str | None = None) -> dict:
    store.ensure_initialized()
    if action in ("evolve", "preview"):
        return evolve(store, preview=action == "preview")
    if action in ("pin", "resume", "feedback"):
        with store._write_tx() as conn:
            if action == "feedback":
                return _feedback(conn, version, rule, agent, result)
            if action == "pin":
                if not version:
                    raise ValueError("pin needs --version ID or --version base")
                _set(conn, ACTIVE, load(conn, version).version)
            else:
                _retire(conn)
            _set(conn, PIN, "1" if action == "pin" else "0")
            return {"active": load(conn).version, "pinned": action == "pin"}

    with store._read_conn() as conn:
        conn.execute("BEGIN")
        if action == "show":
            return load(conn, version).describe()
        if action == "history":
            versions = []
            for key, entry in conn.execute("SELECT key,value FROM meta WHERE key LIKE ?", (PREFIX + "%",)):
                data = json.loads(entry)
                versions.append({"version": key[len(PREFIX):], "rules": len(data["rules"]),
                                 "first_seq": data["first_seq"]})
            return {"active": load(conn).version, "pinned": _get(conn, PIN, "0") == "1",
                    "blocked": len(_blocked(conn)),
                    "observations": int(_get(conn, COUNT, "0")),
                    "last": json.loads(_get(conn, LAST, "null")),
                    "versions": sorted(versions, key=lambda x: (x["first_seq"], x["version"]))}
        if action == "decode-page":
            return {"body": lang.dump(bus_pages.decode(body, lambda v: load(conn, v)))}
        if action in ("encode", "decode"):
            tree = decode(conn, body)
            if action == "decode":
                return {"body": lang.dump(tree)}
            return {"body": load(conn, version).encode(tree)}
        raise ValueError("unknown grammar action")


def render(store, messages: list[dict[str, Any]], *, adaptive: bool = False,
           known_version: str | None = None) -> str:
    """Keep the original symbolic array contract unless the caller opts into adaptive pages."""
    with store._read_conn() as conn:
        grammar = load(conn)
    if adaptive:
        return bus_pages.encode(messages, grammar, known_version)
    out = []
    for msg in messages:
        if msg["dialect"] == "symbolic":
            msg = dict(msg, body=grammar.encode(lang.parse(msg["body"])))
        out.append(msg)
    return lang.dump(out)
