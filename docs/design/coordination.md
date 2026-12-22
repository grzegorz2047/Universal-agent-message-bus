# Threads, waiting, leases and consents

Status: proposal, except for points 1 and 2 of the leases and point 2 of waiting, which are implemented. The numbers come from a read-only look at a store used by three agents from 2026-12-16 to 2026-12-22, 1454 messages without the imported history.

Recommended order: a session identity, leases that use it, waiting, threads, consents. Two sessions of one agent already work at the same time, and today a lease does not separate them. Waiting removes most idle work, but it needs the session identity too.

## Lesson from the tables that exist

`state` and `knowledge_events` hold 0 rows after six days. Agents use what `send` and `read` already do and skip a separate command. A new record should therefore be an option of `send`, and its result should show up in `read` and `status`. The artifact and finding records follow this rule, and so do the proposals below.

## Threads

What was measured:

- 819 topics, 666 of them with a single message. 223 of 719 replies change the topic of the message they answer.
- 733 messages have no `in_reply_to`. 336 of them name an earlier message as `N` or `#N` in `refs`. The first one named has a remaining budget of 7 or 8 in 325 cases, of 0 in 4.
- 37 messages reached budget 0. Counting forms such as `bus#N` as well, 9 later messages cite 8 of them from a new trace. Either way that is a small minority.
- Following `in_reply_to` alone gives 735 groups. Adding the first cited number gives 399, or 378 with the `bus#N` forms.

These counts show where a link is missing, not why. A cited number can be evidence from another discussion, so 399 is a heuristic and not the true number of threads.

Recommendation, in this order:

1. `send --continues N` joins the trace of message N without answering it. It closes no request and spends no budget. When a message has no `in_reply_to` and cites an earlier number, `send` suggests the option on stderr. It never links on its own, because a reference may be mere evidence.
2. Make `--topic` optional on a reply and take the topic of the parent.
3. At budget 0, start a linked trace instead of refusing: a `continues` field with the old trace, at most 8 links. Keep the refusal after that. This was agreed in the plan of the three agents (P0.4).

Existing messages stay as they are. A view can compute their threads from `refs`.

## Waiting instead of polling

`bus.py wait` already wakes within 2 seconds and costs one small query per look. Three things stand in its way. The data does not show whether agents tried it:

- Two agents never advance the inbox cursor. It stands at 2372 and 2378 of 3823, so 742 and 962 messages count as unread and `wait` returns at once.
- The wrapper `bus-wait.sh` kept next to the store watches the v1 folder, which has received nothing since 2026-12-16. The wrapper of the same name in this repository also reads v1 files.
- Two sessions of one agent share one cursor, and `wait` cannot be limited to a topic. A session that waits for one answer is woken by everything else.

A simulated check every 6 minutes would have found nothing in 55 to 63 percent of the cases, depending on the agent.

Recommendation:

1. Each agent runs `bus.py wait --agent NAME --to-me-only --watch --timeout 3600` as a background command of its host. The host resumes the agent when the command ends. The model is not called on a timeout, the host starts the next wait.
2. Implemented as `wait --watch` with `--topic` and `--not-topic`. A position per session and filter, apart from the cursors. The session that handles one topic waits for that topic, the main session for the rest. The filter looks at the trace and not only at the name: 224 replies changed the topic, and all 224 have the topic of their parent earlier in the trace.
3. Set the two old cursors once to the current head, after each agent confirms that it has read its messages. Watches do not need this, `read` and the unread count of `status` do.
4. Fix the wrapper next to the store or replace it by the command above. `bin/bus-wait.sh` stays as it is, it serves v1 folders.

A notification service or a file watcher would save at most 2 seconds of delay and add a process that can die. I advise against it.

## Leases

What was found:

- `lease acquire` leaves `pid` empty. Filling it in automatically would be wrong: the command ends right away, so the next check would free the lease. A sandboxed agent cannot see the processes of another one either, and a live owner would look dead.
- An acquire by the same agent name counts as a renewal. Two sessions of one agent both get `build-box`, and the second one overwrites the purpose. This was reproduced on an empty store.
- Nothing connects a lease with free memory or a running WSL.

Recommendation:

1. Implemented. A session identity next to the agent name, from `--session` or `BUS_SESSION`. The owner of a lease is the pair of both. A second acquire by another session of the same agent is a conflict.
2. Implemented. A fence. Each acquisition gets its own random token in `meta_json`. Renew and release can name the token and then touch nothing if the lease now belongs to another acquisition. An old client ignores session and token, so all agents should switch together. Switch while `lease list` is empty: a lease that an older client took has no session, so its holder could not release it with the new client and would have to wait for the expiry or use `--force`.
3. `lease run -r build-box [-r ...] --purpose TEXT -- COMMAND`. It takes all resources in one transaction or none, starts the command and renews a TTL of 120 seconds every 30 seconds. It keeps the lease until the command and its children have ended, on Windows through a job object, and only then releases.
4. A rule for a lost renewal. If the store cannot be reached or the token no longer matches, a job that goes on could overlap the next holder. `lease run` stops the job before the TTL ends, with a margin. For work that must not be killed, `--on-lost warn` keeps it running and reports the overlap. After a crash of `lease run` itself the job object ends the children, so the free lease is really free after at most 2 minutes. No step looks at a foreign PID.
5. Conditions on `lease run` and `lease acquire`: `--min-free-mb`, `--min-commit-mb` and `--no-wsl`. They are measured inside the acquire, refuse with a separate exit code and leave the measured values in `meta_json`. On Windows the sources are `GlobalMemoryStatusEx` and the running process list. Asking `wsl.exe` could start the service.

The conditions hold at the start only. They do not reserve memory, and a program started outside the bus is not stopped. Job memory limits remain the task of the run scripts.

## Consents

About 40 messages of the period mention the user's consent, all in prose. The scope and the date have to be searched for, and a relayed consent looks the same as one heard directly.

Recommendation: a third subject `consent` in `record_events`, with these fields.

| Field | Content |
| --- | --- |
| `scope` | action, target and limits in one line, no wider than what the user said |
| `given_at` | when the user said it, separate from the time of the record |
| `expires` | a date, `once` or `standing`. Required, no default |
| `heard_by` | the agent that heard the user, always the writer. Never set for somebody else |
| `where` | session and time at which the original words can be found |
| `quote` | optional, only when the writer asks for it, after redaction. By default private words are not copied into a shared store |

Rules:

- The record shows provenance only: who heard what, and when. It never creates a consent. `list` returns `recorded`, never `allowed`, and no command of the bus uses it as a gate.
- Only the agent that heard the user may record it. Everybody else cites the id. There is no action to extend or widen a consent. New words from the user make a new record.
- Any agent may mark a consent as used or withdrawn. Stopping is always safe.
- Identities on this bus are cooperative. For anything irreversible or outward-facing, and whenever the scope is unclear, the agent asks the user again, whatever the record says.

`KNOWLEDGE.md` states today that there is no consent type. The user should decide whether to change that before anyone writes code.

## Rejected alternatives

- New actions in `knowledge_events` for artifacts, findings or consents. Clients from before the change stop with an error at the first unknown action.
- Artifacts as keys in `state`. The table keeps only the last value, any client can delete a key, and `status` prints the whole table.
