"""Shared primitives for Universal Agent Message Bus (Python 3.9+ stdlib only)."""

from __future__ import annotations

import contextlib
import datetime
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterator

AGENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MESSAGE_FILE_RE = re.compile(r"^(\d{4,})-([a-z0-9][a-z0-9_-]*)\.md$")
VALID_KINDS = ("question", "answer", "review", "analysis", "status", "fyi", "ack")


def resolve_bus_dir(explicit: str | None = None) -> Path:
    """Resolve the bus directory from explicit flag, AGENT_BUS_DIR env, or ./.agent-bus."""
    raw = explicit or os.environ.get("AGENT_BUS_DIR", "").strip() or ".agent-bus"
    return Path(raw).expanduser().resolve()


def validate_agent_name(name: str, label: str = "agent") -> str:
    cleaned = name.strip().lower()
    if not AGENT_NAME_RE.match(cleaned):
        raise ValueError(
            f"invalid {label} name {name!r}: must match ^[a-z0-9][a-z0-9_-]{{0,63}}$"
        )
    return cleaned


SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
# Set by agent hosts. BUS_SESSION wins, so any other host can name its session too.
SESSION_ENV = ("BUS_SESSION", "CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID")


def resolve_session(explicit: str | None = None) -> str | None:
    """Which run of an agent is asking. None if the host does not say."""
    raw = explicit if explicit is not None else next(
        (v for v in (os.environ.get(name, "").strip() for name in SESSION_ENV) if v), None)
    return None if raw is None else validate_session(raw)


def validate_session(session: str) -> str:
    if not isinstance(session, str) or not SESSION_RE.fullmatch(session):
        raise ValueError("a session id has up to 128 letters, digits and ._:- characters")
    return session


def parse_bool_flag(raw: str) -> bool:
    val = raw.strip().lower()
    if val in ("true", "yes", "1", "y", "on"):
        return True
    if val in ("false", "no", "0", "n", "off"):
        return False
    raise ValueError(f"invalid boolean value {raw!r}: expected true|false|yes|no|1|0")


def ensure_bus_dirs(bus_dir: Path) -> None:
    (bus_dir / "messages").mkdir(parents=True, exist_ok=True)
    (bus_dir / "cursors").mkdir(parents=True, exist_ok=True)
    (bus_dir / "locks").mkdir(parents=True, exist_ok=True)


@contextlib.contextmanager
def acquire_seq_lock(bus_dir: Path, timeout_seconds: float = 15.0) -> Iterator[None]:
    """Acquire an exclusive cross-platform lock on <bus_dir>/.seq.lock."""
    ensure_bus_dirs(bus_dir)
    lock_path = bus_dir / ".seq.lock"
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o666)
    try:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout_seconds
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out waiting for lock {lock_path}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            deadline = time.monotonic() + timeout_seconds
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out waiting for lock {lock_path}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def list_message_files(bus_dir: Path) -> list[tuple[int, str, Path]]:
    """Return sorted list of (seq, sender, path) for published messages (ignores dotfiles)."""
    msg_dir = bus_dir / "messages"
    if not msg_dir.is_dir():
        return []
    out: list[tuple[int, str, Path]] = []
    for entry in msg_dir.iterdir():
        if not entry.is_file() or entry.name.startswith("."):
            continue
        m = MESSAGE_FILE_RE.match(entry.name)
        if m:
            out.append((int(m.group(1)), m.group(2), entry))
    out.sort(key=lambda item: (item[0], item[2].name))
    return out


def next_seq_locked(bus_dir: Path) -> int:
    """Compute next available sequence number (caller MUST hold acquire_seq_lock)."""
    existing = list_message_files(bus_dir)
    n = (existing[-1][0] + 1) if existing else 1
    msg_dir = bus_dir / "messages"
    while any(msg_dir.glob(f"{n:04d}-*.md")):
        n += 1
    return n


def _yaml_scalar(value: str) -> str:
    """Safely format a YAML scalar, quoting if it contains special YAML syntax characters."""
    cleaned = value.replace("\r\n", " ").replace("\n", " ").strip()
    if not cleaned:
        return '""'
    needs_quote = (
        any(ch in cleaned for ch in (":", "#", ",", "[", "]", "{", "}", '"', "'", "\t"))
        or cleaned[0] in ("-", "?", "&", "*", "!", "|", ">", "%", "@", "`")
        or cleaned.lower() in ("true", "false", "yes", "no", "null", "none", "~")
    )
    if needs_quote:
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return cleaned


def format_frontmatter(
    *,
    seq: int,
    sender: str,
    recipients: list[str],
    kind: str,
    in_reply_to: str,
    needs_reply: bool,
    topic: str,
    refs: list[str],
    timestamp: str | None = None,
) -> str:
    ts = timestamp or datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    to_str = ", ".join(_yaml_scalar(r) for r in recipients)
    refs_str = ", ".join(_yaml_scalar(r) for r in refs)
    nr_str = "true" if needs_reply else "false"
    return (
        "---\n"
        f"seq: {seq}\n"
        f"from: {sender}\n"
        f"to: [{to_str}]\n"
        f"timestamp: {ts}\n"
        f"kind: {kind}\n"
        f"in_reply_to: {in_reply_to}\n"
        f"needs_reply: {nr_str}\n"
        f"topic: {_yaml_scalar(topic)}\n"
        f"refs: [{refs_str}]\n"
        "---\n"
    )


def _parse_yaml_list(val: str) -> list[str]:
    v = val.strip()
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [item.strip().strip("'\"") for item in inner.split(",") if item.strip()]
    return [v.strip("'\"")] if v else []


def parse_message(path: Path, *, preserve_body: bool = False, text: str | None = None) -> dict[str, Any]:
    """Parse YAML-subset frontmatter and body from a bus message file."""
    if text is None:
        text = path.read_text(encoding="utf-8")
    meta: dict[str, Any] = {}
    body = text
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        end_idx = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break
        if end_idx is not None:
            current_list_key: str | None = None
            for raw_line in lines[1:end_idx]:
                if not raw_line.strip() or raw_line.lstrip().startswith("#"):
                    continue
                if raw_line.startswith((" ", "\t")) and raw_line.lstrip().startswith("- ") and current_list_key:
                    item = raw_line.lstrip()[2:].strip().strip("'\"")
                    if item:
                        meta.setdefault(current_list_key, []).append(item)
                    continue
                if ":" in raw_line:
                    k, v = raw_line.split(":", 1)
                    key = k.strip()
                    val = v.strip()
                    if key in ("to", "refs"):
                        if val:
                            meta[key] = _parse_yaml_list(val)
                            current_list_key = None
                        else:
                            meta[key] = []
                            current_list_key = key
                    elif key == "seq":
                        try:
                            meta[key] = int(val)
                        except ValueError:
                            meta[key] = val
                        current_list_key = None
                    elif key == "needs_reply":
                        meta[key] = val.lower() in ("true", "yes", "1")
                        current_list_key = None
                    else:
                        meta[key] = val.strip("'\"")
                        current_list_key = None
            if preserve_body:
                body = "".join(text.splitlines(keepends=True)[end_idx + 1:])
            else:
                body = "\n".join(lines[end_idx + 1 :])
    m = MESSAGE_FILE_RE.match(path.name)
    if "seq" not in meta and m:
        meta["seq"] = int(m.group(1))
    if "from" not in meta and m:
        meta["from"] = m.group(2)
    meta.setdefault("to", ["all"])
    meta.setdefault("kind", "fyi")
    meta.setdefault("in_reply_to", "-")
    meta.setdefault("needs_reply", False)
    meta.setdefault("topic", "")
    meta.setdefault("refs", [])
    meta["filename"] = path.name
    meta["path"] = str(path)
    meta["body"] = body
    return meta


def is_addressed_to(meta: dict[str, Any], agent: str) -> bool:
    """Return True if message is addressed to `agent` (or `all`/wildcard)."""
    recipients = [r.lower() for r in meta.get("to", [])]
    if not recipients or "all" in recipients or "*" in recipients:
        return True
    return agent.lower() in recipients


def load_seen_files(bus_dir: Path, agent: str) -> set[str]:
    seen_path = bus_dir / "cursors" / f"{agent}-seen.txt"
    if not seen_path.is_file():
        return set()
    return {line.strip() for line in seen_path.read_text(encoding="utf-8").splitlines() if line.strip()}


def load_cursor_seq(bus_dir: Path, agent: str) -> int:
    cursor_path = bus_dir / "cursors" / f"{agent}.txt"
    if not cursor_path.is_file():
        return 0
    raw = cursor_path.read_text(encoding="utf-8").strip()
    try:
        return int(raw)
    except ValueError:
        return 0


def save_cursor(bus_dir: Path, agent: str, max_seq: int, seen_files: set[str]) -> None:
    ensure_bus_dirs(bus_dir)
    cursors_dir = bus_dir / "cursors"
    pid = os.getpid()
    cursor_tmp = cursors_dir / f".tmp-{agent}-{pid}.txt"
    cursor_dst = cursors_dir / f"{agent}.txt"
    cursor_tmp.write_text(f"{max_seq:04d}\n", encoding="utf-8")
    os.replace(cursor_tmp, cursor_dst)

    seen_tmp = cursors_dir / f".tmp-{agent}-seen-{pid}.txt"
    seen_dst = cursors_dir / f"{agent}-seen.txt"
    sorted_seen = "\n".join(sorted(seen_files)) + ("\n" if seen_files else "")
    seen_tmp.write_text(sorted_seen, encoding="utf-8")
    os.replace(seen_tmp, seen_dst)


def pid_alive(pid: int) -> bool:
    """Check whether OS process `pid` is still alive (cross-platform)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
