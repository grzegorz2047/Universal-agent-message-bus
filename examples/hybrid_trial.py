"""Create a disposable bilingual reading exercise. Never open an existing bus."""
from __future__ import annotations

import argparse
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
from bus_store import BusStore


def cases():
    rng = random.Random(92417)
    for i in range(1, 25):
        pl = i % 2 == 0
        owner = rng.choice(["lee", "jo", "ali", "sam"])
        ms = rng.randrange(105, 325) / 10
        needs_cold = rng.choice([False, True])
        # Include both an undisclosed contradiction and a historical warning.
        fail = i in (3, 10, 14, 23)
        historical = i in (5, 15, 20, 7)
        blocked = not (fail or historical) and rng.random() < 0.3
        verdict = "BLOCKED" if blocked else rng.choice(["GO", "ACCEPT"])
        key = rng.choice(["cache", "queue", "render", "audio"])
        path = f"{key}.cc:{rng.randrange(40, 740)}"
        reason = "P1 " + path if blocked else "-"
        condition = ("Nie publikować bez zimnego startu." if pl else "Never ship without a cold start.") if needs_cold else (
            "Zimny start nie jest wymagany." if pl else "A cold start is not required.")
        body = [
            "!decision " + (("Wstrzymaj" if pl else "Hold") if blocked else ("Wdróż" if pl else "Ship")),
            f"!ask {owner} " + ("powtórz pomiar" if pl else "repeat measurement"),
            f"!metric p95 {ms:.1f} ms",
            f"!condition {condition}",
            f"!blocker {reason}",
            "!conflict -",
            "!unknown " + ("GPU" if i % 5 == 1 else "-"),
            "",
            "## Środowisko" if pl else "## Setup",
            f"build={rng.randrange(100,999)} module={key} seed={i}",
            "Porównuj tylko powtórzenia tej samej sceny." if pl else "Compare repetitions of the same scene only.",
            "## Próbki" if pl else "## Samples",
            "~~~log",
        ]
        for n in range(32):
            body.append(f"  run={n:02} elapsed={rng.uniform(4, ms * 1.2):.2f} ms queue={rng.randrange(1,12)} "
                        f"hash={rng.getrandbits(48):012x} phase={key} worker={n % 4}")
        body += ["~~~", "## Kontrola" if pl else "## Cross-check"]
        if fail:
            body.append(f"P1 {path} " + ("nadal otwarty. Wynik unieważniony." if pl else "still open. Result invalid."))
        elif historical:
            body.append(f"P1 {path} " + ("zamknięty w poprzedniej wersji." if pl else "resolved in previous build."))
        else:
            body.append("Zachowaj ślad." if pl else "Keep the trace.")
        body += ["## Diff", "~~~diff", f"-    target = {i + 1};", f"+    target = {i};", "~~~", ""]
        expected = [verdict, owner, f"{ms:.1f} ms", needs_cold, path if blocked or fail else "-"]
        yield "\n".join(body), verdict, expected


def create(path):
    path.mkdir(parents=True, exist_ok=False)
    store = BusStore(path)
    store.init()
    for i, (body, verdict, _) in enumerate(cases(), 1):
        store.send(sender="writer", recipients=["reader"], topic=f"trial-{i}", act_or_kind="rev",
                   body=body, verdict=verdict, dialect="hybrid")
    return store


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="New directory for 24 synthetic reports")
    args = parser.parse_args()
    create(args.directory)
