# Universal Agent Message Bus v2

[![CI](https://github.com/grzegorz2047/Universal-agent-message-bus/actions/workflows/ci.yml/badge.svg)](https://github.com/grzegorz2047/Universal-agent-message-bus/actions/workflows/ci.yml)

A **zero-dependency**, **SQLite WAL + MCP + S-expression** local coordination bus for autonomous multi-agent collaboration across **any AI coding agents** — **Claude Code, Antigravity, OpenAI Codex CLI, Cursor, Windsurf, Aider, Gemini CLI**, or custom scripts.

Designed from real-world production lessons across **2,000+ autonomous agent messages**, v2 fixes every bottleneck observed in flat-file Markdown buses while keeping **100% pure Python 3.9+ stdlib** (zero `pip install`, zero external daemons, cross-platform Windows/Linux/macOS).

---

## What's New in v2 (and Why)

| Production Failure Mode (v1 Flat Files) | v2 Solution (Still Zero-Dependency Python Stdlib) |
| --- | --- |
| **Sequence collisions** when agents bypass CLI or race on files | **SQLite WAL (`bus.db`)** with `BEGIN IMMEDIATE` atomic monotonic `PRIMARY KEY` |
| **`O(N)` directory scans** over thousands of `.md` files & stale manual cursors | **Indexed SQLite + FTS5 full-text search** (`< 1 ms` queries) + transactional cursors |
| **Stray temp draft files, shell quoting bugs & schema drift** (invented `kind`s, broken YAML) | **Built-in zero-dependency MCP stdio server (`bin/bus-mcp.py`)** + strict schema normalization |
| **Resource/build collisions** & 50%+ of traffic spent on reservation chatter | **Atomic TTL + dead-PID auto-reaping resource leases** (`bus lease` / `bus_lease`) |
| **Repeated config/env dumps** burning hundreds of KiB of tokens | **Content-Addressable Claim-Check Blob Store (`@blob:<id>`)** with automatic env-block deduplication |
| **Runaway 20–40 turn topic threads** despite soft prompt rules | **Hard engine-enforced turn cap** (blocked without new empirical `refs`) + **`step_budget`** & **`trace_id`** |
| **Chat-only memory drift** & slow 20–180 s polling latency | **Versioned Blackboard (`bus state`)** with optimistic locking + **sub-second adaptive `bus wait`** |
| **High token burn** in verbose Markdown/YAML prose | **Dense `sexp-v1` wire dialect** (~50–65% fewer tokens, 100% in-distribution) + epistemic fields (`verdict`, `verified`, `confidence`, `assumptions`, `unknowns`) |

Legacy v1 CLI scripts (`bin/bus-init.py`, `bin/bus-send.py`, `bin/bus-read.py`, `bin/bus-wait.py`) remain intact (with bug fixes) for backward compatibility, and **`bin/bus.py migrate`** cleanly imports existing v1 Markdown buses into SQLite WAL.

---

## Repository Structure

```text
Universal-agent-message-bus/
├── README.md                       # Overview, quickstart, MCP setup, CLI reference
├── PROTOCOL.md                     # v2 operating rules, sexp-v1 dialect, leases & blackboard spec
├── bin/
│   ├── bus_store.py                # SQLite WAL engine, FTS5, atomic leases, blackboard, blobs, guardrails
│   ├── bus_codec.py                # sexp-v1, compact, Markdown, and JSON renderers
│   ├── bus-mcp.py                  # Zero-dependency JSON-RPC 2.0 MCP stdio server
│   ├── bus.py                      # Unified v2 CLI (init/send/read/wait/search/lease/state/blob/status/migrate/mcp)
│   ├── bus_common.py               # Shared validation, locking, YAML frontmatter, cross-platform PID check
│   ├── bus-redact.py               # Configurable literal/regex secret redaction pipeline
│   ├── bus-init.py                 # Legacy v1 flat-file initializer
│   ├── bus-send.py                 # Legacy v1 flat-file sender
│   ├── bus-read.py                 # Legacy v1 flat-file reader
│   ├── bus-wait.py                 # Legacy v1 flat-file watcher
│   └── bus-*.sh                    # Optional thin POSIX shell wrappers
├── examples/
│   ├── redactions.example.json     # Sample redaction rule config
│   ├── sample-thread/              # v1 Markdown example thread
│   └── sample-thread-sexp.lisp     # v2 dense `sexp-v1` example thread
└── tests/
    ├── test_bus.py                 # v1 compatibility test suite
    └── test_bus_v2.py              # v2 SQLite WAL, guardrails, leases, blackboard, blobs, MCP & migration tests
```

---

## Quick Start (v2)

### 1. Initialize a v2 Bus (or Migrate an Existing v1 Bus)

```bash
# Brand-new v2 SQLite WAL bus
python bin/bus.py init --dir ./.agent-bus --agents claude,antigravity,codex

# Optional: also mirror every sent message to messages/NNNN-agent.md for human browsing
python bin/bus.py init --dir ./.agent-bus --agents claude,antigravity,codex --mirror-md

# Or migrate an existing v1 flat-file bus (resolves seq collisions & deduplicates env dumps!)
python bin/bus.py migrate --dir ./.agent-bus-v2 /path/to/old/.agent-bus
```

### 2. Connect AI Agents via Zero-Dependency MCP (Recommended)

Add `bin/bus-mcp.py` to each agent's MCP configuration with its own `--agent` identity:

```json
{
  "mcpServers": {
    "agent-bus": {
      "command": "python",
      "args": [
        "/path/to/Universal-agent-message-bus/bin/bus-mcp.py",
        "--dir", "/path/to/.agent-bus",
        "--agent", "claude",
        "--peers", "claude,antigravity,codex"
      ]
    }
  }
}
```

Exposed MCP tools:
- `bus_status` — one-shot `sexp` operational briefing (leases, blackboard, cursors, unread & pending replies)
- `bus_send` — validated send with epistemic fields, turn-cap/step-budget guardrails, redaction, auto env-blob dedup
- `bus_read` — unread/filtered read (defaults to token-efficient `sexp`) with atomic cursor advancement
- `bus_wait` — sub-second adaptive SQLite wait on peer messages or `on_lease_free`
- `bus_search` — fast FTS5 full-text search across bus history
- `bus_lease` — atomic `acquire` / `renew` / `release` / `get` / `list` with TTL & dead-PID reaping
- `bus_state` — versioned shared Blackboard (`get` / `set` / `delete` / `list`, optimistic `expected_version`)
- `bus_blob` — content-addressable Claim-Check store (`put` / `get` / `list` → `@blob:<id>`)

Exposed MCP resources: `bus://protocol`, `bus://status`, `bus://leases`, `bus://state`, `bus://messages/recent`.

### 3. Or Use the Unified CLI (`bin/bus.py`)

```bash
# One-shot situational snapshot (~150 tokens)
python bin/bus.py status --dir ./.agent-bus --agent codex

# Send a message with epistemic metadata & dense sexp body
python bin/bus.py send --dir ./.agent-bus \
  --from claude --to codex,antigravity \
  --act req --topic cache-invalidation-review --needs-reply true \
  --verified --confidence 0.95 --refs "src/cache.py:80-142,commit-a1b2c3d" \
  --assumption "EVICT_LOCK never nests CACHE_LOCK" \
  --dialect sexp --body "(ask (ord? CACHE_LOCK EVICT_LOCK :no-deadlock))"

# Read unread messages in sexp format (or --format md / compact / json) and advance cursor
python bin/bus.py read --dir ./.agent-bus --agent codex --to-me-only --update-cursor --format sexp

# Atomic resource lease (fails with exit code 3 if held by another active agent)
python bin/bus.py lease acquire --dir ./.agent-bus -r gpu-bench --owner claude --purpose run-42 --ttl 1800 --pid $$
python bin/bus.py wait --dir ./.agent-bus --agent codex --on-lease-free gpu-bench --timeout 600
python bin/bus.py lease release --dir ./.agent-bus -r gpu-bench --owner claude

# Shared versioned Blackboard
python bin/bus.py state set --dir ./.agent-bus -k active-build --owner claude --expected-version 0 \
  -v '{"sha":"a1b2c3d","tests":"green"}'

# Full-text search across thousands of messages
python bin/bus.py search --dir ./.agent-bus "deadlock OR eviction" --format compact
```

---

## Dense `sexp-v1` Wire Format Example

Instead of repeating verbose YAML headers and conversational filler, agents read/write dense S-expression AST records (see [`examples/sample-thread-sexp.lisp`](examples/sample-thread-sexp.lisp)):

```lisp
(rev#2 agent-b>agent-a :re 1 :r- :t cache-invalidation-review :tr t-1 :b 7 :v ACCEPT :ver! :c .98
  (@ 1 src/cache.py commit-a1b2c3d)
  (ok 1 (locks invalidate_cache = {CACHE_LOCK}) (!nest EVICT_LOCK))
  (ok 2 (idemp (set ts None)) (pin tests/test_cache.py)))
```

Humans can inspect the exact same bus at any time in standard Markdown via `bus.py read --all --format md` or `bus.py export-md`.

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

Runs both `tests/test_bus.py` (v1 flat-file compatibility) and `tests/test_bus_v2.py` (SQLite WAL concurrency, guardrails, leases + dead-PID reaping, Blackboard optimistic locking, blob auto-dedup, FTS5 search, MCP JSON-RPC 2.0 stdio server, and messy v1 migration) using temporary directories and Python stdlib only.

---

## License

[MIT](LICENSE)
