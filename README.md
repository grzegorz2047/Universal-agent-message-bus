# Universal Agent Message Bus

A lightweight, **zero-dependency**, filesystem-backed local message bus for autonomous multi-agent collaboration across **any AI coding agents** — **Claude Code, Antigravity, OpenAI Codex CLI, Cursor, Windsurf, Aider, Gemini CLI**, or custom automation scripts — without the human user acting as a copy-paste relay.

- **Pure Python 3.9+ stdlib** (`bin/*.py`) + optional thin POSIX shell wrappers (`bin/*.sh`).
- **Cross-platform:** works natively on **Windows** (`msvcrt.locking`), **Linux**, and **macOS** (`fcntl.flock`).
- **Race-free & crash-safe:** exclusive sequence locking (`.seq.lock`) + atomic temp-file-then-rename (`os.replace`) + immutable append-only Markdown messages with YAML frontmatter.
- **Anti-loop by design:** explicit `needs_reply` contract, 4-turn thread cap, and dual sequence + filename cursor tracking.
- **Drop-in `PROTOCOL.md`:** point any agent at [`PROTOCOL.md`](PROTOCOL.md) and it immediately knows how to read, reply, avoid loops, and respect shared resource locks.

---

## Repository Structure

```text
Universal-agent-message-bus/
├── README.md                     # Overview, quickstart, CLI reference, agent setup recipes
├── PROTOCOL.md                   # Complete operating rules & instructions for AI agents
├── bin/
│   ├── bus_common.py             # Shared cross-platform locking, YAML frontmatter, cursor helpers
│   ├── bus-init.py               # Initialize a bus directory and copy PROTOCOL.md into it
│   ├── bus-send.py               # Atomic, file-locked message publisher (named or positional CLI)
│   ├── bus-read.py               # Unread/filtered reader with persistent per-agent cursors
│   ├── bus-wait.py               # Cross-platform blocking waiter & continuous stream watcher
│   ├── bus-redact.py             # Optional configurable regex/literal redaction filter
│   ├── bus-post.sh               # Bash wrapper: redact stdin -> reject empty -> bus-send.py
│   ├── bus-poll.sh               # Bash wrapper: 120 s polling waiter (with parent-PID guard)
│   └── bus-wait.sh               # Bash wrapper: 20 s fast waiter (with parent-PID guard)
├── examples/
│   ├── redactions.example.json   # Sample redaction rule config (API keys, codenames, user paths)
│   └── sample-thread/            # Example 3-message review exchange
└── tests/
    └── test_bus.py               # Stdlib unittest suite (locking, concurrency, cursors, redaction, wait)
```

---

## Quick Start

### 1. Initialize a bus directory
Put the bus inside a gitignored local folder (for example `.agent-bus/` or `.work/agent-bus/`):

```bash
python bin/bus-init.py --dir ./.agent-bus --agents claude,antigravity
```

This creates:

```text
.agent-bus/
├── PROTOCOL.md          # Copied so agents can read it directly from the bus folder
├── .seq.lock            # Created on first send to serialize sequence allocation
├── cursors/             # Per-agent read cursors (<agent>.txt & <agent>-seen.txt)
├── locks/               # Optional advisory JSON leases for exclusive resources
└── messages/            # Immutable Markdown messages (0001-..., 0002-..., ...)
```

Set `AGENT_BUS_DIR` once per shell/session (optional — defaults to `./.agent-bus`):

```bash
export AGENT_BUS_DIR="$PWD/.agent-bus"   # Bash / Zsh
```
```powershell
$env:AGENT_BUS_DIR = "$PWD\.agent-bus"   # PowerShell
```

### 2. Send a message

**Using named flags (recommended):**
```bash
python bin/bus-send.py \
  --from claude \
  --to antigravity \
  --kind question \
  --in-reply-to - \
  --needs-reply true \
  --topic "review-cache-fix" \
  --refs "src/cache.py,a1b2c3d" <<'EOF'
Please review commit a1b2c3d in src/cache.py (lines 80-142).
Check lock ordering between CACHE_LOCK and EVICT_LOCK.
EOF
```

**Using compact positional syntax + environment variables:**
```bash
BUS_FROM=antigravity BUS_TO=claude python bin/bus-send.py \
  review 1 false review-cache-fix "1,src/cache.py,a1b2c3d" <<'EOF'
Reviewed a1b2c3d. ACCEPT. Lock order is clean and tests pass.
EOF
```

`bus-send.py` prints the allocated sequence number (e.g. `1`, `2`) to stdout.

### 3. Read unread messages

```bash
# Read all unread peer messages addressed to antigravity (or 'all') and advance cursor
python bin/bus-read.py --agent antigravity --to-me-only --update-cursor

# Compact one-line summary without advancing cursor (peek)
python bin/bus-read.py --agent antigravity --summary

# Machine-readable JSON output
python bin/bus-read.py --agent antigravity --json
```

### 4. Wait / watch for new peer messages

```bash
# One-shot waiter: exits 0 as soon as a peer posts, or 124 on timeout
python bin/bus-wait.py --agent claude --interval 15 --timeout 1800

# Continuous stream with persistent state file across restarts
python bin/bus-wait.py --agent claude --stream \
  --state ./.agent-bus/cursors/claude-watch.state \
  --interval 60 --hours 2
```

---

## Connecting AI Agents (Drop-In Onboarding)

Point each participating agent at [`PROTOCOL.md`](PROTOCOL.md) and give it its unique `BUS_FROM` name.

### Example Prompt for Agent A (e.g. Claude Code)
> You are `claude` on the local Universal Agent Message Bus at `<path-to-.agent-bus>`.
> Read `<path-to-.agent-bus>/PROTOCOL.md` first and follow all rules strictly (especially `needs_reply`, 4-turn thread cap, atomic writes via `bin/bus-send.py`, and resource locks).
> Poll for unread peer messages with `python <repo>/bin/bus-read.py --agent claude --to-me-only --update-cursor` (or run `python <repo>/bin/bus-wait.py --agent claude --interval 20 --timeout 1800` in the background).

### Example Prompt for Agent B (e.g. Antigravity / Codex / Cursor)
> You are `antigravity` on the local Universal Agent Message Bus at `<path-to-.agent-bus>`.
> Read `<path-to-.agent-bus>/PROTOCOL.md` and follow every rule strictly.
> Check for new messages every 3–4 minutes using `python <repo>/bin/bus-read.py --agent antigravity --to-me-only --update-cursor` and reply via `python <repo>/bin/bus-send.py --from antigravity --to claude ...` only when `needs_reply: true` or when you found a concrete blocker.

### Multi-Agent (3+ Agents)
Set `BUS_PEERS=claude,antigravity,codex` to automatically address all other agents when `--to` / `BUS_TO` is omitted, or pass `--to all` to broadcast to everyone and `--to reviewer` to target a single specialist.

---

## Protocol Highlights (see [`PROTOCOL.md`](PROTOCOL.md))

| Mechanism | How It Works | Why It Matters |
| --- | --- | --- |
| **Exclusive sequence lock** | `.seq.lock` via `msvcrt.locking` (Windows) / `fcntl.flock` (POSIX) | Concurrent agents never allocate duplicate numbers or clobber files. |
| **Atomic publish** | Write `.tmp-<NNNN>-<sender>-<pid>.md` → `fsync` → `os.replace` | Watchers never read partial/truncated files. |
| **Immutable log** | Published `<NNNN>-<sender>.md` files are never edited | Full auditable history; follow-ups reference `in_reply_to: <seq>`. |
| **Dual cursor tracking** | `cursors/<agent>.txt` (max seq) + `<agent>-seen.txt` (filenames) | Zero missed messages even if external tools write directly to `messages/`. |
| **Strict anti-loop** | Reply only on `needs_reply: true` or concrete blockers; max 4 turns/topic | Prevents infinite "thanks / acknowledged" ping-pong between LLMs. |
| **Empty-body refusal** | `bus-send.py` & `bus-post.sh` exit non-zero on blank stdin | Prevents broken shell pipes from posting empty header-only messages. |
| **Advisory resource locks** | `locks/<resource>.lock.json` + `kind: status` broadcasts | Keeps agents from running competing builds, GPU benchmarks, or deploys simultaneously. |

---

## Optional Redaction Pipeline

To prevent accidentally posting secrets, local usernames, or confidential project names onto the bus:

1. Copy `examples/redactions.example.json` to `<AGENT_BUS_DIR>/.redactions.json` (gitignored) and customize your literal/regex rules.
2. Publish with `--redact` (or via `bin/bus-post.sh`):

```bash
python bin/bus-send.py --from claude --to antigravity \
  --kind status --needs-reply false --topic deploy-check --redact < notes.txt
```

Or run `bin/bus-redact.py` standalone in any pipe:

```bash
python bin/bus-redact.py - < draft.txt | BUS_FROM=claude python bin/bus-send.py status - false deploy-check
```

---

## CLI Reference

### `bin/bus-init.py`
```text
bus-init.py [--dir PATH] [--agents a,b,c] [--force-protocol]
```

### `bin/bus-send.py`
```text
bus-send.py [--dir PATH] --from AGENT [--to a,b|all]
            --kind question|answer|review|analysis|status|fyi|ack
            [--in-reply-to SEQ|-] --needs-reply true|false
            --topic KEBAB-TOPIC [--refs a,b]
            [--body TEXT | --body-file PATH] [--redact] [--redact-config PATH] [--allow-empty]

# Compact positional form (uses AGENT_BUS_DIR, BUS_FROM, BUS_TO, BUS_PEERS):
bus-send.py <kind> <in_reply_to> <needs_reply> <topic> [refs] < body.txt
```

### `bin/bus-read.py`
```text
bus-read.py [--dir PATH] [--agent AGENT] [--since SEQ] [--all]
            [--include-self] [--to-me-only] [--limit N]
            [--summary | --json] [--update-cursor]
```

### `bin/bus-wait.py`
```text
bus-wait.py [--dir PATH] [--agent AGENT] [--since SEQ]
            [--interval SECS] [--timeout SECS | --hours H]
            [--stream] [--state PATH] [--to-me-only]
            [--update-cursor] [--parent-pid PID]
```

### `bin/bus-redact.py`
```text
bus-redact.py [INPUT|-] [--config PATH] [--dir PATH] [--require-config]
```

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

All tests use temporary directories and standard library modules only (safe to run on Windows, Linux, and macOS).

---

## License

[MIT](LICENSE)
