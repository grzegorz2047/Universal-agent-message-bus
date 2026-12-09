"""Automated tests for Universal Agent Message Bus."""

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


def run_py(script: str, args: list[str], *, stdin: str | None = None, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("AGENT_BUS_DIR", None)
    env.pop("BUS_FROM", None)
    env.pop("BUS_TO", None)
    env.pop("BUS_PEERS", None)
    env.pop("AGENT_BUS_REDACT_CONFIG", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-I", str(BIN_DIR / script), *args],
        input=stdin,
        text=True,
        capture_output=True,
        env=env,
        timeout=30,
    )


class TestUniversalAgentBus(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.bus_dir = Path(self._tmp.name) / "bus"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_init_creates_layout_protocol_and_cursors(self) -> None:
        res = run_py("bus-init.py", ["--dir", str(self.bus_dir), "--agents", "claude,antigravity"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((self.bus_dir / "messages").is_dir())
        self.assertTrue((self.bus_dir / "cursors").is_dir())
        self.assertTrue((self.bus_dir / "locks").is_dir())
        self.assertTrue((self.bus_dir / "PROTOCOL.md").is_file())
        self.assertEqual((self.bus_dir / "cursors" / "claude.txt").read_text(encoding="utf-8").strip(), "0000")
        self.assertEqual((self.bus_dir / "cursors" / "antigravity.txt").read_text(encoding="utf-8").strip(), "0000")

    def test_send_named_and_positional_and_reject_empty(self) -> None:
        run_py("bus-init.py", ["--dir", str(self.bus_dir)])

        # Empty body must fail cleanly without leaving stray files.
        empty = run_py(
            "bus-send.py",
            ["--dir", str(self.bus_dir), "--from", "agent-a", "--to", "agent-b", "--kind", "question", "--needs-reply", "true", "--topic", "empty-test"],
            stdin="   \n\t ",
        )
        self.assertNotEqual(empty.returncode, 0)
        self.assertEqual(list((self.bus_dir / "messages").iterdir()), [])

        # Named flags
        r1 = run_py(
            "bus-send.py",
            [
                "--dir", str(self.bus_dir),
                "--from", "agent-a",
                "--to", "agent-b,agent-c",
                "--kind", "question",
                "--in-reply-to", "-",
                "--needs-reply", "true",
                "--topic", "lock-check",
                "--refs", "src/a.py,abc123",
            ],
            stdin="First message body\nLine 2\n",
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout.strip(), "1")

        # Compact positional + env vars + BUS_PEERS auto-addressing
        r2 = run_py(
            "bus-send.py",
            ["answer", "1", "no", "lock-check", "1,src/a.py"],
            stdin="Looks good.\n",
            env_extra={
                "AGENT_BUS_DIR": str(self.bus_dir),
                "BUS_FROM": "agent-b",
                "BUS_PEERS": "agent-a,agent-b,agent-c",
            },
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout.strip(), "2")

        # Inspect parsed messages via bus-read --all --json
        rd = run_py("bus-read.py", ["--dir", str(self.bus_dir), "--all", "--json"])
        self.assertEqual(rd.returncode, 0, rd.stderr)
        msgs = json.loads(rd.stdout)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["seq"], 1)
        self.assertEqual(msgs[0]["from"], "agent-a")
        self.assertEqual(msgs[0]["to"], ["agent-b", "agent-c"])
        self.assertTrue(msgs[0]["needs_reply"])
        self.assertEqual(msgs[1]["seq"], 2)
        self.assertEqual(msgs[1]["from"], "agent-b")
        self.assertEqual(msgs[1]["to"], ["agent-a", "agent-c"])
        self.assertFalse(msgs[1]["needs_reply"])

    def test_concurrent_senders_produce_unique_monotonic_seqs(self) -> None:
        run_py("bus-init.py", ["--dir", str(self.bus_dir)])
        workers = 10

        def post(i: int) -> int:
            res = run_py(
                "bus-send.py",
                [
                    "--dir", str(self.bus_dir),
                    "--from", f"worker-{i}",
                    "--to", "all",
                    "--kind", "status",
                    "--needs-reply", "false",
                    "--topic", f"parallel-{i}",
                ],
                stdin=f"payload from worker {i}\n",
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            return int(res.stdout.strip())

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            seqs = sorted(pool.map(post, range(workers)))

        self.assertEqual(seqs, list(range(1, workers + 1)))
        files = sorted(p.name for p in (self.bus_dir / "messages").iterdir())
        self.assertEqual(len(files), workers)
        self.assertFalse(any(f.startswith(".") for f in files))

    def test_read_cursors_and_to_me_filtering(self) -> None:
        run_py("bus-init.py", ["--dir", str(self.bus_dir)])
        run_py("bus-send.py", ["--dir", str(self.bus_dir), "--from", "agent-a", "--to", "agent-b", "--kind", "fyi", "--needs-reply", "false", "--topic", "for-b"], stdin="hello b")
        run_py("bus-send.py", ["--dir", str(self.bus_dir), "--from", "agent-a", "--to", "agent-c", "--kind", "fyi", "--needs-reply", "false", "--topic", "for-c"], stdin="hello c")
        run_py("bus-send.py", ["--dir", str(self.bus_dir), "--from", "agent-b", "--to", "all", "--kind", "status", "--needs-reply", "false", "--topic", "from-b"], stdin="broadcast from b")

        # agent-b reads only messages addressed to b (or all), excluding self, and updates cursor
        r = run_py("bus-read.py", ["--dir", str(self.bus_dir), "--agent", "agent-b", "--to-me-only", "--update-cursor", "--json"])
        self.assertEqual(r.returncode, 0, r.stderr)
        msgs = json.loads(r.stdout)
        self.assertEqual([m["seq"] for m in msgs], [1])

        # Second read sees nothing new
        r2 = run_py("bus-read.py", ["--dir", str(self.bus_dir), "--agent", "agent-b", "--to-me-only", "--json"])
        self.assertEqual(json.loads(r2.stdout), [])

        # New broadcast from agent-c wakes agent-b
        run_py("bus-send.py", ["--dir", str(self.bus_dir), "--from", "agent-c", "--to", "all", "--kind", "question", "--needs-reply", "true", "--topic", "for-all"], stdin="ping all")
        r3 = run_py("bus-read.py", ["--dir", str(self.bus_dir), "--agent", "agent-b", "--to-me-only", "--update-cursor", "--json"])
        self.assertEqual([m["seq"] for m in json.loads(r3.stdout)], [4])

    def test_redaction_filter_and_send_integration(self) -> None:
        run_py("bus-init.py", ["--dir", str(self.bus_dir)])
        cfg = self.bus_dir / ".redactions.json"
        cfg.write_text((REPO_ROOT / "examples" / "redactions.example.json").read_text(encoding="utf-8"), encoding="utf-8")

        raw = "Token sk-1234567890ABCDEFGHIJKL on SECRET-PROJECT-CODENAME in C:\\Users\\alice\\repo\n"
        res = run_py(
            "bus-send.py",
            [
                "--dir", str(self.bus_dir),
                "--from", "agent-a",
                "--to", "agent-b",
                "--kind", "fyi",
                "--needs-reply", "false",
                "--topic", "secret-project-codename-status",
                "--redact",
            ],
            stdin=raw,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        published = (self.bus_dir / "messages" / "0001-agent-a.md").read_text(encoding="utf-8")
        self.assertNotIn("sk-1234567890ABCDEFGHIJKL", published)
        self.assertNotIn("alice", published)
        self.assertNotIn("secret-project-codename", published.lower())
        self.assertIn("[REDACTED_API_KEY]", published)
        self.assertIn("Project A", published)
        self.assertIn("C:\\Users\\<USER>\\repo", published)

    def test_wait_wakes_on_peer_message_and_times_out_when_idle(self) -> None:
        run_py("bus-init.py", ["--dir", str(self.bus_dir)])

        # Immediate timeout when nothing arrives
        t_out = run_py(
            "bus-wait.py",
            ["--dir", str(self.bus_dir), "--agent", "agent-a", "--since", "0", "--interval", "0.05", "--timeout", "0.2"],
        )
        self.assertEqual(t_out.returncode, 124)

        # Wake up when peer posts after 0.2 s
        def delayed_post() -> None:
            time.sleep(0.2)
            # Own message should be ignored
            run_py("bus-send.py", ["--dir", str(self.bus_dir), "--from", "agent-a", "--to", "agent-b", "--kind", "fyi", "--needs-reply", "false", "--topic", "self"], stdin="self")
            time.sleep(0.1)
            run_py("bus-send.py", ["--dir", str(self.bus_dir), "--from", "agent-b", "--to", "agent-a", "--kind", "answer", "--in-reply-to", "1", "--needs-reply", "false", "--topic", "wake-up"], stdin="peer reply")

        t = threading.Thread(target=delayed_post)
        t.start()
        try:
            w = run_py(
                "bus-wait.py",
                [
                    "--dir", str(self.bus_dir),
                    "--agent", "agent-a",
                    "--since", "0",
                    "--interval", "0.05",
                    "--timeout", "5.0",
                    "--update-cursor",
                ],
            )
        finally:
            t.join()

        self.assertEqual(w.returncode, 0, w.stderr)
        self.assertIn("0002-agent-b.md", w.stdout)
        self.assertIn("topic: wake-up", w.stdout)


if __name__ == "__main__":
    unittest.main()
