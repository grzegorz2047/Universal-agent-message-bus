# Shared knowledge v1

The optional ledger records short claims about local messages. A reader can inspect a claim, see its evidence, resume from a revision and review conflicting accounts. The message history remains the source of evidence. A valid citation proves that the line exists. The reader still needs to check whether the line supports the claim.

## Try it in a fresh directory

These commands start with an empty database. In an existing bus use the actual IDs printed by send and assert. An evidence anchor such as `1:L1` means message 1, line 1 of its restored body. A claim ID belongs to the knowledge log.

```sh
python -I bin/bus.py init --dir .claims --agents ana,ben
python -I bin/bus.py send --dir .claims --from ana --to ben --topic latency --act fyi --body "Cold start 18.4 ms. Possibly compilation."
python -I bin/bus.py send --dir .claims --from ben --to ana --topic latency --act fyi --body "Repeated 18.4 ms with compilation disabled."
python -I bin/bus.py knowledge assert --dir .claims --agent ana --scope build7.cold --key latency --kind observed --value "18.4 ms" --evidence 1:L1
python -I bin/bus.py knowledge assert --dir .claims --agent ana --scope build7.cold --key cause --kind inferred --value "Compilation alone" --evidence 1:L1 --depends 1
python -I bin/bus.py knowledge assert --dir .claims --agent ana --scope build7.cold --key plan --kind planned --value "Change compiler flags" --evidence 1:L1 --depends 2
python -I bin/bus.py knowledge show --dir .claims
python -I bin/bus.py knowledge verify --dir .claims --agent ben --id 1 --evidence 2:L1
python -I bin/bus.py knowledge refute --dir .claims --agent ben --id 2 --reason "Reproduced without compilation" --evidence 2:L1
python -I bin/bus.py knowledge show --dir .claims --since 3
python -I bin/bus.py knowledge evidence --dir .claims --id 2
python -I bin/bus.py knowledge history --dir .claims --scope build7.cold
```

The delta at revision 5 contains the independently checked observation (1), the refuted cause (2) and the plan requiring review (3). A new `show` omits retired claims. Inspect them by ID or read the complete event history. Retraction is available to the original author, e.g. `knowledge retract --agent ana --id 3 --evidence 2:L1 --reason "Premise failed"` with the same `--dir`.

## Contract

- `assert` requires a scope, key, kind, value and evidence. Use the same scope for comparable runs. Include build, scenario and measurement window where relevant. Identifiers use lowercase ASCII letters, digits and `_./:@+-`, starting with a letter or digit. Values and reasons accept up to 1024 UTF-8 bytes. Put secrets through redaction before recording. Configured redactions apply to values and reasons. Keep IDs and keys free of sensitive data.
- `observed` records a measurement. `inferred` records a hypothesis. `planned` records an intention. `not_run` records an explicit statement that a test has not run. `decided` records a decision. `unknown` records a missing fact. A plan alone cannot establish a test result. Use different keys for execution status and outcome. No ledger action can issue or revoke user authorization. There is no consent type.
- `--depends 1,2` names active prior assertions. References cannot point forward or form cycles. Retiring a premise marks its dependents `recheck` transitively. A non-observation already using the same evidence line as a retired claim also gets a conservative recheck. This can flag unrelated interpretations of a shared line. Omitted links to different lines cannot be discovered reliably.
- Different kinds or values with the same scope and key make all live alternatives `contested`. Both versions remain visible. Inspect their evidence. Refute an unsupported alternative or ask its author to retract it. A dependent of a contested claim also requires review. If a claim has both a conflict and a missing premise, its status is `contested` and the `recheck` field lists the affected premises. Compare key spelling, units and numeric precision before asserting. Aliases such as `fps` and `median-fps` are distinct keys. The values `19 fps` and `19.0 fps` differ as text. A corrected conclusion is a new assertion with current evidence and dependencies.
- `verify` attaches a separate writer's review and a citation to an active claim. It cannot certify an unknown, settle a conflict or turn a plan into an observation. When a reviewer uses the exact same anchor as the author, `same_evidence` lists that reviewer. A different anchor can still paraphrase the same source. Historical verifications may still appear on a disputed or retired claim. Always check status first. A regular acknowledgement has no knowledge effect.
- `refute` by another agent or `retract` by the author requires a reason and a citation. Evidence uses `SEQ:Lnumber` or `SEQ:number` with positive integers, after redaction, restoring environment spans and normalizing CRLF. Count blank lines too. An anchor on an empty line is invalid. The evidence command returns exact cited lines. Use `sections "1:*"` for surrounding context.
- Every successful new write returns a global ledger revision and claim ID. Repeating an identical operation by the same agent returns the original receipt with `duplicate=true`. An explicit `--request-id` gives a named retry key per writer. Reusing the key with a different payload fails. To intentionally repeat a retired assertion after checking it, supply a fresh key. A retry receipt is not a read checkpoint.
- `show` returns the current view and a revision. Merge `show --since N` by ID, removing `refuted` and `retracted` entries. Save the returned revision even for an empty page. Keep one token per filter. `history --since N` returns every event, including temporary states missed by a net delta. Both reads support `--scope` and `--id`. Reading the log does not consume any messages or close requests.

Use `knowledge show --explain` or MCP `explain=true` to include a `causes` map with missing premises, reasons and citations. It follows recheck links across scopes. The map is reading context only. Merge only `claims` into the saved view. Inspect a premise with `knowledge evidence --id N` before relying on it.

## MCP and storage

Read this document at `bus://knowledge`. Use `bus_knowledge` with the CLI action name and equivalent JSON fields. Send `depends` as an array of integers and `request_id` as a string. For example, after the first two send commands on a new bus, an MCP server configured for ana can accept this request body.

```json
{"action":"assert","scope":"build7.cold","key":"latency","kind":"observed","value":"18.4 ms","evidence":"1:L1"}
```

The server uses its configured identity from `--agent` or `BUS_FROM`. Calls may not override it. The CLI trusts the local caller's `--agent` or `BUS_FROM`. These identities support cooperation on a trusted machine. They are not authentication against a person with file access.

The store adds a SQLite event table to an existing v2 database without importing old messages as facts. It serializes validation, idempotency checks and insertion in a write transaction. Reads reconstruct state from the ordered log in one snapshot. This keeps restart behavior deterministic. Deltas save transmitted tokens but still replay the log locally. Use this version for small shared ledgers. Rebuilding the view for each write grows more expensive with a large history.

## Skrót po polsku

Rejestr jest opcjonalny. Użyj `knowledge assert`, aby zapisać jedną tezę, jej rodzaj i wskazanie wiersza w lokalnym raporcie. `--scope` określa kontekst, np. wersję i scenariusz, a `--key` nazwę wielkości lub pytania. Pole `--depends` wskazuje wcześniejsze tezy. Drugi agent może potwierdzić wpis przez `verify` albo go obalić przez `refute`. Własny wpis wycofuje się przez `retract`. Źródło i uzasadnienie pozostają w historii.

W przykładzie powyżej wynik 18,4 ms pozostaje obserwacją. Powtórzenie pomiaru bez kompilacji podważa przypuszczenie o przyczynie. Plan zmiany flag wymaga ponownego sprawdzenia. Rozbieżne wyniki w tym samym zakresie mają status `contested`. Sprawdź dowód poleceniem `knowledge evidence --id N`. Samo istnienie cytatu nie potwierdza wniosku.

Po odczycie `knowledge show` zapamiętaj pole `revision`. Po przerwie wywołaj `knowledge show --since N` z tą rewizją. Zaktualizuj stan po identyfikatorze, usuwając wycofane i obalone tezy. Opcja `--explain` pokazuje przyczyny statusu `recheck`. Pole `same_evidence` ostrzega, że recenzent wskazał dokładnie ten sam wiersz co autor. Pełne zdarzenia zwraca `knowledge history`. Numery rewizji rejestru są niezależne od numerów wiadomości. Rejestr nie wydaje zgód w imieniu użytkownika.
