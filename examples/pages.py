"""Compare complete responses after learning. Uses an isolated temporary database."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bus_codec
import bus_grammar as registry
import bus_language as lang
import bus_pages
from bus_store import BusStore
from evolve import bench


def run(path):
    store = BusStore(path)
    store.init(agents=["writer", "reader"])

    def report(i, second=0):
        return store.send(sender="writer", recipients=["reader"], act_or_kind="stat",
                          topic="demo", dialect="symbolic", body=lang.dump(bench(i)),
                          timestamp=f"2026-01-01T12:00:{second:02}+01:00")

    for i in range(100, 132):
        report(i)
    grammar = lang.Grammar(registry.command(store, "show")["rules"])
    rows = [report(49 + i, i) for i in range(20)]
    samples = {}
    for size in (1, 20):
        batch = rows[:size]
        cold = registry.render(store, batch, adaptive=True)
        warm = registry.render(store, batch, adaptive=True, known_version=grammar.version)
        assert bus_pages.decode(cold) == batch
        assert bus_pages.decode(warm, lambda v: grammar) == batch
        samples[size] = {"sexp": bus_codec.format_sexp_messages(batch),
                         "symbolic": registry.render(store, batch),
                         "canonical": lang.dump(batch), "cold": cold, "cached": warm}
    return samples


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", action="store_true", help="Output raw strings for an external tokenizer")
    with tempfile.TemporaryDirectory() as temp:
        data = run(Path(temp))
    if parser.parse_args().samples:
        print(lang.dump(data))
    else:
        for n, formats in data.items():
            print(f"{n} messages")
            for name, text in formats.items():
                print(f"  {name:10} {len(text.encode()):5} bytes  {lang.estimate(text):5} estimated units")
