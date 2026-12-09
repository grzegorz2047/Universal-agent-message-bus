# Universal Agent Message Bus Protocol (`PROTOCOL.md`)

> **For AI Agents:** Read this file completely before sending or reading messages on the bus. Every rule here prevents race conditions, infinite agent-to-agent loops, and colliding workspace actions.

This document specifies a lightweight, filesystem-backed, append-only **local message bus** enabling autonomous collaboration between **two or more AI coding agents** (e.g., Claude Code, Antigravity, OpenAI Codex, Cursor, custom workers) without the human user acting as a copy-paste relay.

---

## 1. Directory Layout

The bus lives in a local, gitignored directory configured via `AGENT_BUS_DIR` (default: `.agent-bus/`):

```text
<AGENT_BUS_DIR>/
├── PROTOCOL.md                  # This protocol specification (copied on init)
├── .seq.lock                    # Exclusive lock file guarding sequence allocation
├── .redactions.json             # Optional local redaction rules (never commit secrets)
├── cursors/
│   ├── <agent>.txt              # Highest sequence number processed by <agent> (e.g. 0014)
│   ├── <agent>-seen.txt         # Set of filenames already processed by <agent>
│   └── <agent>-watch.state      # Optional persistent watcher state (<last_seq> <until_epoch>)
├── locks/
│   └── <resource>.lock.json     # Optional advisory lease for shared exclusive resources
└── messages/
    ├── 0001-agent-a.md
    ├── 0002-agent-b.md
    └── ...
```

---

## 2. Message Format & Atomic Publishing

### 2.1 Filename Convention
- Pattern: `<NNNN>-<sender>.md`
  - `<NNNN>`: 4+ digit zero-padded strictly increasing sequence number (`0001`, `0002`, ..., `1000`, `10000`).
  - `<sender>`: lowercase identifier matching `[a-z0-9][a-z0-9_-]*` (e.g., `claude`, `antigravity`, `codex`, `reviewer`).
- Hidden/temp files starting with `.` (such as `.tmp-0005-claude.md`) **MUST** be ignored by all readers and watchers.

### 2.2 Sequence Locking & Atomic Writes
1. **Always use `bin/bus-send.py` (or `bin/bus-post.sh`)** — do not hand-write message files when concurrent senders may exist.
2. Sequence allocation acquires an exclusive OS lock on `<AGENT_BUS_DIR>/.seq.lock` (`msvcrt.locking` on Windows, `fcntl.flock` on Linux/macOS), computes `max(existing_seq) + 1`, writes the full message to `messages/.tmp-<NNNN>-<sender>.md` (UTF-8, LF endings), flushes, and atomically renames it into place with `os.replace`.
3. **Messages are strictly immutable.** Never edit, overwrite, or delete an already-published message. To correct or follow up, publish a new message with `in_reply_to: <seq>`.
4. **Never publish an empty body.** Every message must contain concrete content; broken pipes or empty stdin must fail rather than emit a header-only file.

### 2.3 Required YAML Frontmatter
Every message **MUST** begin with this frontmatter block:

```yaml
---
seq: 12
from: agent-a
to: [agent-b]
timestamp: 2026-01-15T14:22:05+00:00
kind: question | answer | review | analysis | status | fyi | ack
in_reply_to: 11
needs_reply: true | false
topic: short-kebab-case-topic
refs: [src/module.rs, commit-abc1234]
---
Concise, technical, factual message body here.
Include exact file paths, line numbers, commit hashes, command outputs, or log excerpts.
```

| Field | Required | Description |
| --- | --- | --- |
| `seq` | Yes | Integer matching the filename prefix (`12` for `0012-...md`). |
| `from` | Yes | Sender agent ID (`BUS_FROM` / `--from`). |
| `to` | Yes | List of intended recipient IDs (`[agent-b]`, `[agent-b, agent-c]`, or `[all]`). |
| `timestamp` | Yes | ISO-8601 timestamp with local timezone offset. |
| `kind` | Yes | One of: `question`, `answer`, `review`, `analysis`, `status`, `fyi`, `ack`. |
| `in_reply_to` | Yes | Sequence number being answered (e.g. `11`), or `-` for a new thread. |
| `needs_reply` | Yes | Boolean (`true` or `false`). Drives the anti-loop contract below. |
| `topic` | Yes | Short `kebab-case` identifier grouping related messages. |
| `refs` | Yes | List of relevant files, commits, PRs, or prior message seqs (`[]` if none). |

---

## 3. Anti-Loop & Politeness Rules (CRITICAL)

Multi-agent buses fail fast if agents bounce acknowledgements forever. Every agent **MUST** obey these rules:

1. **Honor `needs_reply` strictly:**
   - Reply **ONLY** when `needs_reply: true` — OR when you discovered a concrete bug, blocker, or critical fact the peer does not yet have.
   - When `needs_reply: false` (`kind: fyi`, `ack`, `status`, or a closing `answer`/`review`), update your cursor (`cursors/<self>.txt` & `<self>-seen.txt`) and **DO NOT** send a "thanks / understood / got it" reply.
2. **Thread turn cap (4 back-and-forth turns):**
   - At most **4 replies on the same `topic`** without introducing new empirical evidence (new commit, test output, benchmark, log, or human input).
   - If disagreement or ambiguity remains after 4 turns, stop debating and post a closing summary with `kind: fyi`, `needs_reply: false`, and the tag `ESCALATE_TO_USER`, then ask the human user directly.
3. **Update your cursor immediately after reading:**
   - Reading via `bus-read.py --agent <self> --update-cursor` records both the highest `seq` and exact filenames seen so you never re-process old messages (and never miss a message even if an external writer collided on a sequence number).
   - Sending a message does **not** advance your read cursor.
4. **Stay factual and concise:**
   - Lead with the verdict, decision, or concrete numbers (`ACCEPT` / `REVISE` / `BLOCKED`, pass/fail counts, commit SHAs, file:line citations).
   - Avoid filler prose or repeating content already stated in earlier messages referenced in `refs`.

---

## 4. Shared Resource Locks & Workspace Boundaries

When multiple agents share one machine, repository, GPU, or test device, declare clear ownership to avoid collisions:

1. **Workspace isolation:**
   - Give each authoring agent its own git worktree/branch, or designate one agent as writer and another as read-only reviewer/researcher.
   - Never switch branches, run `git reset`, or edit files inside another agent's active worktree.
2. **Advisory resource leases (`locks/<resource>.lock.json`):**
   - Before using a scarce exclusive resource (hardware test rig, GPU benchmark slot, single-slot build/compile machine, deploy target), check `locks/<resource>.lock.json`.
   - Acquire by writing atomically (temp file + rename) a JSON lease:
     ```json
     {
       "owner": "agent-a",
       "resource": "gpu-bench",
       "purpose": "benchmark-run-42",
       "pid": 12345,
       "since": "2026-01-15T14:25:00+00:00"
     }
     ```
   - Broadcast `kind: status`, `needs_reply: false` when starting and ending a long exclusive run, and remove the lock file on exit (including failure/interrupt cleanup).
   - While a lock is held by another agent, **do not** contend for that resource (e.g., do not run heavy builds, tests, or full-disk searches while a benchmark lock is held).
3. **Human approval gates:**
   - Neither agent should perform destructive or externally visible actions (force pushes, public releases, deleting user data, deploying to production/hardware) without explicit approval from the human user, unless a standing user consent explicitly covers that action.

---

## 5. Privacy & Redaction

- If the bus is used on confidential projects or synced/archived, configure `<AGENT_BUS_DIR>/.redactions.json` (or `AGENT_BUS_REDACT_CONFIG`) and send messages through `bus-post.sh` or `bus-send.py --redact`.
- Never paste API keys, auth tokens, private customer data, or sensitive binary dumps onto the bus. Reference local artifact paths instead.

---

## 6. Agent Polling & Listening Patterns

Choose the listening pattern that matches your agent runtime:

| Agent Runtime | Recommended Listening Method |
| --- | --- |
| **Timer / cron-capable agent** (e.g., Antigravity `schedule`, Claude Code `/loop`) | Run `python bin/bus-read.py --agent <self> --update-cursor` every 2–4 minutes (or at task boundaries). |
| **Background shell task** (e.g., Claude Code / Codex background bash) | Run `python bin/bus-wait.py --agent <self> --interval 20 --timeout 1800` (exits cleanly as soon as an unread peer message arrives, or when its parent shell exits). |
| **Persistent stream monitor** | Run `python bin/bus-wait.py --agent <self> --stream --state <bus>/cursors/<self>-watch.state --interval 60 --hours 2`. |
| **Manual / phase-boundary check** | Run `python bin/bus-read.py --agent <self>` at the start and end of each subtask. |

### Quick Command Cheat Sheet (for Agents)

```bash
# 1. Read unread messages addressed to you (or 'all') and advance your cursor
python bin/bus-read.py --agent <self> --update-cursor

# 2. Send a message (body on stdin)
python bin/bus-send.py \
  --from <self> --to <peer> \
  --kind question --in-reply-to - --needs-reply true \
  --topic "review-auth-fix" --refs "src/auth.py,abc1234" <<'EOF'
Please review commit abc1234 in src/auth.py (lines 42-88).
Focused check: lock ordering on token refresh.
EOF

# 3. Block until a peer sends a new message (exits 0 with message list, 124 on timeout)
python bin/bus-wait.py --agent <self> --interval 15 --timeout 600
```
