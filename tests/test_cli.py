"""Checks of the command line against a fake agent, in a throwaway git repository. Run: python -m unittest discover tests"""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"
FAKE = f"{sys.executable} {HERE / 'fake_agent.py'} {{request}}"

CONFIG = f"""
log_dir = "results/agents"
[limits]
max_running = 3
max_running_per_chat = 2
tokens_per_day = 0
[roles.helper]
command = "{FAKE}"
copy = "none"
max_running = 4
[roles.builder]
command = "{FAKE}"
instructions = "docs/roles/builder.md"
copy = "branch"
[roles.reviewer]
command = "{FAKE}"
copy = "snapshot"
save = "docs/reviews"
max_tokens = 500
[roles.longreader]
command = "{sys.executable} {HERE / 'fake_agent.py'} --file {{request_file}}"
[roles.talker]
command = "{FAKE}"
max_output_kb = 50
"""


class Received(http.server.BaseHTTPRequestHandler):
    got = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Received.got.append({**body, "_token": self.headers.get("X-Nudge-Token")})
        self.send_response(200); self.end_headers(); self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.com"); self.git("config", "user.name", "Test")
        (self.root / "agents.toml").write_text(CONFIG)
        (self.root / ".gitignore").write_text("results/\n.env\n")
        (self.root / "README.md").write_text("test\n")
        self.git("add", "-A"); self.git("commit", "-q", "-m", "Start")
        Received.got = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Received)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        (self.root / ".env").write_text(f"NOTIFY_URL=http://127.0.0.1:{self.server.server_address[1]}/nudge\nNOTIFY_TOKEN=s3cret\n")

    def tearDown(self):
        self.run_cli("stop")
        self.server.shutdown(); self.server.server_close()
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True).stdout.strip()

    def run_cli(self, *args, text=None, env=None, cwd=None):
        e = {k: v for k, v in os.environ.items() if k not in ("AGENT_SESSION_ID", "AGYS_ROLE", "AGYS_CHAT", "AGYS_CALL")}
        e.update({"PYTHONPATH": str(SRC), **(env or {})})
        return subprocess.run([sys.executable, "-m", "agys", *args], cwd=cwd or self.root, input=text, capture_output=True, text=True, env=e)

    def call(self, role, text, *args, env=None):
        return self.run_cli("call", role, "-", *args, text=text, env=env)

    def records(self):
        f = self.root / "results/agents/calls.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def ends(self):
        return [r for r in self.records() if r["event"] == "end"]

    def wait_ends(self, n, seconds=20):
        for _ in range(seconds * 10):
            if len(self.ends()) >= n and len(Received.got) >= n:
                return
            time.sleep(0.1)
        self.fail(f"only {len(self.ends())} calls ended and {len(Received.got)} messages arrived: {self.records()}")


class Calls(Base):
    def test_call_records_the_chat_goose_names(self):
        r = self.call("helper", "say hello", env={"AGENT_SESSION_ID": "chat_7"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("done role=helper chat=chat_7 cwd=proj", r.stdout)
        self.assertIn("chat: chat_7", r.stdout)
        start, end = self.records()
        self.assertEqual((start["chat"], end["chat"], end["tokens"], end["cost"], end["model"]), ("chat_7", "chat_7", 1000, 0.5, "fake-1"))
        self.assertEqual(start["pid"] > 0 and start["transcript"].startswith("results/agents/"), True)
        self.assertEqual(Received.got, [])  # no message for a call that was waited for

    def test_named_chat_wins_and_none_is_recorded_as_unknown(self):
        self.call("helper", "a", "--chat", "named", env={"AGENT_SESSION_ID": "chat_7", "AGYS_CHAT": "from_env"})
        self.call("helper", "b", "--kind", "second", env={"AGENT_SESSION_ID": "chat_7", "AGYS_CHAT": "from_env"})
        r = self.call("helper", "c", "--kind", "third")
        self.assertEqual([e["chat"] for e in self.ends()], ["named", "from_env", None])
        self.assertIn("chat: not known", r.stdout)

    def test_an_agent_cannot_start_agents(self):
        r = self.call("helper", "x", env={"AGYS_ROLE": "builder"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot start agents", r.stderr)
        self.assertEqual(self.records(), [])

    def test_unknown_role_and_missing_config(self):
        self.assertEqual(self.call("nobody", "x").returncode, 2)
        with tempfile.TemporaryDirectory() as d:
            r = self.run_cli("status", cwd=d)
            self.assertEqual(r.returncode, 2)
            self.assertIn("agys init", r.stderr)

    def test_request_names_the_role_file(self):
        self.call("builder", "say hello")
        log = next((self.root / "results/agents").glob("*-builder-task.md")).read_text()
        self.assertIn("You are the builder of this repository. Read docs/roles/builder.md first", log)
        self.assertEqual(self.records()[0]["request"], "say hello")


class Copies(Base):
    def test_clean_work_on_a_branch_is_landed(self):
        r = self.call("builder", "commit")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("landed in the main folder", r.stdout)
        self.assertEqual(len(list(self.root.glob("made-*.txt"))), 1)
        self.assertIn("Add work of the fake agent", self.git("log", "--format=%s", "-1"))
        self.assertEqual(list((self.root / "results/agents/copies").iterdir()), [])
        self.assertEqual(self.git("branch", "--list", "call/*"), "")
        self.assertEqual(len(self.ends()[0]["commits"]), 1)

    def test_unclean_work_is_kept_and_can_be_discarded(self):
        r = self.call("builder", "commit dirty")
        self.assertEqual(r.returncode, 3)
        self.assertIn("NOT LANDED", r.stdout)
        self.assertEqual(list(self.root.glob("made-*.txt")), [])
        call_id = self.ends()[0]["id"]
        self.assertTrue((self.root / "results/agents/copies" / call_id).is_dir())
        self.assertIn(call_id, self.run_cli("status").stdout)
        self.assertEqual(self.run_cli("discard", call_id).returncode, 0)
        self.assertFalse((self.root / "results/agents/copies" / call_id).exists())
        self.assertEqual(self.git("branch", "--list", "call/*"), "")

    def test_failed_agent_is_not_landed(self):
        r = self.call("builder", "commit fail")
        self.assertEqual(r.returncode, 3)
        self.assertIn("FAILED (exit code 1)", r.stdout)
        self.assertEqual(list(self.root.glob("made-*.txt")), [])

    def test_snapshot_is_removed_and_the_answer_saved(self):
        r = self.call("reviewer", "look", "--kind", "review")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        call_id = self.ends()[0]["id"]
        self.assertIn(f"cwd={call_id}", r.stdout)
        self.assertEqual(list((self.root / "results/agents/copies").iterdir()), [])
        saved = list((self.root / "docs/reviews").glob("*-reviewer-review.md"))
        self.assertEqual(len(saved), 1)
        self.assertIn("done role=reviewer", saved[0].read_text())
        self.assertIn("OVER THE LIMIT of the role: 1,000 tokens, limit 500", r.stdout)


class Background(Base):
    def test_detached_call_tells_its_chat(self):
        t0 = time.time()
        r = self.call("helper", "sleep 2", "--detach", env={"AGENT_SESSION_ID": "chat_A"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertLess(time.time() - t0, 1.5)
        self.assertIn("Started in the background", r.stdout)
        running = self.run_cli("status", env={"AGENT_SESSION_ID": "chat_A"}).stdout
        self.assertIn("THIS CHAT", running)
        self.assertIn("is still running", self.run_cli("result").stdout)
        self.wait_ends(1)
        m = Received.got[0]
        self.assertEqual((m["sessionId"], m["role"], m["agentsRunning"], m["_token"], m["dir"]), ("chat_A", "helper", 0, "s3cret", str(self.root)))
        self.assertEqual(m["callId"], self.ends()[0]["id"])
        self.assertIn("has ended: finished", m["text"])
        out = self.run_cli("result").stdout
        self.assertIn("recorded by agys", out)
        self.assertIn("message to the chat: sent", out)

    def test_message_says_how_many_of_the_chat_still_run(self):
        self.call("helper", "sleep 4", "--detach", "--kind", "long", "--chat", "chat_A")
        self.call("helper", "sleep 1", "--detach", "--kind", "short", "--chat", "chat_A")
        self.call("helper", "sleep 6", "--detach", "--kind", "other", "--chat", "chat_B")
        self.wait_ends(3)
        by_kind = {m["callId"].rsplit("-", 1)[1]: (m["sessionId"], m["agentsRunning"]) for m in Received.got}
        self.assertEqual(by_kind, {"short": ("chat_A", 1), "long": ("chat_A", 0), "other": ("chat_B", 0)})

    def test_stop(self):
        self.call("helper", "sleep 30", "--detach", "--chat", "chat_A")
        time.sleep(1)
        call_id = [r for r in self.records() if r["event"] == "start"][0]["id"]
        self.assertIn("stopped", self.run_cli("stop", call_id).stdout)
        self.wait_ends(1)
        self.assertTrue(self.ends()[0]["stopped"])
        self.assertIn("STOPPED ON REQUEST", Received.got[0]["text"])

    def test_stop_from_another_list_of_processes(self):
        """A chat behind a wall of its own: the number in the record means another process there, which must be left alone."""
        self.call("helper", "sleep 30", "--detach", "--chat", "chat_A")
        file = self.root / "results/agents/calls.jsonl"
        start = [r for r in self.records() if r["event"] == "start"][0]
        self.assertTrue(start["space"])
        other = subprocess.Popen(["sleep", "30"]); self.addCleanup(other.wait); self.addCleanup(other.kill)
        file.write_text(json.dumps({**start, "space": "pid:[1]", "pid": other.pid, "agent_pid": other.pid}) + "\n")
        self.assertIn(start["id"], self.run_cli("status").stdout)
        self.assertIn("stopped", self.run_cli("stop", start["id"]).stdout)
        self.assertTrue(self.ends()[0]["stopped"]); self.assertIsNone(other.poll())
        self.assertEqual(list(file.parent.glob("*.lock")) + list(file.parent.glob("*.stop")), [])


class Limits(Base):
    def test_one_per_role(self):
        self.call("builder", "sleep 3", "--detach")
        time.sleep(1)
        r = self.call("builder", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("only 1 builder may run at a time", r.stderr)

    def test_per_chat_and_per_project(self):
        for kind in ("a", "b"):
            self.call("helper", "sleep 8", "--detach", "--kind", kind, "--chat", "chat_A")
        time.sleep(1)
        r = self.call("helper", "x", "--chat", "chat_A")
        self.assertEqual(r.returncode, 2)
        self.assertIn("a chat may have only 2", r.stderr)
        self.assertEqual(self.call("helper", "sleep 8", "--detach", "--kind", "c", "--chat", "chat_B").returncode, 0)
        time.sleep(1)
        r = self.call("helper", "x", "--chat", "chat_C")
        self.assertEqual(r.returncode, 2)
        self.assertIn("only 3 may run at a time in this project", r.stderr)
        self.wait_ends(3)

    def test_tokens_per_day(self):
        (self.root / "agents.toml").write_text(CONFIG.replace("tokens_per_day = 0", "tokens_per_day = 2500"))
        self.assertEqual(self.call("helper", "tokens 2000").returncode, 0)
        self.assertEqual(self.call("helper", "tokens 2000", "--kind", "b").returncode, 0)
        r = self.call("helper", "x", "--kind", "c")
        self.assertEqual(r.returncode, 2)
        self.assertIn("used 4,000 tokens, and the limit for a day is 2,500", r.stderr)
        self.assertIn("4,000 tokens of 2,500", self.run_cli("status").stdout)

    def test_output_limit_stops_a_runaway_agent(self):
        t0 = time.time()
        r = self.call("talker", "flood 3000 sleep 30")
        self.assertEqual(r.returncode, 3)
        self.assertLess(time.time() - t0, 15)
        self.assertIn("STOPPED AT THE OUTPUT LIMIT", r.stdout)
        self.assertTrue(self.ends()[0]["over_output"])


class Fixes(Base):
    def test_tool_results_do_not_count_as_output_but_model_text_does(self):
        r = self.call("talker", "toolnoise 400")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.call("talker", "babble 400 sleep 30", "--kind", "b")
        self.assertEqual(r.returncode, 3)
        self.assertIn("STOPPED AT THE OUTPUT LIMIT", r.stdout)

    def test_background_calls_started_in_a_row_respect_the_limit(self):
        first = self.call("builder", "sleep 3", "--detach", "--chat", "chat_A")
        second = self.call("builder", "sleep 3", "--detach", "--chat", "chat_A")   # at once, no pause
        self.assertEqual((first.returncode, second.returncode), (0, 2), second.stdout + second.stderr)
        self.assertIn("only 1 builder may run at a time", second.stderr)
        self.wait_ends(1)
        time.sleep(1)
        self.assertEqual(len(Received.got), 1)   # the refused call sent no message of its own
        self.assertEqual(len([r for r in self.records() if r["event"] == "start"]), 1)   # the second never got that far


class LongRequests(Base):
    def test_a_request_too_long_for_a_command_line_goes_through_a_file(self):
        text = "count " + "word " * 60000   # about 300 kB
        r = self.call("longreader", text)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("words=60001", r.stdout)


class Setup(unittest.TestCase):
    def run_in(self, d, *a):
        env = {**os.environ, "PYTHONPATH": str(SRC), "WORKER_CMD": FAKE, "BUILDER_CMD": FAKE, "REVIEWER_CMD": FAKE}
        return subprocess.run([sys.executable, "-m", "agys", *a], cwd=d, capture_output=True, text=True, env=env)

    def test_init_names_no_particular_roles(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_in(d, "init")
            self.assertIn("Written: agents.toml", r.stdout)
            self.assertFalse((Path(d) / "docs").exists())
            self.assertIn("Nothing written", self.run_in(d, "init").stdout)
            roles = self.run_in(d, "roles").stdout
            self.assertIn("worker: copy none", roles)
            self.assertNotIn("builder", roles + (Path(d) / "agents.toml").read_text())
            r = self.run_in(d, "ping")  # works in a folder that is not a git repository
            self.assertEqual((r.returncode, r.stdout.count(": ok")), (0, 1), r.stdout + r.stderr)

    def test_init_with_a_preset(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_in(d, "init", "--preset", "nothing").returncode, 2)
            self.run_in(d, "init", "--preset", "code")
            self.assertTrue((Path(d) / "docs/roles/orchestrator.md").is_file())
            self.assertIn("builder: copy branch", self.run_in(d, "roles").stdout)
            r = self.run_in(d, "ping")
            self.assertEqual((r.returncode, r.stdout.count(": ok")), (0, 2), r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
