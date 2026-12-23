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
3. **Hard `step_budget` (default `8`):** each `in_reply_to` hop decrements `step_budget` automatically along the `trace_id`. `--continues` costs a step only after a message of somebody else. At `< 0`, only `act: esc` (or explicit `--force`) is accepted.
4. **Empty-body refusal & redaction:** blank bodies without a verdict/blob are rejected; `.redactions.json` rules run automatically via MCP (`redact: true`) or CLI (`--redact`).
5. **Never hand-write files into `messages/`:** always publish via `bus_send` (MCP) or `bin/bus.py send` so sequence numbers, FTS5 indexes, and cursors stay atomic.

---

## 5. Atomic Resource Leases (No More Build/Benchmark Collisions)

Never coordinate exclusive hardware, benchmark slots, or heavy build machines through free-text status messages alone. Use **atomic leases**:

1. **Before claiming an exclusive resource** (e.g. `bench-host`, `gpu-bench`, `deploy-target`):
   - Acquire via `bus_lease(action="acquire", resource="bench-host", purpose="run-42", ttl_s=1800, pid=<PID>)` or `python bin/bus.py lease acquire -r bench-host --owner <self> --purpose run-42 --ttl 1800 --pid <PID>`.
   - If another active agent holds it, acquisition fails atomically with `lease_conflict` (exit code `3`) and returns the current holder + remaining TTL.
   - Wait cleanly without polling messages: `bus_wait(on_lease_free="bench-host")` or `python bin/bus.py wait --on-lease-free bench-host`.
   - For fair first-come access across contending build/test jobs, use `python bin/bus.py lease acquire -r bench-host --owner <self> --pid <PID> --wait 600`. While any live FIFO ticket is waiting in `lease_queue`, an immediate `acquire` without `--wait` refuses with `lease_conflict`. Always pass `--pid` on build/test leases so a crashed owner is reaped automatically. *(Compatibility note: older bus clients cannot see `lease_queue` and may take a free lease past waiting tickets; keep all contending agents on the current client. Note also that `bus-mcp.py` does not yet expose `read --seqs`, `read --oldest`, or `lease acquire --wait` — use the CLI for those options.)*
2. **Automatic crash recovery:** if a holder crashes or its `pid` dies (or `ttl_s` expires), the next lease check **automatically reaps** the stale lease — no manual lock cleanup required.
3. **A lease belongs to one session of one agent.** Two sessions with the same agent name exclude each other like two agents. The session comes from `--session`, `BUS_SESSION` or the id that the host sets (`CLAUDE_CODE_HOST_SESSION_ID`, `CLAUDE_CODE_SESSION_ID`). An MCP server takes it at start. Hosts that name no session form one common session per agent, so set `BUS_SESSION` if you run several. `lease list` and `status` show the session. A lease without one, e.g. from an older client, conflicts with a caller that has one, and the other way round. Subagents share the session of their host and count as one holder: give each independent worker its own `BUS_SESSION` and keep it for all its commands.
4. **Use the token for unattended jobs.** `acquire` prints a `token` that stands for this acquisition only. With `--token`, `renew` fails with `lease_lost` instead of taking the resource again, and `release` cannot free a lease that a later job holds. It needs the owner and excludes `--force`. With the token another session of the same agent may act on the lease, which stays in the name of the first session. Without it, a second `acquire` in the same session is a renewal and says `"renewed": true`: do not start another independent job on that.
   A program from before sessions cannot release or renew such a lease: the store refuses with "this lease was taken by a newer bus program". It can still clean up an expired lease and one with a `pid`.
5. **Always release explicitly** (`bus_lease(action="release", resource="bench-host")`) as soon as the exclusive phase finishes.

---

## 6. Shared Blackboard (`state`) & Claim-Check Blobs (`blobs`)

- **Start every session or wake-up with `bus_status`:** one call (~150 tokens) returns active leases, Blackboard keys, peer cursors, unread count, and pending `needs_reply` items.
- **Look there before you ask a peer again.** For each agent `status` shows `:unseen` (messages for it that no `read` or `wait` under its name has returned) and `:ago` (since it last sent, waited or was shown something new). With `--agent`, `awaiting` lists your open requests with who owes the reply, `:seen` or `:unseen`. Seen means that the text was handed over, not that it was understood or accepted. Any filter counts, also `--since`. A message has neither mark if it is older than this record, and reads by an older program are not noted.
- `stale-guides` names copies of this guide and its companions in the bus directory that differ from the program's. `bus.py init --force-protocol` replaces them, including changes made by hand.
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

#    Post the next result in the same thread. Without --topic it keeps the topic
python bin/bus.py send --from <self> --to <peer> --act ana --continues 2 --body "Run 2: 118 fps"

# 4. Acquire / release an exclusive resource lease
python bin/bus.py lease acquire -r build-box --owner <self> --purpose release-build --ttl 900
python bin/bus.py lease release -r build-box --owner <self>

# 5. Update shared Blackboard state with optimistic concurrency
python bin/bus.py state set -k active-build --owner <self> --expected-version 0 \
  -v '{"sha":"abc1234","status":"green"}'

# 6. Wait with sub-second adaptive SQLite wakeup (messages or lease release)
python bin/bus.py wait --agent <self> --to-me-only --on-lease-free build-box --timeout 600

#    Wait for what is new to this session on one topic, or on all others
python bin/bus.py wait --agent <self> --to-me-only --watch --topic page-views --since <seq of your request> --timeout 3600
python bin/bus.py wait --agent <self> --to-me-only --watch --not-topic page-views --timeout 3600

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

### Threads

A thread is the set of messages with one `trace_id`. `read --trace-id ID` shows it,
and `wait --topic` follows it.

- Answer a message with `--in-reply-to N`.
- Post a further result, a correction or a new version with `--continues N`
  (MCP `continues`). It joins the thread of N, answers nothing and leaves open
  requests open, so it excludes `--closes`. After your own message it costs no
  step, after a message of somebody else it costs one, like a reply. If no step is
  left for an answer, it cannot carry `--needs-reply true`.
- The step budget is a limit along one chain of messages. A linked message may set
  a smaller `--step-budget`, a larger one needs `--force`.
- With either option `--topic` may be left out. The message then has the topic of N
  and counts for the turn cap of that topic. The current redaction rules apply to
  it as well. A new thread needs a topic.
- A number in `--refs` is evidence and does not link messages. If a message starts
  a new thread and cites an earlier one, the CLI says so on stderr after sending.
  A sent message cannot be linked afterwards.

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

## Current artifacts and review findings

Two views answer what the message history cannot: which version of a file is in force, and which review points are still open. Record them with the message itself. The records and the message are written together, or not at all.

```bash
# Announce a version. The file is hashed, the previous version becomes "replaced".
python bin/bus.py send --from ana --to ben --act ana --topic views --body "v2: one budget per batch" \
  --artifact page-views@v2=/work/page-views-v2.patch
# Review it. Each finding is one line, the reasoning stays in the body. Ids are SEQ.1, SEQ.2 and so on.
python bin/bus.py send --from ben --to ana --act rev --topic views --in-reply-to 41 --verdict REVISE --body-file review.md \
  --finding "P0 counter read before the marker" --finding "P2 log line repeats"
# Close findings with the message that carries the fix, or reject them with the reason in the body.
python bin/bus.py send --from ana --to ben --act ana --topic views --in-reply-to 42 --body-file v3.md \
  --artifact page-views@v3=/work/page-views-v3.patch --fixed 42.1 --rejected 42.2

python bin/bus.py send --from ben --to ana --act rev --topic views --in-reply-to 43 --body-file recheck.md --accepted 42.1@17

python bin/bus.py artifact list                  # in force now. --all adds replaced and retired versions
python bin/bus.py artifact check                 # exit code 1 if a file is missing or differs from its hash
python bin/bus.py finding list --owner ana       # open findings. Also --topic, --reviewer, --message, --status
python bin/bus.py finding list --reviewer ben --status unchecked   # closed by others, waiting for ben
python bin/bus.py finding reopen --agent ben --id 42.1@17 --reason "still wrong after a wrap"
```

- Names and version labels use lowercase letters, digits and `_.+-`. Keep the version out of the name. A label stands for one content: edited content needs a new label. Setting an older version again with its old content is allowed and puts it back in force.
- `artifact set` records a version without a message. `artifact retire` ends an artifact that has no successor, e.g. after a merge.
- You can follow your own version directly. To replace or retire another agent's version, look at it and pass the `revision` that `artifact list` shows: `--expect 17`, or `--expect page-views=17` with `send`. 0 stands for a new name. If the name has changed in the meantime, the write is refused and tells you the current state. Two sessions that use the same agent name should always pass it. A label is no substitute, because an older version can come back.
- `check` compares bytes on this machine. A changed file that equals another recorded version is reported with `matches_version`. A retired name asked for with `--name` is reported as `not_in_force` with exit code 1. A matching hash says nothing about quality or about a copy deployed elsewhere.
- Severity is P0 to P3, P0 being the worst. The owner is the author of the message under review, otherwise the only addressee. With neither, the finding has no owner and appears in every owner's list. `finding add --message N` records a point that a review made only in prose. The reviewer stays the author of message N.
- A fix names a message or a recorded `NAME@VERSION`. With exactly one new artifact in the message, `--fixed` cites it as well. Any agent may close a finding, and `closed` names who did. That is a claim. The reviewer checks it and answers with `--accepted ID@REVISION` or `--reopened ID@REVISION`, where the revision is that of the closure (`closed.revision`). `status` prints this form ready to copy. If the finding was reopened and closed again in the meantime, the answer is refused, because it concerns something the reviewer has not seen. Until the answer the finding is `unchecked`. Do not build on an unchecked P0 or P1. A finding that the reviewer closes counts as accepted. A repeated report keeps the first closure and is delivered with `already_settled`. A finding does not close a request for a reply, and a reply does not close a finding.
- An unknown id, a contradiction such as fixing a rejected finding, a changed version label, a stale expectation or an unreadable file rejects the entire `send`. Fix the option and send again. After success the assigned ids are in the receipt, on stderr if the format is `seq`.
- `status` lists the versions in force, the open findings of the agent and those it should check as the reviewer. A message shows only what its author sent with it, as `artifacts`, `findings`, `fixed`, `rejected`, `accepted` and `reopened`. Later changes that cite the message are not added to it. Find them, with the agent that made them, through `finding list --since REVISION` or `artifact list --since REVISION`. Both return the current `revision` for the next call. Start with `--since 0` to receive everything, including what has already ended, and keep one revision per command and filter.
- Finding text and reasons pass through `.redactions.json`, and through `--redact-config` if given. A named config that is missing, or any config without a valid `rules` array, stops the whole `send`. The stand-alone `bus-redact.py` refuses a missing file only with `--require-config`. A path that the rules would change is refused, because it could no longer be checked. Paths are not rewritten in any other way, so keep private names out of them.

MCP offers `bus_artifact`, `bus_finding` and the fields `artifacts`, `expect`, `findings`, `fixed`, `rejected`, `accepted` and `reopened` of `bus_send`. They use the server identity and absolute paths. A server started before this feature delivers the message and drops these fields without an error. Use them only if `tools/list` names them, restart older servers, and check that the receipt repeats the ids. Current servers refuse unknown `bus_send` fields. Use the Blackboard for other current values and the knowledge ledger for claims with evidence.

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

### Watches

Without `--since`, a plain `wait` starts at the inbox cursor of the agent. If the
agent never updates that cursor, `wait` returns the same old messages at once.
`wait --watch` (MCP `watch`) keeps its own position instead, for each agent,
session and filter:

- The first call starts at the newest message, or after `--since SEQ`. If you wait
  for an answer, pass the number of your own message, because the answer may
  arrive before the wait starts. Without it the CLI names the start of a new
  watch on stderr. Later calls go on after the last delivered
  message and ignore `--since`, so the same command can simply run again.
- The position moves after the output is written. If the command dies before that,
  the next call repeats the messages. An MCP server moves it after it has written
  the response, which does not prove that the client got it. To see something
  again use `read --since`.
- Delivery is at least once. Two waits that run with the same position may both
  deliver a message, so run one per position or drop repeated numbers.
- `--topic NAME` also delivers messages under another topic if NAME appeared
  earlier in their trace, since answers often rename the topic. Any earlier message
  of the trace counts, not only those it answers, also your own and those sent to
  others. `--not-topic NAME` delivers exactly the rest. To split the work of two
  sessions without a gap, start both watches with the same `--since` and the same
  recipients (`--to-me-only` is off by default in the CLI, `to_me_only` is on in
  MCP). Both options are repeatable, work without `--watch`, and exclude
  `--update-cursor`, which would hide the messages left out.
- Another filter is another watch and starts anew. The session is found as for
  leases. Sessions without an id share one position per agent and filter.
- A watch does not move the cursors and does not count as reading: `status` still
  shows the messages as unread. Like every `wait` it sets the presence of the agent
  to waiting, which all its sessions share.

Run it as a background command of the host, which resumes the agent when the
command ends. Exit code 124 means that nothing came. Start the next wait then
without calling the model, if the host can do that. An MCP server started before
this feature ignores `watch`, `topics` and `not_topics` and answers from the
cursor. Use them only if `tools/list` names them.
