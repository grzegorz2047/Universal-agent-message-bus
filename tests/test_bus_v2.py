"""Automated tests for Universal Agent Message Bus v2 (SQLite WAL, S-exp, Leases, Blackboard, Blobs, MCP)."""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "bin"


def run_bus(args: list[str], *, stdin: str | None = None, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for k in ("AGENT_BUS_DIR", "BUS_FROM", "BUS_TO", "BUS_PEERS", "AGENT_BUS_REDACT_CONFIG", "AGENT_BUS_MIRROR_MD"):
        env.pop(k, None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-I", str(BIN_DIR / "bus.py"), *args],
        input=stdin,
        text=True,
        capture_output=True,
        env=env,
        timeout=30,
    )


class TestUniversalAgentBusV2(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.bus_dir = Path(self._tmp.name) / "bus-v2"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_init_send_read_sexp_and_epistemic_fields(self) -> None:
        r = run_bus(["init", "--dir", str(self.bus_dir), "--agents", "claude,antigravity,codex"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.bus_dir / "bus.db").is_file())
        self.assertTrue((self.bus_dir / "PROTOCOL.md").is_file())

        # Send with epistemic metadata and sexp dialect (also test parent --dir flag ordering)
        s1 = run_bus(
            [
                "--dir", str(self.bus_dir),
                "send",
                "--from", "claude",
                "--to", "codex,antigravity",
                "--act", "req",
                "--topic", "Cache Race Check: Phase 1",
                "--needs-reply", "true",
                "--refs", "src/cache.py:80-142,commit-abc123",
                "--confidence", "0.95",
                "--verified",
                "--assumption", "EVICT_LOCK never nests CACHE_LOCK",
                "--unknown", "multi-process shared memory behavior",
                "--dialect", "sexp",
                "--body", "(ask (ord? CACHE_LOCK EVICT_LOCK :no-deadlock))",
                "--format", "sexp",
            ]
        )
        self.assertEqual(s1.returncode, 0, s1.stderr)
        self.assertIn("(req#1 claude>codex,antigravity :r+ :t cache-race-check-phase-1", s1.stdout)
        self.assertIn(":ver! :c .95", s1.stdout)
        self.assertIn("(asm \"EVICT_LOCK never nests CACHE_LOCK\")", s1.stdout)
        self.assertIn("(unk \"multi-process shared memory behavior\")", s1.stdout)

        # Reply with verdict and check trace_id / step_budget propagation
        s2 = run_bus(
            [
                "send",
                "--dir", str(self.bus_dir),
                "--from", "codex",
                "--to", "claude",
                "--act", "rev",
                "--in-reply-to", "1",
                "--topic", "cache-race-check-phase-1",
                "--needs-reply", "false",
                "--verdict", "ACCEPT",
                "--verified",
                "--confidence", "0.98",
                "--refs", "1,tests/test_cache.py",
                "--body", "Lock order clean; 12/12 pass.",
                "--format", "json",
            ]
        )
        self.assertEqual(s2.returncode, 0, s2.stderr)
        msg2 = json.loads(s2.stdout)
        self.assertEqual(msg2["seq"], 2)
        self.assertEqual(msg2["trace_id"], "t-1")
        self.assertEqual(msg2["step_budget"], 7)
        self.assertEqual(msg2["verdict"], "ACCEPT")

        # Claude reads unread in sexp format and advances cursor
        rd = run_bus(
            [
                "read", "--dir", str(self.bus_dir),
                "--agent", "claude", "--to-me-only", "--update-cursor", "--format", "sexp",
            ]
        )
        self.assertEqual(rd.returncode, 0, rd.stderr)
        self.assertIn("(rev#2 codex>claude :re 1 :r- :t cache-race-check-phase-1 :tr t-1 :b 7 :v ACCEPT :ver! :c .98", rd.stdout)

        # Second read sees empty sexp
        rd2 = run_bus(["read", "--dir", str(self.bus_dir), "--agent", "claude", "--to-me-only", "--format", "sexp"])
        self.assertEqual(rd2.stdout.strip(), "(msgs)")

    def test_concurrent_sqlite_senders_zero_collisions(self) -> None:
        run_bus(["init", "--dir", str(self.bus_dir)])
        workers = 14

        def post(i: int) -> int:
            res = run_bus(
                [
                    "send", "--dir", str(self.bus_dir),
                    "--from", f"worker-{i}", "--to", "all",
                    "--act", "stat", "--topic", f"par-{i}",
                    "--body", f"status from worker {i}",
                    "--format", "seq",
                ]
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            return int(res.stdout.strip())

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            seqs = sorted(pool.map(post, range(workers)))
        self.assertEqual(seqs, list(range(1, workers + 1)))

    def test_hard_turn_cap_and_step_budget_guardrails(self) -> None:
        run_bus(["init", "--dir", str(self.bus_dir), "--max-turns", "3", "--step-budget", "2"])

        # 3 turns on same topic without new refs succeed
        for i in range(1, 4):
            r = run_bus(
                [
                    "send", "--dir", str(self.bus_dir),
                    "--from", "agent-a" if i % 2 else "agent-b",
                    "--to", "all", "--act", "req", "--topic", "debate-loop",
                    "--body", f"argument {i}", "--format", "seq",
                ]
            )
            self.assertEqual(r.returncode, 0, r.stderr)

        # 4th turn without new empirical refs MUST be rejected with exit code 4
        blocked = run_bus(
            [
                "send", "--dir", str(self.bus_dir),
                "--from", "agent-b", "--to", "all", "--act", "ans", "--topic", "debate-loop",
                "--body", "same opinion again",
            ]
        )
        self.assertEqual(blocked.returncode, 4)
        self.assertIn("GUARDRAIL BLOCKED", blocked.stderr)

        # Attaching NEW empirical evidence in --refs unblocks the topic
        unblocked = run_bus(
            [
                "send", "--dir", str(self.bus_dir),
                "--from", "agent-b", "--to", "all", "--act", "ana", "--topic", "debate-loop",
                "--refs", "bench/run42.json", "--verified",
                "--body", "New benchmark evidence attached.", "--format", "seq",
            ]
        )
        self.assertEqual(unblocked.returncode, 0, unblocked.stderr)

        # Step budget exhaustion on reply chain (budget=2 -> seq5(2) -> seq6(1) -> seq7(0) -> seq8 BLOCKED)
        r1 = run_bus(["send", "--dir", str(self.bus_dir), "--from", "a", "--act", "req", "--topic", "hop-chain", "--body", "hop 0", "--format", "seq"])
        seq1 = r1.stdout.strip()
        r2 = run_bus(["send", "--dir", str(self.bus_dir), "--from", "b", "--act", "ans", "--in-reply-to", seq1, "--topic", "hop-chain", "--refs", "r2", "--body", "hop 1", "--format", "seq"])
        seq2 = r2.stdout.strip()
        r3 = run_bus(["send", "--dir", str(self.bus_dir), "--from", "a", "--act", "ans", "--in-reply-to", seq2, "--topic", "hop-chain", "--refs", "r3", "--body", "hop 2", "--format", "seq"])
        seq3 = r3.stdout.strip()
        r4 = run_bus(["send", "--dir", str(self.bus_dir), "--from", "b", "--act", "ans", "--in-reply-to", seq3, "--topic", "hop-chain", "--refs", "r4", "--body", "hop 3"])
        self.assertEqual(r4.returncode, 4)
        self.assertIn("step_budget exhausted", r4.stderr)

        # Escalation act='esc' is ALWAYS allowed even when budget is exhausted
        esc = run_bus(["send", "--dir", str(self.bus_dir), "--from", "b", "--act", "esc", "--in-reply-to", seq3, "--topic", "hop-chain", "--body", "ESCALATE_TO_USER"])
        self.assertEqual(esc.returncode, 0, esc.stderr)

    def test_atomic_leases_conflict_dead_pid_reaping_and_wait_on_free(self) -> None:
        run_bus(["init", "--dir", str(self.bus_dir)])

        # Acquire lease by claude
        acq = run_bus(["lease", "acquire", "--dir", str(self.bus_dir), "-r", "bench-host", "--owner", "claude", "--purpose", "bench-1", "--ttl", "120"])
        self.assertEqual(acq.returncode, 0, acq.stderr)

        # Codex tries to acquire -> atomic conflict (exit code 3)
        conflict = run_bus(["lease", "acquire", "--dir", str(self.bus_dir), "-r", "bench-host", "--owner", "codex", "--purpose", "build"])
        self.assertEqual(conflict.returncode, 3)
        self.assertIn("lease_conflict", conflict.stderr)

        # Wait on lease free wakes immediately when claude releases
        def release_soon() -> None:
            time.sleep(0.25)
            run_bus(["lease", "release", "--dir", str(self.bus_dir), "-r", "bench-host", "--owner", "claude"])

        t = threading.Thread(target=release_soon)
        t.start()
        try:
            w = run_bus(["wait", "--dir", str(self.bus_dir), "--agent", "codex", "--on-lease-free", "bench-host", "--timeout", "5"])
        finally:
            t.join()
        self.assertEqual(w.returncode, 0, w.stderr)
        self.assertIn("lease_free: bench-host", w.stdout)

        # Dead PID auto-reaping: spawn a short-lived process, record its exited PID on a lease, verify another agent reaps it!
        dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
        dead_proc.wait(timeout=10)
        dead_pid = dead_proc.pid

        acq_dead = run_bus(
            ["lease", "acquire", "--dir", str(self.bus_dir), "-r", "gpu-slot", "--owner", "claude", "--ttl", "600", "--pid", str(dead_pid)]
        )
        self.assertEqual(acq_dead.returncode, 0, acq_dead.stderr)

        reaped_acq = run_bus(
            ["lease", "acquire", "--dir", str(self.bus_dir), "-r", "gpu-slot", "--owner", "codex", "--ttl", "600"]
        )
        self.assertEqual(reaped_acq.returncode, 0, reaped_acq.stderr)
        lease_data = json.loads(reaped_acq.stdout)
        self.assertEqual(lease_data["owner"], "codex")
        self.assertIn("gpu-slot", lease_data["reaped"])

    def test_blackboard_optimistic_concurrency_and_blobs_auto_env_dedup(self) -> None:
        run_bus(["init", "--dir", str(self.bus_dir)])

        # Blackboard versioned set + conflict detection
        st1 = run_bus(["state", "set", "--dir", str(self.bus_dir), "-k", "active-build", "-v", '{"sha":"abc123","status":"green"}', "--owner", "claude", "--expected-version", "0"])
        self.assertEqual(st1.returncode, 0, st1.stderr)
        self.assertEqual(json.loads(st1.stdout)["version"], 1)

        st_conflict = run_bus(["state", "set", "--dir", str(self.bus_dir), "-k", "active-build", "-v", '{"sha":"def456"}', "--owner", "codex", "--expected-version", "0"])
        self.assertEqual(st_conflict.returncode, 3)

        st2 = run_bus(["state", "set", "--dir", str(self.bus_dir), "-k", "active-build", "-v", '{"sha":"def456","status":"review"}', "--owner", "codex", "--expected-version", "1"])
        self.assertEqual(st2.returncode, 0, st2.stderr)
        self.assertEqual(json.loads(st2.stdout)["version"], 2)

        # Auto-dedup repeated env-var dumps (including duplicate overrides like FLAG_A=0 ... FLAG_A=1)
        env_dump_1 = (
            "Starting bench run 1: "
            "CFG_A=0 CFG_B=1 CFG_C=2 CFG_D=3 CFG_E=4 CFG_F=5 CFG_G=6 CFG_H=7 "
            "CFG_I=8 CFG_J=9 CFG_K=10 CFG_L=11 CFG_M=12 CFG_A=1"
        )
        env_dump_2 = (
            "Starting bench run 2: "
            "CFG_A=1 CFG_B=1 CFG_C=2 CFG_D=3 CFG_E=4 CFG_F=5 CFG_G=6 CFG_H=7 "
            "CFG_I=8 CFG_J=9 CFG_K=10 CFG_L=11 CFG_M=12"
        )
        m1 = json.loads(
            run_bus(["send", "--dir", str(self.bus_dir), "--from", "claude", "--act", "stat", "--topic", "run-1", "--body", env_dump_1, "--format", "json"]).stdout
        )
        m2 = json.loads(
            run_bus(["send", "--dir", str(self.bus_dir), "--from", "claude", "--act", "stat", "--topic", "run-2", "--body", env_dump_2, "--format", "json"]).stdout
        )
        self.assertEqual(len(m1["blob_refs"]), 1)
        self.assertEqual(m1["blob_refs"], m2["blob_refs"])  # Identical after collapsing CFG_A override!
        self.assertIn("@blob:", m1["body"])

        blob = json.loads(run_bus(["blob", "get", "--dir", str(self.bus_dir), "--id", m1["blob_refs"][0]]).stdout)
        self.assertIn("CFG_A=1", blob["content"])
        self.assertNotIn("CFG_A=0", blob["content"])
        self.assertEqual(blob["ref_count"], 2)

    def test_fts5_search_and_status_briefing(self) -> None:
        run_bus(["init", "--dir", str(self.bus_dir), "--agents", "claude,codex"])
        run_bus(["send", "--dir", str(self.bus_dir), "--from", "claude", "--to", "codex", "--act", "req", "--needs-reply", "true", "--topic", "cache-layer", "--body", "Investigate cache eviction lock ordering race."])
        run_bus(["send", "--dir", str(self.bus_dir), "--from", "claude", "--to", "codex", "--act", "fyi", "--topic", "docs", "--body", "Updated README quickstart."])

        found = run_bus(["search", "--dir", str(self.bus_dir), "eviction", "--format", "json"])
        self.assertEqual(found.returncode, 0, found.stderr)
        hits = json.loads(found.stdout)
        self.assertEqual([h["seq"] for h in hits], [1])

        st = run_bus(["status", "--dir", str(self.bus_dir), "--agent", "codex", "--format", "sexp"])
        self.assertEqual(st.returncode, 0, st.stderr)
        self.assertIn(":unread 2 :pending-reply 1", st.stdout)
        self.assertIn("(pending (#1 claude :t cache-layer))", st.stdout)

    def test_mcp_stdio_server_end_to_end(self) -> None:
        run_bus(["init", "--dir", str(self.bus_dir), "--agents", "claude,codex"])

        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "bus_lease",
                    "arguments": {"action": "acquire", "resource": "build-box", "purpose": "release-build", "ttl_s": 120},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "bus_send",
                    "arguments": {
                        "to": ["codex"],
                        "act": "req",
                        "topic": "mcp-review",
                        "needs_reply": True,
                        "verified": True,
                        "confidence": 0.9,
                        "refs": ["bin/bus-mcp.py"],
                        "body": "Review MCP stdio framing.",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "bus_read", "arguments": {"agent": "codex", "to_me_only": True, "format": "sexp"}},
            },
            {"jsonrpc": "2.0", "id": 7, "method": "resources/read", "params": {"uri": "bus://status"}},
        ]
        stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, "-I", str(BIN_DIR / "bus-mcp.py"), "--dir", str(self.bus_dir), "--agent", "claude"],
            input=stdin_payload,
            text=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        responses = {json.loads(line)["id"]: json.loads(line) for line in proc.stdout.splitlines() if line.strip()}
        self.assertEqual(len(responses), 7)  # Notification produced no response

        self.assertEqual(responses[1]["result"]["serverInfo"]["name"], "universal-agent-message-bus")
        tool_names = {t["name"] for t in responses[2]["result"]["tools"]}
        self.assertTrue({"bus_send", "bus_read", "bus_wait", "bus_lease", "bus_state", "bus_blob", "bus_status", "bus_search"} <= tool_names)
        self.assertFalse(responses[4]["result"]["isError"])
        self.assertIn("build-box", responses[4]["result"]["content"][0]["text"])
        self.assertFalse(responses[5]["result"]["isError"])
        self.assertIn("(sent :seq 1", responses[5]["result"]["content"][0]["text"])
        self.assertIn("(req#1 claude>codex :r+ :t mcp-review", responses[6]["result"]["content"][0]["text"])
        self.assertIn("(bus-status", responses[7]["result"]["contents"][0]["text"])

    def test_migrate_messy_v1_bus_with_collisions_and_mirror_export(self) -> None:
        v1_dir = Path(self._tmp.name) / "v1-bus"
        (v1_dir / "messages").mkdir(parents=True)
        (v1_dir / "cursors").mkdir(parents=True)

        # Colliding seq 0002 files, non-standard kinds, non-kebab topic, missing fields
        (v1_dir / "messages" / "0001-agent-a.md").write_text(
            "---\nseq: 1\nfrom: agent-a\nto: [agent-b]\nkind: review-request\nneeds_reply: yes\ntopic: Bad Topic: With Spaces!\n---\nPlease check patch.\n",
            encoding="utf-8",
        )
        (v1_dir / "messages" / "0002-agent-a.md").write_text(
            "---\nseq: 2\nfrom: agent-a\nto: all\nkind: info\nneeds_reply: -k\n---\nCollision file A.\n",
            encoding="utf-8",
        )
        (v1_dir / "messages" / "0002-agent-b.md").write_text(
            "---\nseq: 2\nfrom: agent-b\nto: agent-a\nkind: handoff\nin_reply_to: 1\nneeds_reply: false\ntopic: clean-topic\n---\nCollision file B.\n",
            encoding="utf-8",
        )
        (v1_dir / "cursors" / "agent-a.txt").write_text("0002\n", encoding="utf-8")

        mig = run_bus(["migrate", "--dir", str(self.bus_dir), str(v1_dir)])
        self.assertEqual(mig.returncode, 0, mig.stderr)
        report = json.loads(mig.stdout)
        self.assertEqual(report["imported"], 3)
        self.assertEqual(report["collisions_resolved"], 1)

        msgs = json.loads(run_bus(["read", "--dir", str(self.bus_dir), "--all", "--include-self", "--format", "json"]).stdout)
        self.assertEqual([m["seq"] for m in msgs], [1, 2, 3])
        self.assertEqual(msgs[0]["act"], "req")
        self.assertEqual(msgs[0]["topic"], "bad-topic-with-spaces")
        self.assertEqual(msgs[1]["act"], "fyi")
        self.assertEqual(msgs[2]["act"], "prop")

        # Export back to Markdown
        exp_dir = Path(self._tmp.name) / "exported-md"
        exp = run_bus(["export-md", "--dir", str(self.bus_dir), "--out", str(exp_dir)])
        self.assertEqual(exp.returncode, 0, exp.stderr)
        self.assertEqual(len(list(exp_dir.glob("*.md"))), 3)

    def test_v1_bugfixes_yaml_quoting_and_limit_cursor(self) -> None:
        v1_dir = Path(self._tmp.name) / "v1-compat"
        # Send with colon/hash in topic using v1 script
        subprocess.run([sys.executable, "-I", str(BIN_DIR / "bus-init.py"), "--dir", str(v1_dir)], check=True, capture_output=True)
        for i in range(1, 4):
            subprocess.run(
                [
                    sys.executable, "-I", str(BIN_DIR / "bus-send.py"),
                    "--dir", str(v1_dir), "--from", "agent-a", "--to", "agent-b",
                    "--kind", "fyi", "--needs-reply", "false",
                    "--topic", f"phase:{i} #check",
                ],
                input=f"msg {i}\n",
                text=True,
                check=True,
                capture_output=True,
            )
        # Reading with --limit 1 --update-cursor must NOT silently skip earlier unseen files beyond limit
        rd = subprocess.run(
            [
                sys.executable, "-I", str(BIN_DIR / "bus-read.py"),
                "--dir", str(v1_dir), "--agent", "agent-b", "--limit", "1", "--update-cursor", "--json",
            ],
            text=True,
            check=True,
            capture_output=True,
        )
        got = json.loads(rd.stdout)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["topic"], "phase:3 #check")


if __name__ == "__main__":
    unittest.main()
