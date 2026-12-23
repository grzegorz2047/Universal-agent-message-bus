"""SQLite WAL storage engine for Universal Agent Message Bus v2.

Zero external dependencies (Python 3.9+ stdlib `sqlite3` only).

Solves real-world multi-agent failure modes observed at 2,000+ message scale:
  1. Sequence collisions       -> atomic `BEGIN IMMEDIATE` monotonic PRIMARY KEY
  2. O(N) directory scans      -> indexed SQLite WAL + FTS5 full-text search
  3. Stale manual cursors      -> transactional per-agent cursors + liveness presence
  4. Resource build collisions -> atomic leases with TTL + dead-PID auto-reaping
  5. Repeated config/env dumps -> content-addressable Claim-Check blob store (`@blob:<id>`)
  6. Runaway debate loops      -> hard turn-cap & `step_budget` / `trace_id` enforcement
  7. Chat-only state drift     -> versioned Blackboard KV store with optimistic concurrency
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import importlib.util
import json
import math
import logging
import os
import random
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import bus_codec as codec
import bus_common as common
import bus_grammar as grammar
import bus_hybrid as hybrid
import bus_knowledge as ledger
import bus_language as lang
import bus_records as records

SCHEMA_VERSION = 2
CLOSING_MAX_CHARS = 500

GUIDES = ("PROTOCOL.md", "SYMBOLIC.md", "HYBRID.md", "KNOWLEDGE.md")

# A client from before sessions releases or renews any lease of its agent name. It cannot be
# changed any more, but the store can refuse the write. The current program counts "guard" up in
# every write to a lease, and drops it before a delete. Expired leases and those with a pid may
# still be reaped by everybody, or an old client could not even show the status.
LEASE_GUARDS = (
    """
    CREATE TRIGGER IF NOT EXISTS lease_guard_delete BEFORE DELETE ON leases
    WHEN instr(OLD.meta_json, '"guard": ') > 0 AND COALESCE(OLD.pid, 0) <= 0
         AND OLD.expires_at > (julianday('now') - 2440587.5) * 86400.0 + 1.0
    BEGIN
        SELECT RAISE(ABORT, 'this lease was taken by a newer bus program: update this one to release it');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS lease_guard_update BEFORE UPDATE ON leases
    WHEN instr(OLD.meta_json, '"guard": ') > 0 AND NEW.meta_json = OLD.meta_json
    BEGIN
        SELECT RAISE(ABORT, 'this lease was taken by a newer bus program: update this one to renew it');
    END
    """,
)

CANONICAL_ACTS = ("req", "rev", "ans", "ana", "prop", "stat", "fyi", "ack", "esc")
VALID_VERDICTS = ("", "NONE", "ACCEPT", "REVISE", "BLOCKED", "GO", "NO_GO")
VALID_DIALECTS = ("text", "sexp", "md", "symbolic", "hybrid")

# Maps both canonical v2 acts and real-world v1/organic kinds to (act, canonical_kind).
KIND_TO_ACT: dict[str, tuple[str, str]] = {
    "req": ("req", "question"),
    "question": ("req", "question"),
    "request": ("req", "request"),
    "ask": ("req", "question"),
    "review-request": ("req", "review-request"),
    "analysis-request": ("req", "analysis-request"),
    "rev": ("rev", "review"),
    "review": ("rev", "review"),
    "ans": ("ans", "answer"),
    "answer": ("ans", "answer"),
    "reply": ("ans", "reply"),
    "ana": ("ana", "analysis"),
    "analysis": ("ana", "analysis"),
    "finding": ("ana", "finding"),
    "result": ("ana", "result"),
    "prop": ("prop", "handoff"),
    "handoff": ("prop", "handoff"),
    "proposal": ("prop", "proposal"),
    "stat": ("stat", "status"),
    "status": ("stat", "status"),
    "fyi": ("fyi", "fyi"),
    "note": ("fyi", "note"),
    "info": ("fyi", "fyi"),
    "ack": ("ack", "ack"),
    "esc": ("esc", "escalate"),
    "escalate": ("esc", "escalate"),
}

# Extract whole runs on one physical line. Never consume a boundary,
# indentation, a Markdown line break or a partial name inside a word.
ENV_LINE_RE = re.compile(r"(?<!\S)[A-Z][A-Z0-9_]{2,}=\S+(?:[ \t]+[A-Z][A-Z0-9_]{2,}=\S+){11,}")
SLUG_RE = re.compile(r"[^a-z0-9._-]+")


class BusError(Exception):
    """Base error for bus policy or concurrency rejections."""


class TurnCapExceededError(BusError):
    """Raised when a topic hits max turns without introducing new empirical evidence."""


class StepBudgetExhaustedError(BusError):
    """Raised when a reply chain exhausts its hop budget."""


class LeaseConflictError(BusError):
    """Raised when a resource lease is currently held by another active owner."""

    def __init__(self, message: str, holder: dict[str, Any]) -> None:
        super().__init__(message)
        self.holder = holder


class LeaseLostError(BusError):
    """Raised when a renewal names an acquisition that no longer exists."""


class VersionConflictError(BusError):
    """Raised on optimistic concurrency mismatch in the Blackboard state store."""

    def __init__(self, message: str, current_version: int) -> None:
        super().__init__(message)
        self.current_version = current_version


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def normalize_act_and_kind(raw: str) -> tuple[str, str]:
    key = raw.strip().lower()
    if key in KIND_TO_ACT:
        return KIND_TO_ACT[key]
    valid = ", ".join(sorted(set(CANONICAL_ACTS) | set(common.VALID_KINDS)))
    raise ValueError(f"invalid act/kind {raw!r}; expected one of: {valid}")


def normalize_topic(raw: str, max_len: int = 80) -> str:
    cleaned = SLUG_RE.sub("-", raw.strip().lower()).strip("-._")
    if not cleaned:
        raise ValueError("topic must contain at least one alphanumeric character")
    return cleaned[:max_len].rstrip("-._") or "general"


def normalize_verdict(raw: str | None) -> str:
    if not raw:
        return ""
    v = raw.strip().upper().replace("-", "_")
    if v == "NONE":
        return ""
    if v not in VALID_VERDICTS:
        raise ValueError(f"invalid verdict {raw!r}; expected one of: ACCEPT, REVISE, BLOCKED, GO, NO_GO, NONE")
    return v


def normalize_confidence(raw: float | str | None) -> float | None:
    if raw is None or raw == "":
        return None
    val = float(raw)
    if not (0.0 <= val <= 1.0):
        raise ValueError(f"confidence must be between 0.0 and 1.0, got {val}")
    return round(val, 4)


def _load_redactor(bus_dir: Path, explicit_cfg: str | None = None) -> tuple[Any, list[Any]] | None:
    """The optional default rules may be absent. Rules that the caller names must load."""
    redact_path = Path(__file__).resolve().parent / "bus-redact.py"
    spec = importlib.util.spec_from_file_location("bus_redact_v2", redact_path) if redact_path.is_file() else None
    if not spec or not spec.loader:
        if explicit_cfg:
            raise ValueError("cannot redact: bus-redact.py is missing")
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cfg = mod.resolve_config_path(explicit_cfg, bus_dir)
    if cfg is None or not cfg.is_file():
        if explicit_cfg:
            raise ValueError(f"redaction config not found: {explicit_cfg}")
        return None
    try:
        return mod, mod.load_rules(cfg)
    except (ValueError, OSError) as exc:
        raise ValueError(f"invalid redaction config {cfg.name}: {exc}") from exc


def deduplicate_env_tokens(env_block: str) -> str:
    """Collapse repeated KEY=VAL overrides (keeping last occurrence, preserving key order)."""
    tokens = env_block.strip().split()
    seen_order: list[str] = []
    values: dict[str, str] = {}
    extras: list[str] = []
    for tok in tokens:
        if "=" in tok:
            k, v = tok.split("=", 1)
            if k not in values:
                seen_order.append(k)
            values[k] = v
        else:
            extras.append(tok)
    parts = [f"{k}={values[k]}" for k in seen_order] + extras
    return " ".join(parts)


class BusStore:
    """SQLite WAL-backed store for Universal Agent Message Bus v2."""

    def __init__(self, bus_dir: Path | str) -> None:
        self.bus_dir = Path(bus_dir).expanduser().resolve()
        self.db_path = self.bus_dir / "bus.db"
        self._fts_enabled: bool | None = None
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        self.bus_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        return conn

    @contextlib.contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            deadline = time.monotonic() + 25.0
            while True:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and time.monotonic() < deadline:
                        time.sleep(0.01 + random.random() * 0.03)
                        continue
                    raise
            try:
                yield conn
                if conn.in_transaction:
                    conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    with contextlib.suppress(sqlite3.Error):
                        conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    @contextlib.contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def init(
        self,
        *,
        agents: list[str] | None = None,
        mirror_md: bool = False,
        default_max_turns: int = 4,
        default_step_budget: int = 8,
    ) -> None:
        """Initialize SQLite schema, FTS5 index, and optional initial agent cursors."""
        self.bus_dir.mkdir(parents=True, exist_ok=True)
        if mirror_md:
            common.ensure_bus_dirs(self.bus_dir)

        schema_stmts = [
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS messages (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                from_agent TEXT NOT NULL,
                to_agents TEXT NOT NULL,
                act TEXT NOT NULL,
                kind TEXT NOT NULL,
                in_reply_to INTEGER,
                trace_id TEXT NOT NULL,
                step_budget INTEGER NOT NULL DEFAULT 8,
                needs_reply INTEGER NOT NULL DEFAULT 0,
                topic TEXT NOT NULL,
                refs TEXT NOT NULL DEFAULT '[]',
                verdict TEXT NOT NULL DEFAULT '',
                confidence REAL,
                verified INTEGER NOT NULL DEFAULT 0,
                assumptions TEXT NOT NULL DEFAULT '[]',
                unknowns TEXT NOT NULL DEFAULT '[]',
                dialect TEXT NOT NULL DEFAULT 'text',
                body TEXT NOT NULL,
                blob_refs TEXT NOT NULL DEFAULT '[]',
                legacy_filename TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_messages_topic_seq ON messages(topic, seq)",
            "CREATE INDEX IF NOT EXISTS idx_messages_trace_seq ON messages(trace_id, seq)",
            "CREATE INDEX IF NOT EXISTS idx_messages_from_seq ON messages(from_agent, seq)",
            "CREATE INDEX IF NOT EXISTS idx_messages_needs_reply ON messages(needs_reply, seq)",
            """
            CREATE TABLE IF NOT EXISTS v1_imports (
                fingerprint BLOB PRIMARY KEY,
                seq INTEGER NOT NULL REFERENCES messages(seq)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS env_variants (
                fingerprint BLOB PRIMARY KEY,
                content TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS env_spans (
                seq INTEGER NOT NULL REFERENCES messages(seq),
                offset INTEGER NOT NULL,
                blob_id TEXT NOT NULL REFERENCES blobs(blob_id),
                original BLOB REFERENCES env_variants(fingerprint),
                PRIMARY KEY(seq,offset)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS reply_closures (
                response_seq INTEGER NOT NULL REFERENCES messages(seq),
                request_seq INTEGER NOT NULL REFERENCES messages(seq),
                scope TEXT NOT NULL,
                already_closed INTEGER NOT NULL CHECK(already_closed IN (0,1)),
                PRIMARY KEY(response_seq,request_seq)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_closures_request ON reply_closures(request_seq,scope)",
            """
            CREATE TABLE IF NOT EXISTS reply_cancellations (
                seq INTEGER PRIMARY KEY REFERENCES messages(seq),
                cancelled_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_messages_parent ON messages(in_reply_to,seq) WHERE in_reply_to IS NOT NULL",
            """
            CREATE TABLE IF NOT EXISTS watches (
                agent TEXT NOT NULL,
                session TEXT NOT NULL,
                scope TEXT NOT NULL,
                seq INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (agent, session, scope)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS seen (
                agent TEXT NOT NULL,
                seq INTEGER NOT NULL,
                at TEXT NOT NULL,
                PRIMARY KEY (agent, seq)
            ) WITHOUT ROWID
            """,
            """
            CREATE TABLE IF NOT EXISTS cursors (
                agent TEXT PRIMARY KEY,
                last_seq INTEGER NOT NULL DEFAULT 0,
                inbox_seq INTEGER NOT NULL DEFAULT 0,
                wait_id TEXT,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'idle',
                meta_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS leases (
                resource TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                purpose TEXT NOT NULL DEFAULT '',
                pid INTEGER,
                acquired_at TEXT NOT NULL,
                expires_at REAL NOT NULL,
                renewed_at TEXT NOT NULL,
                meta_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS lease_queue (
                ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,
                resource TEXT NOT NULL,
                owner TEXT NOT NULL,
                session TEXT,
                pid INTEGER,
                enqueued_at TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_lease_queue_resource_ticket
                ON lease_queue(resource, ticket_id)
            """,
            """
            CREATE TABLE IF NOT EXISTS state (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                owner TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                ttl_expires_at REAL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS closing_sent (
                trace_id TEXT NOT NULL,
                agent TEXT NOT NULL,
                seq INTEGER NOT NULL,
                PRIMARY KEY (trace_id, agent)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS blobs (
                blob_id TEXT PRIMARY KEY,
                sha256 TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL DEFAULT 'text',
                label TEXT NOT NULL DEFAULT '',
                byte_size INTEGER NOT NULL,
                content TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                ref_count INTEGER NOT NULL DEFAULT 0
            )
            """,
        ]
        fts_stmts = [
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                topic, body, refs, from_agent,
                content='messages', content_rowid='seq'
            )
            """,
            """
            CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
                INSERT INTO messages_fts(rowid, topic, body, refs, from_agent)
                VALUES (new.seq, new.topic, new.body, new.refs, new.from_agent);
            END
            """,
            """
            CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
                INSERT INTO messages_fts(messages_fts, rowid, topic, body, refs, from_agent)
                VALUES ('delete', old.seq, old.topic, old.body, old.refs, old.from_agent);
            END
            """,
            """
            CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
                INSERT INTO messages_fts(messages_fts, rowid, topic, body, refs, from_agent)
                VALUES ('delete', old.seq, old.topic, old.body, old.refs, old.from_agent);
                INSERT INTO messages_fts(rowid, topic, body, refs, from_agent)
                VALUES (new.seq, new.topic, new.body, new.refs, new.from_agent);
            END
            """,
        ]

        with self._write_tx() as conn:
            for stmt in schema_stmts:
                conn.execute(stmt)
            conn.execute(ledger.SCHEMA)
            for stmt in LEASE_GUARDS:
                conn.execute(stmt)
            # Nobody recorded who saw the messages up to here, so nothing is claimed about them.
            conn.execute("INSERT OR IGNORE INTO meta(key, value) "
                         "SELECT 'seen_since', CAST(COALESCE(MAX(seq), 0) AS TEXT) FROM messages")
            for stmt in records.SCHEMA:
                conn.execute(stmt)

            # Older v2 databases had one cursor. Preserve their high-water mark
            # in both views. The write transaction serializes concurrent upgrades.
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(cursors)")}
            if "inbox_seq" not in columns:
                conn.execute("ALTER TABLE cursors ADD COLUMN inbox_seq INTEGER NOT NULL DEFAULT 0")
                conn.execute("UPDATE cursors SET inbox_seq=last_seq")
            if "wait_id" not in columns:
                conn.execute("ALTER TABLE cursors ADD COLUMN wait_id TEXT")

            # Set up FTS5 virtual table + triggers if compiled into this Python's sqlite3.
            try:
                for stmt in fts_stmts:
                    conn.execute(stmt)
                self._fts_enabled = True
            except sqlite3.OperationalError:
                self._fts_enabled = False

            defaults = {
                "schema_version": str(SCHEMA_VERSION),
                "mirror_md": "1" if mirror_md else "0",
                "default_max_turns": str(default_max_turns),
                "default_step_budget": str(default_step_budget),
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (k, v))
            if mirror_md:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('mirror_md', '1')")

            ts = now_iso()
            for agent in agents or []:
                clean = common.validate_agent_name(agent)
                conn.execute(
                    "INSERT OR IGNORE INTO cursors(agent, last_seq, updated_at, status) VALUES (?, 0, ?, 'idle')",
                    (clean, ts),
                )

        self._ready = True

    def ensure_initialized(self) -> None:
        if self._ready:
            return
        if self.db_path.is_file():
            with self._read_conn() as conn:
                required = {"reply_cancellations", "reply_closures", "env_spans", "env_variants", "v1_imports",
                            "knowledge_events", "record_events", "watches", "seen",
                            "lease_guard_delete", "lease_guard_update", "lease_queue", "closing_sent"}
                names = conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'trigger')")
                if required.issubset(row[0] for row in names):
                    self._ready = True
                    return
        self.init()

    def _get_meta(self, conn: sqlite3.Connection, key: str, default: str) -> str:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    @staticmethod
    def _row_to_msg(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "seq": int(row["seq"]),
            "timestamp": row["created_at"],
            "from": row["from_agent"],
            "to": json.loads(row["to_agents"]),
            "act": row["act"],
            "kind": row["kind"],
            "in_reply_to": row["in_reply_to"],
            "trace_id": row["trace_id"],
            "step_budget": int(row["step_budget"]),
            "needs_reply": bool(row["needs_reply"]),
            "topic": row["topic"],
            "refs": json.loads(row["refs"]),
            "verdict": row["verdict"],
            "confidence": row["confidence"],
            "verified": bool(row["verified"]),
            "assumptions": json.loads(row["assumptions"]),
            "unknowns": json.loads(row["unknowns"]),
            "dialect": row["dialect"],
            "body": row["body"],
            "blob_refs": json.loads(row["blob_refs"]),
            "legacy_filename": row["legacy_filename"],
        }

    # ------------------------------------------------------------------
    # Content-Addressable Blob / Claim-Check Store
    # ------------------------------------------------------------------
    def _put_blob_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        content: str,
        created_by: str,
        kind: str = "text",
        label: str = "",
        increment_ref: bool = False,
    ) -> dict[str, Any]:
        normalized = content.replace("\r\n", "\n")
        raw_bytes = normalized.encode("utf-8")
        digest = hashlib.sha256(raw_bytes).hexdigest()
        existing = conn.execute("SELECT * FROM blobs WHERE sha256 = ?", (digest,)).fetchone()
        if existing:
            if increment_ref:
                conn.execute(
                    "UPDATE blobs SET ref_count = ref_count + 1 WHERE blob_id = ?",
                    (existing["blob_id"],),
                )
            return {
                "blob_id": existing["blob_id"],
                "ref": f"@blob:{existing['blob_id']}",
                "sha256": digest,
                "byte_size": int(existing["byte_size"]),
                "kind": existing["kind"],
                "label": existing["label"],
                "deduplicated": True,
            }

        # Pick shortest unique prefix >= 12 chars
        blob_id = digest[:12]
        for length in (12, 16, 24, 32, 64):
            cand = digest[:length]
            clash = conn.execute("SELECT 1 FROM blobs WHERE blob_id = ?", (cand,)).fetchone()
            if not clash:
                blob_id = cand
                break

        ts = now_iso()
        conn.execute(
            """
            INSERT INTO blobs(blob_id, sha256, kind, label, byte_size, content, created_by, created_at, ref_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (blob_id, digest, kind, label, len(raw_bytes), normalized, created_by, ts, 1 if increment_ref else 0),
        )
        return {
            "blob_id": blob_id,
            "ref": f"@blob:{blob_id}",
            "sha256": digest,
            "byte_size": len(raw_bytes),
            "kind": kind,
            "label": label,
            "deduplicated": False,
        }

    def put_blob(
        self,
        *,
        content: str,
        created_by: str,
        kind: str = "text",
        label: str = "",
    ) -> dict[str, Any]:
        self.ensure_initialized()
        owner = common.validate_agent_name(created_by, "created_by")
        with self._write_tx() as conn:
            return self._put_blob_in_tx(conn, content=content, created_by=owner, kind=kind, label=label)

    def get_blob(self, blob_id: str) -> dict[str, Any] | None:
        self.ensure_initialized()
        clean_id = blob_id.strip()
        if clean_id.startswith("@blob:"):
            clean_id = clean_id[len("@blob:") :]
        with self._read_conn() as conn:
            row = conn.execute("SELECT * FROM blobs WHERE blob_id = ?", (clean_id,)).fetchone()
            if not row:
                return None
            return {
                "blob_id": row["blob_id"],
                "ref": f"@blob:{row['blob_id']}",
                "sha256": row["sha256"],
                "kind": row["kind"],
                "label": row["label"],
                "byte_size": int(row["byte_size"]),
                "content": row["content"],
                "created_by": row["created_by"],
                "created_at": row["created_at"],
                "ref_count": int(row["ref_count"]),
            }

    def list_blobs(self, limit: int = 50) -> list[dict[str, Any]]:
        self.ensure_initialized()
        with self._read_conn() as conn:
            rows = conn.execute(
                """
                SELECT blob_id, sha256, kind, label, byte_size, created_by, created_at, ref_count
                FROM blobs ORDER BY created_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                {
                    "blob_id": r["blob_id"],
                    "ref": f"@blob:{r['blob_id']}",
                    "kind": r["kind"],
                    "label": r["label"],
                    "byte_size": int(r["byte_size"]),
                    "created_by": r["created_by"],
                    "created_at": r["created_at"],
                    "ref_count": int(r["ref_count"]),
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Messages: Send, Read, Search, Wait
    # ------------------------------------------------------------------
    def _auto_extract_env_blobs(
        self,
        conn: sqlite3.Connection,
        body: str,
        sender: str,
        blob_refs: list[str],
    ) -> tuple[str, list[str], list[tuple[int, str, bytes | None]]]:
        """Replace huge repeated KEY=VAL env dumps (>=12 vars) with deduplicated @blob:<id>."""
        new_refs = list(blob_refs)

        spans = []
        delta = 0

        def repl(match: re.Match[str]) -> str:
            nonlocal delta
            raw = match.group(0)
            canonical = deduplicate_env_tokens(raw)
            info = self._put_blob_in_tx(
                conn,
                content=canonical,
                created_by=sender,
                kind="env",
                label="env-config",
                increment_ref=True,
            )
            if info["ref"] not in new_refs:
                new_refs.append(info["ref"])
            # Store only exceptions to the shared, last-value-wins view.
            # Offsets refer to the shortened body, never to literal @blob links.
            original = None
            if raw != canonical:
                original = hashlib.sha256(raw.encode("utf-8")).digest()
                conn.execute("INSERT OR IGNORE INTO env_variants(fingerprint,content) VALUES (?,?)",
                             (original, raw))
            spans.append((match.start() + delta, info["blob_id"], original))
            delta += len(info["ref"]) - len(raw)
            return info["ref"]

        updated = ENV_LINE_RE.sub(repl, body)
        return updated, new_refs, spans

    @staticmethod
    def _record_spans(conn, seq, spans):
        if spans:
            conn.executemany("INSERT INTO env_spans(seq,offset,blob_id,original) VALUES (?,?,?,?)",
                             [(seq, *span) for span in spans])

    def source(self, seq: int) -> str:
        """Restore the post-redaction text. Never follow user-supplied references."""
        self.ensure_initialized()
        with self._read_conn() as conn:
            return self._source(conn, seq)

    @staticmethod
    def _source(conn, seq):
        row = conn.execute("SELECT body FROM messages WHERE seq=?", (seq,)).fetchone()
        if not row:
            raise ValueError(f"unknown message #{seq}")
        body = row["body"]
        out = []
        cursor = 0
        for pos, ref, raw in conn.execute(
            "SELECT s.offset,s.blob_id,CASE WHEN s.original IS NULL THEN b.content ELSE v.content END "
            "FROM env_spans s LEFT JOIN blobs b ON b.blob_id=s.blob_id "
            "LEFT JOIN env_variants v ON v.fingerprint=s.original WHERE s.seq=? ORDER BY s.offset", (seq,)
        ):
            marker = "@blob:" + ref
            if raw is None or pos < cursor or not body.startswith(marker, pos):
                raise ValueError(f"invalid environment reference in #{seq}")
            out.extend((body[cursor:pos], raw))
            cursor = pos + len(marker)
        out.append(body[cursor:])
        return "".join(out)

    def _cleaner(self, extra_config: str | None = None):
        """The rules of this bus as a function, plus those of an explicit file. Without rules a no-op."""
        loaded = [_load_redactor(self.bus_dir, cfg) for cfg in dict.fromkeys((None, extra_config))]

        def clean(text):
            for redactor in loaded:
                if redactor:
                    text = redactor[0].apply_redactions(text, redactor[1])
            return text
        return clean

    def knowledge(self, action, *, agent=None, **args):
        """Use the bus identity and configured redaction rules for all claim writes."""
        if "redact" in args:
            raise ValueError("knowledge redaction cannot be overridden")
        clean = self._cleaner() if action in ledger.WRITES else str
        return ledger.command(self, action, agent=agent, redact=clean, **args)

    def artifact(self, action, *, agent=None, **args):
        """Current version of each named file: set, retire, list, check."""
        if "redact" in args:
            raise ValueError("artifact redaction cannot be overridden")
        clean = self._cleaner() if action in records.ARTIFACT_WRITES else str
        return records.command(self, "artifact", action, agent=agent, redact=clean, **args)

    def finding(self, action, *, agent=None, **args):
        """Review points with a state: add, fix, reject, reopen, list."""
        if "redact" in args:
            raise ValueError("finding redaction cannot be overridden")
        if args.get("topic") is not None:
            args["topic"] = normalize_topic(args["topic"])
        clean = self._cleaner() if action in records.FINDING_WRITES else str
        return records.command(self, "finding", action, agent=agent, redact=clean, **args)

    @staticmethod
    def _attach_closures(conn, messages):
        """Keep old envelopes unchanged. Load optional fields in bounded batches."""
        by_seq = {m["seq"]: m for m in messages}
        keys = list(by_seq)
        for start in range(0, len(keys), 500):
            batch = keys[start:start + 500]
            marks = ",".join("?" for _ in batch)
            for response, request, duplicate in conn.execute(
                f"SELECT response_seq,request_seq,already_closed FROM reply_closures "
                f"WHERE response_seq IN ({marks}) ORDER BY response_seq,request_seq", batch
            ):
                msg = by_seq[response]
                msg.setdefault("closes", []).append(request)
                if duplicate:
                    msg.setdefault("already_closed", []).append(request)
        records.attach(conn, messages)
        return messages

    def _closure_targets(self, conn, sender, recipients, closes):
        if closes is None:
            return []
        if not isinstance(closes, list) or not closes or any(
                type(seq) is not int or not 0 < seq < 2**63 for seq in closes):
            raise ValueError("closes must be a nonempty array of positive sequence numbers")
        if len(set(closes)) != len(closes):
            raise ValueError("duplicate sequence in closes")
        opened = {item["seq"] for item in self._pending(conn, sender)}
        targets = []
        for seq in sorted(closes):
            q = conn.execute("SELECT from_agent,to_agents,needs_reply FROM messages WHERE seq=?", (seq,)).fetchone()
            if not q or not q["needs_reply"]:
                raise ValueError(f"#{seq} is not a request requiring a reply")
            addressed = [r.lower() for r in json.loads(q["to_agents"])]
            if sender == q["from_agent"] or not common.is_addressed_to({"to": addressed}, sender):
                raise ValueError(f"only a recipient may close #{seq}")
            if not common.is_addressed_to({"to": recipients}, q["from_agent"]):
                raise ValueError(f"the response must reach the author of #{seq}")
            broadcast = not addressed or "all" in addressed or "*" in addressed
            targets.append((seq, "*" if broadcast else sender, int(seq not in opened)))
        return targets

    def send(
        self,
        *,
        sender: str,
        recipients: list[str] | None,
        act_or_kind: str,
        topic: str | None = None,
        body: str,
        needs_reply: bool = False,
        in_reply_to: int | str | None = None,
        continues: int | None = None,
        closes: list[int] | None = None,
        artifacts: list[str] | None = None,
        expect: list[str] | None = None,
        findings: list[str] | None = None,
        fixed: list[str] | None = None,
        rejected: list[str] | None = None,
        accepted: list[str] | None = None,
        reopened: list[str] | None = None,
        refs: list[str] | None = None,
        verdict: str | None = None,
        confidence: float | None = None,
        verified: bool = False,
        assumptions: list[str] | None = None,
        unknowns: list[str] | None = None,
        dialect: str = "text",
        trace_id: str | None = None,
        step_budget: int | None = None,
        blob_payload: str | None = None,
        blob_kind: str = "text",
        blob_label: str = "",
        auto_dedup_env: bool = True,
        redact: bool = False,
        redact_config: str | None = None,
        max_turns: int | None = None,
        force: bool = False,
        allow_empty: bool = False,
        mirror_md: bool | None = None,
        timestamp: str | None = None,
        legacy_filename: str | None = None,
    ) -> dict[str, Any]:
        """Atomically validate, guard, persist, and optionally MD-mirror a bus message."""
        self.ensure_initialized()

        clean_sender = common.validate_agent_name(sender, "sender")
        clean_to = [common.validate_agent_name(r, "recipient") for r in (recipients or ["all"]) if r.strip()]
        if not clean_to:
            clean_to = ["all"]
        act, kind = normalize_act_and_kind(act_or_kind)
        clean_topic = normalize_topic(topic) if topic is not None else None
        clean_verdict = normalize_verdict(verdict)
        clean_conf = normalize_confidence(confidence)
        clean_dialect = (dialect or "text").strip().lower()
        if clean_dialect not in VALID_DIALECTS:
            raise ValueError(f"invalid dialect {dialect!r}; expected one of: {', '.join(VALID_DIALECTS)}")

        irt_int: int | None = None
        if in_reply_to is not None and str(in_reply_to).strip() not in ("", "-", "none", "null"):
            irt_int = int(str(in_reply_to).strip())
            # Scripts pass 0 for no parent, so only what SQLite cannot hold is refused.
            if abs(irt_int) >= 2**63:
                raise ValueError("in_reply_to is not the number of a message")
        if continues is not None:
            if type(continues) is not int or not 0 < continues < 2**63:
                raise ValueError("continues is the number of a message")
            if closes:
                raise ValueError("a continuation closes no request, answer with in_reply_to and closes")
            if irt_int is not None or (trace_id or "").strip():
                raise ValueError("use one of continues, in_reply_to and trace_id")
        linked = continues if continues is not None else irt_int
        if clean_topic is None and linked is None:
            raise ValueError("a topic is required, unless the message answers or continues another one")

        clean_refs = [r.strip() for r in (refs or []) if r and r.strip() and r.strip() != "-"]
        clean_assumptions = [a.strip() for a in (assumptions or []) if a and a.strip()]
        clean_unknowns = [u.strip() for u in (unknowns or []) if u and u.strip()]
        clean_body = (body or "").replace("\r\n", "\n")
        symbolic = clean_dialect == "symbolic"
        if symbolic:
            clean_body = clean_body.strip()
            # Resolve the original rule before redaction. Always persist the
            # canonical tree, so FTS and existing readers never depend on an ID.
            if clean_body.startswith("@"):
                with self._read_conn() as conn:
                    term = grammar.decode(conn, clean_body)
            else:
                term = lang.parse(clean_body)
            clean_body = lang.dump(term)
            auto_dedup_env = False

        redact_topic = normalize_topic
        if redact or redact_config:
            loaded = _load_redactor(self.bus_dir, redact_config)
            if loaded is not None:
                mod, rules = loaded
                if symbolic:
                    term = lang.redact(term, lambda text: mod.apply_redactions(text, rules))
                    clean_body = lang.dump(term)
                    lang.parse(clean_body)
                else:
                    clean_body = mod.apply_redactions(clean_body, rules)

                def redact_topic(name: str) -> str:
                    return normalize_topic(mod.apply_redactions(name, rules))
                if clean_topic is not None:
                    clean_topic = redact_topic(clean_topic)
                clean_assumptions = [mod.apply_redactions(a, rules) for a in clean_assumptions]
                clean_unknowns = [mod.apply_redactions(u, rules) for u in clean_unknowns]

        if clean_dialect == "hybrid":
            hybrid.card(hybrid.scan(clean_body), clean_verdict, needs_reply)
            auto_dedup_env = False

        if not allow_empty and not clean_body.strip() and not clean_verdict and not blob_payload:
            raise ValueError("empty message body refused (provide body, verdict, blob_payload, or allow_empty=True)")

        ts = timestamp or now_iso()
        plan = None
        if artifacts or expect or findings or fixed or rejected or accepted or reopened:
            plan = records.prepare_send(self._cleaner(redact_config), artifacts=artifacts, expect=expect,
                                        findings=findings, fixed=fixed, rejected=rejected,
                                        accepted=accepted, reopened=reopened)

        with self._write_tx() as conn:
            # Validate against the same snapshot used for insertion. A second
            # legitimate response still commits, marked as already closed.
            targets = self._closure_targets(conn, clean_sender, clean_to, closes)
            eff_max_turns = (
                max_turns
                if max_turns is not None
                else int(self._get_meta(conn, "default_max_turns", "4"))
            )
            default_budget = int(self._get_meta(conn, "default_step_budget", "8"))
            eff_mirror = (
                mirror_md
                if mirror_md is not None
                else (
                    os.environ.get("AGENT_BUS_MIRROR_MD", "").strip().lower() in ("1", "true", "yes")
                    or self._get_meta(conn, "mirror_md", "0") == "1"
                )
            )

            # 1. Resolve trace_id, step_budget and a missing topic from the message that this one is linked to.
            resolved_trace = (trace_id or "").strip()
            resolved_budget = step_budget
            inherited = ""
            if linked is not None:
                parent = conn.execute(
                    "SELECT trace_id, step_budget, topic, from_agent FROM messages WHERE seq = ?",
                    (linked,),
                ).fetchone()
                if parent is None and (continues is not None or clean_topic is None):
                    raise ValueError(f"there is no message #{linked}")
                if parent:
                    if not resolved_trace:
                        resolved_trace = parent["trace_id"]
                    if not force or resolved_budget is None:
                        # Going on after one's own message is free. After a peer's it costs a step like
                        # a reply, or two agents could talk past the limit by continuing each other.
                        free = continues is not None and parent["from_agent"] == clean_sender
                        left = int(parent["step_budget"]) - (0 if free else 1)
                        if resolved_budget is None:
                            resolved_budget = left
                        elif resolved_budget > (max(left, 0) if act == "esc" else left):
                            raise StepBudgetExhaustedError(
                                f"step_budget {resolved_budget} is more than the {max(left, 0)} left after #{linked}. "
                                "Ask for less or pass force=True to raise it.")
                    if clean_topic is None:
                        # The rules may be newer than the topic.
                        clean_topic = redact_topic(parent["topic"])
                        inherited = f", taken from #{linked},"
            if resolved_budget is None:
                resolved_budget = default_budget

            used_closing = False
            if resolved_budget < 0 and act != "esc" and not force:
                closing_ok = False
                closing_reason = ""
                if act in ("ack", "fyi") and not needs_reply and resolved_trace:
                    if len(clean_body) > CLOSING_MAX_CHARS:
                        closing_reason = f" (closing {act} exceeds {CLOSING_MAX_CHARS} chars)"
                    else:
                        prior_close = conn.execute(
                            "SELECT seq FROM closing_sent WHERE trace_id = ? AND agent = ?",
                            (resolved_trace, clean_sender),
                        ).fetchone()
                        if prior_close is None:
                            closing_ok = True
                        else:
                            closing_reason = f" (closing message already sent as #{prior_close['seq']})"
                if closing_ok:
                    resolved_budget = 0
                    used_closing = True
                else:
                    raise StepBudgetExhaustedError(
                        f"step_budget exhausted on trace {resolved_trace or '?'} (linked to #{linked}){closing_reason}. "
                        "Escalate with act='esc' (needs_reply=false) or pass force=True to reset budget."
                    )

            if continues is not None and needs_reply and resolved_budget <= 0 and act != "esc" and not force:
                raise StepBudgetExhaustedError(
                    f"no step is left on trace {resolved_trace} for the reply that this message needs. "
                    "Ask in a new thread, escalate with act='esc' or pass force=True.")

            # 2. Hard turn-cap enforcement per topic (only counts debate/work turns, not routine status/fyi/ack without needs_reply).
            if eff_max_turns > 0 and act not in ("esc", "stat") and not (act in ("fyi", "ack") and not needs_reply) and not force:
                prior_rows = conn.execute(
                    """
                    SELECT seq, act, refs, verified FROM messages
                    WHERE topic = ? ORDER BY seq ASC
                    """,
                    (clean_topic,),
                ).fetchall()
                seen_refs: set[str] = set()
                turns_since_evidence = 0
                for pr in prior_rows:
                    p_refs = set(json.loads(pr["refs"]))
                    if pr["act"] == "esc":
                        turns_since_evidence = 0
                        seen_refs.update(p_refs)
                        continue
                    if pr["act"] in ("stat", "fyi", "ack"):
                        seen_refs.update(p_refs)
                        continue
                    new_prior_refs = p_refs - seen_refs
                    if new_prior_refs:
                        turns_since_evidence = 1
                        seen_refs.update(p_refs)
                    else:
                        turns_since_evidence += 1
                new_current_refs = set(clean_refs) - seen_refs
                if not new_current_refs and turns_since_evidence >= eff_max_turns:
                    raise TurnCapExceededError(
                        f"topic '{clean_topic}'{inherited} reached turn cap ({eff_max_turns}) without new empirical refs. "
                        "Attach new evidence in refs, escalate with act='esc' (ESCALATE_TO_USER), or pass force=True."
                    )

            # 3. Content-Addressable Blobs (explicit payload + optional env-var block dedup).
            blob_refs: list[str] = []
            if blob_payload is not None and blob_payload != "":
                b_content = blob_payload
                if redact or redact_config:
                    loaded = _load_redactor(self.bus_dir, redact_config)
                    if loaded is not None:
                        mod, rules = loaded
                        b_content = mod.apply_redactions(b_content, rules)
                binfo = self._put_blob_in_tx(
                    conn,
                    content=b_content,
                    created_by=clean_sender,
                    kind=blob_kind,
                    label=blob_label,
                    increment_ref=True,
                )
                blob_refs.append(binfo["ref"])
                if binfo["ref"] not in clean_refs:
                    clean_refs.append(binfo["ref"])

            spans = []
            if auto_dedup_env and clean_body:
                clean_body, blob_refs, spans = self._auto_extract_env_blobs(conn, clean_body, clean_sender, blob_refs)

            # Also count explicit @blob:<id> references mentioned in refs or body.
            for match in re.findall(r"@blob:[a-f0-9]{12,64}", clean_body + " " + " ".join(clean_refs)):
                if match not in blob_refs:
                    blob_refs.append(match)
                    conn.execute(
                        "UPDATE blobs SET ref_count = ref_count + 1 WHERE blob_id = ?",
                        (match[len("@blob:") :],),
                    )

            # 4. Insert message atomically.
            cur = conn.execute(
                """
                INSERT INTO messages(
                    created_at, from_agent, to_agents, act, kind, in_reply_to,
                    trace_id, step_budget, needs_reply, topic, refs,
                    verdict, confidence, verified, assumptions, unknowns,
                    dialect, body, blob_refs, legacy_filename
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    clean_sender,
                    json.dumps(clean_to, ensure_ascii=False),
                    act,
                    kind,
                    irt_int,
                    resolved_trace or "pending",
                    max(0, resolved_budget),
                    1 if needs_reply else 0,
                    clean_topic,
                    json.dumps(clean_refs, ensure_ascii=False),
                    clean_verdict,
                    clean_conf,
                    1 if verified else 0,
                    json.dumps(clean_assumptions, ensure_ascii=False),
                    json.dumps(clean_unknowns, ensure_ascii=False),
                    clean_dialect,
                    clean_body,
                    json.dumps(blob_refs, ensure_ascii=False),
                    legacy_filename,
                ),
            )
            seq = int(cur.lastrowid)
            if used_closing:
                conn.execute(
                    "INSERT INTO closing_sent(trace_id, agent, seq) VALUES (?, ?, ?)",
                    (resolved_trace, clean_sender, seq),
                )
            self._record_spans(conn, seq, spans)
            if targets:
                conn.executemany("INSERT INTO reply_closures(response_seq,request_seq,scope,already_closed) "
                                 "VALUES (?,?,?,?)", [(seq, *target) for target in targets])
            learn = symbolic and grammar.observe(conn)
            if not resolved_trace:
                resolved_trace = f"t-{seq}"
                conn.execute("UPDATE messages SET trace_id = ? WHERE seq = ?", (resolved_trace, seq))

            if plan:
                records.record_send(conn, clean_sender, seq, plan)

            # Update sender presence without advancing sender's read cursor!
            conn.execute(
                """
                INSERT INTO cursors(agent, last_seq, updated_at, status)
                VALUES (?, 0, ?, 'working')
                ON CONFLICT(agent) DO UPDATE SET updated_at = excluded.updated_at, status = 'working', wait_id = NULL
                """,
                (clean_sender, ts),
            )

            row = conn.execute("SELECT * FROM messages WHERE seq = ?", (seq,)).fetchone()
            msg = self._row_to_msg(row)
            if targets or plan:
                self._attach_closures(conn, [msg])

        if learn:
            try:
                grammar.evolve(self, through_seq=seq)
            except (ValueError, sqlite3.Error) as exc:
                # The message has committed. Retrying the send would duplicate it.
                logging.getLogger(__name__).warning("message #%s saved, grammar update skipped: %s", seq, exc)

        if eff_mirror:
            self._write_mirror_md(msg)

        return msg

    def cited_message(self, refs: Iterable[str], before: int) -> int | None:
        """First earlier message that the refs name as N or #N."""
        numbers = [int(m[1]) for m in (re.fullmatch(r"#?([0-9]{1,15})", r) for r in refs) if m]
        if not numbers:
            return None
        with self._read_conn() as conn:
            return next((n for n in numbers if 0 < n < before
                         and conn.execute("SELECT 1 FROM messages WHERE seq=?", (n,)).fetchone()), None)

    def _write_mirror_md(self, msg: dict[str, Any]) -> Path:
        common.ensure_bus_dirs(self.bus_dir)
        msg_dir = self.bus_dir / "messages"
        seq = int(msg["seq"])
        sender = msg["from"]
        tmp_path = msg_dir / f".tmp-{seq:04d}-{sender}-{os.getpid()}.md"
        dst_path = msg_dir / f"{seq:04d}-{sender}.md"
        payload = codec.format_markdown_message(msg)
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dst_path)
        return dst_path

    def read(
        self,
        *,
        agent: str | None = None,
        since: int | None = None,
        read_all: bool = False,
        include_self: bool = False,
        to_me_only: bool = False,
        needs_reply_only: bool = False,
        pending_only: bool = False,
        topic: str | None = None,
        trace_id: str | None = None,
        act: str | None = None,
        limit: int = 0,
        update_cursor: bool = False,
        page: bool = False,
        topics: Iterable[str] = (),
        not_topics: Iterable[str] = (),
        seqs: Iterable[int] | None = None,
        oldest: bool = False,
    ) -> list[dict[str, Any]]:
        """Read one snapshot. Cursor-consuming reads always take the oldest page."""
        self.ensure_initialized()
        clean_agent = common.validate_agent_name(agent, "agent") if agent else None
        if update_cursor and not clean_agent:
            raise ValueError("update_cursor=True requires agent")
        if limit < 0:
            raise ValueError("limit must be nonnegative")
        if pending_only and not clean_agent:
            raise ValueError("pending_only requires an agent")
        if seqs is not None:
            if update_cursor:
                raise ValueError("update_cursor cannot be combined with seqs")
            wanted_seqs = sorted({int(s) for s in seqs})
            if any(s <= 0 for s in wanted_seqs):
                raise ValueError("seqs must contain positive integers")
            if not wanted_seqs:
                return []
            with self._read_conn() as conn:
                ids = ",".join(str(s) for s in wanted_seqs)
                rows = conn.execute(f"SELECT * FROM messages WHERE seq IN ({ids}) ORDER BY seq ASC").fetchall()
                msgs = [self._row_to_msg(r) for r in rows]
                if limit:
                    msgs = msgs[:limit] if oldest else msgs[-limit:]
                self._attach_closures(conn, msgs)
            if clean_agent:
                self._mark_seen(clean_agent, msgs)
            return msgs
        filtered = read_all or since is not None or topic or trace_id or act or needs_reply_only or pending_only
        filtered = filtered or topics or not_topics
        consume = update_cursor and not filtered
        with self._read_conn() as conn:
            conn.execute("BEGIN")
            cursor_seq = 0
            if clean_agent and not read_all and not pending_only and since is None:
                row = conn.execute("SELECT last_seq,inbox_seq FROM cursors WHERE agent=?", (clean_agent,)).fetchone()
                if row:
                    cursor_seq = row["inbox_seq" if to_me_only else "last_seq"]
            clauses = ["seq > ?"]
            params = [since if since is not None else cursor_seq]
            if pending_only:
                pending = self._pending(conn, clean_agent)
                if not pending:
                    return []
                # Only integer primary keys from this SQLite snapshot enter the
                # list. Avoid the host variable limit on large inboxes.
                ids = ",".join(str(int(item["seq"])) for item in pending)
                clauses.append(f"seq IN ({ids})")
            if needs_reply_only:
                clauses.append("needs_reply = 1")
            if topic:
                clauses.append("topic = ?")
                params.append(normalize_topic(topic))
            for names, negate in ((topics, ""), (not_topics, "NOT ")):
                if names:
                    # A reply may change the topic, so the topics up to here in its trace count.
                    # Later messages do not: a message must never move from one filter to the other.
                    clauses.append(f"{negate}EXISTS (SELECT 1 FROM messages p WHERE p.trace_id = messages.trace_id "
                                   f"AND p.seq <= messages.seq AND p.topic IN ({','.join('?' * len(names))}))")
                    params.extend(names)
            if trace_id:
                clauses.append("trace_id = ?")
                params.append(trace_id.strip())
            if act:
                clauses.append("act = ?")
                params.append(normalize_act_and_kind(act)[0])

            # The last inspected row bounds the cursor, including skipped
            # recipients. Never use MAX(seq) from a later snapshot.
            scanned = cursor_seq
            msgs = []
            query = conn.execute("SELECT * FROM messages WHERE " + " AND ".join(clauses) + " ORDER BY seq", params)
            for row in query:
                scanned = row["seq"]
                if clean_agent and not include_self and row["from_agent"] == clean_agent:
                    continue
                if clean_agent and to_me_only and not common.is_addressed_to({"to": json.loads(row["to_agents"])}, clean_agent):
                    continue
                msgs.append(self._row_to_msg(row))
                if (page or consume or pending_only or oldest) and limit and len(msgs) == limit:
                    break
            if limit:
                msgs = msgs[:limit] if oldest else msgs[-limit:]
            self._attach_closures(conn, msgs)
        if consume and scanned > cursor_seq:
            self.set_cursor(clean_agent, scanned, inbox=to_me_only)
        if clean_agent:
            self._mark_seen(clean_agent, msgs)
        return msgs

    def _mark_seen(self, agent: str, msgs: list[dict[str, Any]]) -> None:
        """Note that these messages were handed to the agent, whatever filter or cursor it uses.

        Only a note for the sender: a store that cannot be written must not stop a read.
        """
        seqs = [m["seq"] for m in msgs if m["from"] != agent]
        if not seqs:
            return
        with contextlib.suppress(sqlite3.OperationalError):
            with self._read_conn() as conn:
                since = int(self._get_meta(conn, "seen_since", "0"))
                known = {r[0] for r in conn.execute("SELECT seq FROM seen WHERE agent=? AND seq>=?",
                                                    (agent, min(seqs)))}
            fresh = [s for s in seqs if s > since and s not in known]
            if fresh:
                ts = now_iso()
                with self._write_tx() as conn:
                    conn.executemany("INSERT OR IGNORE INTO seen VALUES (?,?,?)", [(agent, s, ts) for s in fresh])
                    # No new row: a reader is not a peer that messages are sent to by default.
                    conn.execute("UPDATE cursors SET updated_at=? WHERE agent=?", (ts, agent))

    def guides(self) -> list[tuple[str, Path, Path]]:
        """Name, source and copy of each guide that this program brings along."""
        root = Path(__file__).resolve().parent.parent
        return [(name, root / name, self.bus_dir / name) for name in GUIDES if (root / name).is_file()]

    def stale_guides(self) -> list[str]:
        """Copies next to the store that differ from the guides of this program, line ends aside."""
        def text(path: Path) -> bytes:
            return path.read_bytes().replace(b"\r\n", b"\n")
        stale = []
        for name, source, copy in self.guides():
            with contextlib.suppress(OSError):
                if copy.is_file() and text(copy) != text(source):
                    stale.append(name)
        return stale

    def set_cursor(self, agent: str, last_seq: int, status: str = "idle", *, inbox: bool = False) -> None:
        self.ensure_initialized()
        clean = common.validate_agent_name(agent, "agent")
        column = "inbox_seq" if inbox else "last_seq"
        with self._write_tx() as conn:
            conn.execute(
                f"""
                INSERT INTO cursors(agent, {column}, updated_at, status)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(agent) DO UPDATE SET
                    {column} = MAX(cursors.{column}, excluded.{column}),
                    updated_at = excluded.updated_at, status = excluded.status, wait_id = NULL
                """,
                (clean, int(last_seq), now_iso(), status),
            )

    def search(self, query: str, *, limit: int = 20, topic: str | None = None) -> list[dict[str, Any]]:
        """Fast FTS5 search across all historical messages (falls back to LIKE if FTS5 unavailable)."""
        self.ensure_initialized()
        q = query.strip()
        if not q:
            return []
        with self._read_conn() as conn:
            try:
                if topic:
                    rows = conn.execute(
                        """
                        SELECT m.* FROM messages_fts f
                        JOIN messages m ON m.seq = f.rowid
                        WHERE messages_fts MATCH ? AND m.topic = ?
                        ORDER BY rank, m.seq DESC LIMIT ?
                        """,
                        (q, normalize_topic(topic), limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT m.* FROM messages_fts f
                        JOIN messages m ON m.seq = f.rowid
                        WHERE messages_fts MATCH ?
                        ORDER BY rank, m.seq DESC LIMIT ?
                        """,
                        (q, limit),
                    ).fetchall()
                return self._attach_closures(conn, [self._row_to_msg(r) for r in rows])
            except sqlite3.OperationalError:
                like = f"%{q}%"
                if topic:
                    rows = conn.execute(
                        """
                        SELECT * FROM messages
                        WHERE (body LIKE ? OR topic LIKE ? OR refs LIKE ?) AND topic = ?
                        ORDER BY seq DESC LIMIT ?
                        """,
                        (like, like, like, normalize_topic(topic), limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT * FROM messages
                        WHERE body LIKE ? OR topic LIKE ? OR refs LIKE ?
                        ORDER BY seq DESC LIMIT ?
                        """,
                        (like, like, like, limit),
                    ).fetchall()
                return self._attach_closures(conn, [self._row_to_msg(r) for r in rows])

    @contextlib.contextmanager
    def _waiting(self, agent: str | None):
        if not agent:
            yield
            return
        token = uuid.uuid4().hex
        with self._write_tx() as conn:
            conn.execute("""
                INSERT INTO cursors(agent, updated_at, status, wait_id)
                VALUES (?, ?, 'waiting', ?)
                ON CONFLICT(agent) DO UPDATE SET updated_at=excluded.updated_at,
                    status='waiting', wait_id=excluded.wait_id
            """, (agent, now_iso(), token))
        try:
            yield
        finally:
            # A send or a second wait may already own the presence indicator.
            with self._write_tx() as conn:
                conn.execute("UPDATE cursors SET status='idle', wait_id=NULL, updated_at=? "
                             "WHERE agent=? AND wait_id=?", (now_iso(), agent, token))

    def _open_watch(self, agent: str, session: str, scope: str, since: int | None) -> tuple[int, bool]:
        """Position of this watch and if it is new. A new one starts at since, or at the newest message."""
        with self._write_tx() as conn:
            row = conn.execute("SELECT seq FROM watches WHERE agent=? AND session=? AND scope=?",
                               (agent, session, scope)).fetchone()
            if row:
                return row[0], False
            head = conn.execute("SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]
            seq = head if since is None else max(0, min(since, head))
            conn.execute("INSERT INTO watches VALUES (?,?,?,?,?)", (agent, session, scope, seq, now_iso()))
            return seq, True

    def confirm_watch(self, watch: dict[str, Any]) -> None:
        """Move a watch on, once its messages are delivered. Without this the next wait repeats them."""
        with self._write_tx() as conn:
            conn.execute("UPDATE watches SET seq=MAX(seq,?), updated_at=? WHERE agent=? AND session=? AND scope=?",
                         (watch["seq"], now_iso(), watch["agent"], watch["session"], watch["scope"]))

    def wait(
        self,
        *,
        agent: str | None = None,
        since: int | None = None,
        to_me_only: bool = True,
        on_lease_free: str | None = None,
        min_interval: float = 0.2,
        max_interval: float = 2.0,
        timeout: float = 600.0,
        update_cursor: bool = False,
        parent_pid: int | None = None,
        limit: int = 0,
        batch_ms: int = 0,
        topics: Iterable[str] = (),
        not_topics: Iterable[str] = (),
        watch: bool = False,
        session: str | None = None,
        on_open: Callable[[int], None] | None = None,
    ) -> dict[str, Any]:
        """Low-latency adaptive SQLite watcher (wakes on new peer messages or resource lease release).

        A watch keeps its own position per agent, session and filter, apart from the cursors of
        the agent. The caller confirms the returned "watch" after it has delivered the messages.
        Two waits on one position may both deliver a message, but none is left out.
        on_open gets the position of a new watch before the wait starts.
        """
        self.ensure_initialized()
        clean_agent = common.validate_agent_name(agent, "agent") if agent else None
        if update_cursor and not clean_agent:
            raise ValueError("update_cursor=True requires agent")
        if type(batch_ms) is not int or batch_ms < 0:
            raise ValueError("batch_ms must be a nonnegative integer")
        if isinstance(topics, str) or isinstance(not_topics, str):
            raise ValueError("topics and not_topics are lists")
        topics, not_topics = (sorted({normalize_topic(t) for t in names}) for names in (topics, not_topics))
        if topics and not_topics:
            raise ValueError("use topics or not_topics, not both")
        if update_cursor and (topics or not_topics):
            raise ValueError("a filtered wait cannot update the cursor, it would hide the messages left out")
        if type(limit) is not int or limit < 0:
            raise ValueError("limit must be a nonnegative integer")
        if since is not None and type(since) is not int:
            raise ValueError("since must be an integer")
        if not all(math.isfinite(v) for v in (timeout, min_interval, max_interval)):
            raise ValueError("timeout and intervals must be finite numbers")
        if on_lease_free:
            normalize_topic(on_lease_free)
        deadline = time.monotonic() + max(timeout, 0.0)
        sleep_s = max(0.05, min(min_interval, max_interval))
        cap_s = max(sleep_s, max_interval)

        # Everything is checked by now: a refused call must not fix where a watch starts.
        position = None
        if watch:
            if not clean_agent:
                raise ValueError("a watch requires agent")
            if update_cursor:
                raise ValueError("a watch has its own position, it does not update the cursor")
            position = {"agent": clean_agent, "session": common.validate_session(session) if session else "",
                        "scope": json.dumps({"to_me_only": bool(to_me_only), "topics": topics, "not_topics": not_topics},
                                             sort_keys=True)}
            since, new = self._open_watch(position["agent"], position["session"], position["scope"], since)
            if new and on_open:
                on_open(since)
        if not clean_agent and since is None:
            with self._read_conn() as conn:
                since = conn.execute("SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]

        def look(after: int | None, count: int) -> list[dict[str, Any]]:
            return self.read(agent=clean_agent, since=after, page=True, limit=count, to_me_only=to_me_only,
                             topics=topics, not_topics=not_topics)

        with self._waiting(clean_agent):
            while True:
                if parent_pid is not None and not common.pid_alive(parent_pid):
                    return {"woke": False, "reason": "parent_exited", "messages": [], "lease_free": False}

                msgs = look(since, limit)
                if msgs:
                    # Opt-in collection window for non-urgent traffic. Never
                    # hold an open transaction while another writer posts.
                    if (batch_ms and (not limit or len(msgs) < limit)
                            and not any(m["needs_reply"] or m["act"] == "esc" for m in msgs)):
                        delay = min(batch_ms, (deadline - time.monotonic()) * 1000) / 1000
                        if delay > 0:
                            time.sleep(delay)
                            msgs.extend(look(msgs[-1]["seq"], limit - len(msgs) if limit else 0))
                    if update_cursor and since is None:
                        with self._write_tx() as conn:
                            column = "inbox_seq" if to_me_only else "last_seq"
                            conn.execute(f"UPDATE cursors SET {column}=MAX({column},?) WHERE agent=?",
                                         (msgs[-1]["seq"], clean_agent))
                    res = {"woke": True, "reason": "messages", "messages": msgs, "lease_free": False}
                    if position:
                        res["watch"] = {**position, "seq": msgs[-1]["seq"]}
                    return res

                if on_lease_free:
                    active = self.get_lease(on_lease_free)
                    if active is None:
                        return {"woke": True, "reason": "lease_free", "messages": [], "lease_free": True, "resource": on_lease_free}

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"woke": False, "reason": "timeout", "messages": [], "lease_free": False}

                time.sleep(min(sleep_s, remaining))
                sleep_s = min(cap_s, sleep_s * 1.4)

    # ------------------------------------------------------------------
    # Atomic Resource Leases (with TTL + Dead-PID Auto-Reaping)
    # ------------------------------------------------------------------
    @staticmethod
    def _delete_lease(conn: sqlite3.Connection, resource: str) -> None:
        conn.execute("UPDATE leases SET meta_json='{}' WHERE resource = ?", (resource,))  # see LEASE_GUARDS
        conn.execute("DELETE FROM leases WHERE resource = ?", (resource,))

    def _reap_stale_leases(self, conn: sqlite3.Connection) -> list[str]:
        now_ep = time.time()
        rows = conn.execute("SELECT resource, pid, expires_at FROM leases").fetchall()
        reaped: list[str] = []
        for r in rows:
            expired = float(r["expires_at"]) <= now_ep
            dead_pid = r["pid"] is not None and int(r["pid"]) > 0 and not common.pid_alive(int(r["pid"]))
            if expired or dead_pid:
                self._delete_lease(conn, r["resource"])
                reaped.append(r["resource"])
        return reaped

    def _reap_stale_tickets(self, conn: sqlite3.Connection, now_ep: float | None = None) -> int:
        now_val = time.time() if now_ep is None else now_ep
        rows = conn.execute("SELECT ticket_id, pid, expires_at FROM lease_queue").fetchall()
        dead: list[int] = []
        for r in rows:
            expired = float(r["expires_at"]) <= now_val
            dead_pid = r["pid"] is not None and int(r["pid"]) > 0 and not common.pid_alive(int(r["pid"]))
            if expired or dead_pid:
                dead.append(int(r["ticket_id"]))
        if dead:
            conn.executemany("DELETE FROM lease_queue WHERE ticket_id = ?", [(t,) for t in dead])
        return len(dead)

    @staticmethod
    def _row_to_ticket(row: sqlite3.Row, now_ep: float | None = None) -> dict[str, Any]:
        now_val = time.time() if now_ep is None else now_ep
        return {
            "resource": row["resource"],
            "owner": row["owner"],
            "session": row["session"],
            "purpose": "queued",
            "ticket_id": int(row["ticket_id"]),
            "pid": row["pid"],
            "enqueued_at": row["enqueued_at"],
            "expires_at": float(row["expires_at"]),
            "ttl_remaining_s": max(0.0, round(float(row["expires_at"]) - now_val, 2)),
        }

    @staticmethod
    def _row_to_lease(row: sqlite3.Row, now_ep: float | None = None) -> dict[str, Any]:
        """Never contains the token. Only the acquirer learns it, from acquire_lease."""
        now_val = time.time() if now_ep is None else now_ep
        meta = json.loads(row["meta_json"])
        meta.pop("token", None)
        meta.pop("guard", None)
        return {
            "resource": row["resource"],
            "owner": row["owner"],
            "session": meta.pop("session", None),
            "purpose": row["purpose"],
            "pid": row["pid"],
            "acquired_at": row["acquired_at"],
            "renewed_at": row["renewed_at"],
            "expires_at": float(row["expires_at"]),
            "ttl_remaining_s": max(0.0, round(float(row["expires_at"]) - now_val, 2)),
            "meta": meta,
        }

    def _check_holder(self, row: sqlite3.Row, owner: str | None, session: str | None, token: str | None) -> None:
        """A lease belongs to one session of one agent. Its token stands for this very acquisition.

        session and token live in meta_json. Older clients keep them on a renewal, but do not check them.
        """
        meta = json.loads(row["meta_json"])
        if token is not None:
            if owner is None:
                raise ValueError("name the owner together with the token")
            if token == meta.get("token") and owner == row["owner"]:
                return
            reason = "the token belongs to another acquisition"
        elif owner == row["owner"] and session == meta.get("session"):
            return
        elif owner is None and session is None and meta.get("session") is None:
            return  # As before sessions: release without an owner.
        elif owner is None:
            reason = "name the owner"
        elif owner == row["owner"]:
            reason = "another session of the same agent"
        else:
            reason = "another agent"
        holder = self._row_to_lease(row)
        raise LeaseConflictError(
            f"resource '{holder['resource']}' is leased by '{holder['owner']}' session {holder['session'] or 'unknown'}: "
            f"{reason} (purpose={holder['purpose']!r}, ttl={holder['ttl_remaining_s']}s)",
            holder=holder,
        )

    def acquire_lease(
        self,
        *,
        resource: str,
        owner: str,
        purpose: str = "",
        ttl_s: float = 600.0,
        pid: int | None = None,
        meta: dict[str, Any] | None = None,
        session: str | None = None,
        token: str | None = None,
        wait_s: float | None = None,
        poll_interval_s: float = 0.25,
    ) -> dict[str, Any]:
        """Atomically acquire an exclusive lease, or renew the caller's own (reaps expired/dead-PID holders).

        With a token this only ever renews that acquisition. If the lease was lost in the
        meantime, taking it again would hide that somebody else may have used the resource.
        With ``wait_s`` set, enqueue a FIFO ticket in ``lease_queue`` and wait up to ``wait_s``
        seconds for the lease to be free and this ticket to reach the head. Immediate acquires
        (``wait_s=None``) refuse with ``LeaseConflictError`` while any live ticket is waiting.
        """
        self.ensure_initialized()
        clean_res = normalize_topic(resource)
        clean_owner = common.validate_agent_name(owner, "owner")
        session = common.validate_session(session) if session is not None else None
        if meta and not meta.keys().isdisjoint(("session", "token", "guard")):
            raise ValueError("the lease metadata keys 'session', 'token' and 'guard' are reserved")
        if wait_s is not None:
            wait_s = float(wait_s)
            if wait_s < 0:
                raise ValueError("wait_s must be nonnegative")
            if token is not None:
                raise ValueError("cannot combine wait_s with token")
        ttl = max(1.0, float(ttl_s))
        poll_s = max(0.02, float(poll_interval_s))

        def _try_once(conn: sqlite3.Connection, my_ticket: int | None) -> tuple[dict[str, Any] | None, LeaseConflictError | None]:
            reaped = self._reap_stale_leases(conn)
            now_ep = time.time()
            self._reap_stale_tickets(conn, now_ep)
            ts = now_iso()
            existing = conn.execute("SELECT * FROM leases WHERE resource = ?", (clean_res,)).fetchone()
            if not existing and token is not None:
                raise LeaseLostError(f"lease on '{clean_res}' was lost: it expired or was released")
            if existing:
                try:
                    self._check_holder(existing, clean_owner, session, token)
                except LeaseConflictError as err:
                    return None, err
                kept = json.loads(existing["meta_json"])
                fence = {k: kept[k] for k in ("session", "token") if k in kept}
                if "guard" in kept:  # The holder of an unguarded lease may be an older client.
                    fence["guard"] = kept["guard"] + 1
                conn.execute(
                    """
                    UPDATE leases SET purpose = ?, pid = ?, expires_at = ?, renewed_at = ?, meta_json = ?
                    WHERE resource = ?
                    """,
                    (
                        purpose or existing["purpose"],
                        pid if pid is not None else existing["pid"],
                        now_ep + ttl,
                        ts,
                        json.dumps({**(kept if meta is None else meta), **fence}, ensure_ascii=False),
                        clean_res,
                    ),
                )
            else:
                head = conn.execute(
                    "SELECT * FROM lease_queue WHERE resource = ? ORDER BY ticket_id ASC LIMIT 1",
                    (clean_res,),
                ).fetchone()
                if head is not None and (my_ticket is None or int(head["ticket_id"]) != my_ticket):
                    queued = self._row_to_ticket(head, now_ep)
                    return None, LeaseConflictError(
                        f"resource '{clean_res}' has a waiting FIFO ticket #{queued['ticket_id']} "
                        f"for '{queued['owner']}' session {queued['session'] or 'unknown'}",
                        holder=queued,
                    )
                fence = {"token": uuid.uuid4().hex, "guard": 1}
                if session is not None:
                    fence["session"] = session
                conn.execute(
                    """
                    INSERT INTO leases(resource, owner, purpose, pid, acquired_at, expires_at, renewed_at, meta_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_res,
                        clean_owner,
                        purpose,
                        pid,
                        ts,
                        now_ep + ttl,
                        ts,
                        json.dumps({**(meta or {}), **fence}, ensure_ascii=False),
                    ),
                )
            if my_ticket is not None:
                conn.execute("DELETE FROM lease_queue WHERE ticket_id = ?", (my_ticket,))
            row = conn.execute("SELECT * FROM leases WHERE resource = ?", (clean_res,)).fetchone()
            lease = self._row_to_lease(row, now_ep)
            lease["reaped"] = reaped
            lease["renewed"] = existing is not None
            if "token" in fence:
                lease["token"] = fence["token"]
            return lease, None

        if wait_s is None:
            with self._write_tx() as conn:
                lease, err = _try_once(conn, None)
                if err is not None:
                    raise err
                assert lease is not None
                return lease

        def _might_acquire_now(my_ticket: int) -> bool:
            """Cheap read-only pre-check so waiters do not spam write transactions while blocked."""
            with self._read_conn() as rconn:
                now_val = time.time()
                existing = rconn.execute("SELECT owner, pid, expires_at, meta_json FROM leases WHERE resource = ?", (clean_res,)).fetchone()
                if existing is not None:
                    expired = float(existing["expires_at"]) <= now_val
                    dead_pid = existing["pid"] is not None and int(existing["pid"]) > 0 and not common.pid_alive(int(existing["pid"]))
                    if not expired and not dead_pid:
                        ex_meta = json.loads(existing["meta_json"])
                        if not (existing["owner"] == clean_owner and ex_meta.get("session") == session):
                            return False
                ahead = rconn.execute(
                    "SELECT ticket_id, pid, expires_at FROM lease_queue WHERE resource = ? AND ticket_id < ? ORDER BY ticket_id ASC",
                    (clean_res, my_ticket),
                ).fetchall()
                for row in ahead:
                    expired = float(row["expires_at"]) <= now_val
                    dead_pid = row["pid"] is not None and int(row["pid"]) > 0 and not common.pid_alive(int(row["pid"]))
                    if not expired and not dead_pid:
                        return False
                return True

        ticket_id: int | None = None
        # Always track the waiting CLI/caller process itself on the ticket so killing a waiter
        # reaps its ticket even when --pid names a longer-lived job process (stored on the lease).
        ticket_pid = os.getpid()
        deadline = time.monotonic() + wait_s
        try:
            with self._write_tx() as conn:
                lease, err = _try_once(conn, None)
                if lease is not None:
                    return lease
                if wait_s == 0:
                    assert err is not None
                    raise err
                now_ep = time.time()
                cur = conn.execute(
                    """
                    INSERT INTO lease_queue(resource, owner, session, pid, enqueued_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (clean_res, clean_owner, session, ticket_pid, now_iso(), now_ep + wait_s + 5.0),
                )
                ticket_id = int(cur.lastrowid)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out_err: LeaseConflictError | None = None
                    with self._write_tx() as conn:
                        lease, err = _try_once(conn, ticket_id)
                        if lease is not None:
                            ticket_id = None
                            return lease
                        conn.execute("DELETE FROM lease_queue WHERE ticket_id = ?", (ticket_id,))
                        ticket_id = None
                        assert err is not None
                        timed_out_err = err
                    raise LeaseConflictError(
                        f"timed out after {wait_s:.2f}s waiting for lease '{clean_res}': {timed_out_err}",
                        holder=timed_out_err.holder,
                    )
                time.sleep(min(poll_s, remaining))
                if not _might_acquire_now(ticket_id):
                    continue
                with self._write_tx() as conn:
                    lease, _ = _try_once(conn, ticket_id)
                    if lease is not None:
                        ticket_id = None
                        return lease
        finally:
            if ticket_id is not None:
                with contextlib.suppress(sqlite3.OperationalError):
                    with self._write_tx() as conn:
                        conn.execute("DELETE FROM lease_queue WHERE ticket_id = ?", (ticket_id,))

    def release_lease(self, *, resource: str, owner: str | None = None, force: bool = False,
                      session: str | None = None, token: str | None = None) -> bool:
        self.ensure_initialized()
        clean_res = normalize_topic(resource)
        clean_owner = common.validate_agent_name(owner, "owner") if owner else None
        session = common.validate_session(session) if session is not None else None
        if force and token is not None:
            raise ValueError("force ignores who holds the lease, a token asks for one acquisition: use one of them")
        with self._write_tx() as conn:
            self._reap_stale_leases(conn)
            existing = conn.execute("SELECT * FROM leases WHERE resource = ?", (clean_res,)).fetchone()
            if not existing:
                return False
            if not force:
                self._check_holder(existing, clean_owner, session, token)
            self._delete_lease(conn, clean_res)
            return True

    def get_lease(self, resource: str) -> dict[str, Any] | None:
        self.ensure_initialized()
        clean_res = normalize_topic(resource)
        with self._write_tx() as conn:
            self._reap_stale_leases(conn)
            row = conn.execute("SELECT * FROM leases WHERE resource = ?", (clean_res,)).fetchone()
            return self._row_to_lease(row) if row else None

    def list_leases(self) -> list[dict[str, Any]]:
        self.ensure_initialized()
        now_ep = time.time()
        with self._write_tx() as conn:
            self._reap_stale_leases(conn)
            rows = conn.execute("SELECT * FROM leases ORDER BY resource ASC").fetchall()
            return [self._row_to_lease(r, now_ep) for r in rows]

    # ------------------------------------------------------------------
    # Versioned Blackboard State Store (Optimistic Concurrency)
    # ------------------------------------------------------------------
    def _reap_expired_state(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "DELETE FROM state WHERE ttl_expires_at IS NOT NULL AND ttl_expires_at <= ?",
            (time.time(),),
        )

    def set_state(
        self,
        *,
        key: str,
        value: Any,
        owner: str,
        expected_version: int | None = None,
        ttl_s: float | None = None,
    ) -> dict[str, Any]:
        self.ensure_initialized()
        clean_key = key.strip()
        if not clean_key:
            raise ValueError("state key cannot be empty")
        clean_owner = common.validate_agent_name(owner, "owner")
        val_json = json.dumps(value, ensure_ascii=False)
        ts = now_iso()
        ttl_exp = (time.time() + float(ttl_s)) if ttl_s is not None else None

        with self._write_tx() as conn:
            self._reap_expired_state(conn)
            existing = conn.execute("SELECT version FROM state WHERE key = ?", (clean_key,)).fetchone()
            cur_ver = int(existing["version"]) if existing else 0
            if expected_version is not None and cur_ver != expected_version:
                raise VersionConflictError(
                    f"state key '{clean_key}' version mismatch: expected {expected_version}, current {cur_ver}",
                    current_version=cur_ver,
                )
            next_ver = cur_ver + 1
            conn.execute(
                """
                INSERT INTO state(key, value_json, version, owner, updated_at, ttl_expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    version = excluded.version,
                    owner = excluded.owner,
                    updated_at = excluded.updated_at,
                    ttl_expires_at = excluded.ttl_expires_at
                """,
                (clean_key, val_json, next_ver, clean_owner, ts, ttl_exp),
            )
            return {
                "key": clean_key,
                "value": value,
                "version": next_ver,
                "owner": clean_owner,
                "updated_at": ts,
            }

    def get_state(self, key: str) -> dict[str, Any] | None:
        self.ensure_initialized()
        with self._write_tx() as conn:
            self._reap_expired_state(conn)
            row = conn.execute("SELECT * FROM state WHERE key = ?", (key.strip(),)).fetchone()
            if not row:
                return None
            return {
                "key": row["key"],
                "value": json.loads(row["value_json"]),
                "version": int(row["version"]),
                "owner": row["owner"],
                "updated_at": row["updated_at"],
            }

    def delete_state(self, key: str) -> bool:
        self.ensure_initialized()
        with self._write_tx() as conn:
            cur = conn.execute("DELETE FROM state WHERE key = ?", (key.strip(),))
            return cur.rowcount > 0

    def list_state(self, prefix: str = "") -> list[dict[str, Any]]:
        self.ensure_initialized()
        with self._write_tx() as conn:
            self._reap_expired_state(conn)
            if prefix:
                rows = conn.execute(
                    "SELECT * FROM state WHERE key LIKE ? ORDER BY key ASC",
                    (f"{prefix}%",),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM state ORDER BY key ASC").fetchall()
            return [
                {
                    "key": r["key"],
                    "value": json.loads(r["value_json"]),
                    "version": int(r["version"]),
                    "owner": r["owner"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Operational Snapshot & V1 Migration / Export
    # ------------------------------------------------------------------
    def cancel(self, *, agent: str, seq: int) -> dict:
        """Withdraw a request for every recipient. Keep both the request and its replies."""
        self.ensure_initialized()
        agent = common.validate_agent_name(agent)
        with self._write_tx() as conn:
            row = conn.execute("SELECT from_agent, needs_reply FROM messages WHERE seq=?", (seq,)).fetchone()
            if not row or not row["needs_reply"] or row["from_agent"] != agent:
                raise ValueError("only the author of a needs_reply message can cancel it")
            conn.execute("INSERT OR IGNORE INTO reply_cancellations VALUES (?,?)", (seq, now_iso()))
        return {"cancelled": seq}

    @staticmethod
    def _pending(conn: sqlite3.Connection, agent: str) -> list[dict]:
        """Resolve obligations from the immutable log, independently of read cursors."""
        rows = conn.execute("""
            SELECT q.seq, q.from_agent, q.topic, q.act, q.to_agents,
                   r.from_agent AS responder, r.to_agents AS reply_to
            FROM messages q
            LEFT JOIN messages r ON r.in_reply_to=q.seq AND r.seq>q.seq
                AND r.act IN ('ans','rev','ana','prop','esc')
                AND r.from_agent!=q.from_agent
                AND NOT EXISTS (SELECT 1 FROM reply_closures x WHERE x.response_seq=r.seq)
            WHERE q.needs_reply=1 AND q.from_agent!=?
              AND NOT EXISTS (SELECT 1 FROM reply_cancellations c WHERE c.seq=q.seq)
              AND NOT EXISTS (SELECT 1 FROM reply_closures x WHERE x.request_seq=q.seq AND x.scope IN ('*',?))
            ORDER BY q.seq
        """, (agent, agent))
        pending = []
        last_seq = None
        for row in rows:
            if row["seq"] != last_seq:
                last_seq = row["seq"]
                recipients = [v.lower() for v in json.loads(row["to_agents"])]
                broadcast = not recipients or "all" in recipients or "*" in recipients
                opened = broadcast or agent in recipients
                if opened:
                    pending.append({"seq": last_seq, "from": row["from_agent"],
                                    "topic": row["topic"], "act": row["act"]})
            if opened and row["responder"] and (broadcast or row["responder"] == agent):
                if common.is_addressed_to({"to": json.loads(row["reply_to"])}, row["from_agent"]):
                    pending.pop()
                    opened = False
        return pending

    def status(self, *, agent: str | None = None) -> dict[str, Any]:
        """Operational briefing: active leases, blackboard, cursors, unread & pending replies."""
        self.ensure_initialized()
        clean_agent = common.validate_agent_name(agent, "agent") if agent else None
        leases = self.list_leases()
        state = self.list_state()

        with self._read_conn() as conn:
            conn.execute("BEGIN")
            latest_seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM messages").fetchone()[0])
            total_msgs = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
            total_blobs = int(conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0])
            since = int(self._get_meta(conn, "seen_since", "0"))
            unseen: dict[str, int] = {}
            agents = [r["agent"] for r in conn.execute("SELECT agent FROM cursors")]
            shown = {(r[0], r[1]) for r in conn.execute("SELECT agent, seq FROM seen")}
            for r in conn.execute("SELECT seq, from_agent, to_agents FROM messages WHERE seq>?", (since,)):
                target = {"to": json.loads(r["to_agents"])}
                for name in agents:
                    if (name != r["from_agent"] and (name, r["seq"]) not in shown
                            and common.is_addressed_to(target, name)):
                        unseen[name] = unseen.get(name, 0) + 1
            cursors = [
                {
                    "agent": r["agent"],
                    "last_seq": int(r["last_seq"]),
                    "inbox_seq": int(r["inbox_seq"]),
                    "updated_at": r["updated_at"],
                    "status": r["status"],
                    "unseen": unseen.get(r["agent"], 0),
                }
                for r in conn.execute("SELECT * FROM cursors ORDER BY agent ASC").fetchall()
            ]

            if clean_agent:
                inbox = next((c["inbox_seq"] for c in cursors if c["agent"] == clean_agent), 0)
                unread = sum(common.is_addressed_to({"to": json.loads(r[0])}, clean_agent)
                             for r in conn.execute("SELECT to_agents FROM messages WHERE seq>? AND from_agent!=?",
                                                   (inbox, clean_agent)))
                pending = self._pending(conn, clean_agent)
                # The same obligations from the other side: who still owes this agent a reply.
                awaiting = [
                    {"seq": p["seq"], "topic": p["topic"], "from": name,
                     "seen": None if p["seq"] <= since else (name, p["seq"]) in shown}
                    for name in agents if name != clean_agent
                    for p in self._pending(conn, name) if p["from"] == clean_agent
                ]
                awaiting.sort(key=lambda a: (a["seq"], a["from"]))
            in_force = records.in_force(conn)
            open_findings = records.open_for(conn, clean_agent)
            unchecked = [f"{f['id']}@{f['closed']['revision']}" for f in records.to_check(conn, clean_agent)] \
                if clean_agent else []

        snap: dict[str, Any] = {
            "latest_seq": latest_seq,
            "total_messages": total_msgs,
            "total_blobs": total_blobs,
            "leases": leases,
            "state": state,
            "cursors": cursors,
            "stale_guides": self.stale_guides(),
            "artifacts": [f"{a['name']}@{a['version']}" for a in in_force],
            "open_findings": [{k: f[k] for k in ("id", "severity", "topic", "owner")} for f in open_findings],
        }
        if clean_agent:
            snap.update(agent=clean_agent, unread_count=unread, pending_reply_count=len(pending),
                        pending_replies=pending, awaiting_replies=awaiting, findings_to_check=unchecked)
        return snap

    def export_markdown(self, out_dir: Path | None = None, since: int = 0) -> int:
        """Export SQLite messages to human-readable Markdown files."""
        self.ensure_initialized()
        target_dir = (out_dir or (self.bus_dir / "messages")).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        msgs = self.read(since=since, read_all=(since == 0), include_self=True)
        written = 0
        for msg in msgs:
            seq = int(msg["seq"])
            sender = msg["from"]
            dst = target_dir / f"{seq:04d}-{sender}.md"
            tmp = target_dir / f".tmp-{seq:04d}-{sender}-{os.getpid()}.md"
            tmp.write_bytes(codec.format_markdown_message(msg).encode("utf-8"))
            os.replace(tmp, dst)
            written += 1
        return written

    def migrate_v1_dir(self, source_bus_dir: Path | str, *, dedup_env: bool = True) -> dict[str, Any]:
        """Import a v1 filesystem bus (messages/*.md + cursors/*.txt) into SQLite WAL.

        Tolerates real-world messy files: duplicate sequence collisions, non-standard kinds,
        non-kebab topics, missing frontmatter fields, and empty bodies.
        """
        src = Path(source_bus_dir).expanduser().resolve()
        msg_dir = src / "messages"
        if not msg_dir.is_dir():
            raise FileNotFoundError(f"v1 messages directory not found: {msg_dir}")

        self.init()
        file_re = re.compile(r"^(\d+)-([a-zA-Z0-9_-]+)\.md$")
        entries: list[tuple[int, str, Path]] = []
        for p in msg_dir.iterdir():
            if not p.is_file() or p.name.startswith("."):
                continue
            m = file_re.match(p.name)
            if m:
                entries.append((int(m.group(1)), m.group(2).lower(), p))
        entries.sort(key=lambda x: (x[0], x[2].name))

        imported = 0
        skipped = 0
        collisions = 0
        seen_orig_seqs: set[int] = set()
        orig_seq_to_new: dict[int, int] = {}
        raw_bytes_in = 0
        stored_body_bytes = 0
        deduped_blobs = 0

        with self._write_tx() as conn:
            for orig_seq, sender_fname, path in entries:
                if orig_seq in seen_orig_seqs:
                    collisions += 1
                seen_orig_seqs.add(orig_seq)

                raw_text = path.read_text(encoding="utf-8")
                raw_bytes = raw_text.encode("utf-8")
                raw_bytes_in += len(raw_bytes)
                # Filename distinguishes colliding v1 sequences. Hash the exact
                # same snapshot that we parse, including the front matter.
                key = hashlib.sha256(path.name.encode("utf-8") + b"\0" + raw_bytes).digest()
                previous = conn.execute("SELECT seq FROM v1_imports WHERE fingerprint=?", (key,)).fetchone()
                if previous:
                    orig_seq_to_new.setdefault(orig_seq, previous[0])
                    skipped += 1
                    continue
                meta = common.parse_message(path, preserve_body=True, text=raw_text)

                raw_sender = str(meta.get("from") or sender_fname)
                try:
                    sender = common.validate_agent_name(raw_sender)
                except ValueError:
                    sender = common.validate_agent_name(sender_fname)

                raw_to = meta.get("to") or ["all"]
                if isinstance(raw_to, str):
                    raw_to = [raw_to]
                recipients: list[str] = []
                for r in raw_to:
                    try:
                        recipients.append(common.validate_agent_name(str(r)))
                    except ValueError:
                        pass
                if not recipients:
                    recipients = ["all"]

                raw_kind = str(meta.get("kind") or "fyi").strip().lower()
                act, kind = KIND_TO_ACT.get(raw_kind, ("fyi", raw_kind or "fyi"))

                raw_topic = str(meta.get("topic") or f"migrated-{orig_seq}")
                try:
                    topic = normalize_topic(raw_topic)
                except ValueError:
                    topic = f"migrated-{orig_seq}"

                raw_irt = str(meta.get("in_reply_to") or "").strip()
                irt_int: int | None = None
                if raw_irt.isdigit():
                    irt_int = orig_seq_to_new.get(int(raw_irt), int(raw_irt))

                needs_reply = bool(meta.get("needs_reply"))
                refs = [str(r).strip() for r in (meta.get("refs") or []) if str(r).strip() and str(r).strip() != "-"]
                ts = str(meta.get("timestamp") or now_iso())
                body = str(meta.get("body") or "").replace("\r\n", "\n")

                blob_refs: list[str] = []
                spans = []
                if dedup_env and body:
                    before_blobs = int(conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0])
                    body, blob_refs, spans = self._auto_extract_env_blobs(conn, body, sender, blob_refs)
                    after_blobs = int(conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0])
                    if blob_refs and after_blobs == before_blobs:
                        deduped_blobs += 1

                stored_body_bytes += len(body.encode("utf-8"))
                cur = conn.execute(
                    """
                    INSERT INTO messages(
                        created_at, from_agent, to_agents, act, kind, in_reply_to,
                        trace_id, step_budget, needs_reply, topic, refs,
                        verdict, confidence, verified, assumptions, unknowns,
                        dialect, body, blob_refs, legacy_filename
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 8, ?, ?, ?, '', NULL, 0, '[]', '[]', 'md', ?, ?, ?)
                    """,
                    (
                        ts,
                        sender,
                        json.dumps(recipients, ensure_ascii=False),
                        act,
                        kind,
                        irt_int,
                        f"t-{orig_seq}",
                        1 if needs_reply else 0,
                        topic,
                        json.dumps(refs, ensure_ascii=False),
                        body,
                        json.dumps(blob_refs, ensure_ascii=False),
                        path.name,
                    ),
                )
                new_seq = int(cur.lastrowid)
                self._record_spans(conn, new_seq, spans)
                conn.execute("INSERT INTO v1_imports(fingerprint,seq) VALUES (?,?)", (key, new_seq))
                orig_seq_to_new.setdefault(orig_seq, new_seq)
                imported += 1

            # Migrate cursors/*.txt if present
            cur_dir = src / "cursors"
            if cur_dir.is_dir():
                for cp in cur_dir.glob("*.txt"):
                    if cp.name.endswith("-seen.txt") or cp.name.endswith("-until.txt") or cp.name.startswith("."):
                        continue
                    raw_agent = cp.stem
                    try:
                        agent = common.validate_agent_name(raw_agent)
                    except ValueError:
                        continue
                    try:
                        orig_cur = int(cp.read_text(encoding="utf-8").strip())
                    except ValueError:
                        orig_cur = 0
                    mapped_cur = orig_seq_to_new.get(orig_cur, min(orig_cur, imported + skipped))
                    conn.execute(
                        """
                        INSERT INTO cursors(agent, last_seq, inbox_seq, updated_at, status)
                        VALUES (?, ?, ?, ?, 'idle')
                        ON CONFLICT(agent) DO UPDATE SET last_seq = MAX(cursors.last_seq, excluded.last_seq),
                            inbox_seq = MAX(cursors.inbox_seq, excluded.inbox_seq)
                        """,
                        (agent, mapped_cur, mapped_cur, now_iso()),
                    )

            total_blobs = int(conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0])

        return {
            "imported": imported,
            "skipped_unchanged": skipped,
            "collisions_resolved": collisions,
            "raw_bytes_in": raw_bytes_in,
            "stored_body_bytes": stored_body_bytes,
            "unique_blobs": total_blobs,
            "blob_dedup_hits": deduped_blobs,
            "db_path": str(self.db_path),
        }
