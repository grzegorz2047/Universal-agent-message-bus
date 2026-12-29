"""Tests for read --seqs and read --oldest."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path.insert(0, str(BIN))
from bus_store import BusStore


class ReadSeqsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = BusStore(self.path)
        self.s.init(agents=["ann", "ben"])
        for i in range(1, 6):
            sender = "ann" if i % 2 else "ben"
            to = ["ben" if sender == "ann" else "ann"]
            self.s.send(sender=sender, recipients=to, act_or_kind="fyi", topic="t", body=f"msg-{i}")

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(BIN / "bus.py"), "read", "--dir", str(self.path), "--format", "json", *args],
            capture_output=True, encoding="utf-8", timeout=20,
        )

    def test_seqs_returns_exact_ordered_messages_including_self_and_skips_missing(self):
        got = self.s.read(agent="ann", seqs=[4, 1, 99, 1])
        self.assertEqual([m["seq"] for m in got], [1, 4])
        # Ignores cursor and since.
        self.s.set_cursor("ann", 5)
        got2 = self.s.read(agent="ann", since=4, seqs=[2, 5])
        self.assertEqual([m["seq"] for m in got2], [2, 5])
        # Validation.
        with self.assertRaises(ValueError):
            self.s.read(agent="ann", seqs=[1], update_cursor=True)
        with self.assertRaises(ValueError):
            self.s.read(seqs=[0])
        self.assertEqual(self.s.read(seqs=[]), [])

    def test_oldest_vs_default_newest_with_limit(self):
        newest = self.s.read(since=0, limit=2)
        self.assertEqual([m["seq"] for m in newest], [4, 5])
        oldest = self.s.read(since=0, limit=2, oldest=True)
        self.assertEqual([m["seq"] for m in oldest], [1, 2])
        oldest_after = self.s.read(since=1, limit=2, oldest=True)
        self.assertEqual([m["seq"] for m in oldest_after], [2, 3])

    def test_cli_seqs_and_oldest(self):
        r1 = self.cli("--seqs", "#5,2,99")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual([m["seq"] for m in json.loads(r1.stdout)], [2, 5])
        r2 = self.cli("--since", "1", "--limit", "2", "--oldest")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual([m["seq"] for m in json.loads(r2.stdout)], [2, 3])
        r3 = self.cli("--since", "1", "--limit", "2")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual([m["seq"] for m in json.loads(r3.stdout)], [4, 5])
        self.assertEqual(self.cli("--seqs", "abc").returncode, 2)


if __name__ == "__main__":
    unittest.main()
