"""telegram-send.sh and the scripts that use it, against a fake Bot API on localhost and a fake docker. Never real Telegram."""
import getpass
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent.parent
SEND = ROOT / "scripts/telegram-send.sh"
TOKEN = "123456:FAKE-token_for_tests_only_0000000000"
CHAT = "424242"


class Api(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        s = self.server
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        s.requests.append((self.path, dict(urllib.parse.parse_qsl(body, keep_blank_values=True, errors="strict"))))
        time.sleep(s.delay)
        data = json.dumps(s.reply[1], separators=(",", ":")).encode()
        self.send_response(s.reply[0])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.t = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
        self.server.handle_error = lambda *a: None
        self.server.requests, self.server.delay, self.server.reply = [], 0, (200, {"ok": True})
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        (self.t / "bin").mkdir()
        # Every curl and docker call records its arguments; curl then runs for real.
        self.tool("curl", f'#!/bin/sh\necho "curl $*" >>"$FAKE/argv"\nexec {shutil.which("curl")} "$@"\n')
        self.tool("docker", '#!/bin/sh\necho "docker $*" >>"$FAKE/argv"\n'
                            'case "$*" in *playwright-mcp*) cat >/dev/null; echo "CLOSED http://example.invalid/"; exit 0;; esac\n'
                            'cat >>"$FAKE/hermes-body"\nexit ${FAKE_DOCKER_RC:-0}\n')
        self.env = {"PATH": f"{self.t / 'bin'}:{os.environ['PATH']}", "HOME": str(self.t), "FAKE": str(self.t),
                    "BUTLER_IAC_CONFIG": str(self.t / "cfg"), "TELEGRAM_API_BASE": f"http://127.0.0.1:{self.server.server_port}"}
        self.set = {"ALERT_TELEGRAM_BOT_TOKEN": TOKEN, "ALERT_TELEGRAM_CHAT_ID": CHAT}

    def tool(self, name, text):
        p = self.t / "bin" / name
        p.write_text(text)
        p.chmod(0o755)

    def read(self, name):
        p = self.t / name
        return p.read_text(errors="replace") if p.exists() else ""

    def run_script(self, script, *args, stdin="", env=None):
        r = subprocess.run([str(script), *args], input=stdin if isinstance(stdin, bytes) else stdin.encode(),
                           env={**self.env, **(self.set if env is None else env)}, capture_output=True, timeout=60)
        r.stdout, r.stderr = r.stdout.decode(), r.stderr.decode(errors="replace")
        for secret in (TOKEN, CHAT):
            self.assertNotIn(secret, r.stdout + r.stderr, "secret in output")
            self.assertNotIn(secret, self.read("argv"), "secret in process arguments")
        return r

    def send(self, subject="Subject", body="body\n", **kw):
        return self.run_script(SEND, subject, stdin=body, **kw)

    def texts(self):
        return [form["text"] for _, form in self.server.requests]

    def hermes_calls(self):
        return [l for l in self.read("argv").splitlines() if " hermes " in l and " send " in l]


class SendTest(Base):
    def test_success(self):
        body = 'line "one" \\n not a newline \\\nnext & ü 🚨 @file =x %20\n```\ncode\t\r\n```\n'
        r = self.send("🚨 Failed · host", body)
        self.assertEqual(r.returncode, 0, r.stderr)
        path, form = self.server.requests[0]
        self.assertEqual(path, f"/bot{TOKEN}/sendMessage")
        self.assertEqual(form, {"chat_id": CHAT, "text": "🚨 Failed · host\n\n" + body.rstrip("\n")})
        self.assertIn("Telegram Bot API", r.stdout)
        self.assertEqual(self.hermes_calls(), [])

    def test_api_error_falls_back_to_hermes(self):
        self.server.reply = (401, {"ok": False, "description": f"Unauthorized {TOKEN} {CHAT}"})
        r = self.send("S", "B")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("401", r.stderr)
        self.assertIn("Unauthorized", r.stderr)
        self.assertEqual(len(self.hermes_calls()), 1)
        self.assertIn("-s S -f -", self.hermes_calls()[0])
        self.assertEqual(self.read("hermes-body"), "B\n")

    def test_http_200_without_ok_is_an_error(self):
        self.server.reply = (200, {"ok": False})
        self.send()
        self.assertEqual(len(self.hermes_calls()), 1)

    def test_both_paths_failing_is_reported(self):
        self.server.reply = (400, {"ok": False, "description": "Bad Request: chat not found"})
        r = self.send(env={**self.set, "FAKE_DOCKER_RC": "1"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("chat not found", r.stderr)
        self.assertIn("NOT delivered", r.stderr)

    def test_timeout(self):
        self.server.delay = 3
        start = time.monotonic()
        r = self.send(env={**self.set, "TELEGRAM_MAX_TIME": "1"})
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("curl exit 28", r.stderr)
        self.assertEqual(len(self.hermes_calls()), 1)

    def test_unreachable(self):
        r = self.send(env={**self.set, "TELEGRAM_API_BASE": "http://127.0.0.1:1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("curl exit 7", r.stderr)
        self.assertEqual(len(self.hermes_calls()), 1)

    def test_long_text_is_cut_to_4096_characters(self):
        for i, body in enumerate(("x" * 6000, "é" * 6000, '"\\\n' * 2500)):
            r = self.send("S", body, env={**self.set, "LANG": "C", "LC_ALL": "C"})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.texts()[i], ("S\n\n" + body)[:4096])

    def test_half_a_character_is_dropped(self):  # callers cut with `head -c`, which can split one
        r = self.send("S", "ok ".encode() + "🚨".encode()[:2])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.texts(), ["S\n\nok "])

    def test_missing_settings_use_hermes(self):
        for env in ({}, {"ALERT_TELEGRAM_BOT_TOKEN": TOKEN}, {"ALERT_TELEGRAM_CHAT_ID": CHAT}):
            r = self.send(env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("not set", r.stderr)
        self.assertEqual(self.server.requests, [])
        self.assertEqual(len(self.hermes_calls()), 3)

    def test_malformed_settings_are_not_sent(self):
        for bad in ({"ALERT_TELEGRAM_BOT_TOKEN": TOKEN + '"\nurl = "http://127.0.0.1:1'}, {"ALERT_TELEGRAM_BOT_TOKEN": "nonsense"},
                    {"ALERT_TELEGRAM_CHAT_ID": CHAT + " x"}):
            r = self.send(env={**self.set, **bad})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("malformed", r.stderr)
        self.assertEqual(self.server.requests, [])
        self.assertEqual(len(self.hermes_calls()), 3)

    def test_settings_are_read_from_stack_env_without_running_it(self):
        (self.t / "cfg").mkdir()
        (self.t / "cfg/stack.env").write_text(f'X=$(touch {self.t}/ran)\nALERT_TELEGRAM_BOT_TOKEN="{TOKEN}"\n'
                                              f"ALERT_TELEGRAM_CHAT_ID='{CHAT}'")
        r = self.send(env={})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.server.requests[0][1]["chat_id"], CHAT)
        self.assertFalse((self.t / "ran").exists())


class CallerTest(Base):
    def check(self, r, *expected):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.texts()), 1, r.stdout + r.stderr)
        for e in expected:
            self.assertIn(e, self.texts()[0])
        self.assertEqual(self.hermes_calls(), [])

    def test_gitops_failure_and_throttle(self):
        env = {**self.set, "GITOPS_NOTIFY_LOG": "boom " + "a" * 40, "GITOPS_NOTIFY_STATE": str(self.t / "state")}
        script = ROOT / "scripts/gitops-pull-notify.sh"
        self.check(self.run_script(script, env=env), "GitOps deploy FAILED", "boom [redacted]")
        self.check(self.run_script(script, env=env), "boom")  # throttled: still one request

    def test_gitops_failed_send_keeps_no_state_and_does_not_fail_the_deploy(self):
        self.server.reply = (500, {"ok": False})
        summary = self.t / "summary"
        summary.write_text("Repo: abc")
        for args in ((), ("success", str(summary))):
            r = self.run_script(ROOT / "scripts/gitops-pull-notify.sh", *args, env={
                **self.set, "FAKE_DOCKER_RC": "1", "GITOPS_NOTIFY_LOG": "boom", "GITOPS_NOTIFY_STATE": str(self.t / "state")})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("NOT delivered", r.stderr)
        self.assertFalse((self.t / "state").exists())

    def test_backup(self):
        self.check(self.run_script(ROOT / "scripts/backup-notify.sh", env={**self.set, "BACKUP_NOTIFY_LOG": "disk full"}),
                   "[backup FAILED]", "disk full")

    def test_resource_alert(self):
        env = {**self.set, "RESOURCE_ALERT_PCT": "0", "RESOURCE_ALERT_STATE": str(self.t / "res")}
        r = self.run_script(ROOT / "scripts/resource-alert.sh", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.texts()), 2)
        self.assertIn("Disk", self.texts()[0])
        self.assertEqual(self.hermes_calls(), [])

    def test_browser_watchdog(self):
        self.check(self.run_script(ROOT / "scripts/browser-watchdog.sh"), "Hung browser tab closed", "CLOSED http://example.invalid/")

    def test_task_reminder(self):
        r = self.run_script(ROOT / "scripts/task-reminder.sh")
        self.check(r)
        self.assertEqual(self.texts()[0], "Task checkout: mark GoTo tasks you worked on today, then add any missing tasks."
                                          "\n\nhttps://butler.williamwibowo.com/tasks?context=goto")

    def test_task_reminder_timer_is_17_00_jakarta(self):
        timer = (ROOT / "systemd/task-reminder.timer").read_text()
        self.assertRegex(timer, r"(?m)^OnCalendar=\*-\*-\* 17:00:00 Asia/Jakarta$")

    def test_settings_reach_stack_env(self):
        runtime, stack = self.t / "runtime.env", self.t / "stack.env"
        runtime.write_text(f'ALERT_TELEGRAM_BOT_TOKEN="{TOKEN}"\nALERT_TELEGRAM_CHAT_ID="{CHAT}"\n')
        r = self.run_script(ROOT / "scripts/stack-env.sh", env={
            "RUNTIME_ENV": str(runtime), "STACK_ENV": str(stack), "STACK_OWNER": getpass.getuser(),
            "WIKI_DIR": "/w", "BUTLER_DIR": "/b"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ALERT_TELEGRAM_BOT_TOKEN=", stack.read_text())
        self.assertIn("ALERT_TELEGRAM_CHAT_ID=", stack.read_text())
        example = (ROOT / ".env.example").read_text()
        self.assertRegex(example, r"(?m)^ALERT_TELEGRAM_BOT_TOKEN=$")
        self.assertRegex(example, r"(?m)^ALERT_TELEGRAM_CHAT_ID=$")

    def stack_env(self, runtime_lines):
        runtime, stack = self.t / "runtime.env", self.t / "stack.env"
        runtime.write_text("".join(line + "\n" for line in runtime_lines))
        r = self.run_script(ROOT / "scripts/stack-env.sh", env={
            "RUNTIME_ENV": str(runtime), "STACK_ENV": str(stack), "STACK_OWNER": getpass.getuser(),
            "WIKI_DIR": "/w", "BUTLER_DIR": "/b"})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r, stack.read_text().splitlines()

    def test_well_formed_settings_are_kept(self):
        for quote in ('"', "'", ""):
            lines = [f"ALERT_TELEGRAM_BOT_TOKEN={quote}{TOKEN}{quote}", f"ALERT_TELEGRAM_CHAT_ID={quote}-100{CHAT}{quote}"]
            r, stack = self.stack_env(lines)
            self.assertEqual([l for l in stack if l.startswith("ALERT_")], lines)
            self.assertNotIn("left out", r.stderr)

    def test_a_setting_that_would_break_compose_is_left_out(self):
        for bad in (f'""{TOKEN}""', f'"\\"{TOKEN}\\""', f"'\"{TOKEN}\"'", f'"{TOKEN} "', f'"{TOKEN}', f'"${TOKEN}"'):
            r, stack = self.stack_env([f"ALERT_TELEGRAM_BOT_TOKEN={bad}", f'ALERT_TELEGRAM_CHAT_ID="{CHAT}"', 'API_SERVER_KEY="k"'])
            self.assertEqual([l for l in stack if l.startswith(("ALERT_", "API_"))],
                             [f'ALERT_TELEGRAM_CHAT_ID="{CHAT}"', 'API_SERVER_KEY="k"'], bad)
            self.assertIn("ALERT_TELEGRAM_BOT_TOKEN left out", r.stderr)
            self.assertNotIn("ALERT_TELEGRAM_CHAT_ID left out", r.stderr)


if __name__ == "__main__":
    unittest.main()
