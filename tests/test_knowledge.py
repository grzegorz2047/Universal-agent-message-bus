"""Tests for the optional, append-only shared knowledge view."""
from __future__ import annotations

import concurrent.futures
import json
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
from bus_store import BusStore

Server = runpy.run_path(str(BIN / "bus-mcp.py"))["BusMCPServer"]


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = BusStore(self.path)
        self.s.init(agents=["ann", "ben", "cam"])
        self.s.send(sender="ann", recipients=["ben", "cam"], act_or_kind="req", topic="perf",
                    needs_reply=True, body="  A: 19 fps  \nMaybe CPU.\n\nLater: GPU, not CPU.\nInvalid run.\n")
        self.s.send(sender="ben", recipients=["ann"], act_or_kind="fyi", topic="bench",
                    body="19 fps confirmed\nA: 21 fps\nB: 19 fps\n")

    def record(self, **kw):
        opts = dict(agent="ann", scope="build-a", key="fps", kind="observed",
                    value="19 fps", evidence="1:1")
        return self.s.knowledge("assert", **{**opts, **kw})

    def show(self, **kw):
        return BusStore(self.path).knowledge("show", **kw)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), "knowledge",
                               "--dir", str(self.path), *args], capture_output=True, encoding="utf-8", timeout=20)

    def test_graph_refutation_replay_and_secondary_citations(self):
        self.record()
        self.record(key="cause", kind="inferred", value="CPU", evidence="1:L2", depends=[1])
        self.record(key="plan", kind="planned", value="change queue", evidence="1:L1", depends=[2])
        self.record(key="impact", kind="decided", value="test", evidence="2:2", depends=[3])
        self.record(key="forgot-edge", kind="inferred", evidence="1:L2")
        self.record(key="independent", kind="observed", evidence="1:L2")
        self.record(key="build-b", kind="not_run", evidence="2:L3", depends=[1])
        prior = self.show()
        args = dict(id=2, evidence="1:L4", agent="ben", reason="GPU evidence")
        self.assertFalse(self.s.knowledge("refute", **args)["duplicate"])
        self.assertTrue(self.s.knowledge("refute", **args)["duplicate"])
        delta = self.show(since=prior["revision"])
        self.assertEqual(delta["revision"], 8)
        self.assertEqual([(r["id"], r["status"]) for r in delta["claims"]],
                         [(2, "refuted"), (3, "recheck"), (4, "recheck"), (5, "recheck")])
        self.assertEqual(delta["claims"][2]["recheck"], [3])
        self.assertEqual([r["id"] for r in self.show()["claims"] if r["status"] == "active"], [1, 6, 7])
        self.assertEqual(self.show(since=8)["claims"], [])
        self.assertEqual(self.show(id=2)["claims"][0]["reason"], "GPU evidence")
        self.assertEqual(self.s.knowledge("evidence", id=2)["lines"],
                         {"1:L2": "Maybe CPU.", "1:L4": "Later: GPU, not CPU."})
        for n in (2, 3, 5, 999):
            with self.assertRaises(ValueError):
                self.record(key="new", depends=[n])
        self.assertEqual(len(self.s.knowledge("history")["events"]), 8)

    def test_explain_cites_retired_causes_and_marks_reused_evidence(self):
        self.record()
        self.s.knowledge("verify", id=1, agent="ben", evidence="1:1")
        self.assertEqual(self.show(id=1)["claims"][0]["same_evidence"], ["ben"])
        self.record(key="cause", kind="inferred", evidence="1:2")
        self.record(key="plan", kind="planned", depends=[3], evidence="2:1")
        self.record(key="follow", kind="planned", scope="other", depends=[4], evidence="2:2")
        self.s.knowledge("refute", id=3, agent="ben", evidence="1:4", reason="GPU evidence")
        self.assertNotIn("causes", self.show())
        answer = self.show(scope="other", explain=True)
        self.assertEqual(answer["causes"]["4"]["recheck"], [3])
        self.assertEqual(answer["causes"]["3"]["reason"], "GPU evidence")
        self.assertEqual(answer["causes"]["3"]["counterevidence"], "1:L4")
        self.assertEqual(json.loads(self.cli("show", "--scope", "other", "--explain").stdout), answer)
        server = Server(self.path, "ben")
        data, error = server.call_tool("bus_knowledge", {"action": "show", "scope": "other", "explain": True})
        self.assertFalse(error, data)
        self.assertEqual(json.loads(data), answer)
        self.assertEqual(self.show(since=6, explain=True)["causes"], {})
        with self.assertRaises(ValueError):
            self.s.knowledge("history", explain=True)

    def test_conflict_and_retraction_do_not_destroy_history(self):
        self.record()
        self.record(scope="build-b", evidence="2:3")
        self.record(key="workflow", kind="planned", depends=[1], evidence="2:1")
        self.record(agent="ben", value="21 fps", evidence="2:L2")
        self.assertEqual([r["status"] for r in self.show()["claims"]],
                         ["contested", "active", "recheck", "contested"])
        with self.assertRaises(ValueError):
            self.s.knowledge("verify", agent="cam", id=4, evidence="1:1")
        with self.assertRaises(ValueError):
            self.s.knowledge("retract", agent="cam", id=4, reason="bad run", evidence="1:5")
        self.s.knowledge("retract", agent="ben", id=4, reason="bad run", evidence="1:5")
        self.assertEqual([r["status"] for r in self.show(scope="build-a", since=4)["claims"]],
                         ["active", "active", "retracted"])
        self.assertEqual(self.show(scope="build-b", since=2)["claims"], [])
        self.assertEqual(len(self.s.knowledge("history", id=4)["events"]), 2)
        self.assertEqual(self.s.knowledge("history", since=4)["events"][0]["by"], "ben")

    def test_provenance_identity_and_independent_verification(self):
        self.record()
        with self.assertRaises(ValueError):
            self.s.knowledge("verify", id=1, agent="ANN", evidence="2:1")
        with self.assertRaises(ValueError):
            self.s.knowledge("refute", id=1, agent="ann", evidence="2:1", reason="own")
        self.s.knowledge("verify", id=1, agent="ben", evidence="2:1")
        self.assertEqual(self.show(id=1)["claims"][0]["verified_by"], {"ben": "2:L1"})
        self.assertEqual(self.s.knowledge("evidence", id=1)["lines"]["1:L1"], "  A: 19 fps  ")
        with self.assertRaises(ValueError):
            self.s.knowledge("verify", id=1, agent="ben", evidence="1:1")
        self.s.knowledge("retract", id=1, agent="ann", reason="invalid", evidence="1:5")
        self.assertEqual(self.show()["claims"], [])
        self.assertTrue(self.record()["duplicate"])
        self.assertEqual(self.show()["claims"], [])
        self.assertEqual(self.record(request_id="fresh")["id"], 4)

    def test_invalid_input_is_atomic_and_never_grants_consent(self):
        for evidence in ("1:0", "999:1", "1:3", "1:6", "1:2:3", "2:s2", "1:L-1", None, True, "0:1"):
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                self.record(evidence=evidence)
        for args in ({"kind": "consent"}, {"kind": "ack"}, {"key": "bad key"},
                     {"value": "\t"}, {"value": "ą" * 1000}, {"depends": [True]},
                     {"depends": "1"}, {"agent": ""}, {"id": 1}, {"scope": []}):
            with self.subTest(case=args), self.assertRaises(ValueError):
                self.record(**args)
        for n in (False, -1, 1, "0"):
            with self.assertRaises(ValueError):
                self.show(since=n)
        self.assertEqual(self.show(), {"revision": 0, "claims": []})

    def test_concurrent_retries_and_independent_readers(self):
        before = self.s.status(agent="ben")
        def submit(_):
            return BusStore(self.path).knowledge("assert", agent="ben", scope="b", key="latency",
                                                 kind="observed", value="19", evidence="2:L1", request_id="x")
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            receipts = list(pool.map(submit, range(16)))
        self.assertEqual(sum(not x["duplicate"] for x in receipts), 1)
        self.assertEqual({x["id"] for x in receipts}, {1})
        with self.assertRaises(ValueError):
            self.record(agent="ben", request_id="x")
        self.assertEqual(self.show()["revision"], 1)
        after = self.s.status(agent="ben")
        for key in ("cursors", "pending_replies", "unread_count", "latest_seq"):
            self.assertEqual(before[key], after[key])

    def test_cli_mcp_roundtrip_and_pinned_identity(self):
        sent = self.cli("assert", "--agent", "ann", "--scope", "a", "--key", "fps", "--kind", "observed",
                        "--value", "19 fps", "--evidence", "1:1")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.assertEqual(json.loads(sent.stdout)["id"], 1)
        args = dict(action="verify", id=1, evidence="2:L1")
        ann = Server(self.path, "ann")
        ben = Server(self.path, "ben")
        for bad in (args, dict(args, agent="ben"), dict(args, **{"from": "ben"}), {}, dict(args, redact=False)):
            self.assertTrue(ann.call_tool("bus_knowledge", bad)[1])
        with patch.dict("os.environ", {"BUS_FROM": ""}):
            self.assertTrue(Server(self.path).call_tool("bus_knowledge", args)[1])
        text, error = ben.call_tool("bus_knowledge", args)
        self.assertFalse(error, text)
        self.assertEqual(json.loads(text)["revision"], 2)
        self.assertIn("verified_by", self.cli("show", "--since", "1").stdout)
        self.assertEqual(self.cli("show", "--since", "3").returncode, 2)
        self.assertEqual(self.cli("assert", "--kind", "consent").returncode, 2)
        self.assertIn("knowledge", ann.read_resource("bus://knowledge")[0])

    def test_redacted_source_and_immutable_view(self):
        cfg = self.path / ".redactions.json"
        cfg.write_text(json.dumps({"rules": [{"pattern": "private", "replacement": "hidden", "regex": False}]}))
        vals = " ".join(f"OPT_{i}={i}" for i in range(12))
        self.s.send(sender="ann", recipients=["cam"], act_or_kind="fyi", topic="example",
                    redact=True, body="\n    OPT_0=private   " + vals)
        self.record(value="private", evidence="3:2")
        self.s.knowledge("retract", agent="ann", id=1, reason="private", evidence="1:L5")
        self.assertNotIn("private", json.dumps(self.s.knowledge("history")))
        quoted = self.s.knowledge("evidence", id=1)["lines"]["3:L2"]
        self.assertEqual(quoted, "    OPT_0=hidden   " + vals)

    def test_prior_schema_upgrade_preserves_messages(self):
        with self.s._write_tx() as conn:
            conn.execute("DROP TABLE knowledge_events")
        fresh = BusStore(self.path)
        self.assertEqual(fresh.knowledge("show")["revision"], 0)
        self.assertEqual(fresh.source(2), self.s.source(2))
