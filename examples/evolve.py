"""Run two generations and a consumer veto on synthetic data in an isolated bus."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import bus_grammar as registry
import bus_language as lang
from bus_store import BusStore


def bench(i):
    return ["bench", ["run", i], ["baseline", i - 1], ["delta", ["fps_pct", 12.4], ["gpu_ms", -1.8]],
            ["crashes", 0], ["decision", "keep"], ["evidence", 682 + i]]


def review(i):
    return ["review", ["change", i], ["checks", ["passed", 20 + i], ["failed", 0]],
            ["reproducible", True], ["decision", "accept"], ["evidence", 3000 + i]]


def run(path):
    store = BusStore(path)
    store.init(agents=["producer", "consumer"])

    def command(action, **kw):
        return registry.command(store, action, **kw)

    term = lang.dump(bench(49))
    print("Original  ", term)
    for i, make in enumerate((bench, review), 1):
        for j in range(32):
            store.send(sender="producer", recipients=["consumer"], act_or_kind="stat",
                       topic="demo", dialect="symbolic", body=lang.dump(make(100 + j)))
        print("Generation", i, lang.dump(command("show")))
        print("Evaluation", lang.dump(command("history")["last"]))
        if i == 1:
            first = command("show")["version"]
            frame = command("encode", body=term)["body"]
            print("Encoded   ", frame)
    assert first != "base" and first != command("show")["version"]
    assert command("decode", body=frame)["body"] == term
    result = command("feedback", version=first, rule=0, agent="consumer", result="fail")
    print("Veto      ", lang.dump(result))
    print("Active    ", lang.dump(command("show")))
    assert command("encode", body=term)["body"] == term
    assert command("decode", body=frame)["body"] == term
    print("OK: old frame decodes exactly after evolution and veto.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, help="Keep a NEW demo directory instead of using a temporary one")
    args = parser.parse_args()
    if args.dir is None:
        with tempfile.TemporaryDirectory() as temp:
            run(Path(temp))
    else:
        args.dir.mkdir(parents=True, exist_ok=False)
        run(args.dir)
