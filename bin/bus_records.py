"""Current artifacts and review findings. One append-only log, two derived views.

An artifact is a named file with versions, of which one at most is in force. A
finding is one point of a review, addressed as MESSAGE.N, that stays open until
somebody marks it fixed or rejected and says where. The reviewer accepts or
reopens such a claim. The log follows the pattern
of bus_knowledge. It is a separate table because clients that predate it would
fail on unknown actions in knowledge_events.
"""
from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path
import re

import bus_common as common

ARTIFACT_WRITES = ("set", "retire")
ARTIFACT_ACTIONS = ARTIFACT_WRITES + ("list", "check")
FINDING_WRITES = ("add", "fix", "reject", "accept", "reopen")
FINDING_ACTIONS = FINDING_WRITES + ("list",)
SEVERITIES = ("P0", "P1", "P2", "P3")
STATUSES = ("open", "fixed", "rejected")
FILTERS = STATUSES + ("unchecked", "all")
SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS record_events (
        revision INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        actor TEXT NOT NULL,
        subject TEXT NOT NULL,
        message INTEGER REFERENCES messages(seq),
        payload TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_records_message ON record_events(message) WHERE message IS NOT NULL",
)
# What the author of a message did with it, as optional envelope fields. Changes
# made later that only cite the message do not appear there. "repeat" marks news
# that was already on record and changes no view.
ENVELOPE = {("artifact", "set"): "artifacts", ("artifact", "repeat"): "already_in_force",
            ("finding", "add"): "findings", ("finding", "fix"): "fixed", ("finding", "reject"): "rejected",
            ("finding", "accept"): "accepted", ("finding", "reopen"): "reopened",
            ("finding", "repeat"): "already_settled"}
FIELDS = tuple(ENVELOPE.values())
# Options of send that carry records. The MCP server advertises the same names.
SEND_FIELDS = ("artifacts", "expect", "findings", "fixed", "rejected", "accepted", "reopened")
_SETTLE = {"fixed": "fix", "rejected": "reject", "accepted": "accept", "reopened": "reopen"}
_NAME = r"[a-z0-9][a-z0-9_.+-]{0,127}"
_FINDING_ID = re.compile(r"[1-9][0-9]{0,18}\.[1-9][0-9]{0,5}")


# ---------------------------------------------------------------- input
def _label(value, name):
    if not isinstance(value, str) or not re.fullmatch(_NAME, value):
        raise ValueError(f"{name} requires lowercase letters, digits and _.+- (up to 128)")
    return value


def _text(value, name, redact):
    """One line. The full argument belongs in the message."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must not be empty")
    value = redact(" ".join(value.split()))
    if len(value.encode("utf-8")) > 1024:
        raise ValueError(f"{name} is limited to 1024 UTF-8 bytes, put the details in the message")
    return value


def _seq(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("message must be a positive sequence number")
    return value


def _finding_id(value):
    value = value.strip().lstrip("#") if isinstance(value, str) else ""
    if not _FINDING_ID.fullmatch(value):
        raise ValueError("a finding id is MESSAGE.N, e.g. 41.2")
    return value


def _closure_ref(value):
    """MESSAGE.N@REVISION, as given to send: a finding and the closure being answered."""
    fid, _, revision = value.partition("@") if isinstance(value, str) else ("", "", "")
    if not re.fullmatch(r"[1-9][0-9]{0,17}", revision.strip()):
        raise ValueError("accepted and reopened name the closure as ID@REVISION, e.g. 41.2@17. "
                         "finding list --status unchecked shows it")
    return _finding_id(fid), int(revision)


def _version_ref(value):
    match = re.fullmatch(f"({_NAME})@({_NAME})", value) if isinstance(value, str) else None
    if not match:
        raise ValueError("an artifact version is NAME@VERSION, e.g. page-views@v3")
    return match[1], match[2]


def parse_artifact(spec):
    """NAME@VERSION=PATH, as given to send."""
    ref, sep, path = spec.partition("=") if isinstance(spec, str) else ("", "", "")
    if not sep or not path.strip():
        raise ValueError("expected an artifact as NAME@VERSION=PATH")
    name, version = _version_ref(ref.strip())
    return {"name": name, "version": version, "path": path.strip()}


def parse_finding(spec):
    """'P1 text' or 'P1: text', as given to send."""
    match = re.fullmatch(r"\s*(P[0-3])\b[\s:.]*(.*)", spec, re.S | re.I) if isinstance(spec, str) else None
    if not match or not match[2].strip():
        raise ValueError("expected a finding as 'P0..P3 text'")
    return {"severity": match[1], "text": match[2]}


def parse_expect(spec):
    """NAME=REVISION, as given to send."""
    name, _, revision = spec.partition("=") if isinstance(spec, str) else ("", "", "")
    if not re.fullmatch(r"[0-9]{1,18}", revision.strip()):
        raise ValueError("expected NAME=REVISION, with 0 for a new name")
    return _label(name.strip(), "name"), int(revision)


def _expect(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("expect must be a revision number, 0 for a new name")
    return value


def digest(path):
    sha = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def measure(args, redact):
    """Read the file. Runs before the write transaction, a large file must not block the bus."""
    name = _label(args.get("name"), "name")
    version = _label(args.get("version"), "version")
    if not isinstance(args.get("path"), str) or not args["path"].strip():
        raise ValueError("path is required")
    path = Path(args["path"].strip()).expanduser().resolve()
    # Before any message that could repeat the text.
    for value in (name, version, args["path"], str(path), path.as_posix()):
        if redact(value) != value:
            raise ValueError("artifact name, version or path holds redacted text, use a neutral copy")
    if not path.is_file():
        raise ValueError(f"artifact {name}@{version}: no such file: {path.as_posix()}")
    try:
        sha = digest(path)
    except OSError as exc:
        raise ValueError(f"artifact {name}@{version}: cannot read the file: {exc.strerror}") from exc
    expected = args.get("sha256")
    if expected is not None and str(expected).strip().lower() != sha:
        raise ValueError(f"artifact {name}@{version}: the file has sha256 {sha}, not the given one")
    data = {"name": name, "version": version, "path": path.as_posix(), "sha256": sha}
    if args.get("note") is not None:
        data["note"] = _text(args["note"], "note", redact)
    return data


# ---------------------------------------------------------------- views
def _events(conn, subject):
    rows = conn.execute("SELECT revision,created_at,actor,message,payload FROM record_events "
                        "WHERE subject=? ORDER BY revision", (subject,))
    events = [dict(json.loads(payload), revision=rev, at=at, by=actor, message=message)
              for rev, at, actor, message, payload in rows]
    return [e for e in events if e["action"] != "repeat"]


def artifacts(conn):
    """All recorded versions per name, oldest first. The last one may be in force.

    revision is the last change of a row. For the last row it is the revision of the name.
    """
    out = {}
    for e in _events(conn, "artifact"):
        rows = out.setdefault(e["name"], [])
        current = rows[-1] if rows and rows[-1]["status"] == "in_force" else None
        if e["action"] == "retire":
            current.update(status="retired", retired_by=e["by"], retired_at=e["at"], reason=e["reason"],
                           revision=e["revision"])
            continue
        after = rows[-1]["revision"] if rows else 0
        if current:
            current.update(status="replaced", replaced_by=e["version"], revision=e["revision"])
        row = {"name": e["name"], "version": e["version"], "status": "in_force", "after": after, "path": e["path"],
               "sha256": e["sha256"], "replaces": current["version"] if current else None,
               "set_by": e["by"], "set_at": e["at"], "message": e["message"], "revision": e["revision"]}
        if "note" in e:
            row["note"] = e["note"]
        rows.append(row)
    return out


def in_force(conn):
    return [rows[-1] for _, rows in sorted(artifacts(conn).items()) if rows[-1]["status"] == "in_force"]


def findings(conn):
    out = {}
    for e in _events(conn, "finding"):
        if e["action"] == "add":
            out[e["id"]] = {"id": e["id"], "severity": e["severity"], "status": "open", "topic": e["topic"],
                            "owner": e["owner"], "reviewer": e["reviewer"], "text": e["text"],
                            "message": e["message"], "added_by": e["by"], "added_at": e["at"], "revision": e["revision"]}
            continue
        row = out[e["id"]]
        row["revision"] = e["revision"]
        what = {k: e[k] for k in ("by", "at", "message", "artifact", "reason") if e.get(k) is not None}
        if e["action"] == "reopen":
            row["status"] = "open"
            row["reopened"] = row.get("reopened", 0) + 1
            row["reopen"] = dict(what, closure=e["closure"])
            row.pop("closed", None)
            row.pop("accepted", None)
        elif e["action"] == "accept":
            row["accepted"] = what
        else:
            row["status"] = "fixed" if e["action"] == "fix" else "rejected"
            row["closed"] = dict(what, revision=e["revision"])
            if e["by"] == row["reviewer"]:
                row["accepted"] = what
    return out


def _unchecked(row):
    return row["status"] != "open" and "accepted" not in row


def open_for(conn, agent=None):
    """Findings this agent has to act on. One without an owner concerns everybody."""
    rows = [r for r in findings(conn).values() if r["status"] == "open"
            and (agent is None or r["owner"] in (None, agent))]
    return sorted(rows, key=_order)


def to_check(conn, reviewer):
    """Closed by somebody else, not yet accepted or reopened by the reviewer."""
    return sorted((r for r in findings(conn).values() if _unchecked(r) and r["reviewer"] == reviewer), key=_order)


def _order(row):
    seq, n = row["id"].split(".")
    return row["severity"], int(seq), int(n)


def attach(conn, messages):
    """Say on each message which records were sent with it, so that a reader learns the ids."""
    by_seq = {m["seq"]: m for m in messages}
    keys = list(by_seq)
    for start in range(0, len(keys), 500):
        batch = keys[start:start + 500]
        marks = ",".join("?" for _ in batch)
        for seq, subject, payload in conn.execute(
                f"SELECT message,subject,payload FROM record_events WHERE message IN ({marks}) ORDER BY revision",
                batch):
            data = json.loads(payload)
            if data.get("sent"):
                value = f"{data['name']}@{data['version']}" if subject == "artifact" else data["id"]
                by_seq[seq].setdefault(ENVELOPE[subject, data["action"]], []).append(value)


# ---------------------------------------------------------------- writes, inside a transaction
def _append(conn, subject, agent, message, data, sent=False):
    if sent:
        data = {**data, "sent": True}
    at = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    conn.execute("INSERT INTO record_events(created_at,actor,subject,message,payload) VALUES (?,?,?,?,?)",
                 (at, agent, subject, message, json.dumps(data, ensure_ascii=False, separators=(",", ":"))))


def _message(conn, seq):
    row = conn.execute("SELECT from_agent,to_agents,topic,in_reply_to FROM messages WHERE seq=?",
                       (_seq(seq),)).fetchone()
    if not row:
        raise ValueError(f"unknown message #{seq}")
    return row


def _guard(name, rows, agent, expect):
    """Refuse to end a version that the caller has not seen.

    Labels cannot tell this, because an older version may come back. Without expect
    an agent may only follow its own version, which is the usual case.
    """
    last = rows[-1] if rows else None
    revision = last["revision"] if last else 0
    if expect is None:
        if not last or last["status"] != "in_force" or last["set_by"] == agent:
            return
    elif expect == revision:
        return
    if not last:
        raise ValueError(f"{name} is a new name, its revision is 0")
    raise ValueError(f"{name} is at revision {revision}: {last['version']} is {last['status']}, set by "
                     f"{last['set_by']}. Look at that version, then pass expect {revision} to go on")


def set_artifact(conn, agent, data, *, message=None, expect=None, sent=False):
    """data comes from measure(). expect is the revision of the name that the caller has seen."""
    if message is not None:
        _message(conn, message)
    name, version = data["name"], data["version"]
    rows = artifacts(conn).get(name, [])
    current = rows[-1] if rows and rows[-1]["status"] == "in_force" else None
    for row in rows:
        if row["version"] == version and row["sha256"] != data["sha256"]:
            raise ValueError(f"{name}@{version} is already recorded with sha256 {row['sha256'][:12]}, "
                             "changed content needs a new version")
    if current and all(current[k] == data[k] for k in ("version", "path", "sha256")):
        # The same request once more: its own expectation held when it was first written.
        if expect is not None and not (current["set_by"] == agent and current["after"] == expect):
            _guard(name, rows, agent, expect)
        if sent:
            _append(conn, "artifact", agent, message, {"action": "repeat", "name": name, "version": version}, sent)
        return {**current, "duplicate": True}
    _guard(name, rows, agent, expect)
    _append(conn, "artifact", agent, message, {"action": "set", **data}, sent)
    return {**artifacts(conn)[name][-1], "duplicate": False}


def _retire(conn, agent, name, reason, expect):
    rows = artifacts(conn).get(name)
    if not rows or rows[-1]["status"] != "in_force":
        raise ValueError(f"no version of {name} is in force")
    _guard(name, rows, agent, expect)
    _append(conn, "artifact", agent, None, {"action": "retire", "name": name, "reason": reason})
    return artifacts(conn)[name][-1]


def _default_owner(message):
    """Whoever wrote the reviewed message, else the only addressee."""
    def concrete(name):
        return name not in ("all", "*") and name != message["from_agent"]
    parent = message["parent_from"]
    if parent and concrete(parent):
        return parent
    to = [a for a in json.loads(message["to_agents"]) if concrete(a)]
    return to[0] if len(to) == 1 else None


def add_finding(conn, agent, *, message, severity, text, owner=None, sent=False):
    row = dict(_message(conn, message))
    parent = conn.execute("SELECT from_agent FROM messages WHERE seq=?", (row["in_reply_to"],)).fetchone()
    row["parent_from"] = parent["from_agent"] if parent else None
    taken = [f for f in findings(conn).values() if f["message"] == message]
    for f in taken:
        if (f["severity"], f["text"]) == (severity, text):
            return {**f, "duplicate": True}
    fid = f"{message}.{len(taken) + 1}"
    _append(conn, "finding", agent, message, {
        "action": "add", "id": fid, "severity": severity, "text": text, "topic": row["topic"],
        "reviewer": row["from_agent"], "owner": owner or _default_owner(row)}, sent)
    return {**findings(conn)[fid], "duplicate": False}


def settle(conn, agent, action, fid, *, message=None, artifact=None, reason=None, expect=None,
           sent=False):
    """fix and reject close a finding. accept and reopen answer one closure.

    expect is the revision of that closure. Without it a late answer to the first
    fix would also approve a second one that the reviewer has never seen.
    """
    row = findings(conn).get(fid)
    if not row:
        raise ValueError(f"unknown finding {fid}")
    if message is not None:
        _message(conn, message)
    if artifact is not None:
        name, version = _version_ref(artifact)
        if not any(r["version"] == version for r in artifacts(conn).get(name, ())):
            raise ValueError(f"{artifact} is not a recorded artifact version")
    if action == "fix" and message is None and artifact is None:
        raise ValueError("fix requires the message or the artifact version that closed the finding")
    if action in ("reject", "reopen") and message is None and reason is None:
        raise ValueError(f"{action} requires a reason or the message that gives it")
    if action in ("accept", "reopen"):
        if action == "accept" and agent != row["reviewer"]:
            raise ValueError(f"only the reviewer {row['reviewer']} can accept {fid}")
        if type(expect) is not int or expect < 1:
            raise ValueError(f"{action} requires expect, the revision of the closure you have checked")
        repeated = action == "reopen" and row["status"] == "open" and row.get("reopen", {}).get("closure") == expect
        if not repeated:
            if row["status"] == "open":
                raise ValueError(f"finding {fid} is open, there is no closure to {action}")
            if row["closed"]["revision"] != expect:
                raise ValueError(f"finding {fid} was closed at revision {row['closed']['revision']} by "
                                 f"{row['closed']['by']}. Check that closure, then pass its revision")
            repeated = action == "accept" and "accepted" in row
    else:
        repeated = row["status"] == {"fix": "fixed", "reject": "rejected"}[action]
    if repeated:
        # A late second report loses nothing: the first record stays in place.
        if sent:
            _append(conn, "finding", agent, message, {"action": "repeat", "id": fid}, sent)
        return {**row, "duplicate": True}
    if action in ("fix", "reject") and row["status"] != "open":
        raise ValueError(f"finding {fid} is already {row['status']}, reopen it first")
    data = {"action": action, "id": fid}
    if expect is not None:
        data["closure"] = expect
    if artifact is not None:
        data["artifact"] = artifact
    if reason is not None:
        data["reason"] = reason
    _append(conn, "finding", agent, message, data, sent)
    return {**findings(conn)[fid], "duplicate": False}


# ---------------------------------------------------------------- send
def prepare_send(redact, *, artifacts=None, expect=None, findings=None, **settled):
    """Validate and hash before the message is written."""
    expected = [parse_expect(e) for e in expect or ()]
    plan = {
        "artifacts": [measure(parse_artifact(a), redact) for a in artifacts or ()],
        "findings": [dict(f, severity=f["severity"].upper(), text=_text(f["text"], "finding", redact))
                     for f in map(parse_finding, findings or ())],
        "expect": dict(expected),
        "settle": [(_SETTLE[field], *(_closure_ref(i) if field in ("accepted", "reopened") else (_finding_id(i), None)))
                   for field in _SETTLE for i in settled.get(field) or ()],
    }
    names = [a["name"] for a in plan["artifacts"]]
    if len(set(names)) != len(names):
        raise ValueError("one message can set only one version of an artifact")
    if len(plan["expect"]) != len(expected) or set(plan["expect"]) - set(names):
        raise ValueError("expect needs one revision for an artifact of the same message")
    ids = [fid for _, fid, _ in plan["settle"]]
    points = [(f["severity"], f["text"]) for f in plan["findings"]]
    if len(set(ids)) != len(ids) or len(set(points)) != len(points):
        raise ValueError("a finding is listed twice")
    return plan if any(plan.values()) else None


def record_send(conn, agent, seq, plan):
    """Part of the send transaction: either all records and the message exist or none does."""
    for data in plan["artifacts"]:
        set_artifact(conn, agent, data, message=seq, expect=plan["expect"].get(data["name"]), sent=True)
    for f in plan["findings"]:
        add_finding(conn, agent, message=seq, sent=True, **f)
    # With a single new version in the message there is no doubt what carries the fix.
    only = plan["artifacts"][0] if len(plan["artifacts"]) == 1 else None
    cited = f"{only['name']}@{only['version']}" if only else None
    for action, fid, closure in plan["settle"]:
        settle(conn, agent, action, fid, message=seq, artifact=cited if action == "fix" else None,
               expect=closure, sent=True)


# ---------------------------------------------------------------- commands
_FIELDS = {
    ("artifact", "set"): {"name", "version", "path", "sha256", "message", "expect", "note"},
    ("artifact", "retire"): {"name", "reason", "expect"},
    ("artifact", "list"): {"name", "all", "since"},
    ("artifact", "check"): {"name"},
    ("finding", "add"): {"message", "severity", "text", "owner"},
    ("finding", "fix"): {"id", "message", "artifact", "reason"},
    ("finding", "reject"): {"id", "message", "reason"},
    ("finding", "accept"): {"id", "message", "reason", "expect"},
    ("finding", "reopen"): {"id", "message", "reason", "expect"},
    ("finding", "list"): {"status", "topic", "owner", "reviewer", "message", "since"},
}


def _check(store, name):
    """Hash without holding a database connection. A mismatch names the version found, if known."""
    with store._read_conn() as conn:
        known = artifacts(conn)
    if name is not None and name not in known:
        raise ValueError(f"unknown artifact {name}")
    out = []
    for key in sorted(known):
        rows = known[key]
        row = rows[-1]
        if name not in (None, key):
            continue
        if row["status"] != "in_force":
            # Asked for by name, silence would read as "all is well".
            if name is not None:
                out.append({"name": key, "version": row["version"], "path": row["path"],
                            "result": "not_in_force", "reason": row["reason"]})
            continue
        result = {"name": key, "version": row["version"], "path": row["path"], "result": "ok"}
        try:
            sha = digest(row["path"])
        except FileNotFoundError:
            result["result"] = "missing"
        except OSError as exc:
            result.update(result="unreadable", error=exc.strerror)
        else:
            if sha != row["sha256"]:
                result.update(result="changed", expected=row["sha256"], actual=sha)
                match = [r["version"] for r in rows if r["sha256"] == sha]
                if match:
                    result["matches_version"] = match[-1]
        out.append(result)
    return {"ok": all(r["result"] == "ok" for r in out), "artifacts": out}


def _list_findings(conn, status=None, topic=None, owner=None, reviewer=None, message=None, since=None):
    # A reader that catches up wants to hear of closures too.
    status = status or ("open" if since is None else "all")
    if status not in FILTERS:
        raise ValueError("status must be one of " + ", ".join(FILTERS))
    rows = [r for r in findings(conn).values()
            if (status in ("all", r["status"]) or status == "unchecked" and _unchecked(r))
            and r["revision"] > (since or 0)
            and (topic is None or r["topic"] == topic)
            and (owner is None or r["owner"] in (None, owner))
            and (reviewer is None or r["reviewer"] == reviewer)
            and (message is None or r["message"] == message)]
    return sorted(rows, key=_order)


def command(store, subject, action, *, agent=None, redact=str, **args):
    if (subject, action) not in _FIELDS:
        raise ValueError(f"unknown {subject} action")
    extra = set(args) - _FIELDS[subject, action]
    if extra:
        raise ValueError(f"unexpected fields for {subject} {action}: {sorted(extra)}")
    store.ensure_initialized()
    if "name" in args:
        _label(args["name"], "name")
    if action == "check":
        return _check(store, args.get("name"))
    if action == "list":
        for key in ("owner", "reviewer"):
            if key in args:
                args[key] = common.validate_agent_name(args[key], key)
        since = args.get("since")
        with store._read_conn() as conn:
            conn.execute("BEGIN")
            revision = conn.execute("SELECT COALESCE(MAX(revision),0) FROM record_events").fetchone()[0]
            if since is not None and (type(since) is not int or not 0 <= since <= revision):
                raise ValueError("since must be a revision of this log")
            if subject == "finding":
                return {"revision": revision, "findings": _list_findings(conn, **args)}
            if args.get("all") or since is not None:
                rows = [r for _, v in sorted(artifacts(conn).items()) for r in v]
            else:
                rows = in_force(conn)
            return {"revision": revision, "artifacts": [
                r for r in rows if args.get("name") in (None, r["name"]) and r["revision"] > (since or 0)]}

    if not isinstance(agent, str):
        raise ValueError(f"{subject} {action} requires an agent identity")
    agent = common.validate_agent_name(agent)
    reason = _text(args["reason"], "reason", redact) if args.get("reason") is not None else None
    if action == "set":
        expect = _expect(args.get("expect"))
        data = measure(args, redact)
        with store._write_tx() as conn:
            return set_artifact(conn, agent, data, message=args.get("message"), expect=expect)
    if action == "retire":
        if reason is None:
            raise ValueError("retire requires a reason")
        with store._write_tx() as conn:
            return _retire(conn, agent, _label(args.get("name"), "name"), reason, _expect(args.get("expect")))
    if action == "add":
        severity = str(args.get("severity") or "").upper()
        if severity not in SEVERITIES:
            raise ValueError("severity must be P0, P1, P2 or P3")
        text = _text(args.get("text"), "text", redact)
        owner = common.validate_agent_name(args["owner"], "owner") if args.get("owner") else None
        with store._write_tx() as conn:
            return add_finding(conn, agent, message=args.get("message"), severity=severity, text=text, owner=owner)
    fid = _finding_id(args.get("id"))
    with store._write_tx() as conn:
        return settle(conn, agent, action, fid, message=args.get("message"),
                      artifact=args.get("artifact"), reason=reason, expect=args.get("expect"))
