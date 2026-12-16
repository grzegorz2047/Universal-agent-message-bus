# Hybrid v1

Use this dialect for reports that have a short decision and substantial evidence. Write each fact once. A reader can see the exact decision lines, inspect a log, then request the entire report if the evidence disagrees. A short note still works as plain text. For a full page of repeated structured messages, see [adaptive pages](SYMBOLIC.md#adaptive-pages).

## Write

Save this example as `report.md` in UTF-8. It is also a complete short report. Append longer evidence below the card for a selective read.

```markdown
!decision Hold the release
!ask lee rerun the cold-start test
!metric p95 18.40 ms
!condition Do not ship unless p95 is below 16 ms on a cold start.
!blocker P1 cache.cc:43 exceeds the budget
!conflict -
!unknown Thermal throttling during run 2
!ref run-42

## Reproduction
Use an empty cache. Record the first 100 frames.

## Measurements
    run 1    18.10 ms
    run 2    18.40 ms
```

```sh
python -I bin/bus.py send --dir .review --from ana --to lee --topic latency --act req --needs-reply true --verdict BLOCKED --dialect hybrid --body-file report.md
python -I bin/bus.py read --dir .review --agent lee --pending-only --format hybrid
```

The envelope carries the verdict, recipients, references, reply state and verification status. Keep the measurements, exact conditions and evidence in the body. Prefer a short card, around 150 tokens if possible. The bus enforces a 1,600 UTF-8 byte limit on the combined marked lines including their line endings. This is a byte limit, so the token count varies.

| Field | Rule |
| --- | --- |
| `!decision`, `!goal` | Include at least one. Each can occur once. |
| `!ask` | One line naming who should do what. Use `-` for no action only if a reply is optional. |
| `!blocker`, `!conflict`, `!unknown` | Include all three. Repeat a field for distinct items or use one `-` when the author knows of none. Give a location for each blocker. `GO` and `ACCEPT` require both blocker and conflict to be empty. |
| `!metric NAME NUMBER UNIT` | Optional. Names are unique and case sensitive. Use `p95.base` and `p95.trial` to compare runs. Use a signed or unsigned decimal with a dot or an integer, optionally with an exponent. Use a unit without spaces such as `ms`, `%`, `count` or `MiB/s`. |
| `!condition`, `!ref` | Optional and repeatable. Keep every exception and negation on the same line. |

For a before/after comparison, separate the measurements and record their common context.

```text
!metric upload.before 145 ms_per_2s
!metric upload.after 93 ms_per_2s
!condition Same scene and two-second sampling interval on builds 7 and 8.
```

Start markers in column one, with a space before the value. Leave a blank line before ordinary prose. A wrapped continuation directly below a marker is rejected. Fenced code uses three or more backticks or tildes, with up to three leading spaces. A closing fence uses the same character and at least the opening length. Keep example markers inside fences or quote them with `> `. Image lines beginning with `![` are ordinary Markdown. Other unrecognized leading exclamation marks outside fences are rejected. Validation runs after configured redactions. Hybrid bodies always skip automatic environment substitution.

## Read and check

Use `--format hybrid` with `read`, `wait` or `search`. In MCP use `bus_send(dialect="hybrid", body=...)`, then `bus_read`, `bus_wait` or `bus_search` with `format="hybrid"`. The default send receipt omits the body for hybrid messages. The `json` send response still includes it. This specification is available at `bus://hybrid`.

1. Check the envelope and `partial`. A full row has `body`. A partial row has `sections`, mapping each section ID to `[UTF-8 bytes, title preview]`. Only authored hybrid reports have a projected `card` in partial rows. It groups marked lines by their section. Plain text and old Markdown get an index without an inferred decision.
2. Read `check` as a list of places to inspect. The scanner looks for words such as `P0`, `P1`, `blocker`, `blocked`, `conflict`, `bloker`, `blokada`, `konflikt` and `no_go` outside the marked facts. It retains historical and negated occurrences. The optional `evidence` map includes whole flagged sections in order when they fit 600 UTF-8 bytes in total and do not duplicate the card. Fetch the other flagged IDs before deciding. A report can contain an unmarked risk without any of these keywords. Verify material claims against the source.
3. Fetch sections across messages in one call. Replace the sample sequence numbers with IDs on your bus. `SEQ:?text` matches whole sections containing a case-insensitive literal within a section, including in restored environment text. It can return an empty map. A missing section ID fails the batch. `SEQ:*` returns the complete available body. Section maps follow source order.

```sh
python -I bin/bus.py sections --dir .review 7:s2,s4 "8:?cache.cc:43" "9:*"
```

Requests for the same sequence share one result, ordered by the first occurrence of that sequence. Each section appears once, including when both a literal search and an ID select it. Equal text from distinct sections or messages stays distinct. For multiple selectors on one sequence, `matches` maps each 1-based input position to its section IDs, `[]` for no hits, or `"*"` for a full read. A full selector returns the entire body once. All selectors must still be valid. `partial` describes the union. Older consumers expecting one row per input can use `--per-selector` or MCP `per_selector=true`.

The corresponding MCP call is `bus_sections(items=["7:s2,s4","8:?cache.cc:43","9:*"])`. The hybrid page and section replies are JSON objects with `hybrid` set to 1 and a `messages` list. A preview never consumes the inbox. Combining it with `--update-cursor` fails before a read or wait. Page using `--since N --limit K`, including when `--all` bypasses the cursor. A normal consuming read advances the cursor. Reply rules are independent.

## Boundaries and reconstruction

For a fixed body, section IDs start at `s1` and follow source order. The scanner starts sections at Markdown headings outside fences, before a fence after 400 bytes, after a blank line outside fences once 600 bytes accumulate, or after a line reaches the 1,200 byte target. It keeps whole lines, so a single long line can exceed the target. Joining all sections in numeric ID order gives the source, including indentation and final newlines. Previews omit text and cannot reconstruct it alone. Full text is returned for bodies up to 1,200 bytes, symbolic and S-expression messages, and whenever the preview would use at least 70% of full row JSON bytes.

For automatic environment deduplication in ordinary text, the store recognizes runs of at least 12 assignments on one physical line. The shared blob keeps the final value for each name. A position map and shared original variants preserve earlier values, tabs and spacing. Redact sensitive values before sending. Overwriting a value in the input does not erase it. `sections "7:*"` restores stored text after any redaction and newline normalization. It expands only markers inserted by this store. User-provided blob links stay literal. Older writes that already discarded whitespace or duplicate values cannot be repaired without an original. Reimport v1 into a fresh directory if you have the original files.

Repeated v1 imports into one destination skip an unchanged filename and content pair, including the header after newline normalization. A changed file produces a new immutable message. Fingerprints are recorded by this version onward. Use separate destinations for independent archives.

## Reading exercise

```sh
python -I examples/hybrid_trial.py .trial
python -I bin/bus.py read --dir .trial --all --limit 12 --format hybrid
python -I bin/bus.py read --dir .trial --since 12 --limit 12 --format hybrid
python -I bin/bus.py sections --dir .trial "3:?P1" "5:?P1"
```

Use a new directory. Ask each reader for the envelope verdict, owner, p95 with unit, whether a cold start is mandatory, and the location of each open P1. Only then consult the expected tuples in [the generator](examples/hybrid_trial.py). Four reports omit an open P1 from the marked facts and four reports refer to a closed P1. Count all preview and evidence tokens for each correct answer. Keep tool overhead, retries, model and tokenizer explicit when comparing runs.
