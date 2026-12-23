"""Staying in a thread without answering, and the topic taken from the parent."""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path.insert(0, str(BIN))
from bus_store import BusStore, StepBudgetExhaustedError, TurnCapExceededError

Server = runpy.run_path(str(BIN / "bus-mcp.py"))["BusMCPServer"]


class ThreadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = BusStore(self.path)
        self.s.init(agents=["ann", "ben"])
        clean = patch.dict("os.environ", {k: v for k, v in os.environ.items() if not k.startswith("BUS_")}, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def send(self, sender="ann", topic=None, act="stat", **kw):
        to = kw.pop("to", ["ben" if sender == "ann" else "ann"])
        return self.s.send(sender=sender, recipients=to, act_or_kind=act, topic=topic, body="text", **kw)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), "send", "--dir", str(self.path), "--from", "ann",
                               "--to", "ben", "--act", "stat", "--body", "x", *args], capture_output=True, encoding="utf-8", timeout=20)

    def test_a_continuation_stays_in_the_thread_and_answers_nothing(self):
        ask = self.send("ben", "views", act="req", needs_reply=True)
        answer = self.send(topic="views-numbers", in_reply_to=ask["seq"])
        more = self.send(continues=answer["seq"])
        self.assertEqual((more["trace_id"], more["topic"], more["in_reply_to"]), (ask["trace_id"], "views-numbers", None))
        renamed = self.send(topic="Run 2", continues=more["seq"])
        self.assertEqual((renamed["trace_id"], renamed["topic"]), (ask["trace_id"], "run-2"))
        self.assertEqual([m["seq"] for m in self.s.read(read_all=True, trace_id=ask["trace_id"])], [1, 2, 3, 4])
        # A watch on the topic of the request follows the thread.
        self.assertEqual([m["seq"] for m in self.s.wait(agent="ben", topics=["views"], since=0, timeout=0)["messages"]], [2, 3, 4])

    def test_a_continuation_leaves_the_request_open(self):
        ask = self.send("ben", "views", act="req", needs_reply=True)
        self.send(act="ans", continues=ask["seq"])
        self.assertEqual([m["seq"] for m in self.s.read(agent="ann", pending_only=True)], [ask["seq"]])
        self.send(act="ans", in_reply_to=ask["seq"])
        self.assertEqual(self.s.read(agent="ann", pending_only=True), [])

    def test_budget(self):
        first = self.send(topic="views", step_budget=2)
        self.assertEqual(self.send(continues=first["seq"])["step_budget"], 2)
        self.assertEqual(self.send(in_reply_to=first["seq"])["step_budget"], 1)  # As before.
        # Continuing each other must run into the same limit as answering.
        last, seen = first["seq"], []
        for sender in ("ben", "ann"):
            msg = self.send(sender, continues=last)
            last = msg["seq"]
            seen.append(msg["step_budget"])
        self.assertEqual(seen, [1, 0])
        with self.assertRaisesRegex(StepBudgetExhaustedError, f"linked to #{last}"):
            self.send("ben", continues=last)
        self.assertEqual(self.send("ann", continues=last)["step_budget"], 0)
        self.assertEqual(self.send("ben", act="esc", continues=last)["trace_id"], first["trace_id"])

    def test_a_larger_budget_needs_force(self):
        first = self.send(topic="views", step_budget=3)["seq"]
        for link in ("continues", "in_reply_to"):
            with self.subTest(link):
                self.assertEqual(self.send("ben", step_budget=1, **{link: first})["step_budget"], 1)
                self.assertEqual(self.send("ben", step_budget=2, **{link: first})["step_budget"], 2)
                with self.assertRaisesRegex(StepBudgetExhaustedError, "more than the 2 left"):
                    self.send("ben", step_budget=3, **{link: first})
                self.assertEqual(self.send("ben", step_budget=9, force=True, **{link: first})["step_budget"], 9)
        self.assertEqual(self.send(step_budget=3, continues=first)["step_budget"], 3)
        last = self.send(topic="fog", step_budget=0)["seq"]
        self.assertEqual(self.send("ben", act="esc", step_budget=0, continues=last)["step_budget"], 0)
        for act, budget in (("esc", 1), ("stat", 0)):
            with self.subTest(act), self.assertRaises(StepBudgetExhaustedError):
                self.send("ben", act=act, step_budget=budget, continues=last)
        self.assertEqual(self.send("ben", step_budget=4, topic="fog")["step_budget"], 4)

    def test_a_question_needs_a_step_for_its_answer(self):
        last = self.send(topic="views", step_budget=0)["seq"]
        self.assertEqual(self.send(continues=last)["step_budget"], 0)
        with self.assertRaisesRegex(StepBudgetExhaustedError, "for the reply"):
            self.send(continues=last, needs_reply=True)
        self.send(continues=last, needs_reply=True, act="esc")
        self.send(continues=last, needs_reply=True, force=True)
        one = self.send(topic="fog", step_budget=1)["seq"]
        asked = self.send(continues=one, needs_reply=True)
        self.assertEqual(self.send("ben", in_reply_to=asked["seq"])["step_budget"], 0)

    def test_a_continuation_closes_nothing(self):
        ask, other = (self.send("ben", topic, act="req", needs_reply=True)["seq"] for topic in ("views", "fog"))
        server = Server(self.path, "ann")
        for target in (ask, other):
            with self.subTest(target):
                with self.assertRaisesRegex(ValueError, "closes no request"):
                    self.send(continues=ask, closes=[target])
                self.assertEqual(self.cli("--continues", str(ask), "--closes", str(target)).returncode, 2)
                self.assertTrue(server.call_tool("bus_send", {"to": ["ben"], "act": "stat", "body": "x", "continues": ask, "closes": [target]})[1])
        self.assertEqual(self.s.status()["latest_seq"], other)
        self.assertEqual([m["seq"] for m in self.s.read(agent="ann", pending_only=True)], [ask, other])

    def test_a_third_agent_joins_at_the_usual_cost(self):
        ask = self.send("ben", "views", act="req", needs_reply=True)
        note = self.send("cam", to=["ann", "ben"], continues=ask["seq"])
        self.assertEqual((note["trace_id"], note["step_budget"]), (ask["trace_id"], ask["step_budget"] - 1))
        self.assertEqual([m["seq"] for m in self.s.read(agent="ann", pending_only=True)], [ask["seq"]])
        with self.assertRaisesRegex(ValueError, "only a recipient may close"):
            self.send("cam", to=["ben"], in_reply_to=ask["seq"], closes=[ask["seq"]])

    def test_the_topic_of_the_parent(self):
        ask = self.send("ben", "Views 2")
        self.assertEqual(self.send(in_reply_to=ask["seq"])["topic"], "views-2")
        self.assertEqual(self.send(in_reply_to=str(ask["seq"]), topic="other")["topic"], "other")
        with self.assertRaisesRegex(ValueError, "topic is required"):
            self.send()
        for empty in ("", " "):
            with self.assertRaises(ValueError):
                self.send(topic=empty, in_reply_to=ask["seq"])
        # It counts for the turn cap of that topic like a topic that was typed.
        for _ in range(4):
            self.send(act="ana", in_reply_to=ask["seq"])
        with self.assertRaises(TurnCapExceededError):
            self.send(act="ana", in_reply_to=ask["seq"])
        # A reply to a message that is not there keeps working with a topic, as before.
        self.assertEqual(self.send(topic="views", in_reply_to=99)["in_reply_to"], 99)
        with self.assertRaisesRegex(ValueError, "no message #99"):
            self.send(in_reply_to=99)

    def test_wrong_use(self):
        seq = self.send(topic="views")["seq"]
        for kw in (dict(continues=99), dict(continues=99, topic="views"), dict(continues=0), dict(continues=-1), dict(continues=2**63),
                   dict(in_reply_to=2**63, topic="views"), dict(in_reply_to=str(-2**63), topic="views"), dict(in_reply_to=0),
                   dict(continues=str(seq)), dict(continues=True),
                   dict(continues=seq, in_reply_to=seq), dict(continues=seq, trace_id="t-1")):
            with self.subTest(kw), self.assertRaises(ValueError):
                self.send(**kw)
        self.assertEqual(self.s.status()["latest_seq"], seq)
        # Scripts say 0 for no parent.
        self.assertEqual(self.send(topic="views", in_reply_to=0)["trace_id"], f"t-{seq + 1}")

    def test_a_failing_hint_does_not_look_like_a_failed_send(self):
        self.send(topic="views")
        for fault in ("s.BusStore.cited_message = broken", "sys.stderr = type('E', (), {'write': broken, 'flush': broken})()"):
            code = ("import runpy, sys\nsys.path.insert(0, sys.argv.pop(1))\nimport bus_store as s\n"
                    f"def broken(*a, **k): raise OSError('gone')\n{fault}\n"
                    "sys.argv[0] = sys.argv.pop(1)\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
            before = self.s.status()["latest_seq"]
            done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(BIN), str(BIN / "bus.py"), "send", "--dir", str(self.path),
                                   "--from", "ann", "--to", "ben", "--act", "stat", "--topic", "views", "--body", "x", "--refs", "1"],
                                  capture_output=True, encoding="utf-8", timeout=20)
            self.assertEqual((done.returncode, done.stdout.split()), (0, [str(before + 1)]), done.stderr)
        with patch.object(self.s, "_read_conn", side_effect=OSError):
            self.assertIsNone(self.s.cited_message(["abc", "src/a.py:3"], 9))

    def test_redaction_with_the_topic_of_the_parent(self):
        rules = self.path / "rules.json"
        rules.write_text(json.dumps({"rules": [{"pattern": "text", "replacement": "[x]"}]}), encoding="utf-8")
        seq = self.send(topic="views")["seq"]
        msg = self.send(continues=seq, redact=True, redact_config=str(rules))
        self.assertEqual((msg["topic"], msg["body"]), ("views", "[x]"))
        # A rule that is newer than the topic, also where the topic counts for the turn cap.
        rules.write_text(json.dumps({"rules": [{"pattern": "secret", "replacement": "open"}]}), encoding="utf-8")
        old = self.send(topic="secret-plan")["seq"]
        for link in ("continues", "in_reply_to"):
            msg = self.send(redact=True, redact_config=str(rules), **{link: old})
            self.assertEqual(msg["topic"], "open-plan")
        for _ in range(4):
            self.send(topic="open-plan", act="ana")
        with self.assertRaisesRegex(TurnCapExceededError, f"'open-plan', taken from #{old}, reached"):
            self.send(act="ana", redact=True, redact_config=str(rules), continues=old)

    def test_cited_messages(self):
        for _ in range(3):
            self.send(topic="views")
        for refs, cited in ((["src/a.py:2", "#2", "1"], 2), (["3"], 3), (["99", "1"], 1), (["4"], None), (["0", "-1", "2.1", "v2", "9" * 30], None),
                            ([], None), (["a2", "bus#2"], None)):
            with self.subTest(refs):
                self.assertEqual(self.s.cited_message(refs, 4), cited)
        self.assertIsNone(self.s.cited_message(["3", "9" * 5000], 3))

    def test_cli(self):
        self.assertEqual(self.cli().returncode, 2)
        first = self.cli("--topic", "views", "--refs", "abc1234")
        self.assertEqual((first.stdout.strip(), first.stderr), ("1", ""))
        hint = self.cli("--topic", "views", "--refs", "abc1234,#1")
        self.assertEqual((hint.returncode, hint.stdout.strip()), (0, "2"))
        self.assertIn("cites #1", hint.stderr)
        self.assertIn("--continues 1", hint.stderr)
        for args in (("--continues", "1"), ("--in-reply-to", "1"), ("--topic", "views", "--trace-id", "t-1")):
            done = self.cli("--refs", "1", *args)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual([m["trace_id"] for m in self.s.read(read_all=True)], ["t-1", "t-2", "t-1", "t-1", "t-1"])
        self.assertEqual(self.cli("--continues", "99").returncode, 2)

    def test_mcp(self):
        server = Server(self.path, "ann")
        base = {"to": ["ben"], "act": "stat", "body": "x"}
        self.send("ben", "views")
        text, error = server.call_tool("bus_send", {**base, "continues": 1, "format": "json"})
        self.assertFalse(error, text)
        self.assertEqual((json.loads(text)["trace_id"], json.loads(text)["topic"]), ("t-1", "views"))
        self.assertFalse(server.call_tool("bus_send", {**base, "in_reply_to": 1})[1])
        for bad in ({}, {"continues": 99}, {"continues": "1"}, {"continues": 2**63}, {"in_reply_to": 2**70, "topic": "views"}, {"continues": 1, "in_reply_to": 1}, {"continues": 1, "from": "cam"}):
            with self.subTest(bad):
                self.assertTrue(server.call_tool("bus_send", {**base, **bad})[1])
        self.assertEqual(self.s.status()["latest_seq"], 3)
        self.assertFalse(server.call_tool("bus_send", {**base, "continues": 1})[1])

    def test_one_short_closing_message_after_budget_exhausted(self):
        last = self.send("ben", topic="close-me", step_budget=0)["seq"]
        def raw(sender, act, body, **kw):
            to = ["ben" if sender == "ann" else "ann"]
            return self.s.send(sender=sender, recipients=to, act_or_kind=act, body=body, **kw)
        # Non-closing acts, needs_reply=True, and oversized closing bodies stay refused.
        with self.assertRaises(StepBudgetExhaustedError):
            raw("ann", "ans", "short", in_reply_to=last)
        with self.assertRaises(StepBudgetExhaustedError):
            raw("ann", "ack", "short", in_reply_to=last, needs_reply=True)
        with self.assertRaisesRegex(StepBudgetExhaustedError, "exceeds 500 chars"):
            raw("ann", "ack", "x" * 501, in_reply_to=last, needs_reply=False)
        # First short ack/fyi without needs_reply is allowed and recorded with budget 0.
        c1 = raw("ann", "ack", "agreed, dropping lead", in_reply_to=last, needs_reply=False)
        self.assertEqual(c1["step_budget"], 0)
        # Second closing message from the same agent on the same trace is refused.
        with self.assertRaisesRegex(StepBudgetExhaustedError, "already sent"):
            raw("ann", "fyi", "one more", in_reply_to=last, needs_reply=False)
        # The other agent still gets its own single closing message.
        c2 = raw("ben", "fyi", "noted", in_reply_to=c1["seq"], needs_reply=False)
        self.assertEqual(c2["step_budget"], 0)
        with self.assertRaisesRegex(StepBudgetExhaustedError, "already sent"):
            raw("ben", "ack", "again", in_reply_to=c1["seq"], needs_reply=False)


if __name__ == "__main__":
    unittest.main()
