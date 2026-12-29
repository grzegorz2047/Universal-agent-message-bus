"""Who was shown a message, when an agent was last active, and outdated guides next to the store."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path.insert(0, str(BIN))
import bus_codec as codec
from bus_store import GUIDES, BusStore


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = BusStore(self.path)
        self.s.init(agents=["ann", "ben", "cat"])

    def send(self, sender="ann", to=("ben",), **kw):
        kw.setdefault("act_or_kind", "info")
        return self.s.send(sender=sender, recipients=list(to), topic="t", body="text", **kw)["seq"]

    def agent(self, name):
        return next(c for c in self.s.status()["cursors"] if c["agent"] == name)

    def awaiting(self, agent="ann"):
        return [(a["seq"], a["from"], a["seen"]) for a in self.s.status(agent=agent)["awaiting_replies"]]

    def test_every_way_of_reading_counts(self):
        ways = {
            "since": lambda n: self.s.read(agent="ben", since=n - 1),
            "all": lambda n: self.s.read(agent="ben", read_all=True),
            "cursor": lambda n: self.s.read(agent="ben", update_cursor=True),
            "wait": lambda n: self.s.wait(agent="ben", since=n - 1, timeout=1),
            "watch": lambda n: self.s.wait(agent="ben", since=n - 1, timeout=1, watch=True, session=str(n)),
        }
        for name, read in ways.items():
            with self.subTest(name):
                seq = self.send()
                self.assertEqual(self.agent("ben")["unseen"], 1)
                read(seq)
                self.assertEqual(self.agent("ben")["unseen"], 0)

    def test_only_what_was_shown_counts(self):
        first, second = self.send(), self.send()
        self.send(to=["cat"])
        self.s.read(agent="ben", since=0, limit=1)  # the newest one
        self.assertEqual(self.agent("ben")["unseen"], 2)
        self.s.read(agent="ben", since=first, limit=1, page=True)
        self.assertEqual(self.agent("ben")["unseen"], 1)
        self.s.read(read_all=True)  # without a name nobody is noted
        self.s.search("text")
        self.assertEqual((self.agent("ben")["unseen"], self.agent("cat")["unseen"]), (1, 1))
        self.assertEqual(self.agent("ann")["unseen"], 0)
        self.assertGreater(second, first)

    def test_the_sender_sees_who_owes_a_reply(self):
        seq = self.send(to=["ben", "cat"], act_or_kind="req", needs_reply=True)
        self.assertEqual(self.awaiting(), [(seq, "ben", False), (seq, "cat", False)])
        self.s.read(agent="ben", since=0)
        self.assertEqual(self.awaiting(), [(seq, "ben", True), (seq, "cat", False)])
        self.assertIn(f"(awaiting :n 2 (#{seq} ben :seen) (#{seq} cat :unseen))",
                      codec.format_sexp_status(self.s.status(agent="ann")))
        self.send("ben", ["ann"], act_or_kind="ans", in_reply_to=seq)
        self.assertEqual(self.awaiting(), [(seq, "cat", False)])
        self.assertEqual(self.awaiting("ben"), [])

    def test_messages_from_before_the_record_are_unknown(self):
        old = self.send(act_or_kind="req", needs_reply=True)
        with self.s._write_tx() as conn:
            conn.execute("DROP TABLE seen")
            conn.execute("DELETE FROM meta WHERE key='seen_since'")
        self.s = BusStore(self.path)
        self.assertEqual((self.agent("ben")["unseen"], self.awaiting()), (0, [(old, "ben", None)]))
        self.s.read(agent="ben", since=0)
        self.assertEqual(self.awaiting(), [(old, "ben", None)])
        self.send()
        self.assertEqual(self.agent("ben")["unseen"], 1)

    def test_reading_never_fails_or_adds_a_peer(self):
        self.send()
        with patch.object(self.s, "_write_tx", side_effect=sqlite3.OperationalError("readonly database")):
            self.assertEqual(len(self.s.read(agent="ben", since=0)), 1)
        self.assertEqual(self.agent("ben")["unseen"], 1)
        self.s.read(agent="guest", since=0)
        self.assertNotIn("guest", [c["agent"] for c in self.s.status()["cursors"]])

    def test_activity(self):
        with self.s._write_tx() as conn:
            conn.execute("UPDATE cursors SET updated_at='2026-01-01T00:00:00+00:00' WHERE agent='ben'")
            conn.execute("UPDATE cursors SET updated_at='unreadable' WHERE agent='cat'")
        first, shown = self.s.status(), codec.format_sexp_status(self.s.status())
        self.assertRegex(shown, r"\(ben [^)]*:ago \d+d\)")
        self.assertRegex(shown, r"\(cat [^)]*:st idle\)")
        self.assertEqual(self.s.status(), first)  # the snapshot itself does not depend on the clock
        self.send()
        self.s.read(agent="ben", since=0)
        self.assertRegex(codec.format_sexp_status(self.s.status()), r"\(ben [^)]*:ago \d+s\)")

    def test_outdated_guides_are_named_and_kept(self):
        def init(*args):
            return subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), "init", "--dir", str(self.path), *args],
                                  capture_output=True, encoding="utf-8", timeout=20, env=os.environ)
        self.assertEqual(self.s.stale_guides(), [])  # none copied
        self.assertEqual(init().stderr, "")
        copy = self.path / GUIDES[0]
        copy.write_bytes(copy.read_bytes().replace(b"\r\n", b"\n"))
        self.assertEqual(self.s.stale_guides(), [])
        copy.write_text("my notes", encoding="utf-8")
        self.assertIn(f"(stale-guides {GUIDES[0]} ", codec.format_sexp_status(self.s.status()))
        self.assertIn(GUIDES[0], init().stderr)
        self.assertEqual(copy.read_text(encoding="utf-8"), "my notes")
        self.assertEqual(init("--force-protocol").stderr, "")
        self.assertEqual(self.s.stale_guides(), [])


if __name__ == "__main__":
    unittest.main()
