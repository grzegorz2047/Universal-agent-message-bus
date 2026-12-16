"""A small symbolic term language and deterministic induction of typed tree productions.

A term is ["operator", ...arguments]. A production replaces a repeated tree of
operators with a numeric head and its leaves in depth-first order. Strings are
always data. Nothing in a term, rule or dictionary is executed.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from functools import lru_cache
from typing import Any, Callable

MAX_BYTES = 16384
MAX_NODES = 128
MAX_DEPTH = 12
MAX_RULES = 12
MIN_SAMPLES = 16
MIN_SUPPORT = 4
OP = re.compile(r"[a-z][a-z0-9_]{0,39}")
FRAME = re.compile(r"@([0-9a-f]{16}) (.+)", re.DOTALL)
PIECES = re.compile(r"[a-zA-Z]+|[0-9]{1,3}|[^a-zA-Z0-9\s]{1,2}")


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def estimate(text: str) -> int:
    """Cheap deterministic proxy, not a model's tokenizer."""
    return len(PIECES.findall(text))


def _limit(text: str) -> None:
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"symbolic input must be a string of at most {MAX_BYTES} bytes")


def _load(text: str) -> Any:
    _limit(text)
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid symbolic JSON") from exc


def _type(value: Any) -> str:
    if value is None:
        return "z"
    if isinstance(value, bool):
        return "b"
    if isinstance(value, str):
        value.encode("utf-8")  # reject unpaired surrogate escapes
        return "s"
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return "n"
    raise ValueError("expected finite number, string, boolean, null or nested term")


def _repeat(pattern: list) -> bool:
    return (len(pattern) == 2 and isinstance(pattern[1], list)
            and len(pattern[1]) == 2 and pattern[1][0] == "*")


def _visit(tree: Any, *, coded: bool = False, template: bool = False) -> None:
    remaining = MAX_NODES
    has_repeat = False

    def visit(node: Any, depth: int) -> None:
        nonlocal remaining, has_repeat
        remaining -= 1
        if remaining < 0 or depth > MAX_DEPTH:
            raise ValueError("symbolic tree too large or deeply nested")
        if not isinstance(node, list):
            tag = _type(node)
            if template and (tag != "s" or node not in ("n", "s", "b", "z", "t")):
                raise ValueError("invalid hole in grammar")
            return
        if not node:
            raise ValueError("empty term")
        head = node[0]
        if not (coded and type(head) is int and head >= 0):
            if not isinstance(head, str) or not OP.fullmatch(head):
                raise ValueError("operator must match [a-z][a-z0-9_]{0,39}")
        if template and _repeat(node):
            if has_repeat or not isinstance(node[1][1], list):
                raise ValueError("one homogeneous sequence of terms is allowed per rule")
            has_repeat = True
            visit(node[1][1], depth + 1)
            return
        for child in node[1:]:
            visit(child, depth + 1)

    if not isinstance(tree, list):
        raise ValueError("expected a symbolic term")
    visit(tree, 0)


def parse(text: str) -> list:
    tree = _load(text)
    _visit(tree)
    _limit(dump(tree))
    return tree


def redact(tree: list, replace: Callable[[str], str]) -> list:
    """Protect escaped strings without applying text substitutions to JSON syntax."""
    if replace(tree[0]) != tree[0]:
        raise ValueError("redaction would change a symbolic operator")
    out = [tree[0]]
    for value in tree[1:]:
        if isinstance(value, list):
            value = redact(value, replace)
        elif isinstance(value, str):
            value = replace(value)
        out.append(value)
    return out


def _shape(node: Any) -> Any:
    if isinstance(node, list):
        return [node[0], *(_shape(x) for x in node[1:])]
    return _type(node)


def _bind(template: Any, value: Any, args: list) -> bool:
    """Bind one bounded production. A t slot transports a whole uncoded term."""
    if isinstance(template, list):
        if not isinstance(value, list) or not value or value[0] != template[0]:
            return False
        if _repeat(template):
            args.append(len(value) - 1)
            return all(_bind(template[1][1], child, args) for child in value[1:])
        if len(value) != len(template):
            return False
        for i in range(1, len(template)):
            if not _bind(template[i], value[i], args):
                return False
        return True
    if ("t" if isinstance(value, list) else _type(value)) != template:
        return False
    args.append(value)
    return True


def _sequences(shape: list):
    """Offer one variable-length homogeneous child run at any depth."""
    if len(shape) > 1 and isinstance(shape[1], list) and all(x == shape[1] for x in shape[2:]):
        yield [shape[0], ["*", shape[1]]], len(shape) - 1
    for i, child in enumerate(shape[1:], 1):
        if isinstance(child, list):
            for replacement, length in _sequences(child):
                yield [*shape[:i], replacement, *shape[i+1:]], length


def _patterns(node: list):
    # Generalize one direct child only when another structured sibling is fixed.
    # Record its shape, never its values, to distinguish variation from repetition.
    nested = [i for i in range(1, len(node)) if isinstance(node[i], list)]
    if nested:
        shape = _shape(node)
        yield dump(shape), None
        for sequence, length in _sequences(shape):
            yield dump(sequence), length
        if len(nested) > 1:
            for i in nested:
                generalized = shape.copy()
                generalized[i] = "t"
                yield dump(generalized), dump(shape[i])
        for i in nested:
            yield from _patterns(node[i])


def _expand(template: list, args: list) -> list:
    values = iter(args)

    def take():
        try:
            return next(values)
        except StopIteration as exc:
            raise ValueError("missing grammar argument") from exc

    remaining = MAX_NODES

    def fill(part: Any) -> Any:
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise ValueError("expanded rule exceeds node limit")
        if isinstance(part, list):
            if _repeat(part):
                length = take()
                if type(length) is not int or not 0 <= length <= remaining:
                    raise ValueError("invalid sequence length")
                return [part[0], *(fill(part[1][1]) for _ in range(length))]
            return [part[0], *(fill(x) for x in part[1:])]
        value = take()
        if part == "t":
            _visit(value)
            return value
        if _type(value) != part:
            raise ValueError(f"wrong argument type, expected {part}")
        return value

    result = fill(template)
    if list(values):
        raise ValueError("extra grammar arguments")
    return result


class Grammar:
    """An ordered, content-addressed dictionary. Rule numbers are local to its ID."""

    def __init__(self, rules: list):
        if not isinstance(rules, list) or len(rules) > MAX_RULES:
            raise ValueError("invalid dictionary size")
        for rule in rules:
            _visit(rule, template=True)
        self.rules = rules
        # Index once. No subtree serialization during matching. With bounded
        # rule count and rule size, encoding visits O(nodes) positions.
        self.by_head = {}
        for i, rule in enumerate(rules):
            arity = None if _repeat(rule) else len(rule)
            self.by_head.setdefault((rule[0], arity), []).append((i, rule))
        if len({dump(rule) for rule in rules}) != len(rules):
            raise ValueError("duplicate grammar rule")
        digest = hashlib.sha256(("symbolic/1\n" + dump(rules)).encode()).hexdigest()
        self.version = digest[:16] if rules else "base"

    def describe(self) -> dict:
        return {"version": self.version, "rules": self.rules}

    def pack(self, tree: list) -> list:
        """Apply the rules. The caller prices a single frame or a complete page."""
        def pack(node: Any) -> Any:
            if not isinstance(node, list):
                return node
            exact = self.by_head.get((node[0], len(node)), ())
            repeated = self.by_head.get((node[0], None), ())
            for code, template in sorted((*exact, *repeated)):
                args = []
                if _bind(template, node, args):
                    return [code, *args]
            return [node[0], *(pack(x) for x in node[1:])]

        packed = pack(tree)
        if packed != tree:
            # Empty runs can add a length word to a term at the node limit.
            try:
                _visit(packed, coded=True)
            except ValueError:
                return tree
        return packed

    def encode(self, tree: list, cost: Callable = estimate) -> str:
        """Choose the canonical form when a short frame would cost more."""
        raw = dump(tree)
        if not self.rules:
            return raw
        packed = self.pack(tree)
        if packed == tree:
            return raw
        frame = f"@{self.version} {dump(packed)}"
        if len(frame.encode()) > MAX_BYTES or cost(frame) >= cost(raw):
            return raw
        return frame

    def decode(self, text: str) -> list:
        _limit(text)
        if not text.startswith("@"):
            return parse(text)
        match = FRAME.fullmatch(text)
        if not match or match[1] != self.version:
            raise ValueError("invalid frame or wrong grammar version")
        wire = _load(match[2])
        _visit(wire, coded=True)

        def expand(node: Any) -> Any:
            if not isinstance(node, list):
                return node
            if type(node[0]) is int:
                if node[0] >= len(self.rules):
                    raise ValueError("unknown grammar rule")
                return _expand(self.rules[node[0]], node[1:])
            return [node[0], *(expand(x) for x in node[1:])]

        tree = expand(wire)
        _visit(tree)
        _limit(dump(tree))
        return tree


def evolve(samples: list[list], active: Grammar, cost: Callable = estimate,
           *, blocked: frozenset[str] = frozenset()) -> tuple[Grammar, dict]:
    """Induce on the older 75%, then compare whole dictionaries on the newest 25%."""
    report = {"samples": len(samples), "previous": active.version, "version": active.version}
    if len(samples) < MIN_SAMPLES:
        return active, dict(report, reason="insufficient_samples", minimum=MIN_SAMPLES)
    cost = lru_cache(maxsize=512)(cost)
    split = len(samples) - len(samples) // 4
    train, check = samples[:split], samples[split:]
    counts: Counter = Counter()
    variants = {}
    for tree in train:
        seen = set()
        for pattern, variant in _patterns(tree):
            seen.add(pattern)
            if variant is not None:
                variants.setdefault(pattern, set()).add(variant)
        counts.update(seen)  # one vote per message per production
    candidates = [s for s, n in counts.items() if n >= MIN_SUPPORT and s not in blocked
                  and (s not in variants or len(variants[s]) >= 2)]
    candidates.sort(key=lambda s: (-counts[s] * cost(s), s))

    def score(grammar: Grammar, rows: list) -> int:
        legend = cost(dump(grammar.describe())) if grammar.rules else 0
        return legend + sum(cost(grammar.encode(row, cost)) for row in rows)

    # Greedy mutations charge for overlap, the dictionary and every version prefix.
    # Rebuilding from the rolling window also allows obsolete rules to disappear.
    base = Grammar([])
    child = base
    best = score(base, train)
    for pattern in candidates[:24]:
        trial = Grammar(child.rules + [json.loads(pattern)])
        trial_score = score(trial, train)
        # A different checksum can tokenize more cheaply by chance. Never
        # add a shadowed production solely for its effect on the prefix.
        if trial_score < best and any(trial.pack(t) != child.pack(t) for t in train):
            child, best = trial, trial_score
        if len(child.rules) == MAX_RULES:
            break

    # Later additions can make an earlier rule redundant. Eliminate those
    # rules on training data only, before looking at the validation suffix.
    pruned = 0
    for i in reversed(range(len(child.rules))):
        trial = Grammar(child.rules[:i] + child.rules[i + 1:])
        trial_score = score(trial, train)
        if trial_score <= best:
            child, best = trial, trial_score
            pruned += 1

    baseline, old, new = (score(g, check) for g in (base, active, child))
    winner = min(((old, active), (baseline, base), (new, child)), key=lambda pair: pair[0])[1]
    # Refuse even a cheap dictionary if it changes any sample, including leaf types.
    for tree in samples:
        if dump(winner.decode(winner.encode(tree, cost))) != dump(tree):
            raise ValueError("grammar round-trip failed")
    return winner, dict(report, version=winner.version, training=len(train), validation=len(check),
                        candidates=len(candidates), pruned=pruned, baseline_cost=baseline, previous_cost=old,
                        candidate_cost=new, selected_cost=min(baseline, old, new),
                        round_trips=len(samples), reason="changed" if winner.version != active.version else "stable")
