"""Leases of several sessions of one agent, and the token of one acquisition."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import runpy
import sqlite3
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
import bus_codec as codec
import bus_common as common
from bus_store import BusStore, LeaseConflictError, LeaseLostError

Server = runpy.run_path(str(BIN / "bus-mcp.py"))["BusMCPServer"]


class LeaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = BusStore(self.path)
        self.s.init()
        env = {k: v for k, v in os.environ.items() if k not in common.SESSION_ENV + ("BUS_FROM", "AGENT_BUS_DIR")}
        clean = patch.dict("os.environ", env, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def take(self, session=None, owner="ann", resource="box", **kw):
        return self.s.acquire_lease(resource=resource, owner=owner, session=session, **kw)

    def free(self, session=None, owner="ann", resource="box", **kw):
        return self.s.release_lease(resource=resource, owner=owner, session=session, **kw)

    def expire(self):
        with self.s._write_tx() as conn:
            conn.execute("UPDATE leases SET expires_at=0, meta_json=meta_json || ' '")  # past the guard

    def cli(self, *args, **env):
        return subprocess.run([sys.executable, "-I", "-B", str(BIN / "bus.py"), "lease", "--dir", str(self.path), *args],
                              capture_output=True, encoding="utf-8", timeout=20, env={**os.environ, **env})

    def test_sessions_of_one_agent_exclude_each_other(self):
        first = self.take("a", purpose="tests")
        self.assertEqual((first["renewed"], first["session"]), (False, "a"))
        # Unknown is not the same as "a": it may be the other session.
        for session in ("b", None):
            with self.subTest(session), self.assertRaisesRegex(LeaseConflictError, "session a: another session") as caught:
                self.take(session, purpose="build")
            self.assertEqual(caught.exception.holder["purpose"], "tests")
            with self.subTest(session), self.assertRaises(LeaseConflictError):
                self.free(session)
        with self.assertRaisesRegex(LeaseConflictError, "another agent"):
            self.take("a", owner="ben")
        self.assertEqual(self.s.get_lease("box")["purpose"], "tests")
        again = self.take("a", purpose="more tests", ttl_s=50)
        self.assertEqual((again["renewed"], again["token"], again["acquired_at"]), (True, first["token"], first["acquired_at"]))
        self.assertTrue(self.free("a"))
        self.assertFalse(self.take("b")["renewed"])

    def test_hosts_without_a_session_keep_the_old_rules(self):
        self.take()
        self.assertTrue(self.take(purpose="again")["renewed"])
        with self.assertRaisesRegex(LeaseConflictError, "session unknown"):
            self.take("a")
        with self.assertRaises(LeaseConflictError):
            self.free("a")
        self.assertTrue(self.free())
        self.take()
        self.assertTrue(self.free(owner=None))
        self.take("a")
        with self.assertRaises(LeaseConflictError):
            self.free(owner=None)
        self.assertTrue(self.free("b", force=True))

    def test_a_release_without_an_owner_needs_both_sides_unnamed(self):
        named = {"BUS_SESSION": "a"}
        for holder, caller in (("a", None), ("a", "a"), ("a", "b"), (None, "a")):
            with self.subTest(holder=holder, caller=caller):
                self.take(holder)
                with self.assertRaisesRegex(LeaseConflictError, "name the owner"):
                    self.free(caller, owner=None)
                self.assertEqual(self.cli("release", "-r", "box", **({"BUS_SESSION": caller} if caller else {})).returncode, 3)
                text, error = Server(self.path, session=caller).call_tool("bus_lease", {"action": "release", "resource": "box"})
                self.assertEqual((error, json.loads(text).get("error")), (True, "lease_conflict"), text)
                self.assertTrue(self.free(holder))
        self.take()
        self.assertEqual(self.cli("release", "-r", "box").returncode, 0)
        self.take()
        self.assertFalse(Server(self.path).call_tool("bus_lease", {"action": "release", "resource": "box"})[1])
        token = self.take("a")["token"]
        with self.assertRaisesRegex(ValueError, "name the owner"):
            self.free("a", owner=None, token=token)
        self.assertEqual(self.cli("release", "-r", "box", "--token", token, **named).returncode, 2)
        with self.assertRaises(ValueError):
            self.free("a b")
        self.assertIsNotNone(self.s.get_lease("box"))

    def test_waiting_for_a_writer_does_not_use_up_the_lease(self):
        held, freed = threading.Event(), []

        def hold():
            with BusStore(self.path)._write_tx():
                held.set()
                time.sleep(1.5)
                freed.append(time.time())
        writer = threading.Thread(target=hold)
        writer.start()
        self.addCleanup(writer.join)
        self.assertTrue(held.wait(5))
        lease = self.take("a", ttl_s=1)
        # Not compared with the clock now: a slow disk may take longer than the lease lasts.
        self.assertGreaterEqual(lease["expires_at"], freed[0] + 1)
        with self.s._read_conn() as conn:
            self.assertEqual(conn.execute("SELECT expires_at FROM leases").fetchone()[0], lease["expires_at"])

    def test_force_and_a_token_exclude_each_other(self):
        """A late clean-up with both must not free the box under a newer job."""
        old = self.take("a")["token"]
        self.free("a")
        new = self.take("a", purpose="job 2")["token"]
        for token in (old, new):
            with self.subTest(token == new), self.assertRaisesRegex(ValueError, "use one of them"):
                self.free("a", token=token, force=True)
            done = self.cli("release", "-r", "box", "--owner", "ann", "--force", "--token", token, "--session", "a")
            self.assertEqual(done.returncode, 2)
            text, error = Server(self.path, "ann", session="a").call_tool(
                "bus_lease", {"action": "release", "resource": "box", "force": True, "token": token})
            self.assertTrue(error, text)
        self.assertEqual(self.s.get_lease("box")["purpose"], "job 2")

    def test_the_token_stands_for_one_acquisition(self):
        old = self.take("a", purpose="job 1")["token"]
        self.expire()
        with self.assertRaises(LeaseLostError):
            self.take("a", token=old)
        self.assertFalse(self.free("a", token=old))
        new = self.take("a", purpose="job 2")["token"]
        self.assertNotEqual(old, new)
        # The clean-up of job 1 must not free the box under job 2.
        for run in (self.take, self.free):
            with self.assertRaisesRegex(LeaseConflictError, "another acquisition"):
                run("a", token=old)
        self.assertEqual(self.s.get_lease("box")["purpose"], "job 2")
        # It can be handed to another session, not to another agent.
        self.assertEqual(self.take("b", token=new)["session"], "a")
        with self.assertRaises(LeaseConflictError):
            self.free("a", owner="ben", token=new)
        self.assertTrue(self.free("b", token=new))

    def test_the_token_is_shown_to_the_acquirer_only(self):
        token = self.take("a", meta={"job": 1})["token"]
        with self.assertRaises(LeaseConflictError) as caught:
            self.take("b")
        shown = [caught.exception.holder, str(caught.exception), self.s.get_lease("box"), self.s.list_leases(),
                 self.s.status(agent="ann"), self.cli("list").stdout]
        self.assertNotIn(token, json.dumps(shown, default=str))
        lease = self.s.get_lease("box")
        self.assertEqual((lease["session"], lease["meta"]), ("a", {"job": 1}))
        self.assertEqual(self.take("a", meta={"job": 2})["token"], token)
        self.assertEqual(self.s.get_lease("box")["meta"], {"job": 2})
        self.assertIn("(box :by ann :session a :ttl", codec.format_sexp_status(self.s.status()))

    def test_leases_of_older_clients(self):
        with self.s._write_tx() as conn:
            conn.execute("INSERT INTO leases VALUES ('box','ann','old',NULL,'2026-01-01T00:00:00+00:00',9e9,"
                         "'2026-01-01T00:00:00+00:00','{\"note\": 1}')")
        self.assertIsNone(self.s.get_lease("box")["session"])
        with self.assertRaises(LeaseConflictError):
            self.take("a")
        renewed = self.take()
        self.assertEqual((renewed["renewed"], renewed["meta"]), (True, {"note": 1}))
        renewed = self.take(meta={"note": 2})
        self.assertEqual((renewed["session"], renewed["meta"]), (None, {"note": 2}))
        for key in ("session", "token", "guard"):
            with self.subTest(key), self.assertRaisesRegex(ValueError, "reserved"):
                self.take(meta={key: "a"})
            with self.subTest(key), self.assertRaisesRegex(ValueError, "reserved"):
                self.take(resource="new", meta={key: "a"})
        self.assertNotIn("token", renewed)
        self.assertTrue(self.free())

    def test_older_clients_cannot_take_over_a_lease(self):
        """These are the statements of the client from before sessions, which checks only the owner."""
        def old_client(sql, *args):
            with self.s._write_tx() as conn:
                return conn.execute(sql, args).rowcount

        renew = "UPDATE leases SET purpose='old', expires_at=?, renewed_at='now', meta_json=? WHERE resource='box'"
        delete = "DELETE FROM leases WHERE resource='box'"
        row = "SELECT meta_json FROM leases WHERE resource='box'"
        for renewals in range(3):  # The guard has to survive renewals by the holder.
            self.take("a", purpose="job", meta={"n": renewals})
            with self.s._read_conn() as conn:
                meta = conn.execute(row).fetchone()[0]
            with self.assertRaisesRegex(sqlite3.IntegrityError, "newer bus program"):
                old_client(delete)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "newer bus program"):
                old_client(renew, time.time() + 60, json.dumps(json.loads(meta), ensure_ascii=False))
        lease = self.s.get_lease("box")
        self.assertEqual((lease["purpose"], lease["session"], lease["meta"]), ("job", "a", {"n": 2}))
        self.assertTrue(self.free("a"))
        # An expired lease and one with a pid stay open to the clean-up of every client.
        self.take("a")
        self.expire()
        self.assertEqual(old_client(delete), 1)
        self.take("a", pid=os.getpid())
        self.assertEqual(old_client(delete), 1)
        self.take("a")
        self.assertTrue(self.s.release_lease(resource="box", force=True))

    def test_the_guard_reaches_existing_stores(self):
        with self.s._write_tx() as conn:
            for name in ("lease_guard_delete", "lease_guard_update"):
                conn.execute(f"DROP TRIGGER {name}")
        self.s = BusStore(self.path)
        self.take("a")
        with self.assertRaises(sqlite3.IntegrityError), self.s._write_tx() as conn:
            conn.execute("DELETE FROM leases")

    def test_one_of_many_sessions_wins(self):
        def submit(n):
            try:
                return BusStore(self.path).acquire_lease(resource="box", owner="ann", session=f"s{n}")["session"]
            except LeaseConflictError:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            winners = [r for r in pool.map(submit, range(8)) if r]
        self.assertEqual(winners, [self.s.get_lease("box")["session"]])

    def test_existing_scripts_are_protected_through_the_environment(self):
        """The launch scripts name only the owner, and their clean-up runs even if the acquire failed."""
        a = dict(CLAUDE_CODE_HOST_SESSION_ID="local_a", CLAUDE_CODE_SESSION_ID="x")
        b = dict(CLAUDE_CODE_HOST_SESSION_ID="local_b", CLAUDE_CODE_SESSION_ID="x")
        take = ("acquire", "--resource", "box", "--owner", "ann", "--purpose", "run")
        free = ("release", "--resource", "box", "--owner", "ann")
        self.assertEqual(json.loads(self.cli(*take, **a).stdout)["session"], "local_a")
        refused = self.cli(*take, **b)
        self.assertEqual((refused.returncode, json.loads(refused.stderr)["error"]), (3, "lease_conflict"))
        self.assertEqual(self.cli(*free, **b).returncode, 3)
        self.assertEqual(self.s.get_lease("box")["session"], "local_a")
        self.assertEqual(self.cli(*free, "--session", "local_a", **b).returncode, 0)
        token = json.loads(self.cli(*take, BUS_SESSION="own", **a).stdout)
        self.assertEqual(token["session"], "own")
        lost = self.cli("renew", "-r", "gone", "--owner", "ann", "--token", token["token"], **a)
        self.assertEqual((lost.returncode, json.loads(lost.stderr)["error"]), (3, "lease_lost"))
        self.assertEqual(self.cli(*free, "--token", token["token"], **b).returncode, 0)
        self.assertEqual(self.cli(*take, BUS_SESSION="a b").returncode, 2)

    def test_mcp_servers_have_their_own_session(self):
        a, b = Server(self.path, "ann", session="a"), Server(self.path, "ann", session="b")
        text, error = a.call_tool("bus_lease", {"action": "acquire", "resource": "box"})
        self.assertFalse(error, text)
        token = json.loads(text)["token"]
        for action in ("acquire", "renew", "release"):
            text, error = b.call_tool("bus_lease", {"action": action, "resource": "box"})
            self.assertTrue(error)
            self.assertEqual(json.loads(text)["error"], "lease_conflict")
        self.assertFalse(b.call_tool("bus_lease", {"action": "release", "resource": "box", "token": token})[1])
        text, error = a.call_tool("bus_lease", {"action": "renew", "resource": "box", "token": token})
        self.assertEqual((error, json.loads(text)["error"]), (True, "lease_lost"))
        self.assertFalse(a.call_tool("bus_lease", {"action": "acquire", "resource": "box"})[1])
        self.assertFalse(a.call_tool("bus_lease", {"action": "release", "resource": "box"})[1])
        with patch.dict("os.environ", {"CLAUDE_CODE_SESSION_ID": "from-host"}):
            self.assertEqual(Server(self.path, "ann").session, "from-host")

    def test_session_names(self):
        for bad in ("", " ", "a b", "-a", "a" * 129, "a\n"):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.take(bad)
        self.assertIsNone(common.resolve_session())

    def test_fifo_queue_two_processes_and_immediate_refusal(self):
        # Hold the lease while two subprocess waiters enqueue in order.
        self.take("h", owner="holder", ttl_s=30)
        p1 = subprocess.Popen(
            [sys.executable, "-I", "-B", str(BIN / "bus.py"), "lease", "--dir", str(self.path),
             "acquire", "-r", "box", "--owner", "w1", "--wait", "10"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with self.s._read_conn() as conn:
                if conn.execute("SELECT COUNT(*) FROM lease_queue WHERE owner='w1'").fetchone()[0] == 1:
                    break
            time.sleep(0.02)
        p2 = subprocess.Popen(
            [sys.executable, "-I", "-B", str(BIN / "bus.py"), "lease", "--dir", str(self.path),
             "acquire", "-r", "box", "--owner", "w2", "--wait", "10"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        while time.monotonic() < deadline:
            with self.s._read_conn() as conn:
                if conn.execute("SELECT COUNT(*) FROM lease_queue WHERE owner='w2'").fetchone()[0] == 1:
                    break
            time.sleep(0.02)
        # Holder can still renew while tickets wait.
        self.assertTrue(self.take("h", owner="holder", ttl_s=30)["renewed"])
        # Release: immediate acquire by newcomer MUST refuse while w1/w2 wait.
        self.assertTrue(self.free("h", owner="holder"))
        with self.assertRaisesRegex(LeaseConflictError, "waiting FIFO ticket"):
            self.take("c", owner="cutter")
        out1, err1 = p1.communicate(timeout=10)
        self.assertEqual(p1.returncode, 0, err1)
        self.assertEqual(json.loads(out1)["owner"], "w1")
        # w2 must still be waiting until w1 releases.
        self.assertIsNone(p2.poll())
        self.assertTrue(self.free(owner="w1"))
        out2, err2 = p2.communicate(timeout=10)
        self.assertEqual(p2.returncode, 0, err2)
        self.assertEqual(json.loads(out2)["owner"], "w2")
        self.assertTrue(self.free(owner="w2"))

    def test_killed_waiter_and_expired_ticket_are_reaped(self):
        self.take("h", owner="holder", ttl_s=30)
        p = subprocess.Popen(
            [sys.executable, "-I", "-B", str(BIN / "bus.py"), "lease", "--dir", str(self.path),
             "acquire", "-r", "box", "--owner", "deadw", "--wait", "30"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with self.s._read_conn() as conn:
                if conn.execute("SELECT COUNT(*) FROM lease_queue WHERE owner='deadw'").fetchone()[0] == 1:
                    break
            time.sleep(0.02)
        p.kill()
        p.wait(timeout=5)
        if p.stdout:
            p.stdout.close()
        if p.stderr:
            p.stderr.close()
        # Also insert an expired ticket directly.
        with self.s._write_tx() as conn:
            conn.execute(
                "INSERT INTO lease_queue(resource, owner, session, pid, enqueued_at, expires_at) VALUES (?,?,?,?,?,?)",
                ("box", "stale", None, None, "2020-01-01T00:00:00Z", 1.0),
            )
        self.assertTrue(self.free("h", owner="holder"))
        got = self.take("ok", owner="next")
        self.assertEqual(got["owner"], "next")
        with self.s._read_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lease_queue").fetchone()[0], 0)

    def test_existing_db_without_new_tables_upgrades_on_first_use(self):
        # Simulate an ae0ab03 database missing lease_queue and closing_sent.
        with self.s._write_tx() as conn:
            conn.execute("DROP TABLE IF EXISTS lease_queue")
            conn.execute("DROP TABLE IF EXISTS closing_sent")
        fresh = BusStore(self.path)
        got = fresh.acquire_lease(resource="upg", owner="ann")
        self.assertEqual(got["owner"], "ann")
        self.assertTrue(fresh.release_lease(resource="upg", owner="ann", token=got["token"]))
        last = fresh.send(sender="ann", recipients=["ben"], act_or_kind="stat", topic="upg", body="hi", step_budget=0)
        c = fresh.send(sender="ben", recipients=["ann"], act_or_kind="ack", in_reply_to=last["seq"], needs_reply=False, body="ok")
        self.assertEqual(c["step_budget"], 0)

    def test_killed_waiter_with_living_job_pid_is_reaped(self):
        living_job_pid = os.getpid()
        self.take("h", owner="holder", ttl_s=30)
        p = subprocess.Popen(
            [sys.executable, "-I", "-B", str(BIN / "bus.py"), "lease", "--dir", str(self.path),
             "acquire", "-r", "box", "--owner", "deadw", "--pid", str(living_job_pid), "--wait", "40"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with self.s._read_conn() as conn:
                row = conn.execute("SELECT pid FROM lease_queue WHERE owner='deadw'").fetchone()
                if row is not None:
                    self.assertEqual(int(row["pid"]), p.pid, "ticket must track waiter PID, not job --pid")
                    break
            time.sleep(0.02)
        p.kill()
        p.wait(timeout=5)
        if p.stdout:
            p.stdout.close()
        if p.stderr:
            p.stderr.close()
        self.assertTrue(self.free("h", owner="holder"))
        got = self.take("ok", owner="next", pid=living_job_pid)
        self.assertEqual((got["owner"], got["pid"]), ("next", living_job_pid))
        with self.s._read_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lease_queue").fetchone()[0], 0)

    def test_successful_waiter_stores_caller_job_pid_on_lease(self):
        living_job_pid = os.getpid()
        self.take("h", owner="holder", ttl_s=30)
        p = subprocess.Popen(
            [sys.executable, "-I", "-B", str(BIN / "bus.py"), "lease", "--dir", str(self.path),
             "acquire", "-r", "box", "--owner", "w1", "--pid", str(living_job_pid), "--wait", "10"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with self.s._read_conn() as conn:
                if conn.execute("SELECT COUNT(*) FROM lease_queue WHERE owner='w1'").fetchone()[0] == 1:
                    break
            time.sleep(0.02)
        self.assertTrue(self.free("h", owner="holder"))
        out, err = p.communicate(timeout=10)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(json.loads(out)["pid"], living_job_pid)
        self.assertTrue(self.free(owner="w1"))

    def test_old_client_bypass_leaves_waiter_queued_until_released(self):
        self.take("h", owner="holder", ttl_s=30)
        p = subprocess.Popen(
            [sys.executable, "-I", "-B", str(BIN / "bus.py"), "lease", "--dir", str(self.path),
             "acquire", "-r", "box", "--owner", "waiter", "--wait", "10"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with self.s._read_conn() as conn:
                if conn.execute("SELECT COUNT(*) FROM lease_queue WHERE owner='waiter'").fetchone()[0] == 1:
                    break
            time.sleep(0.02)
        # Simulate an older client bypassing lease_queue directly into leases.
        with self.s._write_tx() as conn:
            conn.execute(
                "UPDATE leases SET owner='oldclient', expires_at=?, meta_json='{}' WHERE resource='box'",
                (time.time() + 30.0,),
            )
        time.sleep(0.4)
        self.assertIsNone(p.poll(), "waiter must stay queued while old client holds lease")
        self.assertTrue(self.free(owner="oldclient", force=True))
        out, err = p.communicate(timeout=10)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(json.loads(out)["owner"], "waiter")
        self.assertTrue(self.free(owner="waiter"))

    def test_wait_validation_and_timeout(self):
        with self.assertRaises(ValueError):
            self.take(wait_s=-1.0)
        with self.assertRaises(ValueError):
            self.take(token="abc", wait_s=1.0)
        self.take("h", owner="holder")
        with self.assertRaises(LeaseConflictError):
            self.take("w", owner="waiter", wait_s=0.1, poll_interval_s=0.05)
        with self.s._read_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lease_queue").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
