"""Tests for the artifact registry and the state of review findings."""
from __future__ import annotations

import concurrent.futures
import hashlib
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
import bus_codec as codec
import bus_records as records
from bus_store import BusStore

Server = runpy.run_path(str(BIN / "bus-mcp.py"))["BusMCPServer"]


class RecordTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "bus"
        self.s = BusStore(self.path)
        self.s.init(agents=["ann", "ben", "cam"])

    def file(self, name, content):
        path = self.root / name
        path.write_bytes(content.encode())
        return str(path)

    def send(self, sender="ann", to=("ben",), act="ana", topic="views", body="text", **kw):
        return self.s.send(sender=sender, recipients=list(to), act_or_kind=act, topic=topic, body=body, **kw)

    def put(self, version, content, name="patch", agent="ann", **kw):
        path = self.file(f"{name}-{version}.patch", content)
        return self.s.artifact("set", agent=agent, name=name, version=version, path=path, **kw)

    def current(self, **kw):
        return [(a["name"], a["version"]) for a in BusStore(self.path).artifact("list", **kw)["artifacts"]]

    def open(self, **kw):
        return [f["id"] for f in BusStore(self.path).finding("list", **kw)["findings"]]

    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), args[0], "--dir", str(self.path),
                               *args[1:]], capture_output=True, encoding="utf-8", timeout=20)

    # ------------------------------------------------------------ artifacts
    def test_new_version_replaces_the_old_one_and_keeps_it_on_record(self):
        first = self.put("v1", "one")
        self.assertEqual((first["replaces"], first["status"], first["duplicate"]), (None, "in_force", False))
        self.assertEqual(first["sha256"], hashlib.sha256(b"one").hexdigest())
        msg = self.send()
        second = self.put("v2", "two", agent="ben", expect=1, message=msg["seq"], note="cap  is\nper window")
        self.assertEqual((second["replaces"], second["set_by"], second["message"], second["note"]),
                         ("v1", "ben", msg["seq"], "cap is per window"))
        self.put("v1", "other", name="wine")
        self.assertEqual(self.current(), [("patch", "v2"), ("wine", "v1")])
        old, new = self.s.artifact("list", name="patch", all=True)["artifacts"]
        self.assertEqual((old["status"], old["replaced_by"], new["status"]), ("replaced", "v2", "in_force"))
        self.assertEqual((old["revision"], new["revision"], new["after"]), (2, 2, 1))

    def test_a_version_label_means_one_content(self):
        self.put("v1", "one")
        self.assertTrue(self.put("v1", "one")["duplicate"])
        with self.assertRaisesRegex(ValueError, "needs a new version"):
            self.put("v1", "edited")
        self.put("v2", "two")
        with self.assertRaisesRegex(ValueError, "needs a new version"):
            self.put("v1", "edited")
        # Going back to the old content is a legitimate decision.
        back = self.put("v1", "one")
        self.assertEqual((back["replaces"], back["duplicate"]), ("v2", False))
        self.assertEqual(self.current(), [("patch", "v1")])
        self.assertEqual(len(self.s.artifact("list", all=True)["artifacts"]), 3)

    def test_guards_and_retire(self):
        path = self.file("a.patch", "one")
        for bad in (dict(name="Patch"), dict(name="a@b"), dict(version="v 1"), dict(version=None), dict(path=""),
                    dict(path=str(self.root)), dict(path=str(self.root / "none")), dict(sha256="0" * 64),
                    dict(message=99), dict(message=True), dict(expect=1), dict(expect="0"), dict(reason="x")):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.s.artifact("set", agent="ann", **{**dict(name="a", version="v1", path=path), **bad})
        with self.assertRaises(ValueError):
            self.s.artifact("set", name="a", version="v1", path=path)
        self.assertEqual(self.current(all=True), [])
        self.put("v1", "one", expect=0, sha256=hashlib.sha256(b"one").hexdigest().upper())
        with self.assertRaisesRegex(ValueError, "at revision 1: v1 is in_force, set by ann"):
            self.put("v3", "three", expect=0)
        self.put("v2", "two", expect=1)
        with self.assertRaises(ValueError):
            self.s.artifact("retire", agent="ann", name="patch")
        with self.assertRaisesRegex(ValueError, "pass expect 2"):
            self.s.artifact("retire", agent="ben", name="patch", reason="merged")
        gone = self.s.artifact("retire", agent="ben", name="patch", reason="merged", expect=2)
        self.assertEqual((gone["status"], gone["retired_by"], gone["reason"]), ("retired", "ben", "merged"))
        self.assertEqual(self.current(), [])
        with self.assertRaises(ValueError):
            self.s.artifact("retire", agent="ben", name="patch", reason="again")
        self.assertIsNone(self.put("v3", "three")["replaces"])

    def test_stale_intent_never_replaces_another_agents_version(self):
        self.put("v1", "one")
        self.put("v3", "three", agent="ben", expect=1)
        three = f"patch@v2={self.file('p2', 'two')}"
        # ann still believes that v1 is in force, with and without saying so.
        for kw in ({}, dict(expect=["patch=1"])):
            with self.subTest(kw), self.assertRaisesRegex(ValueError, "at revision 2"):
                self.send(artifacts=[three], **kw)
        for expect in (None, 1):
            with self.assertRaisesRegex(ValueError, "at revision 2"):
                self.s.artifact("retire", agent="ann", name="patch", reason="merged", **({"expect": expect} if expect else {}))
        self.assertEqual((self.current(), self.s.status()["latest_seq"]), ([("patch", "v3")], 0))
        # A label that comes back does not hide what happened in between.
        self.put("v1", "one", agent="ben")
        with self.assertRaisesRegex(ValueError, "at revision 3"):
            self.put("v2", "two", expect=1)
        self.assertEqual(self.send(artifacts=[three], expect=["patch=3"])["artifacts"], ["patch@v2"])

    def test_a_retry_with_the_same_expectation_is_recognized(self):
        self.put("v1", "one")
        self.put("v2", "two", agent="ben", expect=1)
        self.assertTrue(self.put("v2", "two", agent="ben", expect=1)["duplicate"])
        with self.assertRaises(ValueError):
            self.put("v2", "two", agent="ann", expect=1)
        self.assertEqual(self.send(artifacts=[f"patch@v2={self.root / 'patch-v2.patch'}"])["already_in_force"], ["patch@v2"])
        self.assertEqual(len(self.s.artifact("list", all=True)["artifacts"]), 2)

    def test_check_reports_changed_missing_and_reverted_files(self):
        self.put("v1", "one")
        self.put("v2", "two")
        self.put("v1", "same", name="wine")
        self.put("v1", "gone", name="old")
        self.assertTrue(self.s.artifact("check")["ok"])
        (self.root / "patch-v2.patch").write_bytes(b"one")
        (self.root / "old-v1.patch").unlink()
        report = self.s.artifact("check")
        rows = {r["name"]: r for r in report["artifacts"]}
        self.assertFalse(report["ok"])
        self.assertEqual({k: r["result"] for k, r in rows.items()},
                         {"patch": "changed", "wine": "ok", "old": "missing"})
        self.assertEqual(rows["patch"]["matches_version"], "v1")
        self.assertTrue(self.s.artifact("check", name="wine")["ok"])
        with self.assertRaises(ValueError):
            self.s.artifact("check", name="nothing")
        self.s.artifact("retire", agent="ann", name="old", reason="merged")
        self.assertEqual([r["name"] for r in self.s.artifact("check")["artifacts"]], ["patch", "wine"])
        ended = self.s.artifact("check", name="old")
        self.assertEqual((ended["ok"], ended["artifacts"][0]["result"]), (False, "not_in_force"))
        self.assertEqual(self.cli("artifact", "check", "--name", "old").returncode, 1)
        self.assertEqual(self.cli("artifact", "check").returncode, 1)
        self.assertEqual(self.cli("artifact", "check", "--name", "wine").returncode, 0)

    def test_concurrent_versions_leave_one_in_force_and_an_unbroken_chain(self):
        for n in range(8):
            self.file(f"c{n}", str(n))

        def submit(n):
            return BusStore(self.path).artifact("set", agent="ann", name="c", version=f"v{n}",
                                                path=str(self.root / f"c{n}"))
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(submit, range(8)))
        rows = self.s.artifact("list", all=True)["artifacts"]
        self.assertEqual([r["status"] for r in rows], ["replaced"] * 7 + ["in_force"])
        self.assertEqual([r["replaces"] for r in rows], [None] + [r["version"] for r in rows[:-1]])

    # ------------------------------------------------------------ findings
    def review(self):
        work = self.send()
        return self.send("ben", ("ann", "cam"), "rev", in_reply_to=work["seq"], verdict="REVISE",
                         findings=["p1: budget is per entry", "P0 wrong\nsnapshot", "P3 naming"])

    def test_findings_get_ids_an_owner_and_a_severity_order(self):
        msg = self.review()
        self.assertEqual(msg["findings"], ["2.1", "2.2", "2.3"])
        rows = self.s.finding("list")["findings"]
        self.assertEqual([(r["id"], r["severity"], r["text"]) for r in rows],
                         [("2.2", "P0", "wrong snapshot"), ("2.1", "P1", "budget is per entry"), ("2.3", "P3", "naming")])
        # The author of the reviewed message owns them, not every addressee.
        self.assertEqual({(r["owner"], r["reviewer"], r["topic"]) for r in rows}, {("ann", "ben", "views")})
        self.assertEqual(self.open(owner="cam"), [])
        self.assertEqual(self.open(reviewer="ben", topic="Views", message=2), ["2.2", "2.1", "2.3"])
        self.assertEqual(self.open(topic="other"), [])
        # A finding with no single addressee is everybody's.
        self.send("ben", ("all",), "rev", findings=["P2 unclear"])
        self.assertEqual(self.open(owner="cam"), ["3.1"])
        late = self.s.finding("add", agent="cam", message=2, severity="p2", text="from the prose", owner="cam")
        self.assertEqual((late["id"], late["added_by"], late["reviewer"], late["owner"]), ("2.4", "cam", "ben", "cam"))
        self.assertTrue(self.s.finding("add", agent="ann", message=2, severity="P2", text="from the prose")["duplicate"])

    def test_closing_names_the_message_and_the_version(self):
        self.review()
        fix = self.send(act="ana", in_reply_to=2, fixed=["2.1", "#2.2"], rejected=["2.3"],
                        artifacts=["patch@v2=" + self.file("p", "two")])
        self.assertEqual((fix["artifacts"], fix["fixed"], fix["rejected"]), (["patch@v2"], ["2.1", "2.2"], ["2.3"]))
        self.assertEqual(self.open(), [])
        fixed, rejected = (self.s.finding("list", status=s)["findings"] for s in ("fixed", "rejected"))
        self.assertEqual({k: fixed[0]["closed"][k] for k in ("by", "message", "artifact")},
                         {"by": "ann", "message": 3, "artifact": "patch@v2"})
        self.assertNotIn("artifact", rejected[0]["closed"])
        # Repeated news keeps the first closure, a contradiction needs a decision.
        self.assertTrue(self.s.finding("fix", agent="cam", id="2.1", message=1)["duplicate"])
        with self.assertRaisesRegex(ValueError, "reopen it first"):
            self.s.finding("fix", agent="ann", id="2.3", message=3)
        self.assertEqual(self.open(status="unchecked", reviewer="ben"), ["2.2", "2.1", "2.3"])
        again = self.s.finding("reopen", agent="ben", id="2.1", reason="still per entry", expect=fixed[1]["closed"]["revision"])
        self.assertEqual((again["status"], again["reopened"], again["reopen"]["reason"]), ("open", 1, "still per entry"))
        self.assertNotIn("closed", again)
        self.assertEqual(self.open(owner="ann"), ["2.1"])
        self.assertEqual(self.s.finding("fix", agent="ann", id="2.1", artifact="patch@v2")["status"], "fixed")

    def test_a_fix_is_a_claim_until_the_reviewer_accepts_it(self):
        self.review()
        self.send(in_reply_to=2, fixed=["2.1", "2.2"])
        self.assertEqual(self.s.status(agent="ben")["findings_to_check"], ["2.2@5", "2.1@4"])
        self.assertIn("(findings-to-check :n 2 2.2@5 2.1@4)", codec.format_sexp_status(self.s.status(agent="ben")))
        for agent, fid, expect in (("ann", "2.1", 4), ("cam", "2.1", 4), ("ben", "2.3", 3), ("ben", "2.1", 5),
                                   ("ben", "2.1", None), ("ben", "2.1", True)):
            with self.subTest(agent=agent, id=fid, expect=expect), self.assertRaises(ValueError):
                self.s.finding("accept", agent=agent, id=fid, expect=expect)
        check = self.send("ben", ("ann",), "rev", in_reply_to=3, accepted=["2.1@4"], reopened=["2.2@5"])
        self.assertEqual((check["accepted"], check["reopened"]), (["2.1"], ["2.2"]))
        row = self.s.finding("list", status="fixed")["findings"][0]
        self.assertEqual((row["closed"]["by"], row["accepted"]["by"], row["accepted"]["message"]), ("ann", "ben", 4))
        self.assertEqual((self.open(), self.open(status="unchecked")), (["2.2", "2.3"], []))
        # A retry is recognized by the closure it answers.
        self.assertTrue(self.s.finding("accept", agent="ben", id="2.1", expect=4)["duplicate"])
        self.assertTrue(self.s.finding("reopen", agent="ben", id="2.2", expect=5, reason="x")["duplicate"])
        # The reviewer's own closure needs no second opinion. Repeating a fix is not an approval.
        self.s.finding("reject", agent="ben", id="2.3", reason="taste")
        self.s.finding("fix", agent="ann", id="2.2", message=4)
        self.assertEqual(self.open(status="unchecked"), ["2.2"])
        self.assertTrue(self.s.finding("fix", agent="ben", id="2.2", message=1)["duplicate"])
        self.assertEqual(self.open(status="unchecked"), ["2.2"])
        closure = self.s.finding("list", status="unchecked")["findings"][0]["closed"]["revision"]
        self.assertIn("accepted", self.s.finding("accept", agent="ben", id="2.2", expect=closure))
        self.assertNotIn("accepted", self.s.finding("reopen", agent="ben", id="2.2", reason="again", expect=closure))

    def test_a_late_answer_does_not_touch_a_newer_closure(self):
        self.review()
        first = self.s.finding("fix", agent="ann", id="2.1", message=1)["closed"]["revision"]
        # Another session of the reviewer reopens, and the author closes it differently.
        self.s.finding("reopen", agent="ben", id="2.1", reason="wraps", expect=first)
        second = self.s.finding("reject", agent="ann", id="2.1", reason="cannot happen")["closed"]["revision"]
        for kw in (dict(accepted=[f"2.1@{first}"]), dict(reopened=[f"2.1@{first}"]), dict(accepted=["2.1"])):
            with self.subTest(kw), self.assertRaises(ValueError):
                self.send("ben", ("ann",), "rev", in_reply_to=1, **kw)
        for action in ("accept", "reopen"):
            with self.subTest(action), self.assertRaisesRegex(ValueError, f"at revision {second} by ann"):
                self.s.finding(action, agent="ben", id="2.1", expect=first, reason="late")
        self.assertEqual((self.open(status="unchecked"), self.s.status()["latest_seq"]), (["2.1"], 2))
        self.send("ben", ("ann",), "rev", in_reply_to=1, accepted=[f"2.1@{second}"])
        self.assertEqual(self.open(status="unchecked"), [])

    def test_later_changes_are_not_put_into_the_mouth_of_a_message(self):
        self.review()
        mark = self.s.finding("list")["revision"]
        self.s.finding("fix", agent="cam", id="2.1", message=1)
        self.s.finding("add", agent="cam", message=1, severity="P2", text="noted later")
        self.put("v1", "one", message=1)
        old = self.s.read(read_all=True, include_self=True)[0]
        for field in records.FIELDS:
            self.assertNotIn(field, old)
        news = self.s.finding("list", since=mark)
        self.assertEqual([(f["id"], f["status"]) for f in news["findings"]], [("2.1", "fixed"), ("1.1", "open")])
        self.assertEqual(news["findings"][0]["closed"]["by"], "cam")
        self.assertEqual(self.s.finding("list", since=news["revision"])["findings"], [])
        self.assertEqual(len(self.s.artifact("list", since=mark)["artifacts"]), 1)
        for bad in (-1, 99, True, "1"):
            with self.assertRaises(ValueError):
                self.s.finding("list", since=bad)

    def test_catching_up_from_zero_includes_what_has_ended(self):
        self.review()
        self.send(in_reply_to=2, fixed=["2.1"])
        self.put("v1", "one")
        self.s.artifact("retire", agent="ann", name="patch", reason="merged")
        self.assertNotIn("2.1", self.open())
        self.assertEqual(self.current(), [])
        for run in (lambda what: json.loads(self.cli(what, "list", "--since", "0").stdout),
                    lambda what: json.loads(Server(self.path, "ann").call_tool("bus_" + what, {"action": "list", "since": 0})[0])):
            self.assertEqual(sorted(f["id"] for f in run("finding")["findings"]), ["2.1", "2.2", "2.3"])
            self.assertEqual([a["status"] for a in run("artifact")["artifacts"]], ["retired"])

    def test_finding_input_is_checked(self):
        self.review()
        for action, args in (("fix", dict(id="2.1")), ("fix", dict(id="2.1", message=77)),
                             ("fix", dict(id="2.1", artifact="patch@v9")), ("fix", dict(id="2.1", artifact="patch")),
                             ("fix", dict(id="2.9", message=1)), ("fix", dict(id="2", message=1)),
                             ("reject", dict(id="2.1")), ("reopen", dict(id="2.1")), ("reject", dict(id=None)),
                             ("add", dict(message=2, severity="high", text="x")), ("add", dict(message=2, severity="P1")),
                             ("add", dict(severity="P1", text="x")), ("add", dict(message=2, severity="P1", text="ą" * 600)),
                             ("add", dict(message=2, severity="P1", text="x", topic="y")), ("list", dict(status="closed"))):
            with self.subTest(action=action, args=args), self.assertRaises(ValueError):
                self.s.finding(action, agent="ann", **args)
        with self.assertRaises(ValueError):
            self.s.finding("fix", id="2.1", message=1)
        self.assertEqual(len(self.open()), 3)

    # ------------------------------------------------------------ messages
    def test_a_late_repeat_is_delivered_and_named(self):
        self.review()
        self.send(in_reply_to=2, fixed=["2.1"])
        late = self.send("cam", ("ben",), fixed=["2.1", "2.2"])
        self.assertEqual((late["fixed"], late["already_settled"]), (["2.2"], ["2.1"]))
        self.assertEqual(self.s.read(read_all=True)[-1]["already_settled"], ["2.1"])
        self.assertEqual(self.s.finding("list", status="fixed", message=2)["findings"][1]["closed"]["by"], "ann")

    def test_send_writes_everything_or_nothing(self):
        self.review()
        good = "patch@v1=" + self.file("p", "one")
        self.put("v1", "different")
        for kw in (dict(artifacts=[good]), dict(artifacts=["patch=x"]), dict(artifacts=["x@v1=" + str(self.root / "no")]),
                   dict(artifacts=["x@v1=" + self.file("a", "a"), "x@v2=" + self.file("b", "b")]),
                   dict(findings=["P1 fine", "no severity"]), dict(findings=["P1 "]), dict(findings=["P11 x"]),
                   dict(findings=["P1 fine"], fixed=["2.1", "9.9"]), dict(fixed=["2.1"], rejected=["2.1"]),
                   dict(findings=["P1 same", "p1:  same"]), dict(accepted=["2.1@1"]), dict(reopened=["2.1@1"]),
                   dict(expect=["patch=0"]), dict(artifacts=[good], expect=["patch"])):
            with self.subTest(kw), self.assertRaises(ValueError):
                self.send(**kw)
        self.assertEqual(self.s.status()["latest_seq"], 2)
        self.assertEqual(len(self.open()), 3)
        self.assertEqual(self.current(), [("patch", "v1")])

    def test_readers_see_the_records_and_plain_messages_do_not_change(self):
        plain = self.send()
        for key in records.FIELDS:
            self.assertNotIn(key, plain)
        self.send("ben", ("ann",), "rev", in_reply_to=1, findings=["P1 a", "P2 b"])
        self.send(in_reply_to=2, fixed=["2.1"], artifacts=["patch@v1=" + self.file("p", "one")])
        first, second, third = self.s.read(read_all=True, include_self=True)
        self.assertNotIn("findings", first)
        self.assertEqual((second["findings"], third["fixed"], third["artifacts"]), (["2.1", "2.2"], ["2.1"], ["patch@v1"]))
        self.assertIn(":findings (2.1 2.2)", codec.format_sexp_message(second))
        self.assertIn("fixed:2.1", codec.format_compact_line(third))
        self.assertIn('artifacts: ["patch@v1"]', codec.format_markdown_message(third))
        hybrid = json.loads(self.cli("read", "--all", "--format", "hybrid").stdout)["messages"]
        self.assertEqual(hybrid[1]["findings"], ["2.1", "2.2"])
        page = self.cli("read", "--all", "--format", "adaptive").stdout
        self.assertEqual(json.loads(self.cli("grammar", "decode-page", "--body", page).stdout)[2]["fixed"], ["2.1"])

    def test_status_names_what_is_in_force_and_open(self):
        empty = codec.format_sexp_status(self.s.status(agent="ann"))
        self.assertNotIn("artifacts", empty)
        self.assertNotIn("open-findings", empty)
        self.review()
        self.put("v1", "one")
        snap = self.s.status(agent="ann")
        self.assertEqual((snap["artifacts"], [f["id"] for f in snap["open_findings"]]), (["patch@v1"], ["2.2", "2.1", "2.3"]))
        self.assertEqual(self.s.status(agent="cam")["open_findings"], [])
        text = codec.format_sexp_status(snap)
        self.assertIn("(artifacts patch@v1)", text)
        self.assertIn("(open-findings :n 3 (2.2 P0 :t views)", text)
        self.assertEqual(text.count("("), text.count(")"))

    # ------------------------------------------------------------ interfaces
    def test_repeated_options_do_not_lose_ids(self):
        send = ("send", "--act", "rev", "--topic", "views", "--body", "x", "--force")
        self.send(findings=[f"P1 point {n}" for n in range(1, 7)])

        def revision(n):
            return next(f["closed"]["revision"] for f in self.s.finding("list", status="all")["findings"] if f["id"] == n)
        for name, args in (("fixed", ("1.1", "1.2,1.3")), ("rejected", ("1.4", "1.5"))):
            done = self.cli(*send, "--from", "ben", "--to", "ann", *(x for a in args for x in ("--" + name, a)))
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.open(), ["1.6"])
        self.assertEqual(self.open(status="rejected"), ["1.4", "1.5"])
        for name, ids in (("accepted", ("1.1", "1.4")), ("reopened", ("1.2", "1.3"))):
            args = (x for n in ids for x in ("--" + name, f"{n}@{revision(n)}"))
            done = self.cli(*send, "--from", "ann", "--to", "ben", *args)
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.open(), ["1.2", "1.3", "1.6"])
        self.assertEqual(self.open(status="unchecked"), ["1.5"])

    def test_cli(self):
        path = self.file("p", "one")
        sent = self.cli("send", "--from", "ann", "--to", "ben", "--act", "ana", "--topic", "views", "--body", "v1",
                        "--artifact", f"patch@v1={path}")
        self.assertEqual((sent.returncode, sent.stdout, sent.stderr), (0, "1\n", "records: artifacts patch@v1\n"))
        self.assertEqual(self.cli("send", "--from", "ben", "--to", "ann", "--act", "rev", "--topic", "views", "--body", "no",
                                  "--in-reply-to", "1", "--finding", "P1 a, b", "--finding", "P2 c").stdout.strip(), "2")
        listed = json.loads(self.cli("finding", "list", "--owner", "ann").stdout)["findings"]
        self.assertEqual([f["text"] for f in listed], ["a, b", "c"])
        self.assertEqual(self.cli("finding", "reject", "--agent", "ann", "--id", "2.2", "--reason", "by design").returncode, 0)
        path2 = self.file("p2", "two")
        done = self.cli("artifact", "set", "--agent", "ann", "--name", "patch", "--version", "v2", "--path", path2,
                        "--expect", "1")
        self.assertEqual(json.loads(done.stdout)["replaces"], "v1")
        self.assertEqual(self.cli("send", "--from", "ann", "--to", "ben", "--act", "ana", "--topic", "views", "--body", "done",
                                  "--fixed", "2.1").returncode, 0)
        self.assertEqual(json.loads(self.cli("finding", "list").stdout)["findings"], [])
        wrong = self.cli("finding", "fix", "--agent", "ann", "--id", "2.1")
        self.assertEqual((wrong.returncode, wrong.stdout), (2, ""))
        self.assertIn("bus finding:", wrong.stderr)

    def test_mcp_uses_the_server_identity_and_absolute_paths(self):
        path = self.file("p", "one")
        ann, ben = Server(self.path, "ann"), Server(self.path, "ben")

        def call(server, tool, **args):
            text, error = server.call_tool(tool, args)
            return error, text

        base = dict(act="ana", topic="views", body="x", to=["ben"])
        self.assertFalse(call(ann, "bus_send", artifacts=[f"patch@v1={path}"], **base)[0])
        self.assertTrue(call(ann, "bus_send", artifacts=["patch@v2=p"], **base)[0])
        self.assertTrue(call(ann, "bus_send", findings=["P1 x"], **{"from": "ben"}, **base)[0])
        self.assertTrue(call(ann, "bus_artifact", action="set", name="q", version="v1", path="p")[0])
        self.assertTrue(call(ann, "bus_artifact", action="list", agent="ben")[0])
        self.assertFalse(call(ben, "bus_send", act="rev", topic="views", body="x", in_reply_to=1, to=["ann"],
                              findings=["P1 x"])[0])
        error, text = call(ann, "bus_finding", action="fix", id="2.1", artifact="patch@v1")
        self.assertEqual((error, json.loads(text)["closed"]["by"]), (False, "ann"))
        self.assertTrue(json.loads(call(ann, "bus_artifact", action="check")[1])["ok"])
        with patch.dict("os.environ", {"BUS_FROM": ""}):
            self.assertTrue(call(Server(self.path), "bus_finding", action="reopen", id="2.1", reason="x", expect=3)[0])
        self.assertFalse(call(ben, "bus_finding", action="reopen", id="2.1", reason="x", expect=3)[0])

    def test_mcp_never_drops_a_record_field_silently(self):
        """A caller relies on tools/list. A server without a field must not send the message without it."""
        ann, ben = Server(self.path, "ann"), Server(self.path, "ben")
        tools = ann.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        fields = next(t for t in tools if t["name"] == "bus_send")["inputSchema"]["properties"]
        self.assertLessEqual(set(records.SEND_FIELDS), set(fields))
        base = dict(act="ana", topic="views", body="x", to=["ben"])
        text, error = ann.call_tool("bus_send", dict(base, verdicts=["later field"]))
        self.assertTrue(error)
        self.assertIn("verdicts", text)
        self.assertEqual(self.s.status()["latest_seq"], 0)
        self.assertFalse(ann.call_tool("bus_send", dict(base, artifacts=[f"a@v1={self.file('p', '1')}"], expect=["a=0"]))[1])
        self.assertFalse(ben.call_tool("bus_send", dict(base, act="rev", to=["ann"], in_reply_to=1, findings=["P1 x", "P2 y"]))[1])
        self.assertFalse(ann.call_tool("bus_send", dict(base, in_reply_to=2, fixed=["2.1"], rejected=["2.2"]))[1])
        text, error = ben.call_tool("bus_send", dict(base, dialect="hybrid", body="!decision partly\n!ask -\n!blocker -\n!conflict -\n!unknown -\n",
                                                     to=["ann"], accepted=["2.1@4"], reopened=["2.2@5"]))
        self.assertFalse(error, text)
        self.assertIn(":accepted (2.1) :reopened (2.2)", text)

    def test_redaction_applies_to_text_and_refuses_paths(self):
        (self.path / ".redactions.json").write_text(
            json.dumps({"rules": [{"pattern": "private", "replacement": "hidden", "regex": False}]}))
        self.send(findings=["P1 private name"])
        self.assertEqual(self.s.finding("list")["findings"][0]["text"], "hidden name")
        with self.assertRaisesRegex(ValueError, "neutral copy") as caught:
            self.s.artifact("set", agent="ann", name="a", version="v1", path=self.file("private.patch", "x"))
        self.assertNotIn("private", str(caught.exception))
        with self.assertRaisesRegex(ValueError, "neutral copy"):
            self.s.artifact("set", agent="ann", name="a", version="v1", path=str(self.root / "private" / "missing.patch"))
        with self.assertRaises(ValueError):
            self.s.finding("list", redact=False)

    def test_explicit_rules_cover_the_records_too(self):
        (self.path / ".redactions.json").write_text(json.dumps({"rules": [{"pattern": "always"}]}))
        extra = self.root / "extra.json"
        extra.write_text(json.dumps({"rules": [{"pattern": "secret", "replacement": "X"}]}))
        self.send(body="secret", findings=["P1 secret always"], redact=True, redact_config=str(extra))
        self.assertEqual(self.s.source(1), "X")
        self.assertEqual(self.s.finding("list")["findings"][0]["text"], "X [REDACTED]")
        with self.assertRaisesRegex(ValueError, "neutral copy"):
            self.send(artifacts=["a@v1=" + self.file("secret.patch", "x")], redact_config=str(extra))

    def test_named_rules_that_do_not_load_stop_the_send(self):
        self.send(needs_reply=True)
        shapes = ['{', '[]', '{}', '{"rule": [{"pattern": "secret"}]}', '{"rules": {}}', '{"rules": ""}', '{"rules": null}',
                  '{"rules": ["secret"]}', '{"rules": [{}]}', '{"rules": [{"pattern": ""}]}', '{"rules": [{"pattern": 7}]}',
                  '{"rules": [{"pattern": "secret", "regex": "false"}]}', '{"rules": [{"pattern": "secret", "ignore_case": 0}]}',
                  '{"rules": [{"pattern": "secret", "replacement": null}]}', '{"rules": [{"pattern": "s.*t", "regexp": true}]}',
                  '{"rules": [{"pattern": "(secret", "regex": true}]}']
        broken = [self.file(f"{n}.json", text) for n, text in enumerate(shapes)] + [str(self.root / "none.json")]
        for cfg in broken:
            with self.subTest(cfg), self.assertRaisesRegex(ValueError, "redaction config") as caught:
                self.send("ben", ("ann",), "ans", body="secret", in_reply_to=1, closes=[1], findings=["P1 secret"],
                          blob_payload="secret", redact_config=cfg)
            self.assertNotIn("secret", str(caught.exception))
        # The command line and the stand-alone filter stop as well.
        for cfg in (broken[3], broken[-1]):
            self.assertEqual(self.cli("send", "--from", "ann", "--to", "ben", "--act", "fyi", "--topic", "t",
                                      "--body", "secret", "--redact-config", cfg).returncode, 2)
        snap = self.s.status(agent="ben")
        self.assertEqual((snap["latest_seq"], snap["total_blobs"], snap["pending_reply_count"], snap["open_findings"]),
                         (1, 0, 1, []))
        tool = subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus-redact.py"), "--config", broken[3]],
                              input="secret", capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual((tool.returncode, tool.stdout), (2, ""))
        # The optional default file may still be absent, and a list may be empty on purpose.
        self.assertEqual(self.send(redact=True)["seq"], 2)
        self.assertEqual(self.send(redact_config=self.file("empty.json", '{"rules": []}'))["seq"], 3)

    def test_upgrade_is_repeatable_and_keeps_data(self):
        self.review()
        before = self.s.source(2)
        with self.s._write_tx() as conn:
            conn.execute("DROP TABLE record_events")
        for _ in range(2):
            self.assertEqual(BusStore(self.path).finding("list"), {"revision": 0, "findings": []})
        self.put("v1", "one")
        BusStore(self.path).init()
        self.assertEqual(self.current(), [("patch", "v1")])
        self.assertEqual(BusStore(self.path).source(2), before)

    def test_parsers(self):
        self.assertEqual(records.parse_artifact("a.b@v1+x=C:/d/e=f"), {"name": "a.b", "version": "v1+x", "path": "C:/d/e=f"})
        self.assertEqual(records.parse_finding("P2: a: b"), {"severity": "P2", "text": "a: b"})


if __name__ == "__main__":
    unittest.main()
