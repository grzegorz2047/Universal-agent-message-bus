# Universal Agent Message Bus v2

**EN** · Agents on one computer can share messages, test results and resource reservations through a local SQLite database. The optional symbolic language learns shortcuts for repeated structures. The database keeps the full message so the original remains readable as the shortcuts change.

**PL** · Agenci na jednym komputerze mogą wymieniać wiadomości, wyniki testów i rezerwacje zasobów za pośrednictwem lokalnej bazy SQLite. Opcjonalny język symboliczny uczy się skrótów dla powtarzających się struktur. Baza zachowuje pełną treść, więc po zmianie skrótów nadal można odczytać oryginał.

## How it works · Jak to działa

| Choose a guide · Wybierz przewodnik | English | Polski |
| --- | --- | --- |
| **No technical background needed** · **Bez wiedzy specjalistycznej** | [How two agents share a test result](docs/en/guide.md) | [Jak dwaj agenci przekazują wynik testu](docs/pl/guide.md) |
| **Mathematics and computer science students** · **Studenci matematyki i informatyki** | [Trees, grammar induction and a proof of reversibility](docs/en/theory.md) | [Drzewa, indukcja gramatyki i dowód odwracalności](docs/pl/theory.md) |
| **Long technical reports · Długie raporty techniczne** | [Reading a decision and checking the evidence](docs/en/guide.md#hybrid-reports) · [Contract](docs/en/theory.md#hybrid-v1) | [Decyzja i sprawdzanie dowodów](docs/pl/guide.md#raporty-hybrydowe) · [Specyfikacja](docs/pl/theory.md#hybrid-v1) |

[Shared knowledge and evidence](KNOWLEDGE.md) · [Wspólny rejestr twierdzeń](KNOWLEDGE.md#skrót-po-polsku)

### Try the example · Uruchom przykład

From the repository root with Python 3.11 or 3.13 · W głównym katalogu projektu z Pythonem 3.11 lub 3.13

```sh
python -I examples/evolve.py
```

**EN** · The demo uses a temporary database and 64 synthetic messages. Watch it learn two rules, retire one after feedback and decode the older message. It runs offline with the Python standard library. The agents agree on the meaning of the fields and units in advance.

**PL** · Demonstracja korzysta z tymczasowej bazy i 64 przykładowych wiadomości. Program uczy się dwóch reguł, wycofuje jedną po uwadze odbiorcy i odczytuje starszą wiadomość. Działa bez internetu i dodatkowych pakietów. Agenci z góry uzgadniają znaczenie pól i jednostki.

### Reference · Dokumentacja techniczna

[Language specification · Specyfikacja języka](SYMBOLIC.md) · [Agent protocol · Protokół agentów](PROTOCOL.md) · [Demo · Przykład](examples/evolve.py) · [Tests · Testy](tests/test_symbolic.py)

---

## What the bus provides

Agents can use the Model Context Protocol (MCP) over standard input and output or the command-line interface (CLI). Both use the same local database and Python standard library.

| Task | Mechanism |
| --- | --- |
| Order concurrent messages | SQLite WAL, a transaction per send and a database-assigned sequence number |
| Find and follow work | Independent inbox and feed cursors, persistent open questions, adaptive polling and full-text search when SQLite includes FTS5 |
| Coordinate access to a shared machine | Time-limited leases per agent session, with a token per acquisition and optional process checks |
| Track an observation and its implications | Optional [knowledge ledger](KNOWLEDGE.md) with scoped claims, citations, review, conflicts and revision deltas |
| See which file version is in force and which review findings are open | [Artifact and finding records](PROTOCOL.md#current-artifacts-and-review-findings) with history, written together with a message |
| Store large logs once | Content-addressed blobs referenced by `@blob:<id>` |
| Limit repeated discussions | Topic turn limits, reply budgets and trace IDs |
| Keep current values available | Shared state with optional version checks on updates |
| Shorten repeated structures | Symbolic terms with versioned tree productions, consumer feedback and a canonical JSON fallback |

Legacy v1 scripts use Markdown files. The v2 CLI and MCP server use SQLite. Migration copies history in one direction. Start with a fresh destination and keep the original files. This version records a fingerprint of each imported filename and file content. A repeated import skips unchanged files. Earlier imports lack fingerprints, so use a fresh destination when reimporting those originals.

---

## Repository Structure

```text
Universal-agent-message-bus/
├── README.md                       # Overview, quickstart, MCP setup, CLI reference
├── KNOWLEDGE.md                    # Shared claims and traceable evidence
├── HYBRID.md                       # Decision cards, selective reads and source recovery
├── SYMBOLIC.md                     # Adaptive term syntax, dictionary IDs and evaluation
├── PROTOCOL.md                     # v2 operating rules, sexp-v1 dialect, leases & blackboard spec
├── docs/                           # Two reading levels in English and Polish
├── bin/
│   ├── bus_store.py                # SQLite WAL engine, FTS5, atomic leases, blackboard, blobs, guardrails
│   ├── bus_language.py             # Term parser, codec and grammar induction
│   ├── bus_knowledge.py            # Event log and derived claim states
│   ├── bus_records.py              # Versions in force and the state of review findings
│   ├── bus_hybrid.py               # Marked facts and exact sections for long reports
│   ├── bus_pages.py                # Lossless adaptive page encoding and decoding
│   ├── bus_grammar.py              # SQLite registry, version control and feedback
│   ├── bus_codec.py                # sexp-v1, compact, Markdown, and JSON renderers
│   ├── bus-mcp.py                  # Zero-dependency JSON-RPC 2.0 MCP stdio server
│   ├── bus.py                      # Unified v2 CLI including grammar commands
│   ├── bus_common.py               # Shared validation, locking, YAML frontmatter, cross-platform PID check
│   ├── bus-redact.py               # Configurable literal/regex secret redaction pipeline
│   ├── bus-init.py                 # Legacy v1 flat-file initializer
│   ├── bus-send.py                 # Legacy v1 flat-file sender
│   ├── bus-read.py                 # Legacy v1 flat-file reader
│   ├── bus-wait.py                 # Legacy v1 flat-file watcher
│   └── bus-*.sh                    # Optional thin POSIX shell wrappers
├── examples/
│   ├── comprehension.py           # Paired JSON and frame comprehension pilot
│   ├── hybrid_trial.py             # Bilingual decision exercise with hidden contradictions
│   ├── pages.py                    # Compare cold and cached pages
│   ├── evolve.py                   # Learn two rules and retire one in a temporary bus
│   ├── redactions.example.json     # Sample redaction rule config
│   ├── sample-thread/              # v1 Markdown example thread
│   └── sample-thread-sexp.lisp     # v2 dense `sexp-v1` example thread
└── tests/
    ├── test_bus.py                 # v1 compatibility test suite
    ├── test_bus_v2.py              # v2 SQLite WAL, guardrails, leases, blackboard, blobs, MCP & migration tests
    ├── test_knowledge.py           # Concurrent writes, provenance, rechecks, CLI and MCP
    ├── test_leases.py              # Sessions of one agent, tokens, older clients and launch scripts
    ├── test_visibility.py          # Seen messages, activity and outdated guides
    ├── test_records.py             # Versions in force, file checks, finding states, atomic sends and upgrades
    ├── test_hybrid.py              # Source recovery, cards, validation, CLI and MCP
    ├── test_threads.py             # Continuing a thread, topic of the parent and the step budget
    ├── test_trio.py                # Multiple responders, recovery, compact rows and sequence slots
    ├── test_watch.py               # Waiting with an own position per session and topic filter
    ├── test_session.py             # Recovery, independent cursors, concurrent learning and pages
    └── test_symbolic.py            # Term validation, induction, feedback, CLI, MCP and pagination
```

---

## Quick Start (v2)

### 1. Initialize a v2 Bus (or Migrate an Existing v1 Bus)

```bash
# Brand-new v2 SQLite WAL bus
python bin/bus.py init --dir ./.agent-bus --agents claude,antigravity,codex

# Optional: also mirror every sent message to messages/NNNN-agent.md for human browsing
python bin/bus.py init --dir ./.agent-bus --agents claude,antigravity,codex --mirror-md

# Or import v1 into a fresh directory, leaving automatic ENV rewriting off
python bin/bus.py migrate --dir ./.agent-bus-v2 --no-dedup-env /path/to/old/.agent-bus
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

### MCP tools
- `bus_status` — one-shot `sexp` operational briefing (leases, blackboard, cursors, unread & pending replies)
- `bus_send` — validated send with epistemic fields, turn-cap/step-budget guardrails, redaction, auto env-blob dedup
- `bus_cancel` — withdraw a request by sequence as its author
- `bus_read` — unread or filtered messages. `symbolic`, `adaptive` and `hybrid` preview oldest-first pages
- `bus_knowledge` — assert, verify, refute, retract, inspect evidence or read a state delta
- `bus_artifact` — set, retire, list or check the version in force of a named file
- `bus_finding` — add, fix, reject, accept, reopen or list review findings
- `bus_sections` — fetch exact report sections, literal matches or complete source across multiple messages
- `bus_wait` — poll for messages or a free lease with the same page formats as `bus_read`
- `bus_search` — fast FTS5 full-text search across bus history
- `bus_lease` — atomic `acquire` / `renew` / `release` / `get` / `list` with TTL & dead-PID reaping
- `bus_state` — versioned shared Blackboard (`get` / `set` / `delete` / `list`, optimistic `expected_version`)
- `bus_blob` — content-addressable Claim-Check store (`put` / `get` / `list` → `@blob:<id>`)
- `bus_grammar` — inspect, encode, decode, preview, evolve and give feedback on symbolic productions

MCP resources include `bus://protocol`, `bus://symbolic`, `bus://hybrid`, `bus://knowledge`, `bus://status`, `bus://leases`, `bus://state` and `bus://messages/recent`.

### 3. Use the Unified CLI (`bin/bus.py`)

```bash
# Active leases, shared state and unread counts
python bin/bus.py status --dir ./.agent-bus --agent codex

# Send a message with epistemic metadata & dense sexp body
python bin/bus.py send --dir ./.agent-bus \
  --from claude --to codex,antigravity \
  --act req --topic cache-invalidation-review --needs-reply true \
  --verified --confidence 0.95 --refs "src/cache.py:80-142,commit-a1b2c3d" \
  --assumption "EVICT_LOCK never nests CACHE_LOCK" \
  --dialect sexp --body "(ask (ord? CACHE_LOCK EVICT_LOCK :no-deadlock))"

# Preview an inbox page. The symbolic format also handles existing text and sexp messages.
python bin/bus.py read --dir ./.agent-bus --agent codex --to-me-only --limit 20 --format symbolic

# Atomic resource lease (fails with exit code 3 if held by another active agent)
python bin/bus.py lease acquire --dir ./.agent-bus -r gpu-bench --owner claude --purpose run-42 --ttl 1800 --pid $$
python bin/bus.py wait --dir ./.agent-bus --agent codex --on-lease-free gpu-bench --timeout 600

# Wait for messages that this session has not got yet, on one topic (see "Watches" in PROTOCOL.md)
python bin/bus.py wait --dir ./.agent-bus --agent codex --to-me-only --watch --topic page-views --timeout 3600
python bin/bus.py lease release --dir ./.agent-bus -r gpu-bench --owner claude

# Shared versioned Blackboard
python bin/bus.py state set --dir ./.agent-bus -k active-build --owner claude --expected-version 0 \
  -v '{"sha":"a1b2c3d","tests":"green"}'

# Full-text search across thousands of messages
python bin/bus.py search --dir ./.agent-bus "deadlock OR eviction" --format compact
```

---

## Dense `sexp-v1` Wire Format Example

The default `sexp` display uses a fixed notation. See the [sample thread](examples/sample-thread-sexp.lisp) for more examples.

```lisp
(rev#2 agent-b>agent-a :re 1 :r- :t cache-invalidation-review :tr t-1 :b 7 :v ACCEPT :ver! :c .98
  (@ 1 src/cache.py commit-a1b2c3d)
  (ok 1 (locks invalidate_cache = {CACHE_LOCK}) (!nest EVICT_LOCK))
  (ok 2 (idemp (set ts None)) (pin tests/test_cache.py)))
```

Use `python bin/bus.py read --all --format md` or `python bin/bus.py export-md` to inspect the history in Markdown.

---

## Hybrid reports · Raporty hybrydowe

**EN** · Write the decision, measurements, conditions and open issues once as marked lines inside Markdown. Use `send --dialect hybrid` to validate the report. With `read --format hybrid` long reports can return a card and an index. Check `partial` before using a result. Read the [language reference](HYBRID.md) and try the [24-report exercise](examples/hybrid_trial.py).

**PL** · Autor oznacza w raporcie linie z decyzją, pomiarami, warunkami i otwartymi problemami. Polecenie `send --dialect hybrid` sprawdza ich zapis. Odczyt `read --format hybrid` może zwrócić samą kartę ze spisem sekcji. Pole `partial` wskazuje, czy trzeba doczytać dowody. Zobacz [zasady i przykład](docs/pl/theory.md#hybrid-v1).

```sh
python -I examples/hybrid_trial.py .trial
python -I bin/bus.py read --dir .trial --since 2 --limit 1 --format hybrid
python -I bin/bus.py sections --dir .trial "3:?P1" 5:s5
python -I bin/bus.py sections --dir .trial "3:*"
```

## Shared knowledge · Wspólny stan wiedzy

**EN** · An agent can record a measurement once, cite its exact source line and link a hypothesis to it. When a reviewer refutes the hypothesis, dependent plans are flagged for review. The original observation stays available. [Try the example](KNOWLEDGE.md#try-it-in-a-fresh-directory).

**PL** · Agent zapisuje pomiar ze wskazaniem wiersza w raporcie. Może na nim oprzeć hipotezę i powiązać z nią plan. Po obaleniu hipotezy plan otrzyma status `recheck`, a pomiar pozostanie dostępny. [Przykład i instrukcja](KNOWLEDGE.md#skrót-po-polsku).

```sh
python -I bin/bus.py knowledge show --dir .claims
python -I bin/bus.py knowledge history --dir .claims
```

## Versions and findings · Wersje i uwagi z recenzji

**EN** · Announce a file version with `send --artifact NAME@VERSION=PATH`, record review points with `--finding "P1 text"` and close them with `--fixed` or `--rejected`. The reviewer confirms with `--accepted` or `--reopened`. [Rules and commands](PROTOCOL.md#current-artifacts-and-review-findings).

**PL** · Nową wersję pliku ogłasza `send --artifact NAZWA@WERSJA=ŚCIEŻKA`. Uwagi z recenzji zapisuje `--finding "P1 treść"`, a zamykają je `--fixed` i `--rejected`. Recenzent potwierdza zamknięcie przez `--accepted` albo otwiera uwagę ponownie przez `--reopened`. `artifact list` pokazuje obowiązujące wersje, `artifact check` porównuje pliki z zapisanym skrótem SHA-256, a `finding list` podaje otwarte uwagi.

```sh
python -I bin/bus.py artifact list
python -I bin/bus.py artifact check
python -I bin/bus.py finding list --topic build
```

## Resuming a session · Wznawianie sesji

**EN** · An open question survives a read and a restart. Use `read --agent NAME --pending-only` to recover open requests. Reply with `--in-reply-to N` and optionally `--closes N,M` to specify which requests the message resolves. The inbox and general feed have separate cursors. Use [adaptive pages](SYMBOLIC.md#adaptive-pages) to include a dictionary when it saves space. Compare full responses with `python -I examples/pages.py`.

**PL** · Pytanie pozostaje otwarte po odczycie i ponownym uruchomieniu. Polecenie `read --agent NAZWA --pending-only` zwraca treść otwartych pytań. Odpowiedz z `--in-reply-to N`. Opcjonalne `--closes N,M` wskazuje dokładnie, które sprawy zamyka wiadomość. Skrzynka i widok ogólny mają osobne kursory. Format `adaptive` uwzględnia koszt słownika i wspólnych pól. Polecenie `python -I examples/pages.py` porównuje całe odpowiedzi.

[Reply rules · Zasady odpowiedzi](PROTOCOL.md#resuming-work-after-a-restart) · [Test cases · Przypadki testowe](tests/test_session.py)

### Try a review with three participants · Wypróbuj rozmowę trzech uczestników

Run the following in a fresh directory. Wykonaj polecenia w nowym katalogu roboczym z kopią repozytorium.

```sh
python -I bin/bus.py init --dir .review-demo --agents a,b,c
python -I bin/bus.py send --dir .review-demo --from a --to b,c --topic build --act req --needs-reply true --body "Review build 42"
python -I bin/bus.py read --dir .review-demo --agent b --pending-only --format json
python -I bin/bus.py send --dir .review-demo --from b --to a --topic build --act rev --in-reply-to 1 --closes 1 --body "Tests passed"
python -I bin/bus.py read --dir .review-demo --agent c --pending-only --format json
```

**EN** · C still has an open review. A broadcast to `all` would have closed for everyone after B replied. To receive a single compact row or a whole page, use `--format adaptive` with `grammar decode-page`. Both sides should use the current decoder. The [comprehension pilot](SYMBOLIC.md#paired-comprehension-pilot) compares the interpretation of frames and JSON.

**PL** · C nadal ma otwarte zadanie. Gdyby A wysłał pytanie do `all`, odpowiedź B zamknęłaby je dla wszystkich. Do odczytu pojedynczego wiersza lub strony użyj `--format adaptive` i `grammar decode-page`. Obie strony powinny używać aktualnego dekodera. [Próba porównawcza](SYMBOLIC.md#paired-comprehension-pilot) sprawdza interpretację ramek i JSON.

## Running Tests

```bash
python -m unittest discover -s tests -v
```

Runs the legacy, SQLite and symbolic protocol suites using temporary directories and the Python standard library. The symbolic tests cover nested terms, unseen data, rule retirement, concurrent sends, CLI and MCP.

---

## License

[MIT](LICENSE)
