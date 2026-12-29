"""Projection, selective retrieval, and reversible environment deduplication."""
from __future__ import annotations

import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
sys.path[:0] = [str(BIN), str(ROOT / "examples")]
import bus_codec
import bus_hybrid as h
from bus_store import BusStore
from hybrid_trial import cases


CARD = ("!decision Hold\n!ask bob rerun\n!condition Nie uruchamiaj bez kopii.\n"
        "!metric p95 17.30 ms\n!blocker -\n!conflict -\n!unknown GPU\n")
LOG = "\n## Log\n~~~text\n" + "    cztery  spacje  \n" * 140 + "~~~\n"
ENV = " ".join(f"CFG_{i}={i}" for i in range(12))


class Reports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.store = BusStore(self.path)
        self.store.init(agents=["alice", "bob"], default_max_turns=0)

    def send(self, body, dialect="text", **kw):
        return self.store.send(sender="alice", recipients=["bob"], act_or_kind="rev",
                               topic="trial", body=body, dialect=dialect, **kw)

    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), "--dir",
                               str(self.path), *args], capture_output=True, encoding="utf-8", timeout=15)

    def test_exact_spacing_no_match_and_physical_boundaries(self):
        for text in ("    def fun():  \n        pass\n\n", "\tA   B  \n", "prefix" + ENV,
                     ENV.replace(" ", "\n", 1), "    | X  |  Y |  \n"):
            msg = self.send(text)
            self.assertEqual(msg["body"], text)
            self.assertFalse(msg["blob_refs"])
            self.assertEqual(self.store.source(msg["seq"]), text)
        self.assertIn("    a  b  ", bus_codec.format_sexp_message(self.send("    a  b  ")))
        with self.assertRaises(ValueError):
            self.send("    \t \n")

    def test_source_overrides_multiple_spans_unicode_and_literal_links(self):
        marker = self.send(ENV)["blob_refs"][0]
        variant = "CFG_0=old\t" + ENV.replace(" ", "   ")
        text = f"  ą🐈 {marker}   {variant}  \n    {ENV}\n{marker}\t"
        msg = self.send(text.replace("\n", "\r\n"))
        self.assertEqual(msg["body"], f"  ą🐈 {marker}   {marker}  \n    {marker}\n{marker}\t")
        self.assertEqual(msg["blob_refs"], [marker])
        self.assertEqual(BusStore(self.path).source(2), text)
        self.assertEqual(self.send(text, auto_dedup_env=False)["body"], text)
        self.assertEqual(self.store.source(3), text)
        self.assertEqual(self.send(CARD + "\n" + text, "hybrid")["body"], CARD + "\n" + text)
        self.send(variant)
        with self.store._read_conn() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM env_variants").fetchone()[0], 1)
        self.assertEqual(self.store.source(5), variant)

    def test_migration_whitespace_and_repeat(self):
        old = self.path / "legacy"
        (old / "messages").mkdir(parents=True)
        text = "\n    " + ENV + "  \n  next    line \n\n"
        (old / "messages" / "0012-alice.md").write_bytes(("---\nfrom: alice\n---\n" + text).encode())
        self.assertEqual(self.store.migrate_v1_dir(old)["imported"], 1)
        self.assertEqual(self.store.migrate_v1_dir(old)["skipped_unchanged"], 1)
        self.assertEqual(self.store.source(1), text)
        self.assertEqual(len(self.store.read(read_all=True)), 1)

        (old / "messages" / "0013-bob.md").write_bytes(b"---\nin_reply_to: 12\n---\nReply\n")
        self.assertEqual(self.store.migrate_v1_dir(old)["imported"], 1)
        self.assertEqual(self.store.read(read_all=True)[1]["in_reply_to"], 1)
        (old / "messages" / "0012-alice.md").write_bytes(b"Revised\n")
        self.assertEqual(self.store.migrate_v1_dir(old)["imported"], 1)
        self.assertEqual(self.store.source(3), "Revised\n")
        self.assertEqual(self.store.source(1), text)

    def test_schema_upgrade_does_not_invent_missing_originals(self):
        self.send("old @blob:0123456789ab")
        with self.store._write_tx() as conn:
            conn.execute("DROP TABLE env_spans")
        self.assertEqual(BusStore(self.path).source(1), "old @blob:0123456789ab")

    def test_source_only_recovers_after_redaction(self):
        cfg = self.path / ".redactions.json"
        cfg.write_text(json.dumps({"rules": [{"pattern": "private", "replacement": "hidden", "regex": False}]}))
        self.send("CFG_0=private  " + ENV, redact=True)
        self.assertEqual(self.store.source(1), "CFG_0=hidden  " + ENV)
        msg = self.send(CARD + "\n!ref private\n" + LOG, "hybrid", redact=True)
        self.assertNotIn("private", h.render(self.store, [msg]))
        self.assertIn("hidden", self.store.source(2))

    def test_markers_are_literal_and_code_is_opaque(self):
        example = "\n![image](url)\n> !metric bad\n   ~~~~log\n~~~\n!conflict fake\n~~~~\n"
        body = CARD + example + "\x60\x60\x60\n!ask impostor\n\x60\x60\x60\n" + LOG + "## Risk\n!ref src:4  \n"
        msg = self.send(body, "hybrid", needs_reply=True, confidence=0, unknowns=["time"])
        row = h.view(msg, body)
        self.assertTrue(row["partial"])
        self.assertEqual([x for lines in row["card"].values() for x in lines], CARD.splitlines() + ["!ref src:4  "])
        self.assertEqual(row["confidence"], 0)
        self.assertFalse(row["verified"])
        self.assertEqual(row["unknowns"], ["time"])
        self.assertTrue(row["needs_reply"])
        self.assertNotIn("body", row)

    def test_reject_ambiguous_or_incomplete_cards_atomically(self):
        for text in ("!ask bob", CARD.replace("!ask bob rerun", "!ask -"), CARD.replace("!metric", "!metirc"),
                     CARD + "!unknown -", CARD + "!metric p95 12.5 s", CARD + "!metric bad 12",
                     CARD + "!metric x NaN ms", CARD + "   unless verified", CARD + "- exception",
                     CARD + "!condition " + "ą" * 810, CARD.replace("!conflict -", "!conflict unresolved"),
                     CARD.replace("!blocker -", "!blocker P0 a.py:4"), CARD + "!decision Ship"):
            with self.subTest(sample=text[:60]), self.assertRaises(ValueError):
                self.send(text, "hybrid", needs_reply=True, verdict="GO")
        self.assertEqual(self.store.read(read_all=True), [])

    def test_sections_and_fallbacks(self):
        body = CARD + LOG + "## Check\nP1 worker.cc:45 remains open\n"
        msg = self.send(body, "hybrid")
        row = h.view(msg, body)
        sid = row["check"][0]
        self.assertEqual(row["sections"][sid][1], "## Check")
        self.assertEqual(row["sections"][sid][0], len(row["evidence"][sid].encode()))
        self.assertIn("P1 worker.cc:45", row["evidence"][sid])
        matches = json.loads(h.sections(self.store, ["1:?WoRker.cc:45", "1:?not found"], per_selector=True))["messages"]
        self.assertEqual(matches[0]["sections"], row["evidence"])
        self.assertEqual(matches[1]["sections"], {})
        self.assertTrue(matches[1]["partial"])
        result = json.loads(h.sections(self.store, [f"1:{sid}", "1:*"], per_selector=True))["messages"]
        self.assertTrue(result[0]["partial"])
        self.assertTrue(result[0]["sections"][sid].endswith("remains open\n"))
        self.assertEqual(result[1], {"seq": 1, "partial": False, "body": body})
        keys = ",".join(reversed(row["sections"]))
        all_parts = json.loads(h.sections(self.store, [f"1:{keys}"]))["messages"][0]
        self.assertFalse(all_parts["partial"])
        self.assertEqual("".join(all_parts["sections"].values()), body)
        self.assertNotIn("card", h.view(self.send(body), body))
        self.assertEqual(h.view(self.send(CARD, "hybrid"), CARD)["body"], CARD)
        dense = "## X\n" * 500
        self.assertFalse(h.view(self.send(dense), dense)["partial"])
        for bad in ([], "1:*", ["1:s1", "1:s999"], ["1:*,s2"], [None],
                    ["456:*"], ["-1:s3"], ["9999999999999999999:*"]):
            with self.assertRaises(ValueError):
                h.sections(self.store, bad)

    def test_overlapping_selectors_union_in_source_order(self):
        text = "## A\ntrim once\n## B\nagain trim\n## B\nagain trim\n"
        self.send(text)
        self.send(text)
        items = ["1:s2,s2", "2:s2", "1:?TRIM", "1:?absent", "2:s2"]
        result = json.loads(h.sections(self.store, items))["messages"]
        self.assertEqual([x["seq"] for x in result], [1, 2])
        self.assertEqual(result[0]["matches"], {"1": ["s2"], "3": ["s1", "s2", "s3"], "4": []})
        self.assertFalse(result[0]["partial"])
        self.assertEqual("".join(result[0]["sections"].values()), text)
        self.assertEqual(list(result[1]["sections"]), ["s2"])
        self.assertTrue(result[1]["partial"])
        self.assertEqual(json.loads(self.cli("sections", *items).stdout)["messages"], result)
        legacy = self.cli("sections", "--per-selector", "1:s2", "2:*", "1:?trim")
        self.assertEqual([x["seq"] for x in json.loads(legacy.stdout)["messages"]], [1, 2, 1])

    def test_full_request_wins_but_validates_entire_batch(self):
        text = "## A\ntrim once\n## B\nagain trim\n"
        self.send(text)
        items = ["1:s1", "1:*", "1:?trim", "1:*"]
        expected = [{"seq": 1, "partial": False, "body": text,
                     "matches": {"1": ["s1"], "2": "*", "3": ["s1", "s2"], "4": "*"}}]
        self.assertEqual(json.loads(h.sections(self.store, items))["messages"], expected)
        with self.assertRaises(ValueError):
            h.sections(self.store, ["1:*", "1:s999"])
        server = runpy.run_path(str(BIN / "bus-mcp.py"))["BusMCPServer"](self.path, "bob")
        output, error = server.call_tool("bus_sections", {"items": items})
        self.assertFalse(error, output)
        self.assertEqual(json.loads(output)["messages"], expected)
        old, error = server.call_tool("bus_sections", {"items": items, "per_selector": True})
        self.assertEqual(len(json.loads(old)["messages"]), 4)

    def test_cli_batch_and_cursor(self):
        self.send(CARD + LOG, "hybrid", needs_reply=True)
        self.send(ENV)
        def positions():
            return [(c["last_seq"], c["inbox_seq"]) for c in self.store.status()["cursors"]]
        before = positions()
        args = ("--agent", "bob", "--format", "hybrid")
        for op in [("read", *args, "--pending-only"), ("wait", *args, "--timeout", "1"),
                   ("search", "rerun", "--format", "hybrid")]:
            result = self.cli(*op)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["messages"][0]["partial"])
        for command in ["read", "wait"]:
            self.assertEqual(self.cli(command, *args, "--update-cursor").returncode, 2)
        page = self.cli("read", *args, "--all", "--since", "1", "--limit", "1")
        self.assertEqual([x["seq"] for x in json.loads(page.stdout)["messages"]], [2])
        output = self.cli("sections", "1:s1", "2:*")
        self.assertEqual(json.loads(output.stdout)["messages"][1]["body"], ENV)
        self.assertEqual(self.cli("sections", "1:s0").returncode, 2)
        self.assertEqual(positions(), before)

    def test_mcp_hybrid_round_trip(self):
        server = runpy.run_path(str(BIN / "bus-mcp.py"))["BusMCPServer"](self.path, "bob")
        self.assertIn("!decision", server.read_resource("bus://hybrid")[0])
        call = server.call_tool
        args = {"from": "alice", "to": ["bob"], "act": "rev", "topic": "trial",
                "dialect": "hybrid", "body": CARD + LOG}
        receipt, error = call("bus_send", args)
        self.assertFalse(error, receipt)
        self.assertNotIn("rerun", receipt)
        for name in ["bus_read", "bus_search", "bus_wait"]:
            data, error = call(name, {"format": "hybrid", "query": "rerun", "timeout": 1})
            self.assertFalse(error, data)
            self.assertTrue(json.loads(data)["messages"][0]["partial"])
        self.assertTrue(call("bus_read", {"format": "hybrid", "update_cursor": True})[1])
        self.assertTrue(call("bus_sections", {"items": ["1:s999"]})[1])
        data, error = call("bus_sections", {"items": ["1:*"]})
        self.assertEqual(json.loads(data)["messages"][0]["body"], args["body"])
        self.assertEqual(self.store.status(agent="bob")["unread_count"], 1)
        data, error = call("bus_send", dict(args, dialect="text", auto_dedup_env=False, body=ENV, format="json"))
        self.assertEqual(json.loads(data)["body"], ENV)

    def test_large_evidence_keeps_pointer_and_literal_search(self):
        text = CARD + LOG + "## Check\nP1 " + "ę" * 320 + "\n"
        row = h.view(self.send(text, "hybrid"), text)
        self.assertNotIn("evidence", row)
        self.assertEqual(row["check"], list(json.loads(h.sections(self.store, ["1:?P1"]))["messages"][0]["sections"]))
        data = json.loads(h.sections(self.store, ["1:?.*"]))["messages"][0]
        self.assertEqual(data["sections"], {})

    def test_trial_evidence_and_round_trip(self):
        rows = list(cases())
        self.assertEqual(len(rows), 24)
        for text, verdict, expected in rows:
            h.card(h.scan(text), verdict)
            self.assertEqual("".join(h.index(h.scan(text)).values()), text)
            row = h.view({"dialect": "hybrid", "verdict": verdict, "needs_reply": False}, text)
            self.assertTrue(row["partial"])
            if expected[-1] != "-" and verdict != "BLOCKED":
                self.assertIn("check", row)
                self.assertIn(expected[-1], "".join(row["evidence"].values()))
