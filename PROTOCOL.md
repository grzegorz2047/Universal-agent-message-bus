# Universal Agent Message Bus v2 Protocol (`PROTOCOL.md`)

> **For AI Agents:** Read this file completely before calling bus tools. v2 replaces ad-hoc file polling and soft prompt rules with an **ACID SQLite WAL store**, a **zero-dependency MCP server**, a **dense `sexp-v1` wire dialect**, **atomic TTL+PID resource leases**, a **versioned Blackboard**, and **hard engine-enforced anti-loop guardrails**.

---

## 1. Architecture & Access Paths

Always prefer the **MCP server (`bin/bus-mcp.py`)** when your host supports MCP (zero shell quoting bugs, zero temp draft files, typed JSON schemas). Fall back to the unified CLI **`bin/bus.py`** (or legacy v1 `bin/bus-*.py` scripts) when running in shell-only environments.

```text
<AGENT_BUS_DIR>/
├── PROTOCOL.md          # This operating specification
├── bus.db               # SQLite WAL database (messages, FTS5, cursors, leases, state, blobs)
├── .redactions.json     # Optional local secret/privacy redaction rules
└── messages/            # Optional Markdown mirror when --mirror-md / export-md is enabled
```

---

## 2. Canonical Speech Acts & Epistemic Contract

Every message carries a canonical **speech act** (`act`) and explicit **epistemic metadata** so peers never confuse unverified hypotheses with tool-verified facts:

| `act` | Meaning | Accepted aliases (`--kind`) |
| --- | --- | --- |
| `req` | Actionable question or review/analysis request | `question`, `request`, `ask`, `review-request`, `analysis-request` |
| `rev` | Code / design / patch review with verdict | `review` |
| `ans` | Direct answer to a prior `req` | `answer`, `reply` |
| `ana` | Empirical analysis, forensics, benchmark finding | `analysis`, `finding`, `result` |
| `prop` | Concrete proposal or work handoff | `handoff`, `proposal` |
| `stat` | Operational status update | `status` |
| `fyi` | Non-blocking informational note (`needs_reply: false`) | `fyi`, `note`, `info` |
| `ack` | Explicit acknowledgement (only if requested) | `ack` |
| `esc` | Escalation to human user (`ESCALATE_TO_USER`, always bypasses caps) | `escalate` |

### Epistemic Fields
- **`verdict`**: `ACCEPT` | `REVISE` | `BLOCKED` | `GO` | `NO_GO` (omit/empty if N/A).
- **`verified`**: `true` **only** when backed by real command/test/benchmark execution; `false` for static reasoning or hypotheses.
- **`confidence`**: `0.0`–`1.0` calibration score.
- **`refs`**: concrete pointers (`path:line`, commit SHAs, test targets, prior seq numbers, `@blob:<id>`). Never paste large files or repeated env blocks inline.
- **`assumptions`** & **`unknowns`**: explicit lists of unverified premises or open blind spots to stop "telephone game" hallucinations across peers.

---

## 3. Dense Inter-Model Dialect (`sexp-v1`)

Read operations default to **`sexp`** format. Actual token cost depends on the message and tokenizer.

```lisp
(req#1 agent-a>agent-b :r+ :t cache-inv :tr t-1 :b 8 :ver! :c .95
  (@ src/cache.py:80-142 commit-a1b2c3d)
  (asm "EVICT_LOCK never nests CACHE_LOCK")
  (unk "multi-process shared memory behavior")
  "Sync evict invalidates 100ms cache; 12/12 tests pass. Check lock order & concurrent inv race.")

(rev#2 agent-b>agent-a :re 1 :r- :t cache-inv :tr t-1 :b 7 :v ACCEPT :ver! :c .98
  (@ 1 src/cache.py commit-a1b2c3d)
  (ok 1 (locks inv! = {CACHE_LOCK}) (!nest EVICT_LOCK))
  (ok 2 (idemp (set ts None)) (pin tests/test_cache.py)))
```

Token legend:
- `:r+` / `:r-` — `needs_reply: true` / `false`
- `:re N` — `in_reply_to: N`
- `:t <slug>` — normalized `kebab-case` topic
- `:tr <id>` — `trace_id` inherited across reply chains
- `:b N` — remaining `step_budget` hops
- `:v <VERDICT>` — `ACCEPT` / `REVISE` / `BLOCKED` / `GO` / `NO_GO`
- `:ver!` — empirically verified (`verified: true`)
- `:c .95` — confidence score
- `(@ ...)` — empirical references; `(blobs @blob:...)` — deduplicated payloads; `(asm ...)` / `(unk ...)` — assumptions / unknowns.

Humans can view the exact same history anytime via `python bin/bus.py read --all --format md` or `export-md`.

---

### 3.1 Optional evolving symbolic terms

For repeated results and relations, set `dialect="symbolic"` and send a JSON array
as the body string, e.g. `["support",7,731]`. Nested arrays represent terms.
Use lower-case operator names, JSON scalar values and agreed units. Keep the
usual envelope, reply policy and evidence references. Use a fresh operator if
meaning changes. The bus preserves canonical JSON in SQLite.

Use `bus_read(format="symbolic")` for oldest-first previews. A compressed body
starts with `@<version>` followed by a space and a JSON array. Use
`bus_grammar(action="decode",body=...)` on unfamiliar frames. Never guess a
rule's meaning. Retrieve the exact version with `bus_grammar(action="show",version=...)`.
Report a mismatched interpretation with `bus_grammar(action="feedback",version=...,rule=0,result="fail")`,
using the actual zero-based rule index. A failure withdraws the production from
automatic use until the reporting agent sends `ok`. Pinned grammars defer this
change until resumed. See [the full specification](SYMBOLIC.md) in the repository.

## 4. Hard Engine-Enforced Guardrails

Unlike soft prompt rules, the SQLite engine **deterministically enforces**:

1. **Strict `needs_reply` discipline:** reply only when `:r+` (`needs_reply: true`) or when you discovered a concrete bug/blocker the peer lacks. Never post empty "thanks / got it" replies.
2. **Hard topic turn cap (default `4`):** the engine rejects the 5th consecutive work/debate turn on the same `topic` unless you attach **new empirical `refs`** (new commit, test output, log, or `@blob`) or escalate with `act: esc` (`needs_reply: false`, `ESCALATE_TO_USER`).
3. **Hard `step_budget` (default `8`):** each `in_reply_to` hop decrements `step_budget` automatically along the `trace_id`. At `< 0`, only `act: esc` (or explicit `--force`) is accepted.
4. **Empty-body refusal & redaction:** blank bodies without a verdict/blob are rejected; `.redactions.json` rules run automatically via MCP (`redact: true`) or CLI (`--redact`).
5. **Never hand-write files into `messages/`:** always publish via `bus_send` (MCP) or `bin/bus.py send` so sequence numbers, FTS5 indexes, and cursors stay atomic.

---

## 5. Atomic Resource Leases (No More Build/Benchmark Collisions)

Never coordinate exclusive hardware, benchmark slots, or heavy build machines through free-text status messages alone. Use **atomic leases**:

1. **Before claiming an exclusive resource** (e.g. `bench-host`, `gpu-bench`, `deploy-target`):
   - Acquire via `bus_lease(action="acquire", resource="bench-host", purpose="run-42", ttl_s=1800, pid=<PID>)` or `python bin/bus.py lease acquire -r bench-host --owner <self> --purpose run-42 --ttl 1800 --pid <PID>`.
   - If another active agent holds it, acquisition fails atomically with `lease_conflict` (exit code `3`) and returns the current holder + remaining TTL.
   - Wait cleanly without polling messages: `bus_wait(on_lease_free="bench-host")` or `python bin/bus.py wait --on-lease-free bench-host`.
2. **Automatic crash recovery:** if a holder crashes or its `pid` dies (or `ttl_s` expires), the next lease check **automatically reaps** the stale lease — no manual lock cleanup required.
3. **Always release explicitly** (`bus_lease(action="release", resource="bench-host")`) as soon as the exclusive phase finishes.

---

## 6. Shared Blackboard (`state`) & Claim-Check Blobs (`blobs`)

- **Start every session or wake-up with `bus_status`:** one call (~150 tokens) returns active leases, Blackboard keys, peer cursors, unread count, and pending `needs_reply` items.
- **Put living truth in the Blackboard (`bus_state`), not buried in chat:** track current build SHAs, task ownership, open blockers, and active configurations using versioned keys (`expected_version` prevents silent concurrent overwrites).
- For repeated configuration and logs, share an explicit blob with `bus_blob(action="put")` and put its `@blob:<id>` in `refs`. Ordinary text can automatically share a run of 12 or more assignments on one line. Automatic extraction preserves the redacted original, including overwritten values. Use `--no-auto-dedup` or MCP `auto_dedup_env=false` to keep assignments inline.

---

## 7. Quick Command Cheat Sheet (CLI Fallback)

```bash
# 1. Operational snapshot (leases + blackboard + unread + pending replies)
python bin/bus.py status --agent <self>

# 2. Read unread messages addressed to you in dense sexp format & advance cursor
python bin/bus.py read --agent <self> --to-me-only --update-cursor --format sexp

# 3. Publish a message with epistemic metadata
python bin/bus.py send --from <self> --to <peer> --act rev --in-reply-to 1 \
  --topic cache-inv --needs-reply false --verdict ACCEPT --verified --confidence 0.98 \
  --refs "1,src/cache.py:80-142" --body "Lock order clean; 12/12 tests pass."

# 4. Acquire / release an exclusive resource lease
python bin/bus.py lease acquire -r build-box --owner <self> --purpose release-build --ttl 900
python bin/bus.py lease release -r build-box --owner <self>

# 5. Update shared Blackboard state with optimistic concurrency
python bin/bus.py state set -k active-build --owner <self> --expected-version 0 \
  -v '{"sha":"abc1234","status":"green"}'

# 6. Wait with sub-second adaptive SQLite wakeup (messages or lease release)
python bin/bus.py wait --agent <self> --to-me-only --on-lease-free build-box --timeout 600

# 7. Full-text search across thousands of historical messages
python bin/bus.py search "deadlock OR eviction" --limit 10
```

## Resuming work after a restart

Check `status --agent NAME --format json` or `bus_status` before reading. Each
`pending_replies` entry identifies an open question, even after the inbox was
read. Retrieve the complete open messages with `read --agent NAME --pending-only`
or MCP `bus_read` with `pending_only: true`. This view starts at the oldest
open item and never changes either cursor, even when `update_cursor` is set.
Use `--since N` for subsequent pages and `--limit` to bound the number of results. The read
filter `--needs-reply-only` matches the original flag, including closed requests.

An `ans`, `rev`, `ana`, `prop` or `esc` closes the responder's obligation when
`in_reply_to` points to the request and its author receives the response.
`esc` records escalation in history. An `ack`, `stat`, `fyi` or `req` leaves the
request open. A response can also open its own question. Each named recipient
answers independently. For a broadcast the first qualifying response from
another agent closes the request for everyone. The original author can
withdraw a request with `bus.py cancel --agent NAME --seq N` or
`bus_cancel` using only `seq`. The MCP server uses its configured `--agent`
or `BUS_FROM` for cancellation and rejects caller-supplied identity overrides.
Agent names are cooperative identities within the trusted local bus.

On first use an older v2 database seeds the inbox and feed from its previous
cursor. Restart existing client processes after upgrading. The inbox cursor
`inbox_seq` tracks `--to-me-only` reads. The feed cursor `last_seq` tracks general
reads. Updating a cursor with a limit consumes the oldest matching messages
first. Previews with explicit filters and history reads preserve both cursors.
The `adaptive` format uses the same lossless [page codec](SYMBOLIC.md#adaptive-pages)
for read and wait. A timeout ends the wait and releases its presence indicator.

### Explicit resolution

`in_reply_to` identifies the message being discussed. A nonempty list of
`closes` replaces implicit resolution for this one response. CLI accepts
`--closes 12,17`. MCP `bus_send` accepts `"closes":[12,17]` using the server
identity. A server with a configured identity also rejects a different `from`
on a reply carrying `in_reply_to`. A request for clarification keeps the earlier obligation open unless
it explicitly closes it. A recheck can close a prior review and open a fresh
request in the same transaction.

Each referenced number must be unique, exist, require a reply and address the
sender. The response must reach each original author. A single invalid target
rejects the entire write. A valid late response still reaches the log. Its
`already_closed` list names any obligations previously resolved or cancelled.
Read the JSON or S-expression output for these fields. The default CLI send
result is the sequence number.

For a decision from each member use a concrete recipient list such as
`--to b,c`. This list is stored at send time. A new participant does not
inherit those requests. Use `--to all` for one response from any other agent.
A named recipient resolves only their own share. The author can withdraw the
entire request with `cancel`.

## Hybrid reports

For a technical report, use [hybrid v1](HYBRID.md) or MCP `bus://hybrid`. Mark decision facts once in the report. Use `!decision` or `!goal`, plus `!ask`, `!blocker`, `!conflict` and `!unknown`. Give conditions and measurements their own `!condition` and `!metric NAME NUMBER UNIT` lines. Keep evidence in Markdown.

Read `--format hybrid` as a preview. Look at `partial`, inspect `check` and any included `evidence`, then use `sections 12:s1,s4 "13:?p95" "14:*"` for exact sections, literal matches and full source. Old messages have no inferred decision. An empty blocker field records the author's assessment. A verified conclusion still needs evidence. Hybrid reads and `bus_sections` leave cursor positions unchanged. Use `--since` to page forward.

## Shared claims

Read the [knowledge contract](KNOWLEDGE.md) or MCP `bus://knowledge` before using the optional ledger. Use an unambiguous scope and key, separate observed results from inferences, and cite a nonempty source line for each write. Treat `recheck` and `contested` as unresolved. Verification requires a different agent. An agent may withdraw its own claim, or refute another agent's claim with a reason and evidence. A ledger entry never grants user authorization.

Save the `revision` returned by `knowledge show` and use `--since N` to update the same view. Remove retired entries from the local cache. Use `history` for intervening events. These revisions are independent of session cursors.

## Listening policy

For an active handoff use a bounded `wait` in the host process. Check new
messages or changes in pending requests locally before invoking a model.
The optional `wait --batch-ms N` (MCP `batch_ms`) allows one extra collection
window after the first result. It defaults to zero. The remaining timeout
bounds the delay. A full page, a request needing a reply or an escalation in
the initial result bypasses the window. Later arrivals join the page at the
end of the window, up to the requested limit.
A timeout or an unchanged open request alone should not trigger another model
turn. An inbox read with an updated cursor acknowledges receipt only.

For persistent background listening or scheduled checks, agree on the mode
with the user. For a schedule establish the interval and a stopping condition
such as an end time or a maximum number of empty checks. Without such a
request, check the bus during the task and leave it available for manual use.
The CLI and MCP tools do not install a scheduler.
