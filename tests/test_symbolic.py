"""Symbolic syntax, independent validation, evolution and bus integration."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path[:0] = [str(BIN), str(ROOT / "examples")]
import bus_language as lang
import bus_grammar as registry
from bus_store import BusStore
from evolve import bench, review


class SyntaxTests(unittest.TestCase):
    def test_strict_terms(self):
        for text in ('[]', '{}', 'true', '["A"]', '[1,2]', '["x",[]]', '["x",{}]',
                     '["x",NaN]', '["x",1e800]', '["x","\\ud800"]', '["ok"] ["other"]',
                     '["x",' * 18 + 'true' + ']' * 18, '["x",' + '1,' * 128 + '0]',
                     '["x","' + 'x' * lang.MAX_BYTES + '"]'):
            with self.subTest(text=text[:50]), self.assertRaises(ValueError):
                lang.parse(text)

    def test_codec_checks_types_arity_and_version(self):
        g = lang.Grammar([["p", ["a", "s"], ["b", "n"], ["c", "b"], ["d", "z"]]])
        prefix = "@" + g.version + " "
        self.assertEqual(g.decode(prefix + '[0,"a  b",1,true,null]'),
                         ["p", ["a", "a  b"], ["b", 1], ["c", True], ["d", None]])
        for bad in ('[0]', '[0,"x",false,true,null]', '[0,"x",1,1,null]',
                    '[0,"x",1,true,null,4]', '[1]', '[-1]', '[false]', '[0,["x"],1,true,null]'):
            with self.subTest(frame=bad), self.assertRaises(ValueError):
                g.decode(prefix + bad)
        with self.assertRaises(ValueError):
            lang.Grammar([]).decode(prefix + '[0,"x",1,true,null]')

    def test_deterministic_learning_and_composition(self):
        train = [bench(i) for i in range(32)]
        grammar, report = lang.evolve(train, lang.Grammar([]))
        self.assertEqual((report["training"], report["validation"]), (24, 8))
        self.assertLess(report["selected_cost"], report["baseline_cost"])
        self.assertEqual(grammar.version, lang.evolve(train, lang.Grammar([]))[0].version)
        self.assertNotIn("keep", lang.dump(grammar.describe()))
        self.assertEqual(grammar.encode(["new", 1]), '["new",1]')
        rng = random.Random(37)
        for i in range(100):
            row = bench(i + 100)
            row[3][1][1] = rng.uniform(-20, 20)
            row[5][1] = 'żółć  \n"literal"\\path (ok) ' + str(i)
            tree = ["verify", row, bench(i), ["nonce", i, None, False]]
            frame = grammar.encode(tree)
            self.assertTrue(frame.startswith("@"))
            self.assertEqual(lang.dump(tree), lang.dump(grammar.decode(frame)))

    def test_recent_holdout_prevents_useless_rule(self):
        g, report = lang.evolve([bench(i) for i in range(24)] + [review(i) for i in range(8)],
                                lang.Grammar([]))
        self.assertGreater(report["candidate_cost"], report["baseline_cost"])
        self.assertEqual(g.version, "base")
        old, _ = lang.evolve([bench(i) for i in range(32)], g)
        self.assertEqual(lang.evolve([["short", i] for i in range(32)], old)[0].version, "base")
        self.assertEqual(lang.evolve([bench(i) for i in range(8)], old)[0].version, old.version)

    def test_no_promotion_when_dictionary_is_expensive(self):
        cost = lambda s: 100000 if s.startswith('{"version"') else len(s)
        g, _ = lang.evolve([bench(i) for i in range(32)], lang.Grammar([]), cost)
        self.assertFalse(g.rules)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"AGENT_BUS_REDACT_CONFIG": "", "AGENT_BUS_MIRROR_MD": "",
                                      "BUS_FROM": "", "BUS_TO": "", "BUS_PEERS": ""})
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = BusStore(self.path)
        self.s.init()

    def send(self, value, **kw):
        return self.s.send(sender="a", recipients=["b"], act_or_kind="stat", topic="demo",
                           body=value if isinstance(value, str) else lang.dump(value), dialect="symbolic", **kw)

    def command(self, action, **kw):
        return registry.command(self.s, action, **kw)

    def train(self, n=32):
        for i in range(n):
            self.send(bench(i))

    def test_generation_feedback_retirement_and_old_frame(self):
        self.train()
        first = self.command("show")["version"]
        original = lang.dump(bench(49))
        frame = self.command("encode", body=original)["body"]
        self.assertTrue(frame.startswith("@" + first))
        for i in range(32):
            self.send(review(i))
        new = self.command("show")
        self.assertNotEqual(first, new["version"])
        self.assertEqual(len(new["rules"]), 2)
        self.assertEqual(self.send(frame)["body"], original)
        self.assertEqual(self.command("show", version=first)["rules"][0][0], "bench")
        args = dict(version=first, rule=0, agent="b")
        self.assertTrue(self.command("feedback", result="fail", **args)["blocked"])
        self.command("evolve")
        self.assertEqual(self.command("encode", body=original)["body"], original)
        self.assertEqual(self.command("decode", body=frame)["body"], original)
        self.assertTrue(self.command("feedback", version=first, rule=0, agent="c", result="ok")["blocked"])
        self.assertFalse(self.command("feedback", result="ok", **args)["blocked"])
        self.command("evolve")
        # A cleared veto only makes the rule eligible again. The held-out
        # messages are mostly reviews, so one bench cannot pay for the rule.
        self.assertEqual(self.command("encode", body=original)["body"], original)
        self.train(31)
        self.assertTrue(self.command("encode", body=original)["body"].startswith("@"))

    def test_preview_pin_and_resume(self):
        self.train(24)
        before = self.command("history")
        preview = self.command("preview")
        self.assertEqual(self.command("history"), before)
        self.assertNotEqual(preview["version"], "base")
        self.assertEqual(self.command("evolve")["version"], preview["version"])
        self.command("pin", version="base")
        self.train(8)
        self.assertEqual(self.command("show")["version"], "base")
        with self.assertRaises(ValueError):
            self.command("evolve")
        self.command("resume")
        self.assertEqual(self.command("evolve")["version"], preview["version"])
        with self.assertRaises(ValueError):
            self.command("pin", version="invalid")

    def test_redact_escaped_literals_preserve_spaces_and_env(self):
        cfg = {"rules": [{"pattern": "example", "replacement": 'a "safe" string'}]}
        (self.path / ".redactions.json").write_text(json.dumps(cfg), encoding="utf-8")
        env = " ".join(f"ABC{i}=1" for i in range(15))
        m = self.send(r'["test","a  b\n    \u0065xample","' + env + '"]', redact=True)
        self.assertEqual(json.loads(m["body"]), ["test", 'a  b\n    a "safe" string', env])
        self.assertEqual(m["blob_refs"], [])
        with self.assertRaises(ValueError):
            self.send('["example",1]', redact=True)
        with self.assertRaises(ValueError):
            self.send('@aaaaaaaaaaaaaaaa [0,1]')
        self.assertEqual(self.command("history")["observations"], 1)

    def test_non_symbolic_traffic_does_not_train(self):
        self.s.send(sender="a", recipients=["b"], act_or_kind="fyi", topic="text", body=lang.dump(bench(1)))
        self.assertEqual(self.command("history")["observations"], 0)
        self.assertEqual(self.command("preview")["samples"], 0)

    def test_concurrent_boundary(self):
        self.train(30)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            result = list(pool.map(self.send, [bench(i) for i in range(30, 34)]))
        self.assertEqual(sorted(m["seq"] for m in result), [31, 32, 33, 34])
        history = self.command("history")
        self.assertEqual(history["observations"], 34)
        self.assertEqual(history["last"]["through_seq"], 32)
        self.assertEqual(len(history["versions"]), 1)

    def test_symbolic_pages_do_not_skip_unread_or_consume_filtered_history(self):
        self.train(21)
        opts = dict(agent="b", page=True, to_me_only=True, update_cursor=True)
        self.assertEqual(self.s.read(since=20, **opts)[0]["seq"], 21)
        self.assertEqual(self.s.read(limit=1, topic="demo", **opts)[0]["seq"], 1)
        first = self.s.read(limit=20, **opts)
        second = self.s.read(limit=20, **opts)
        self.assertEqual([m["seq"] for m in first + second], list(range(1, 22)))
        self.assertEqual(self.s.read(**opts), [])

    def test_cli_and_mcp_roundtrip_across_processes(self):
        self.train()
        version = self.command("show")["version"]

        def cli(*args, body=None, code=0):
            p = subprocess.run([sys.executable, "-I", str(BIN / "bus.py"), "--dir", str(self.path), *args],
                               input=body, capture_output=True, encoding="utf-8", timeout=20)
            self.assertEqual(p.returncode, code, p.stderr)
            return p.stdout.strip()

        original = lang.dump(bench(49))
        cli("init")
        self.assertTrue((self.path / "SYMBOLIC.md").exists())
        frame = cli("grammar", "encode", body=original)
        self.assertEqual(cli("grammar", "decode", "--body", frame), original)
        cli("grammar", "decode", "--body", "@bad [0]", code=2)
        cli("send", "--from", "a", "--to", "b", "--act", "stat", "--topic", "test",
            "--dialect", "symbolic", "--body", frame)
        items = json.loads(cli("read", "--agent", "b", "--format", "symbolic"))
        self.assertEqual(items[-1]["body"], frame)
        calls = [
            ("bus_grammar", {"action": "show"}),
            ("bus_grammar", {"action": "pin", "version": "base"}),
            ("bus_grammar", {"action": "decode", "body": "@bad [0]"}),
            ("bus_grammar", {"action": "encode", "body": original}),
            ("bus_read", {"format": "symbolic", "limit": 1}),
            ("bus_grammar", {"action": "feedback", "version": version, "rule": 0, "result": "fail"}),
            ("bus_send", {"act": "stat", "topic": "demo", "body": frame, "dialect": "symbolic", "format": "json"}),
        ]
        lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                             "params": {"name": name, "arguments": args}}) for i, (name, args) in enumerate(calls)]
        lines.append(json.dumps({"jsonrpc": "2.0", "id": 99, "method": "resources/read",
                                 "params": {"uri": "bus://symbolic"}}))
        p = subprocess.run([sys.executable, "-I", str(BIN / "bus-mcp.py"), "--dir", str(self.path), "--agent", "b"],
                           input="\n".join(lines)+"\n", capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        results = [json.loads(line)["result"] for line in p.stdout.splitlines()]
        self.assertIn("evolving grammars", results.pop()["contents"][0]["text"])
        self.assertEqual([r["isError"] for r in results], [False, True, True, False, False, False, False])
        bodies = [r["content"][0]["text"] for r in results]
        self.assertEqual(json.loads(bodies[0])["version"], version)
        self.assertEqual(bodies[3], frame)
        self.assertEqual(json.loads(bodies[4])[0]["seq"], 1)
        self.assertEqual(json.loads(bodies[4])[0]["body"], self.command("encode", version=version, body=lang.dump(bench(0)))["body"])
        self.assertTrue(json.loads(bodies[5])["blocked"])
        self.assertEqual(json.loads(bodies[6])["body"], original)
        self.assertEqual(len(self.s.read(agent="b")), 33)


if __name__ == "__main__":
    unittest.main()
