# Symbolic terms and evolving grammars

Use `dialect=symbolic` to send facts, relations and requests between agents sharing
a local v2 SQLite bus. The runtime uses Python's standard library. The grammar
learner works with messages the agents already send. It requires no API keys,
network, model internals or fine-tuning.

## Try two generations in isolation

```sh
python -I examples/evolve.py
```

The example creates a temporary bus and publishes 32 benchmark results followed
by 32 reviews. It prints each learned dictionary, simulates a consumer reporting
a misunderstanding, and verifies that the first compressed message still decodes.
Pass `--dir demo-bus` to keep the data in a new directory. The demo refuses an
existing directory.

## Language

Terms use JSON arrays as the concrete syntax for ordered trees. An operator has
a fixed spelling. Its meaning comes from the domain contract shared by the agents.
The learned part consists of reusable productions that rewrite these trees.

```ebnf
message   = term | frame ;
term      = "[" operator { "," (scalar | term) } "]" ;
operator  = JSON string matching [a-z][a-z0-9_]{0,39} ;
scalar    = JSON string | finite JSON number | true | false | null ;
frame     = "@" 16-lowercase-hex-digits " " packed ;
packed    = "[" operator { "," (scalar | packed) } "]"
          | "[" rule-index { "," scalar } "]" ;
```

In this grammar `rule-index` is a nonnegative integer. It indexes the ordered
dictionary for that frame, starting at zero. Limits are 16 KiB UTF-8 per term or
frame, 128 nodes including scalar arguments and 12 levels below the root.
Use strings for exact decimal values and IDs outside the receiving client's
integer range. The Python decoder represents fractional numbers as floats.
Use blob references for larger evidence.

### Example vocabulary for a coding team

| Term | Contract |
| --- | --- |
| `["obs",49,["gt",["fps",49],["fps",48]]]` | Run 49 measured higher FPS than run 48 |
| `["hyp",7,["causes",["cache_miss"],["gpu_stall"]]]` | Hypothesis 7 proposes a causal relation |
| `["support",7,731]` | Evidence 731 supports hypothesis 7 |
| `["refute",7,734]` | Evidence 734 contradicts hypothesis 7 |
| `["verify",7]` | Request verification of hypothesis 7 |
| `["and",["support",7,731],["verify",7]]` | Conjunction of two terms |

IDs in this example are local to the bus. Bind evidence to immutable records.
Use the normal bus envelope for sender, recipients, act, topic, parent, verification
and reply flags. `["verify",7]` is data. The bus never runs a command encoded in a term.
Applications remain responsible for domain constraints, such as resolving IDs,
checking units and deciding which actions are permitted. Use a new operator if
its meaning or units change. The learner infers structure only.

### Worked production

The benchmark profile expresses a signed change in FPS as a percentage, GPU time
as a change in milliseconds and crashes as an absolute count for the current run.

```json
["bench",["run",49],["baseline",48],["delta",["fps_pct",12.4],["gpu_ms",-1.8]],["crashes",0],["decision","keep"],["evidence",731]]
```

The first generation in the demo learns this dictionary.

```json
{"version":"2f3914f785202df8","rules":[["bench",["run","n"],["baseline","n"],["delta",["fps_pct","n"],["gpu_ms","n"]],["crashes","n"],["decision","s"],["evidence","n"]]]}
```

A rule retains the operators and replaces each scalar with a typed slot. The tags
are `n` for numbers, `s` for strings, `b` for booleans and `z` for null.
A `t` slot carries an entire uncoded term. It must pass the same validation
as a standalone term. The learner can replace one direct child with `t` when
the training set shows at least two shapes for it and a structured sibling
stays fixed. Upgrade all readers before using these new templates. A decoder
fills these slots left to right, depth first. Here the leading zero selects the
first production.

```text
@2f3914f785202df8 [0,49,48,12.4,-1.8,0,"keep",731]
```

The same production works inside a new relation. The following frame expands
the benchmark under a previously unseen operator.

```text
@2f3914f785202df8 ["audit",[0,49,48,12.4,-1.8,0,"keep",731]]
```

Plain JSON terms always work. A version is the first 16 hex digits of SHA-256
over the UTF-8 string `symbolic/1`, one LF and the compact JSON rule list.
Every version used by the bus remains in its SQLite metadata. A missing version,
checksum mismatch, unknown rule, wrong type or wrong argument count is an error.
Never infer a version from a bare numeric array. A peer on a separate bus can
request the canonical term instead. The hash identifies content and provides
no authentication.

## Lists of repeated terms

A template can contain one homogeneous sequence. For example, the following
rule encodes a list of zero or more points. The `*` marker is reserved for
templates and occupies the only child position of the list operator.

```json
["points",["*",["point","n","s"]]]
```

With rule index 0 the term `["points",["point",1,"x"],["point",3,"y"]]`
packs as `[0,2,1,"x",3,"y"]`. The first argument after the rule number
specifies the count. The decoder consumes the item slots for each repetition in
order. Zero is valid. Use a named term such as `["errors"]` or `["decoded"]` for an empty collection.
A bare `[]` has no operator and is invalid inside a symbolic term. Ordinary JSON
files such as the exercise answers can contain empty arrays.
Negative, fractional and boolean counts, nested sequence
markers, extra data and expansions beyond the node budget are rejected.

The learner considers different nonempty lengths sharing an item shape and
checks the savings against the same validation window. A learned pattern can
also match an empty list. A mixed list cannot use this production. The codec
can still use other rules or the full term. A new rule must change the packed
representation of a training example to prevent spurious savings from a
different dictionary checksum alone.

## Evolution and feedback

1. A successful symbolic send contributes one canonical term to the bus.
   The original text, Markdown and S-expression dialects do not participate.
   Redaction, if configured, applies to string leaves before storage. A rule
   that would change an operator rejects the message. Automatic ENV substitution
   is disabled inside symbolic terms to preserve string contents.
2. Every 32 symbolic sends, the learner examines the latest 128 terms in order.
   Manual evaluation requires at least 16. The oldest 75% supply candidate trees
   and subtrees. Each structure needs support in at least four distinct messages.
3. The learner ranks repeated structures, tries at most 24 candidates and greedily
   retains up to 12 productions. A trial must reduce total cost after counting the
   dictionary once and every version prefix. A reverse pass then drops any rule
   whose removal keeps or reduces training cost. Literal argument values stay out of
   the dictionary. Keep private data out of operator names.
4. On the newest quarter it compares the candidate dictionary, active grammar
   and uncompressed base. The current grammar wins ties. A candidate that helps
   only past traffic can disappear. An individual term stays uncompressed when
   encoding offers no estimated saving.
5. The selected codec must reconstruct every canonical term in the window exactly
   before activation. Canonicalization removes JSON formatting differences.
   The send commits the observation count and message together. Learning runs
   after commit on the prefix ending at that message. A short write transaction
   rechecks the active dictionary, latest evaluation, pin and vetoes before
   publication. The send may wait for learning, while other writers can proceed.
   If an evaluation fails, the message remains available. Use `grammar evolve`
   to retry the evaluation.
6. Each agent can mark a production `ok` or `fail`. A failure excludes the
   structure across versions until that same agent clears its vote with `ok`.
   Clearing a veto makes the rule eligible for the next cost comparison.
   A pinned version stays fixed until `resume`, which applies pending vetoes.

The built-in `lexical_proxy` estimates cost from letter groups, numbers and
punctuation. It does not measure a particular provider's billed tokens.
`bus_language.evolve(samples, active, cost=...)` accepts a tokenizer cost function
for offline experiments. Round-trip checks measure structural correctness.
An independent evaluation with the target agents is needed to measure task
accuracy, semantic misunderstandings and the cost of retries or tool schemas.

## CLI

Start in a new bus, or use the v2 bus directory shared by all clients.

```sh
python -I bin/bus.py send --dir .agent-bus --from a --to b --act req --needs-reply true --topic review --dialect symbolic --body '["verify",7]'
python -I bin/bus.py read --dir .agent-bus --agent b --format symbolic
python -I bin/bus.py grammar history --dir .agent-bus
python -I bin/bus.py grammar preview --dir .agent-bus
python -I bin/bus.py grammar evolve --dir .agent-bus
python -I bin/bus.py grammar show --dir .agent-bus
python -I bin/bus.py grammar encode --dir .agent-bus --body '["verify",7]'
```

The encode and decode commands accept UTF-8 stdin. Use `--body-file` for
`send` if shell quoting is inconvenient. After creating the retained example
with `python -I examples/evolve.py --dir demo-bus`, try the historical ID below.

```sh
python -I bin/bus.py grammar show --dir demo-bus --version 2f3914f785202df8
python -I bin/bus.py grammar decode --dir demo-bus --body '@2f3914f785202df8 [0,49,48,12.4,-1.8,0,"keep",731]'
python -I bin/bus.py grammar feedback --dir demo-bus --version 2f3914f785202df8 --rule 0 --agent consumer --result ok
python -I bin/bus.py grammar pin --dir demo-bus --version base
python -I bin/bus.py grammar resume --dir demo-bus
```

Pin accepts any known version including `base`. Resume restores automatic
selection. Run `evolve` for an immediate comparison. The stored messages always
contain the canonical JSON body. Existing reads and search can use that body
without the dictionary. Only `read --format symbolic` adapts its representation.

## MCP

Use one MCP process per agent with the same `--dir` and distinct `--agent`.
The following are example tool names and arguments.

```json
{"name":"bus_send","arguments":{"to":["b"],"act":"req","topic":"review","needs_reply":true,"dialect":"symbolic","body":"[\"verify\",7]"}}
{"name":"bus_read","arguments":{"format":"symbolic","update_cursor":false}}
{"name":"bus_grammar","arguments":{"action":"show","version":"2f3914f785202df8"}}
{"name":"bus_grammar","arguments":{"action":"decode","body":"@2f3914f785202df8 [0,49,48,12.4,-1.8,0,\"keep\",731]"}}
{"name":"bus_grammar","arguments":{"action":"feedback","version":"2f3914f785202df8","rule":0,"result":"fail"}}
```

Use the version present in the incoming frame. Cache dictionaries by ID, never by
rule number alone. Use `decode` for unfamiliar frames and check the reconstructed
meaning before acting. Feedback uses the server's configured agent identity.
In a trusted local group, use `preview` for read-only inspection and `evolve` to
apply a comparison. Pin and resume are CLI-only controls. By default an MCP
symbolic read leaves the existing v2 cursor unchanged. Pages are oldest first.
Use `since` with the last sequence returned to get the next page. Explicit updates advance the selected inbox or feed independently. History,
explicit offsets, topic, trace, act and reply filters leave both cursors untouched.

## Adaptive pages

Both `read` and `wait` accept `--format symbolic` for the established array of
messages and `--format adaptive` to minimize the estimated cost of a **whole
response**. The default CLI preview leaves both cursors alone. In MCP use
`bus_read` or `bus_wait` with `format: "adaptive"`. When a wait wakes on a
message, it uses the same encoder as read. Timeout and lease notifications
retain their existing forms.

```sh
python -I bin/bus.py read --dir .agent-bus --agent b --to-me-only --limit 20 --format adaptive
python -I bin/bus.py wait --dir .agent-bus --agent b --to-me-only --timeout 5 --format adaptive
python -I bin/bus.py read --dir .agent-bus --agent b --to-me-only --format adaptive | python -I bin/bus.py grammar decode-page --dir .agent-bus
python -I examples/pages.py
```

The response is a JSON array, a tagged single row or a versioned object. The candidates are the
original compact array, a page without productions, a page with productions
and, for a known dictionary, an array with framed bodies. For a single
message the codec also tries a `row1` array. The lowest estimated cost wins
only when it saves at least 5% and at least eight units of the lexical estimate
relative to compact JSON, without increasing the UTF-8 byte count. Otherwise
the original array wins. Mixed key sets fall back to the original array so
optional metadata survives. An empty inbox returns `[]`.

The order for a tagged single message is fixed.

```text
["row1",seq,timestamp,from,to,act,kind,trace_id,step_budget,topic,dialect,body,extras]
```

The body is a string. A cached frame starts with `@ID`. Merge the following
defaults with the `extras` object, then add the positional fields. The decoder
rejects collisions between extras and positional fields. Every other extension,
including explicit closures, survives. Defaults compare by serialized JSON type.

```json
{"in_reply_to":null,"needs_reply":false,"refs":[],"verdict":"","confidence":null,"verified":false,"assumptions":[],"unknowns":[],"blob_refs":[],"legacy_filename":null}
```

Upgrade the reader before enabling this version of adaptive output. Older
arrays and version 1 pages remain decodable. Plain `json` preserves named fields.

A page has `page: 1`, a `common` object with shared metadata, a `fields` array of
other keys and a `rows` array. Zip each row with the fields and merge with
the common values. Symbolic bodies appear as trees or as `{"f":[...]}` with a
packed tree. One `grammar` ID covers the page. A cold response includes the
ordered `rules` when needed. Supply `--known-version ID` (MCP `known_version`)
only when you hold that dictionary. A different ID causes a cold response.
The decoder checks the dictionary ID and slot types. The bus never infers
cache contents from reading a message.

Use `grammar decode-page` or MCP `bus_grammar` with action `decode-page` and the
response string as `body` to recover ordinary messages. Python clients can
call `bus_pages.decode(text, lookup)`, where `lookup(version)` returns a
`Grammar`. Cached arrays may contain versioned frames. Cold responses are
self-contained. For a reproducible cost comparison run `examples/pages.py
--samples` and tokenize each decoded string independently.

## Paired comprehension pilot

```sh
python -I examples/comprehension.py generate pilot
python -I examples/comprehension.py score pilot
```

Run the first command with a new directory name. Give `A.txt` and `B.txt`
to separate readers. Each sees 10 full terms and 10 frames with a dictionary.
Each question appears in the other format for the other reader. Ask for
independent answers in the original order, without reading the generator or
using scripts to solve the questions. Record any decoder calls by item number.
Store each response as `A.json` or `B.json` with an `answers` array of 20 JSON
values and a `decoded` array of item numbers, empty when unused. Then run the
second command. The score compares serialized values so booleans, numbers,
strings and null remain distinct.

This small paired exercise measures fact extraction with a visible dictionary.
It does not establish equal performance for longer conversations, unfamiliar
templates or other readers. Use new questions and independent sessions before
generalizing. For a cost comparison, count the encoded input including the
dictionary and any decoder calls separately from the answer tokens.
