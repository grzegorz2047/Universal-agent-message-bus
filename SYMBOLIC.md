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
are `n` for numbers, `s` for strings, `b` for booleans and `z` for null. A decoder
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
   dictionary once and every version prefix. Literal argument values stay out of
   the dictionary. Keep private data out of operator names.
4. On the newest quarter it compares the candidate dictionary, active grammar
   and uncompressed base. The current grammar wins ties. A candidate that helps
   only past traffic can disappear. An individual term stays uncompressed when
   encoding offers no estimated saving.
5. The selected codec must reconstruct every canonical term in the window exactly
   before activation. Canonicalization removes JSON formatting differences.
   Grammar publication and the triggering send share one SQLite transaction.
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
Use `since` with the last sequence returned to get the next page. In symbolic
format explicit cursor updates apply to the unfiltered inbox only. History,
explicit offsets, topic, trace, act and reply filters are views and leave the
global cursor untouched.
