"""Paired comprehension pilot. Generate two sheets, then score independent responses."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import bus_language as lang


def cases():
    rng = random.Random(9927)
    questions = [
        "What is duration_ms minus queue_ms, in milliseconds?",
        "Did the final check pass? Return a boolean.",
        "Return the second warning code, preserving its JSON type.",
        "Return the fallback version, preserving null.",
        "Return the initial version, not the version after retry.",
    ]
    for i in range(20):
        queue, duration = rng.randrange(11, 90), rng.randrange(201, 990)
        ok = rng.choice([True, False])
        second = rng.choice(["011", "007", "042", "008"])
        version = f"{rng.randrange(1, 7)}.{rng.randrange(10, 90)}"
        fallback = None if i < 10 else "0.9"
        tree = ["run", ["duration_ms", duration], ["queue_ms", queue],
                ["checks", ["initial", not ok], ["final", ok]],
                ["warnings", ["code", "012"], ["code", second]],
                ["versions", ["initial", version], ["retry", "8.0"], ["fallback", fallback]]]
        answer = [duration - queue, ok, second, fallback, version][i % 5]
        yield tree, questions[i % 5], answer, ("A" if i % 2 == 0 else "B")


def sheets():
    rules = [["run", ["duration_ms", "n"], ["queue_ms", "n"],
              ["checks", ["initial", "b"], ["final", "b"]],
              ["warnings", ["code", "s"], ["code", "s"]],
              ["versions", ["initial", "s"], ["retry", "s"], ["fallback", tag]]]
             for tag in ("z", "s")]
    g = lang.Grammar(rules)
    pages = {k: [lang.dump(g.describe())] for k in ("A", "B")}
    for i, (tree, question, _, framed) in enumerate(cases(), 1):
        wire = g.encode(tree)
        if not wire.startswith("@") or g.decode(wire) != tree:
            raise ValueError("fixture must use a reversible frame")
        for key in pages:
            payload = wire if key == framed else lang.dump(tree)
            pages[key].append(f"{i}. {question}  {payload}")
    return pages


def score(folder):
    totals = {fmt: {"correct": 0, "total": 0, "decoded": 0} for fmt in ("json", "frame")}
    wrong = []
    for key in ("A", "B"):
        data = json.loads((folder / f"{key}.json").read_text(encoding="utf-8-sig"))
        answers, decoded = data["answers"], data["decoded"]
        if (not isinstance(answers, list) or len(answers) != 20 or not isinstance(decoded, list)
                or any(type(i) is not int or not 1 <= i <= 20 for i in decoded)):
            raise ValueError("expected 20 answers and a list of decoded item numbers")
        for i, (_, _, truth, framed) in enumerate(cases(), 1):
            fmt = "frame" if framed == key else "json"
            hit = lang.dump(answers[i-1]) == lang.dump(truth)
            totals[fmt]["correct"] += int(hit)
            totals[fmt]["total"] += 1
            totals[fmt]["decoded"] += decoded.count(i)
            if not hit:
                wrong.append([key, i])
    return {"scores": totals, "incorrect": wrong}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["generate", "score"])
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "generate":
        pages = sheets()
        args.folder.mkdir(parents=True, exist_ok=False)
        for key, lines in pages.items():
            (args.folder / f"{key}.txt").write_text("\n".join(lines)+"\n", encoding="utf-8")
    else:
        print(lang.dump(score(args.folder)))
