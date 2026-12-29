"""Regression cases for interrupted reviews, adaptive delivery and sequence rules."""
from __future__ import annotations

import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path[:0] = [str(BIN), str(ROOT / "examples")]
import bus_language as lang
import bus_pages
from bus_store import BusStore
import comprehension


class TrioTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = BusStore(self.path)
        self.s.init(agents=["a", "b", "c"], default_max_turns=0)

    def send(self, sender="a", to="b", act="req", **kw):
        return self.s.send(sender=sender, recipients=to.split(","), act_or_kind=act,
                           needs_reply=act == "req", topic="demo", body="test message", **kw)

    def pending(self, agent, **kw):
        return [r["seq"] for r in BusStore(self.path).read(agent=agent, pending_only=True, **kw)]

    def test_resume_filtered_across_both_cursors(self):
        self.send()
        self.send(to="c")
        self.send()
        self.send()
        self.send("b", "a", "ans", in_reply_to=3)
        for inbox in (True, False):
            self.s.read(agent="b", to_me_only=inbox, update_cursor=True)
        before = self.s.status()["cursors"]
        self.assertEqual(self.pending("b", update_cursor=True), [1, 4])
        self.assertEqual(self.pending("b", limit=1), [1])
        self.assertEqual(self.pending("b", since=1, limit=1), [4])
        self.assertEqual(self.pending("b", topic="other"), [])
        self.assertEqual(self.pending("b", trace_id="t-4"), [4])
        self.assertEqual(self.s.status()["cursors"], before)
        self.assertEqual(self.s.status(agent="b")["unread_count"], 0)
        self.assertEqual(self.s.status(agent="b")["pending_reply_count"], 2)
        with self.assertRaises(ValueError):
            self.s.read(pending_only=True)

    def test_close_only_selected_obligations_and_keep_history(self):
        self.send(to="b,c")
        self.send()
        self.send()
        answer = self.send("b", "a", "rev", in_reply_to=2, closes=[3, 1])
        self.assertEqual(answer["closes"], [1, 3])
        self.assertEqual(self.pending("b"), [2])
        self.assertEqual(self.pending("c"), [1])
        self.assertEqual(self.s.status(agent="c")["pending_reply_count"], 1)
        self.send("c", "a,b", "ans", in_reply_to=4, closes=[1])
        self.assertEqual(self.pending("c"), [])
        self.assertEqual(self.s.read(read_all=True)[3], answer)
        self.assertIn(answer, self.s.search("message"))
        self.assertEqual(self.send("b", "a", "ans", closes=[1])["already_closed"], [1])
        self.s.cancel(agent="a", seq=2)
        self.assertEqual(self.send("b", "a", "ans", closes=[2])["already_closed"], [2])

    def test_recheck_opens_new_request_atomically(self):
        self.send()
        self.s.send(sender="b", recipients=["a"], act_or_kind="rev", body="change this",
                    topic="demo", needs_reply=True, verdict="REVISE", in_reply_to=1)
        self.send("a", "b", in_reply_to=2)
        self.assertEqual(self.pending("a"), [2])
        self.send("a", "b", in_reply_to=2, closes=[2])
        self.assertEqual(self.pending("a"), [])
        self.assertEqual(self.pending("b"), [3, 4])

    def test_invalid_closures_roll_back_everything(self):
        self.send()
        self.send(act="stat")
        for sender, to, targets in (("a", "all", [1]), ("c", "a", [1]), ("b", "c", [1]),
                                    ("b", "a", [1, 99]), ("b", "a", [1, 2]), ("b", "a", [1, 1]),
                                    ("b", "a", []), ("b", "a", [True]), ("b", "a", [2**63])):
            with self.subTest(targets=targets, sender=sender, to=to), self.assertRaises(ValueError):
                self.send(sender, to, "ans", closes=targets)
        self.assertEqual(self.s.status()["total_messages"], 2)
        self.assertEqual(self.pending("b"), [1])

    def test_two_valid_broadcast_responses_commit_once_each(self):
        self.send(to="all")
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            rows = list(pool.map(lambda name: self.send(name, "a", "ans", closes=[1]), ["b", "c"]))
        self.assertEqual(sorted(m["seq"] for m in rows), [2, 3])
        self.assertEqual([m["already_closed"] for m in rows if "already_closed" in m], [[1]])
        self.assertEqual(self.pending("b") + self.pending("c"), [])
        self.assertEqual(self.s.read(read_all=True)[2]["already_closed"], [1])

    def test_pending_explicit_receipts_through_cli_and_mcp(self):
        def cli(*args):
            p = subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), "--dir",
                                str(self.path), *args], capture_output=True, encoding="utf-8", timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout

        self.send(to="b,c")
        cli("read", "--agent", "b", "--to-me-only", "--update-cursor")
        data = cli("read", "--agent", "b", "--pending-only", "--format", "adaptive")
        self.assertEqual(bus_pages.decode(data)[0]["seq"], 1)
        out = cli("send", "--from", "b", "--to", "a", "--act", "ans", "--body", "ok",
                  "--topic", "demo", "--closes", "1", "--format", "json")
        self.assertEqual(json.loads(out)["closes"], [1])
        self.assertEqual(self.pending("c"), [1])
        send = {"to": ["a"], "act": "ans", "topic": "demo", "body": "ok", "closes": [1], "format": "json"}
        calls = [("bus_read", {"pending_only": True, "format": "json"}),
                 ("bus_send", dict(send, **{"from": "b"})), ("bus_send", send),
                 ("bus_read", {"pending_only": True, "format": "json"}),
                 ("bus_send", {"from": "b", "to": ["a"], "act": "ans", "topic": "demo",
                               "body": "wrong identity", "in_reply_to": 1})]
        lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                             "params": {"name": name, "arguments": args}}) for i, (name, args) in enumerate(calls)]
        proc = subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus-mcp.py"), "--dir", str(self.path),
                               "--agent", "c"], input="\n".join(lines)+"\n", capture_output=True,
                              encoding="utf-8", timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        results = [json.loads(json.loads(line)["result"]["content"][0]["text"]) for line in proc.stdout.splitlines()]
        self.assertEqual(results[0][0]["seq"], 1)
        self.assertEqual(results[1]["error"], "invalid_request")
        self.assertEqual(results[2]["closes"], [1])
        self.assertEqual(results[3], [])
        self.assertEqual(results[4]["error"], "invalid_request")

    def test_wait_batch_is_bounded_and_skips_urgent_messages(self):
        self.send(act="stat")
        with patch("bus_store.time.sleep", side_effect=lambda delay: self.send(act="stat")) as sleep:
            batch = self.s.wait(agent="b", batch_ms=25, timeout=1, limit=2, update_cursor=True)
            sleep.assert_called_once_with(0.025)
        self.assertEqual([m["seq"] for m in batch["messages"]], [1, 2])
        self.send()
        with patch("bus_store.time.sleep") as sleep:
            self.s.wait(agent="b", batch_ms=200, timeout=1)
            sleep.assert_not_called()
        with self.assertRaises(ValueError):
            self.s.wait(agent="b", batch_ms=-1)

    def test_row_defaults_extensions_and_mixed_pages(self):
        msg = self.send(act="stat")
        msg.update(confidence=0.0, extension=[1.0, True, 1], verified=True, assumptions=["one"])
        wire = bus_pages.encode([msg], lang.Grammar([]))
        self.assertEqual(json.loads(wire)[0], "row1")
        self.assertLess(len(wire), len(lang.dump([msg])))
        self.assertEqual(json.dumps(bus_pages.decode(wire), sort_keys=True), json.dumps([msg], sort_keys=True))
        mixed = [msg, dict(msg, closes=[1])]
        self.assertEqual(bus_pages.decode(bus_pages.encode(mixed, lang.Grammar([]))), mixed)
        bad = json.loads(wire)
        bad[-1]["seq"] = 99
        with self.assertRaises(ValueError):
            bus_pages.decode(lang.dump(bad))

    def test_page_margin_both_conditions_and_bytes(self):
        for price, candidate, accept in ((100, 92, True), (100, 93, False),
                                         (200, 190, True), (200, 191, False)):
            self.assertEqual(bus_pages._select("base", ["row"], {"base": price, "row": candidate}.get),
                             "row" if accept else "base")
        self.assertEqual(bus_pages._select("base", ["longer"], {"base": 100, "longer": 1}.get), "base")


class SequenceTests(unittest.TestCase):
    @staticmethod
    def report(count):
        return ["build", ["version", "1.4"], ["elapsed_ms", 344], ["success", False],
                ["errors", *[["error", "warn", "file", i, "example"] for i in range(count)]]]

    def test_one_learned_rule_handles_zero_to_five_and_unseen_lengths(self):
        examples = [self.report(i % 6) for i in range(64)]
        g, report = lang.evolve(examples, lang.Grammar([]))
        self.assertEqual(report["round_trips"], 64)
        self.assertEqual(len(g.rules), 1)
        self.assertIn('["*"', lang.dump(g.rules))
        for n in range(9):
            original = self.report(n)
            wire = g.encode(original)
            self.assertTrue(wire.startswith("@"))
            self.assertEqual(g.decode(wire), original)
        mixed = self.report(3)
        mixed[-1].append(["unrelated", True])
        self.assertEqual(g.decode(g.encode(mixed)), mixed)
        self.assertEqual(g.encode(mixed), lang.dump(mixed))
        with tempfile.TemporaryDirectory() as tmp:
            store = BusStore(Path(tmp))
            store.init()
            for row in examples[:32]:
                store.send(sender="a", recipients=["b"], act_or_kind="stat", topic="demo",
                           body=lang.dump(row), dialect="symbolic")
            import bus_grammar as registry
            frame = registry.command(store, "encode", body=lang.dump(self.report(5)))["body"]
            self.assertTrue(frame.startswith("@"))
            registry.command(store, "feedback", version=frame[1:17], rule=0, agent="b", result="fail")
            self.assertEqual(registry.command(store, "decode", body=frame)["body"], lang.dump(self.report(5)))

    def test_bad_sequence_templates_and_frames(self):
        for pattern in (["*", ["x"]], ["list", ["*", "n"]], ["list", ["*", ["x"]], "n"],
                        ["outer", ["*", ["inner", ["*", ["x"]]]]]):
            with self.assertRaises(ValueError):
                lang.Grammar([pattern])
        g = lang.Grammar([["list", ["*", ["point", "n", "s"]]]])
        for bad in ([0], [0, -1], [0, True], [0, 1.0], [0, 1], [0, 1, 2, 3],
                    [0, 0, "extra"], [0, 2**40]):
            with self.assertRaises(ValueError):
                g.decode(f"@{g.version} {lang.dump(bad)}")
        sample = ["list", ["point", 1, "x"], ["point", 3, "y"]]
        self.assertEqual(g.pack(sample), [0, 2, 1, "x", 3, "y"])
        self.assertEqual(g.decode(f"@{g.version} [0,0]"), ["list"])

    def test_comprehension_counterbalancing_and_scoring(self):
        pages = comprehension.sheets()
        for key in pages:
            self.assertEqual(len(pages[key]), 21)
            self.assertEqual(sum("@" in line for line in pages[key]), 10)
        for a, b in zip(pages["A"][1:], pages["B"][1:]):
            self.assertNotEqual("@" in a, "@" in b)
        with tempfile.TemporaryDirectory() as tmp:
            for key in pages:
                answers = [r[2] for r in comprehension.cases()]
                if key == "A":
                    answers[1] = int(answers[1])
                (Path(tmp) / (key+".json")).write_text(json.dumps({"answers": answers, "decoded": []}))
            report = comprehension.score(Path(tmp))
            self.assertEqual(report["incorrect"], [["A", 2]])
            self.assertEqual(report["scores"]["frame"]["correct"], 20)
