"""Regression cases from the first two-agent trial."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path[:0] = [str(BIN), str(ROOT / "examples")]
import bus_grammar as registry
import bus_language as lang
import bus_pages
from bus_store import BusStore
from evolve import bench


class SessionTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"AGENT_BUS_MIRROR_MD": "0"})
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.store = BusStore(self.path)
        self.store.init(agents=["a", "b", "c"], default_max_turns=0)

    def send(self, sender="a", to="b", act="req", parent=None, **kw):
        kw.setdefault("needs_reply", act == "req")
        kw.setdefault("body", "message")
        return self.store.send(sender=sender, recipients=to.split(","), act_or_kind=act, topic="test",
                               in_reply_to=parent, **kw)

    def pending(self, agent="b"):
        # A new client knows only the committed database.
        return [r["seq"] for r in BusStore(self.path).status(agent=agent)["pending_replies"]]

    def cursor(self, agent="b"):
        return next(c for c in self.store.status()["cursors"] if c["agent"] == agent)

    def test_read_does_not_answer_and_handoff_can_ask_again(self):
        self.send()
        self.store.read(agent="b", to_me_only=True, update_cursor=True)
        self.assertEqual(self.store.status(agent="b")["unread_count"], 0)
        self.assertEqual(self.pending(), [1])
        for act in ("ack", "stat", "fyi", "req"):
            self.send("b", "a", act, 1, needs_reply=False)
        self.send("c", "a", "ans", 1)
        self.send("b", "c", "ans", 1)
        self.assertEqual(self.pending(), [1])
        reply = self.send("b", "all", "prop", 1, needs_reply=True)
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.pending("a"), [reply["seq"]])
        self.assertEqual(self.pending("c"), [reply["seq"]])
        self.send("a", "b", "rev", reply["seq"])
        self.assertEqual(self.pending("c"), [])

    def test_explicit_recipients_broadcast_and_author_cancellation(self):
        for act in ("ana", "rev", "esc", "ans", "prop"):
            seq = self.send(to="b,c")["seq"]
            self.send("b", "a", act, seq)
            self.assertEqual(self.pending(), [])
            self.assertEqual(self.pending("c"), [seq])
            with self.assertRaises(ValueError):
                self.store.cancel(agent="c", seq=seq)
            self.store.cancel(agent="a", seq=seq)
            self.store.cancel(agent="a", seq=seq)
            self.assertEqual(self.pending("c"), [])
        self.assertEqual(len(self.store.read(read_all=True)), 10)
        num = self.send(to="all")["seq"]
        self.send("a", "all", "ans", num)
        self.assertEqual(self.pending(), [num])
        self.send("c", "a", "ans", num)
        self.assertEqual(self.pending(), [])

    def test_separate_feed_inbox_limits_and_empty_scans(self):
        read = dict(agent="b", to_me_only=True, update_cursor=True)
        self.send(to="c")
        self.assertEqual(self.store.read(**read), [])
        self.assertEqual(self.cursor()["inbox_seq"], 1)
        self.send()
        self.send()
        self.assertEqual(self.store.read(**read, limit=1)[0]["seq"], 2)
        self.assertEqual(self.cursor()["last_seq"], 0)
        self.assertEqual(self.cursor()["inbox_seq"], 2)
        self.assertEqual([r["seq"] for r in self.store.read(agent="b", update_cursor=True)], [1, 2, 3])
        self.assertEqual(self.store.status(agent="b")["unread_count"], 1)
        self.assertEqual(self.store.read(**read, topic="test")[0]["seq"], 3)
        self.assertEqual(self.store.read(**read)[0]["seq"], 3)
        self.assertEqual(self.pending(), [2, 3])

    def test_concurrent_insert_between_read_and_cursor_is_not_lost(self):
        self.send()
        advance = self.store.set_cursor

        def insert(*args, **kw):
            self.send()
            advance(*args, **kw)

        with patch.object(self.store, "set_cursor", side_effect=insert):
            self.store.read(agent="b", to_me_only=True, update_cursor=True)
        self.assertEqual(self.cursor()["inbox_seq"], 1)
        self.assertEqual(self.store.read(agent="b", to_me_only=True)[0]["seq"], 2)

    def test_upgrade_v2_preserves_both_positions_without_replaying(self):
        self.send()
        with sqlite3.connect(self.store.db_path) as db:
            db.executescript("""
                DROP TABLE reply_cancellations;
                DROP TABLE cursors;
                CREATE TABLE cursors(agent TEXT PRIMARY KEY, last_seq INTEGER DEFAULT 0,
                                     updated_at TEXT, status TEXT, meta_json TEXT DEFAULT '{}');
                INSERT INTO cursors VALUES('b',1,'old','idle','{}');
            """)
        db.close()
        self.store = BusStore(self.path)
        self.assertEqual(self.pending(), [1])
        self.assertEqual(self.cursor()["inbox_seq"], 1)
        self.assertEqual(self.cursor()["last_seq"], 1)
        self.assertEqual(self.store.read(agent="b", to_me_only=True), [])
        self.send()
        self.assertEqual(self.store.read(agent="b", to_me_only=True)[0]["seq"], 2)

    def test_wait_cleanup_and_replaced_presence(self):
        self.assertEqual(self.store.wait(agent="b", timeout=0)["reason"], "timeout")
        self.assertEqual(self.cursor()["status"], "idle")
        self.assertTrue(self.store.wait(agent="b", on_lease_free="free", timeout=0)["lease_free"])
        self.assertEqual(self.cursor()["status"], "idle")
        with patch.object(self.store, "read", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.store.wait(agent="b", timeout=0)
        self.assertEqual(self.cursor()["status"], "idle")
        with self.store._waiting("b"):
            self.send("b", "a", "stat")
        self.assertEqual(self.cursor()["status"], "working")

    def reports(self, count=32):
        return [self.send(act="stat", dialect="symbolic", body=lang.dump(bench(i+100))) for i in range(count)]

    def test_page_cost_cold_warm_mixed_and_malformed(self):
        rows = self.reports()
        g = lang.Grammar(registry.command(self.store, "show")["rules"])
        rows.append(self.send(act="stat", body="@12 original\nPolski tekst"))
        rows.append(self.send(act="stat", dialect="symbolic", body='["short",true]'))
        warm = bus_pages.encode(rows, g, g.version)
        cold = bus_pages.encode(rows, g, "0000000000000000")
        self.assertIn("rules", json.loads(cold))
        self.assertNotIn("rules", json.loads(warm))
        self.assertEqual(bus_pages.decode(cold), rows)
        self.assertEqual(bus_pages.decode(warm, lambda v: g), rows)
        with self.assertRaises(ValueError):
            bus_pages.decode(warm)
        with self.assertRaises(ValueError):
            bus_pages.decode(warm, lambda v: lang.Grammar([]))
        self.assertLess(lang.estimate(warm), lang.estimate(cold))
        self.assertLess(lang.estimate(cold), lang.estimate(lang.dump(rows)))
        self.assertEqual(bus_pages.encode([], g), "[]")
        self.assertEqual(bus_pages.decode(bus_pages.encode(rows[:1], g)), rows[:1])
        # Legacy single-message arrays remain readable. The new row removes
        # exact default values and includes extensions only when present.
        self.assertEqual(bus_pages.decode(lang.dump(rows[:1])), rows[:1])
        self.assertEqual(json.loads(bus_pages.encode(rows[:1], g))[0], "row1")
        single = bus_pages.encode(rows[:1], g, g.version)
        self.assertEqual(json.loads(single)[0], "row1")
        self.assertTrue(json.loads(single)[-2].startswith("@"))
        self.assertLess(len(single), len(lang.dump(rows[:1])) // 2)
        self.assertEqual(bus_pages.decode(single, lambda v: g), rows[:1])
        for key, bad in [("rules", []), ("fields", ["body", "body"]), ("rows", [[1]]), ("page", 9)]:
            obj = json.loads(cold)
            obj[key] = bad
            with self.assertRaises(ValueError):
                bus_pages.decode(lang.dump(obj))

    def test_subtree_slot_learned_and_rejects_non_terms(self):
        rows = [["long_report", ["baseline", i], ["input_sample", i], ["output_sample", i],
                 ["review_cycle", i], ["current_state", "pass"], ["extra_" + str(i), i]] for i in range(32)]
        grammar, _ = lang.evolve(rows, lang.Grammar([]))
        self.assertTrue(any("t" in rule for rule in grammar.rules))
        for row in rows:
            self.assertEqual(grammar.decode(grammar.encode(row)), row)
        g = lang.Grammar([["wrap", "t"]])
        for invalid in ("false", "[0,2]", '"a"'):
            with self.assertRaises(ValueError):
                g.decode(f"@{g.version} [0,{invalid}]")

    def test_learner_does_not_hold_writer_lock_or_override_new_feedback(self):
        self.reports()
        version = registry.command(self.store, "show")["version"]
        started, release = threading.Event(), threading.Event()
        evolve = lang.evolve

        def delayed(*args, **kw):
            started.set()
            if not release.wait(10):
                raise AssertionError("learner blocked another writer")
            return evolve(*args, **kw)

        with patch.object(lang, "evolve", side_effect=delayed), concurrent.futures.ThreadPoolExecutor(2) as pool:
            result = pool.submit(registry.command, self.store, "evolve")
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(pool.submit(self.send).result(timeout=5)["seq"], 33)
                registry.command(self.store, "feedback", version=version, rule=0, agent="b", result="fail")
            finally:
                release.set()
            result.result(timeout=5)
        self.assertEqual(registry.command(self.store, "show")["version"], "base")

    def test_late_learner_cannot_rollback_newer_result(self):
        self.reports(33)
        registry.command(self.store, "evolve")
        self.assertEqual(registry.evolve(self.store, through_seq=32)["reason"], "superseded")
        self.assertEqual(registry.command(self.store, "history")["last"]["through_seq"], 33)

    def test_cli_mcp_same_pages_and_cancellation(self):
        def cli(*args, data=None, code=0):
            p = subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), "--dir", str(self.path), *args],
                               input=data, capture_output=True, encoding="utf-8", timeout=20)
            self.assertEqual(p.returncode, code, p.stderr)
            return p.stdout.strip()

        reports = self.reports()
        version = registry.command(self.store, "show")["version"]
        opts = ["--agent", "b", "--to-me-only", "--format", "adaptive", "--limit", "20"]
        cold = cli("read", *opts)
        self.assertEqual(cli("wait", *opts, "--timeout", "0"), cold)
        self.assertEqual(json.loads(cli("grammar", "decode-page", data=cold)), reports[:20])
        warm = cli("wait", *opts, "--timeout", "0", "--known-version", version)
        self.assertLess(len(warm), len(cold))
        legacy = cli("wait", "--agent", "b", "--to-me-only", "--format", "symbolic", "--timeout", "0")
        self.assertEqual(json.loads(legacy)[0]["seq"], 1)
        seq = self.send()["seq"]
        cli("cancel", "--agent", "b", "--seq", str(seq), code=2)
        cli("cancel", "--agent", "a", "--seq", str(seq))
        self.assertEqual(self.pending(), [])
        ask = self.send()["seq"]
        own = self.send("b", "c")["seq"]
        calls = [
            ("bus_read", {"format": "adaptive", "limit": 20}),
            ("bus_wait", {"format": "adaptive", "limit": 20, "timeout": 0}),
            ("bus_wait", {"format": "adaptive", "limit": 20, "timeout": 0, "known_version": version,
                          "update_cursor": True}),
            ("bus_grammar", {"action": "decode-page", "body": warm}),
            ("bus_cancel", {"agent": "a", "seq": ask}),
            ("bus_cancel", {"seq": ask}),
            ("bus_cancel", {"seq": own}),
            ("bus_wait", {"format": "symbolic", "limit": 1, "timeout": 0}),
        ]
        lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                             "params": {"name": name, "arguments": args}}) for i, (name, args) in enumerate(calls)]
        proc = subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus-mcp.py"), "--dir", str(self.path),
                               "--agent", "b"], input="\n".join(lines)+"\n", capture_output=True,
                              encoding="utf-8", timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        results = [json.loads(line)["result"]["content"][0]["text"] for line in proc.stdout.splitlines()]
        self.assertEqual(results[:3], [cold, cold, warm])
        self.assertEqual(json.loads(results[3]), reports[:20])
        self.assertEqual(json.loads(results[4])["error"], "invalid_request")
        self.assertEqual(json.loads(results[5])["error"], "invalid_request")
        self.assertEqual(json.loads(results[6]), {"cancelled": own})
        self.assertEqual(self.pending("b"), [ask])
        self.assertEqual(self.pending("c"), [])
        self.assertEqual(json.loads(results[7])[0]["seq"], 21)
        self.assertEqual(self.cursor()["inbox_seq"], 20)
        self.assertEqual(self.cursor()["last_seq"], 0)

    def test_commit_survives_failed_learning(self):
        with patch.object(registry, "INTERVAL", 1), patch.object(lang, "evolve", side_effect=ValueError("test")):
            with self.assertLogs("bus_store", level="WARNING"):
                self.reports(1)
        self.assertEqual(self.store.status()["total_messages"], 1)
        self.assertEqual(registry.command(self.store, "history")["observations"], 1)

    def test_short_rows_pay_for_one_header_and_preserve_distinct_json_types(self):
        g = lang.Grammar([["obs", ["id", "n"], ["ok", "b"]]])
        rows = [{"dialect": "symbolic", "confidence": [True, 1, 1.0][i % 3],
                 "body": lang.dump(["obs", ["id", i], ["ok", True]])} for i in range(20)]
        self.assertFalse(g.encode(lang.parse(rows[0]["body"])).startswith("@"))
        wire = bus_pages.encode(rows, g)
        self.assertEqual(json.loads(wire)["grammar"], g.version)
        self.assertNotIn("confidence", json.loads(wire)["common"])
        self.assertEqual([lang.dump(m["confidence"]) for m in bus_pages.decode(wire)],
                         [lang.dump(m["confidence"]) for m in rows])
