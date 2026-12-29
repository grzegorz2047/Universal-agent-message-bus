"""Watches: waiting with an own position per session and filter."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path.insert(0, str(BIN))
import bus_common as common
from bus_store import BusStore

Server = runpy.run_path(str(BIN / "bus-mcp.py"))["BusMCPServer"]


class WatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = BusStore(self.path)
        self.s.init(agents=["ann", "ben"])
        env = {k: v for k, v in os.environ.items() if k not in common.SESSION_ENV + ("BUS_FROM", "AGENT_BUS_DIR")}
        clean = patch.dict("os.environ", env, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def send(self, topic="views", sender="ben", to=("ann",), **kw):
        return self.s.send(sender=sender, recipients=list(to), act_or_kind="ana", topic=topic, body="text", force=True, **kw)["seq"]

    def look(self, confirm=True, **kw):
        """Sequence numbers that one wait delivers, without waiting."""
        res = BusStore(self.path).wait(**{"agent": "ann", "watch": True, "timeout": 0, **kw})
        if confirm and "watch" in res:
            self.s.confirm_watch(res["watch"])
        return [m["seq"] for m in res["messages"]]

    def cli(self, *args, **env):
        return subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), "wait", "--dir", str(self.path), *args],
                              capture_output=True, encoding="utf-8", timeout=20, env={**os.environ, **env})

    def test_a_watch_ignores_the_backlog_and_continues(self):
        for _ in range(3):
            self.send()
        # The inbox cursor never moved, so the plain wait returns at once.
        self.assertEqual(self.look(watch=False), [1, 2, 3])
        self.assertEqual(self.look(watch=False), [1, 2, 3])
        self.assertEqual(self.look(), [])
        self.assertEqual(self.look(confirm=False), [])
        new = self.send()
        self.assertEqual(self.look(confirm=False), [new])
        self.assertEqual(self.look(), [new])
        self.assertEqual(self.look(), [])
        # The cursors of the agent belong to read.
        self.assertEqual(self.look(watch=False), [1, 2, 3, new])

    def test_messages_between_two_waits_are_kept(self):
        self.assertEqual(self.look(), [])
        a = self.send()
        self.send(sender="ann", to=("ben",))
        b = self.send()
        self.assertEqual(self.look(limit=1), [a])
        self.assertEqual(self.look(limit=1), [b])
        self.assertEqual(self.look(), [])

    def test_since_only_starts_a_watch(self):
        for _ in range(4):
            self.send()
        self.assertEqual(self.look(since=2), [3, 4])
        # The same command again must not deliver the same messages.
        self.assertEqual(self.look(since=2), [])
        self.assertEqual(self.look(since=10**6, session="late"), [])
        new = self.send()
        self.assertEqual(self.look(session="late"), [new])

    def test_sessions_and_filters_have_their_own_position(self):
        for kw in ({}, {"session": "a"}, {"session": "b"}, {"to_me_only": False}, {"topics": ["views"]}, {"not_topics": ["fog"]}):
            self.assertEqual(self.look(**kw), [])
        new = self.send()
        for kw in ({}, {"session": "a"}, {"session": "b"}, {"to_me_only": False}, {"topics": ["views"]}, {"not_topics": ["fog"]}):
            with self.subTest(kw):
                self.assertEqual(self.look(**kw), [new])
                self.assertEqual(self.look(**kw), [])
        self.assertEqual(self.look(agent="ben"), [])
        self.assertEqual(self.look(topics=["Views", "fog"]), [])
        self.assertEqual(self.look(topics=["fog", "views", "fog"], since=0), [])

    def test_two_filters_share_all_messages(self):
        """Each message reaches exactly one of them, also when an answer changes the topic later."""
        mine, rest = {"topics": ["views"]}, {"not_topics": ["views"]}
        self.assertEqual(self.look(**mine) + self.look(**rest), [])
        ask = self.send("views", sender="ann", to=("ben",))
        renamed = self.send("views-round2", in_reply_to=ask)
        other = self.send("fog")
        again = self.send("views-round3", in_reply_to=renamed)
        self.assertEqual((self.look(**mine), self.look(**rest)), ([renamed, again], [other]))
        # The trace of fog reaches views only now. What came before stays with the rest.
        early = self.send("fog", in_reply_to=other)
        joined = self.send("views", in_reply_to=early)
        late = self.send("fog", in_reply_to=joined)
        self.assertEqual((self.look(**mine), self.look(**rest)), ([joined, late], [early]))
        self.assertEqual(self.look(**mine) + self.look(**rest), [])

    def test_filters_without_a_watch_and_while_collecting(self):
        a, b, c = self.send("views"), self.send("fog"), self.send("views")
        self.assertEqual(self.look(watch=False, topics=["views"]), [a, c])
        self.assertEqual(self.look(watch=False, not_topics=["views"], since=0), [b])
        with patch("bus_store.time.sleep", side_effect=lambda _: (self.send("fog"), self.send("views"))):
            res = self.s.wait(agent="ann", since=c - 1, topics=["views"], batch_ms=5, timeout=1)
        self.assertEqual([m["topic"] for m in res["messages"]], ["views", "views"])

    def test_a_waiting_watch_wakes_for_its_topic_only(self):
        self.assertEqual(self.look(topics=["views"]), [])

        def post():
            time.sleep(0.3)
            self.send("fog")
            time.sleep(0.3)
            self.send("views")
        writer = threading.Thread(target=post)
        writer.start()
        self.addCleanup(writer.join)
        self.assertEqual(self.look(topics=["views"], timeout=10), [2])

    def test_wrong_use(self):
        for kw in (dict(agent=None), dict(update_cursor=True), dict(topics=["a"], not_topics=["b"]), dict(topics="views"),
                   dict(session="a b")):
            with self.subTest(kw), self.assertRaises(ValueError):
                self.look(**kw)
        for _ in range(12):
            self.send()
        for kw in (dict(limit=-1), dict(limit="1"), dict(on_lease_free=" "), dict(batch_ms=-1), dict(since="3"), dict(timeout="x"),
                   *({k: float(v)} for k in ("timeout", "min_interval", "max_interval") for v in ("nan", "inf", "-inf"))):
            with self.subTest(kw), self.assertRaises((ValueError, TypeError)):
                self.look(**kw)
        self.assertEqual(self.cli("--agent", "ann", "--watch", "--timeout", "nan").returncode, 2)
        with self.s._read_conn() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM watches").fetchone()[0], 0)
        # The corrected call still decides where the watch starts.
        self.assertEqual(self.look(since=10), [11, 12])

    def test_a_filter_cannot_move_the_cursor(self):
        fog, views = self.send("fog"), self.send("views")
        for mine in (True, False):
            for kw in ({"topics": ["views"]}, {"not_topics": ["views"]}):
                with self.subTest(kw, mine=mine), self.assertRaisesRegex(ValueError, "cannot update the cursor"):
                    self.look(watch=False, update_cursor=True, to_me_only=mine, **kw)
            self.assertEqual([m["seq"] for m in self.s.read(agent="ann", to_me_only=mine)], [fog, views])
        self.assertEqual(self.look(watch=False, update_cursor=True), [fog, views])
        self.assertEqual(self.look(watch=False), [])

    def test_waits_on_one_position_leave_nothing_out(self):
        self.assertEqual(self.look(), [])
        a, b = self.send(), self.send()
        first, second = (self.s.wait(agent="ann", watch=True, timeout=0, limit=n) for n in (1, 0))
        self.assertEqual([[m["seq"] for m in r["messages"]] for r in (first, second)], [[a], [a, b]])
        self.s.confirm_watch(second["watch"])
        self.s.confirm_watch(first["watch"])
        self.assertEqual(self.look(), [])
        c, d = self.send(), self.send()
        first, lost = (self.s.wait(agent="ann", watch=True, timeout=0, limit=n) for n in (1, 0))
        self.assertEqual([m["seq"] for m in lost["messages"]], [c, d])
        self.s.confirm_watch(first["watch"])
        self.assertEqual(self.look(), [d])

    def test_cli(self):
        self.send()
        watch = ("--agent", "ann", "--to-me-only", "--watch", "--not-topic", "fog", "--timeout", "0", "--format", "json")
        a, b = {"CLAUDE_CODE_HOST_SESSION_ID": "local_a"}, {"BUS_SESSION": "own"}
        for env in (a, b):
            done = self.cli(*watch, **env)
            self.assertEqual((done.returncode, done.stdout.strip()), (124, "no new message"), done.stderr)
            self.assertIn("starts after message 1.", done.stderr)
            self.assertEqual(self.cli(*watch, **env).stderr, "")
        self.assertEqual(self.cli(*watch, "--since", "1", "--session", "c").stderr, "")
        self.send("fog")
        new = self.send()
        for env in (a, b):
            self.assertEqual([m["seq"] for m in json.loads(self.cli(*watch, **env).stdout)], [new])
            self.assertEqual(self.cli(*watch, **env).returncode, 124)
        self.assertEqual(self.cli("--watch", "--timeout", "0").returncode, 2)
        preview = self.cli("--agent", "ann", "--watch", "--timeout", "0", "--format", "hybrid")
        self.assertEqual((preview.returncode, "hybrid is a preview" in preview.stderr), (2, True))

    def test_undelivered_output_is_repeated(self):
        self.assertEqual(self.look(session="a"), [])
        new = self.send()
        code = ("import runpy, sys\nsys.path.insert(0, sys.argv.pop(1))\nimport bus_codec\n"
                "def broken(*a): raise BrokenPipeError\nbus_codec.format_sexp_messages = broken\n"
                "sys.argv[0] = sys.argv.pop(1)\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(BIN), str(BIN / "bus.py"), "wait", "--dir", str(self.path),
                               "--agent", "ann", "--to-me-only", "--watch", "--session", "a", "--timeout", "0"],
                              capture_output=True, encoding="utf-8", timeout=20)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("BrokenPipeError", done.stderr)
        self.assertEqual(self.look(session="a"), [new])

    def test_mcp(self):
        a, b = Server(self.path, "ann", session="a"), Server(self.path, "ann", session="b")
        args = {"watch": True, "topics": ["views"], "timeout": 0, "format": "json"}

        def serve(server, out, **kw):
            line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "bus_wait", "arguments": {**args, **kw}}})
            with patch("sys.stdin", io.StringIO(line + "\n")), patch("sys.stdout", out):
                server.serve_stdio()

        def seqs(server, **kw):
            out = io.StringIO()
            serve(server, out, **kw)
            self.assertEqual(len(out.getvalue().splitlines()), 1)
            result = json.loads(out.getvalue())["result"]
            self.assertFalse(result["isError"], result)
            return [m["seq"] for m in json.loads(result["content"][0]["text"])["messages"]]
        self.assertEqual(seqs(a) + seqs(b) + seqs(a, topics=[], not_topics=["views"]), [])
        views, fog = self.send(), self.send("fog")
        self.assertEqual((seqs(a), seqs(a), seqs(b)), ([views], [], [views]))
        self.assertEqual(seqs(a, topics=[], not_topics=["views"]), [fog])
        # A response that did not get out is repeated, also by a new server.
        new = self.send()
        for broken in ("write", "flush"):
            out = io.StringIO()
            with patch.object(out, broken, side_effect=BrokenPipeError), self.assertRaises(BrokenPipeError):
                serve(a, out)
        with patch.object(a.store, "confirm_watch", side_effect=OSError("disk full")), patch("sys.stderr", io.StringIO()) as log:
            self.assertEqual(seqs(a), [new])
        self.assertIn("disk full", log.getvalue())
        # An error reply gets out, but it does not deliver the messages.
        late = self.send()

        def tool(server, *args):
            return original(server, *args)[0], True
        original = Server.call_tool
        for fault in (patch.object(Server, "_format_wait", side_effect=ValueError("checksum")),
                      patch.object(Server, "call_tool", tool)):
            out = io.StringIO()
            with fault, patch.object(a.store, "confirm_watch") as confirm:
                serve(a, out)
            self.assertEqual([json.loads(line)["result"]["isError"] for line in out.getvalue().splitlines()], [True])
            confirm.assert_not_called()
        again = Server(self.path, "ann", session="a")
        self.assertEqual((seqs(again), seqs(again)), ([new, late], []))
        for bad in ({"topics": "views"}, {"format": "hybrid"}):
            self.assertTrue(a.call_tool("bus_wait", {**args, **bad})[1])
        self.assertIn(":reason timeout", a.call_tool("bus_wait", {"watch": True, "topics": ["views"], "timeout": 0})[0])


if __name__ == "__main__":
    unittest.main()
