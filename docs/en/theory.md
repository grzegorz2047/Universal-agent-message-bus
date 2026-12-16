# How the bus learns a reversible grammar

[Project home](../../README.md) · [Po polsku](../pl/theory.md) · [General introduction](guide.md) · [Syntax reference](../../SYMBOLIC.md)

**Problem.** Two programs exchange structured reports. Can a sender omit repeated field names, let the shorthand change as the workload changes and still guarantee that a reader can recover yesterday's report?

The bus learns **typed tree templates**. Each template keeps the shape of an expression and assigns a position and type to each value. The version on a compressed message identifies the dictionary that makes its positions meaningful. The goal is to reduce the cost of communicating existing information. Meaning, units and the truth of each claim remain application concerns.

## 1. Separate storage, representation and meaning

| Layer | Responsibility | Implementation |
| --- | --- | --- |
| Application | Agree on operators, units, evidence IDs and permitted actions | [Example producers](../../examples/evolve.py) |
| Interface | Accept the envelope and body, expose commands and previews | [CLI](../../bin/bus.py) and [MCP server](../../bin/bus-mcp.py) |
| Store | Validate a send, allocate its sequence and keep the full canonical body | [BusStore](../../bin/bus_store.py) |
| Registry | Count samples, persist versions and votes, choose the active dictionary | [bus_grammar.py](../../bin/bus_grammar.py) |
| Codec and learner | Parse, infer templates, score candidates, encode and reconstruct | [bus_language.py](../../bin/bus_language.py) |

The CLI and MCP processes share a local SQLite database. A send with `dialect="symbolic"` accepts a full term or a frame encoded with a known dictionary. The store expands a frame, applies any configured redaction to string leaves, then serializes the tree to compact JSON. This dialect skips automatic rewriting of environment variable blocks. Operator names enter the dictionary, so use stable public labels and keep private values in the leaves.

The envelope carries the sender, recipients, topic, sequence and reply information. The learner examines only symbolic bodies. A symbolic read may encode a stored term differently today than it did yesterday. A regular JSON read still exposes the stored body. The bus can separately hold shared state, evidence blobs and time-limited resource reservations. A term referencing a measurement does not fetch it or reserve any resource.

## 2. Define the language

Let $\Sigma$ be the operator names matching `[a-z][a-z0-9_]{0,39}`. Let $A$ contain finite numbers, strings, booleans and null. A term is an ordered tree.

```math
t=[o,x_1,\ldots,x_k],\qquad o\in\Sigma,\quad k\geq 0,\quad x_i\in A\cup T
```

Here $T$ is the smallest set closed under this construction. The wire syntax uses JSON arrays. Parentheses, mathematical notation and ellipses in this guide are explanatory. A full input uses literal JSON.

```json
["bench",["run",49],["baseline",48],["delta",["fps_pct",12.4],["gpu_ms",-1.8]],["crashes",0],["decision","keep"],["evidence",731]]
```

Run 49 uses run 48 as its baseline. The signed changes are +12.4% in frame rate and −1.8 ms in GPU time. The zero counts crashes in this run. The decision and evidence ID are application data.

The shape map $\sigma$ keeps internal nodes and replaces each leaf by its tag. The traversal $L$ emits leaves from left to right, descending into each subtree before visiting its next sibling.

| Leaf | Tag | Example |
| --- | --- | --- |
| Number | `n` | `49`, `-1.8` |
| String | `s` | `"keep"` |
| Boolean | `b` | `true` |
| Null | `z` | `null` |

The implementation checks booleans before numbers because Python treats `bool` as a subclass of `int`. In the example we obtain the following template and vector.

```json
["bench",["run","n"],["baseline","n"],["delta",["fps_pct","n"],["gpu_ms","n"]],["crashes","n"],["decision","s"],["evidence","n"]]
```

```json
[49,48,12.4,-1.8,0,"keep",731]
```

The additional slot `t` captures a complete ordinary subtree as one argument. To propose it the learner observes at least two shapes at one child position with another structured sibling held fixed. The same support threshold applies. For this slot the leaf vector contains the entire child in place of its individual leaves. The decoder validates it as a term and inserts it unchanged. This extends the reconstruction argument below to varying subtrees.

A sequence slot replaces a run of children with the same template. For example, `["errors",["*",["error","s","n"]]]` emits the count $k$ followed by $k$ pairs of a string and a number. The count determines exactly how many times the decoder applies the item template. For $k=0$ it restores the named empty container. For $k+1$ it reconstructs the first entry and consumes the remaining $k$ entries by the same rule. A rule contains at most one sequence slot. Its marker is reserved for dictionaries.

A grammar $G=(p_0,\ldots,p_{r-1})$ is an ordered list of distinct templates. If $\sigma(t)=p_j$, a production can replace $t$ with $[j,L(t)_1,\ldots,L(t)_m]$. The numeric head distinguishes a production from an ordinary operator. In the first demo dictionary, $j=0$.

```text
@2f3914f785202df8 [0,49,48,12.4,-1.8,0,"keep",731]
```

The encoder tries the largest matching subtree at each visited node. If the root has no match, it recurses into children. A new operator can therefore reuse an existing production.

```text
@2f3914f785202df8 ["audit",[0,49,48,12.4,-1.8,0,"keep",731]]
```

A frame starts with `@`, the first 16 hexadecimal digits of SHA-256 over `symbolic/1`, one LF and the compact JSON rule list in UTF-8, then a space. The empty dictionary has the name `base`. The registry checks a stored dictionary against its ID and refuses a different rule list under an occupied ID. This 64-bit identifier selects a version. It provides no sender authentication.

## 3. Prove what the decoder preserves

**Claim.** For every accepted canonical tree $t$ and its matching dictionary $G$, decoding the encoder output returns $t$.

```math
D_G(E_G(t))=t
```

**Proof by structural induction.**

1. A scalar child is copied. A zero-argument operator has an empty list of children and reconstructs unchanged.
2. At a matched node, $p_j$ fixes the operator names, order, nesting and leaf types. The encoder emits exactly one value for each slot, in traversal order. The decoder uses the same traversal to fill those slots. Each value therefore returns to its original position.
3. At an unmatched node, the operator and child order survive. By induction the decoder reconstructs every child, so it reconstructs the node.
4. The encoder may fall back to canonical JSON if the frame is too long or does not save cost. Parsing that JSON recovers the canonical tree directly.

The proof concerns the tree **after parsing and configured redaction**. Whitespace between JSON elements, alternative spellings of numbers and redacted content need not survive. Use strings for exact decimal representations. Unknown IDs, missing or surplus arguments, invalid tags and out-of-range indices cause errors. The parser bounds each term or frame to 16 KiB, 128 nodes and depth 12 below the root.

**Counterexample to semantic correctness.** Swapping `49` and `48` still fills two numeric slots correctly. The decoder recovers the swapped report exactly. A separate application check must verify the direction of the comparison. A lossless codec cannot establish whether the sender measured anything.

## 4. Infer and select a grammar

Automatic evaluation runs on every 32nd successful symbolic send unless a dictionary is pinned. The registry reads up to the most recent 128 symbolic bodies in sequence order. A manual evaluation below 16 samples reports `insufficient_samples`.

For $N$ samples, the newest $\lfloor N/4\rfloor$ constitute validation set $V$ and the earlier samples form training set $U$. Each eligible subtree has at least one nested term. Define its support by counting messages containing the pattern.

```math
s(p)=\sum_{t\in U}\mathbf{1}\{p\in\operatorname{patterns}(t)\}
```

Four copies within one message contribute **one** vote. Separate messages with identical content can each vote. The learner filters out blocked shapes and requires $s(p)\geq4$.

Let $c$ be the length estimate for a serialized string, $h(G)$ the cost of describing the dictionary once, with $h(\varnothing)=0$, and $E_G$ the actual encoder including its version prefix and fallback.

```math
J(G,S)=h(G)+\sum_{t\in S}c(E_G(t))
```

1. Rank eligible shapes by decreasing $s(p)c(p)$, where $c(p)$ measures the serialized shape. Break ties by the serialized text.
2. Start a new candidate at the empty grammar. Try appending each of the top 24 shapes in order. Keep an addition only when it changes at least one packed training tree and strictly decreases $J(G,U)$. This avoids rewarding a redundant rule for an accidental change in the cost of the version string. Stop at 12 rules. Visit the retained rules in reverse order and remove each one whose removal does not increase training cost.
3. Compare the active grammar, the empty grammar and the candidate on $V$. Choose the smallest $J(G,V)$, breaking ties in that order.
4. Encode and decode every sample with the winner. Compare the canonical serializations before publishing the version.

This is a deterministic greedy search. A large production may overlap several small ones. Each trial re-encodes examples to account for overlap, but the algorithm does not explore every ordering or combination. Rebuilding the candidate from recent samples allows obsolete patterns to disappear.

The default `lexical_proxy` counts ASCII letter runs, groups of up to three digits and short punctuation groups. Its treatment of non-ASCII text can differ substantially from a model tokenizer. The function `evolve(samples, active, cost=...)` accepts an alternative offline scorer. For a fair experiment, freeze the selected grammar and measure a **third, unseen batch** with the target tokenizer, including dictionary downloads, envelopes, retries and task errors. The selection set $V$ has already influenced the winner.

## 5. Work through two generations

In [the demo](../../examples/evolve.py), run 49 is a separate example. The 32 training and validation reports use run IDs 100 through 131. The next 32 messages are code reviews.

| Evaluation | Training / validation | Full bodies | Active before selection | Candidate including dictionary | Winner |
| --- | --- | ---: | ---: | ---: | --- |
| After 32 sends | 24 / 8 | 424 | 424 | 326 | `bench` |
| After 64 sends | 48 / 16 | 640 | 718 | 508 | `bench` and `review` |

In generation one the eight validation reports cost 53 units each in full, or 31 each in frames plus 78 for the dictionary. Thus $8\cdot53=424$ and $78+8\cdot31=326$. For reports of these lengths the break-even condition is $78+31m<53m$, so the fourth report pays for the dictionary.

In generation two the latest 16 examples are reviews. The previous grammar has no matching rule and still incurs its dictionary cost, giving $78+16\cdot40=718$. The candidate costs $124+16\cdot24=508$. All numbers here use the built-in estimate, not billed tokens.

## 6. Coordinate concurrent agents

The send transaction stores the message and increments the observation count. After commit the learner copies its window, ending at the triggering sequence. It computes the result outside the writer transaction. The sender waits for this computation, while another writer can post a message. Before publishing, the learner checks the current version, pin, vetoes and latest evaluation under a short write lock. It discards superseded results and retries a changed configuration once. If a process stops after the send commits, the message survives. A manual evaluation or the next interval can retrain the grammar.

The encoder indexes templates by operator and arity. With the number and size of rules bounded, matching takes $O(n)$ work on a tree of $n$ nodes, plus the cost of processing literal bytes. Candidate extraction, scoring multiple dictionaries and tokenization are separate costs.

The registry stores immutable rule lists, an active ID, votes and the last evaluation in SQLite metadata. The current version can change without rewriting previously stored bodies.

| Event | Rule zero | Version |
| --- | --- | --- |
| First generation | Benchmark | `2f3914f785202df8` |
| Second generation | Benchmark, with review at index 1 | `cbfdc4205b0828fe` |
| Consumer vetoes the benchmark | Review | `ecb3cff69a3ed3ba` |

Feedback identifies a version and rule index, then the registry records a vote by **shape and agent**. A single `fail` blocks automatic reuse of that shape across versions. Each objecting agent must clear its own vote with `ok`. Eligibility returns immediately once all objections clear. Selection still depends on cost. CLI `pin` forces a known dictionary, including `base`. Votes accumulate while pinned. `resume` applies pending vetoes and restores automatic selection.

Symbolic reads return oldest-first pages and default to preview. For the next page, set `since` to the last returned sequence. Explicit updates advance only the selected unfiltered inbox or feed. Reading a request leaves it open until a qualifying response or cancellation. The [adaptive page codec](../../SYMBOLIC.md#adaptive-pages) compares estimated costs including envelope fields and any dictionary needed by the reader. A short frame can be uneconomical alone but worthwhile when multiple rows share a dictionary ID. A cursor tracks progress through messages. It cannot certify that an external action completed exactly once.

## 7. Reproduce the result

Run the following from the repository root in a POSIX shell or PowerShell 7.3+ with Python 3.11 or 3.13. Choose a new directory name if `grammar-lab` already exists.

```sh
python -I examples/evolve.py --dir grammar-lab
python -I bin/bus.py grammar history --dir grammar-lab
python -I bin/bus.py grammar show --dir grammar-lab --version 2f3914f785202df8
python -I bin/bus.py grammar decode --dir grammar-lab --body '@2f3914f785202df8 [0,49,48,12.4,-1.8,0,"keep",731]'
python -I bin/bus.py grammar preview --dir grammar-lab
python -I -m unittest discover -s tests -p test_symbolic.py -v
```

After the demo, `history` reports 64 observations and one blocked shape. The last automatic evaluation describes generation two. The active dictionary reflects the later veto. The decode command still returns the complete benchmark above. To test a negative case, replace `"keep"` by `true` in the frame. The decoder must reject the type mismatch.

[Inspect the tests](../../tests/test_symbolic.py) · [Use the CLI and MCP tools](../../SYMBOLIC.md) · [Read the agent protocol](../../PROTOCOL.md)

## 7. Evaluate the complete response

Let $r$ be the estimated cost of compact canonical JSON and $w$ the estimated cost of an alternative. The adaptive codec requires $r-w$ to be at least both 8 and $0.05r$, with no increase in UTF-8 bytes. The single-row candidate `row1` uses fixed positions, restores exact defaults and carries additional fields separately. The comparison includes any dictionary needed by the reader. These estimates can differ from a provider's tokenizer.

The [paired exercise](../../examples/comprehension.py) compares independent readers using the same 20 questions in opposite formats. Score exact typed answers and record decoder use separately. Reversible encoding alone cannot measure interpretation by a model.

## Hybrid v1

The [report language](../../HYBRID.md) separates deterministic projection from learned compression. Let $T$ be the redacted, newline-normalized body. The scanner partitions $T$ into consecutive sections $S_1,\ldots,S_n$. Every physical line is appended exactly once, including its terminator if present. Consequently $S_1\cdots S_n=T$. An ID such as `s3` identifies a section within a given sequence and scanner version.

The card projects marked lines from $T$ and groups them by section. Two reports may share all marked lines but differ in their evidence, so this projection is many-to-one. A condition can preserve every character of a negation and still be factually wrong. Tests check structural consistency, scanner boundaries and exact recovery. Reading trials test how readers interpret the evidence.

For a workload, measure the tokens in the preview plus every follow-up call and its response. Compare the sum with a full read at equal decision accuracy. A byte threshold is only a local heuristic. A reader who will inspect every section can request the complete body immediately. [Run the bilingual exercise](../../HYBRID.md#reading-exercise).

For ordinary text, environment extraction records the offsets of inserted references in the shortened body. Replacing only those positions from left to right with the original variants recovers $T$. Two inputs with different earlier assignments can share the same effective blob. A literal reference typed by a user is left intact. This guarantee applies to new writes with the position map.
