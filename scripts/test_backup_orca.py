#!/usr/bin/env python3
"""The Orca part of scripts/backup.sh (backup-orca.sh) and restore-orca.sh. Same set-up as test_backup.py: made-up data only."""
import datetime, hashlib, json, os, pathlib, re, shutil, signal, sqlite3, subprocess, tempfile, threading, time, unittest

from test_backup import Base, SCRIPTS, files, write

CHAT = "0a0a0a0a-1111-4222-8333-444444444444"
SECRET = "made-up-sign-in"  # must never reach a repository
LAUNCH = "made-up-launch-token"
BOT, OTHER = ".orca/bots/tester", ".orca/bots/helper"
CONFIG, PROJECTS = ".config/orca", ".claude/projects"
SAVED = {
    f"{BOT}/SOUL.md": "made-up soul\n", f"{BOT}/MEMORY.md": "made-up memory\n", f"{BOT}/AGENTS.md": "a\n", f"{BOT}/CLAUDE.md": "@AGENTS.md\n",
    f"{BOT}/bot.json": '{"id": "made-up"}', f"{BOT}/memory/tea.md": "likes tea\n", f"{BOT}/memory/journal/day.md": "a day\n",
    f"{BOT}/skills/brew/SKILL.md": "brew\n", f"{BOT}/skills/brew/brew.sh": "echo brew\n", f"{BOT}/import/old.md": "old\n",
    f"{OTHER}/MEMORY.md": "another bot\n",
    f"{PROJECTS}/-made-up-token-link/{CHAT}.jsonl": '{"chat": "one"}\n',  # a word like token in a folder name is no secret
    f"{PROJECTS}/-made-up-token-link/{CHAT}/tool-results/out.txt": "result\n",
    f"{PROJECTS}/-made-up-token-link/{CHAT}/subagents/agent-a1.jsonl": '{"chat": "sub"}\n',
    f"{PROJECTS}/-made-up-token-link/{CHAT}/subagents/agent-a1.meta.json": "{}",
    f"{PROJECTS}/-made-up/memory/MEMORY.md": "made-up\n",
    f"{CONFIG}/agent-session-attachments/{CHAT}/picture.png": "png\n", f"{CONFIG}/bot-memory-history/{CHAT}.json": "{}",
}
# Planted sign-ins: files Orca, Claude and Codex really have beside what is saved, and the same kinds inside the saved folders.
SECRETS = [
    f"{CONFIG}/agent-session-authority.key", f"{CONFIG}/orca-e2ee-keypair.json", f"{CONFIG}/orca-devices.json",
    f"{CONFIG}/orca-secret-protection.json", f"{CONFIG}/orca-runtime.json", f"{CONFIG}/daemon/daemon-v1.token", f"{CONFIG}/agent-hooks/endpoint.env",
    f"{CONFIG}/codex-runtime-home/home/auth.json", f"{CONFIG}/later.sqlite",
    ".orca/orcad-secret-store-0a0a.json", ".orca/composio-pending-cleanup.json", ".claude/.credentials.json", ".claude.json", ".claude/settings.json",
    ".codex/auth.json", f"{BOT}/.env", f"{BOT}/skills/brew/.env.local", f"{BOT}/skills/brew/auth.json", f"{BOT}/memory/Server.KEY",
    f"{BOT}/memory/id_ed25519", f"{BOT}/.claude/.credentials.json", f"{BOT}/.claude/settings.local.json", f"{BOT}/.agents/hook-secret",
    f"{BOT}/later-kind", ".orca/bots/loose-file", f"{PROJECTS}/loose-file", f"{PROJECTS}/-loose.json", f"{PROJECTS}/-made-up/{CHAT}/subagents/agent-a1.txt",
    f"{CONFIG}/agent-session-attachments/loose.png", f"{CONFIG}/agent-session-attachments/other/picture.png", f"{CONFIG}/agent-session-attachments/{CHAT}/later.kind",
    *(f"{BOT}/skills/brew/{n}" for n in ("prod.env", "endpoint.env", "endpoint.curl", ".netrc", ".npmrc", ".git-credentials", "credentials", "token.json", "cookies.txt")), f"{PROJECTS}/-made-up/.credentials.json", f"{PROJECTS}/-made-up/later.json", f"{PROJECTS}/-made-up/{CHAT}/later/x.txt",
    f"{PROJECTS}/-made-up/{CHAT}/tool-results/server.pem", f"{PROJECTS}/-made-up/{CHAT}/subagents/model-calls/calls.jsonl.record",
    f"{PROJECTS}/-made-up/memory/hook.token", f"{CONFIG}/bot-memory-history/orca-devices.json.bak",
    f"{CONFIG}/agent-session-attachments/{CHAT}/orca-devices.json", f"{CONFIG}/agent-session-attachments/{CHAT}/orca-e2ee-keypair.json",
]
BULK = [f"{CONFIG}/chat-scratch/x/big.md", f"{CONFIG}/agent-runtimes/claude/claude", f"{CONFIG}/logs/orca.log", ".claude/cache/x", ".claude/file-history/x"]
STATE = f"{CONFIG}/profiles/local-default/profile-state.db"
RECORDS = {  # Orca's own list of bots and what belongs to them; the keys are Orca's, the values made up
    "bots": [{"id": "bot-1", "name": "Tester", "hostId": "local", "folder": "tester", "folderWorkspaceId": "fw-1", "agent": "claude", "avatar": None,
              "paused": False, "launch": {"model": "made-up", "options": {"effort": "high"}}, "members": [], "chatSessionId": CHAT,
              "notifications": {"needsPermission": True, "taskComplete": True, "couldNotFinish": True},
              "slack": None, "linear": None, "github": None, "createdAt": 1, "updatedAt": 1}],
    "folderWorkspaces": [{"id": "fw-1", "projectGroupId": "pg-1", "name": "Tester", "folderPath": "/made/up", "connectionId": None, "createdAt": 1, "updatedAt": 1}],
    "projectGroups": [{"id": "pg-1", "name": "Group", "parentPath": None, "createdAt": 1, "updatedAt": 1}],
    "automations": [{"id": "au-1", "name": "Brew", "prompt": "brew tea", "enabled": False, "bot": {"botId": "bot-1"}, "createdAt": 1, "updatedAt": 1}],
    "projects": [{"id": "pr-1", "displayName": "tea", "sourceRepoIds": ["re-1"], "gitRemoteIdentity": {"remoteUrl": "git@example.invalid:tea.git"}}],
    "repos": [{"id": "re-1", "path": "/made/up/tea", "displayName": "tea"}],
}
DATABASES = ("bot-items.sqlite", "bot-work.sqlite", "orchestration.db", "agent-session-domain.db")


class OrcaBase(Base):
    def setUp(self):
        super().setUp()
        for name, text in SAVED.items():
            write(self.home / name, text)
        for name in SECRETS:
            write(self.home / name, SECRET)
        for name in BULK:
            write(self.home / name, "bulk-not-wanted")
        for kind in (".agents", ".claude"):
            (self.home / BOT / kind).mkdir(exist_ok=True)
            (self.home / BOT / kind / "skills").symlink_to(self.home / BOT / "skills")
        self.orca = self.home / CONFIG
        poisoned = json.loads(json.dumps(RECORDS))
        poisoned["bots"][0].update(slack={"appId": "a", "botToken": SECRET}, laterKind={"x": SECRET})
        poisoned["bots"][0]["launch"]["apiKey"] = SECRET
        poisoned["projects"][0]["gitRemoteIdentity"]["pushUrl"] = f"https://me:{SECRET}@example.invalid/tea.git?token={SECRET}"
        poisoned["repos"][0]["env"] = {"A": SECRET}
        for key in ("apiKeys", "tokens", "Authorization", "webhookUrl", "env", "headers"):
            poisoned["automations"][0]["bot"][key] = {"x": SECRET}
        poisoned["automations"][0]["precheck"] = {"command": " ".join((
            "check --all --max-tokens 500", f"--api-key {SECRET}", f"--auth-token={SECRET}", f"--password '{SECRET} {SECRET}'", f"TEA_API_KEY={SECRET}",
            f'-H "Authorization: Bearer {SECRET}"', f"https://hooks.example.invalid/services/T0/{SECRET}", f"https://example.invalid/api/webhooks/1/{SECRET}",
            f"https://files.example.invalid/a?x=1&sig={SECRET}", f"https://files.example.invalid/b?X-Amz-Signature={SECRET}&y=2",
            "https://example.invalid/search?q=tea --fast"))}
        self.make_state({**poisoned, "settings": {"opencodeSessionCookie": SECRET}, "ui": {"x": SECRET}, "sshTargets": [SECRET]})
        with self.database("orchestration.db") as con:
            con.execute("PRAGMA secure_delete=OFF")  # Orca's SQLite may not wipe what is deleted, as Ubuntu's does
            con.execute("CREATE TABLE mail_wake_attempts (pane_key TEXT PRIMARY KEY, launch_token TEXT, launch_token_hash TEXT)")
            con.execute("CREATE TABLE strict_ones (id INTEGER PRIMARY KEY, apiKey TEXT NOT NULL UNIQUE)")
            con.execute("INSERT INTO strict_ones VALUES (8, ?)", (LAUNCH + "-other",))
            con.execute("CREATE TRIGGER no_change BEFORE UPDATE ON mail_wake_attempts BEGIN SELECT made_up_function(); END")
            con.executemany("INSERT INTO mail_wake_attempts VALUES (?, ?, 'a-hash')", [(f"pane{n}", f"{LAUNCH}-{n}") for n in range(300)])
            con.execute("INSERT INTO strict_ones VALUES (7, ?)", (LAUNCH,))
            con.execute("DELETE FROM mail_wake_attempts WHERE pane_key != 'pane1'")
        self.assertIn(f"{LAUNCH}-200".encode(), (self.orca / "orchestration.db").read_bytes(), "no old token in the free pages")

    def records(self, path):
        return {d: json.loads(p) for d, p in self.query(path, "SELECT domain, payload FROM profile_state_documents")}

    def database(self, name):
        con = sqlite3.connect(self.orca / name, isolation_level=None, check_same_thread=False)
        self.addCleanup(con.close)
        return con

    def orca_backup(self, fails="", **env):
        r = self.run_script("backup-orca.sh", REMOTE_RESTIC_REPOSITORY=str(self.t / "drive"), **env)
        self.check(r, fails)

    def check(self, r, fails):
        self.assertEqual(r.returncode != 0, bool(fails), self.out)
        self.assertIn(fails, self.out)
        self.assertFalse((self.t / "stage-orca").exists(), "the copies of the databases were left behind")
        for word in (SECRET, LAUNCH, CHAT, "tester", "-made-up", "tea.md", "private-name"):  # the end of the log goes to Telegram
            self.assertNotIn(word, self.out)

    def tags(self, repo="local"):
        """good or bad, oldest first."""
        return ["good" if s["tags"] == ["orca-bots"] else "bad" if s["tags"] == ["orca-bots-bad"] else s["tags"]
                for s in json.loads(self.restic(repo, "snapshots", "--json")) if str(self.t / "stage-orca") in s["paths"]]

    def restored(self, repo="local", tag="orca-bots"):
        target = pathlib.Path(tempfile.mkdtemp(dir=self.t))
        self.restic(repo, "restore", "latest", "--tag", tag, "--target", str(target))
        return target / str(self.home).lstrip("/"), target / str(self.t / "stage-orca").lstrip("/")

    def query(self, path, sql):
        con = sqlite3.connect(path)
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()


class Saved(OrcaBase):
    def test_everything_wanted_and_nothing_secret_in_both_repositories(self):
        before = files(self.home)
        self.check(self.run_script("backup.sh"), "")
        self.assertIn("agent state: exit 0; hivestash: exit 0; orca: exit 0", self.out)
        self.assertEqual({k: v for k, v in files(self.home).items() if not k.endswith(("-wal", "-shm"))}, before)
        self.assertAgentStateSaved(); self.assertBadTag(False)
        for repo in ("local", "drive"):
            with self.subTest(repo):
                self.assertEqual(self.tags(repo), ["good"])
                home, stage = self.restored(repo)
                links = {f"{BOT}/{kind}/skills": str(self.home / BOT / "skills") for kind in (".agents", ".claude")}
                self.assertEqual(files(home), {**{k: v.encode() for k, v in SAVED.items()}, **links})
                self.assertEqual(sorted(p.name for p in stage.iterdir()), sorted([*DATABASES, "orca-records.json"]))
                everything = [*files(home).values(), *files(stage).values()]
                for word in (SECRET, LAUNCH, "bulk-not-wanted"):
                    self.assertFalse([1 for v in everything if word.encode() in (v if isinstance(v, bytes) else v.encode())], word)
                saved = json.loads((stage / "orca-records.json").read_text())
                expected = json.loads(json.dumps(RECORDS))
                expected["projects"][0]["gitRemoteIdentity"]["pushUrl"] = "https://example.invalid/tea.git?token=[removed]"
                check = saved["automations"]["value"][0].pop("precheck")["command"]  # what is no sign-in stays
                self.assertRegex(check, r"^check --all --max-tokens 500 --api-key .*https://example\.invalid/search\?q=tea --fast$")
                self.assertEqual({k: v["value"] for k, v in saved.items()}, expected)
                # Blanked, and nothing else changed.
                self.assertEqual(self.query(stage / "orchestration.db", "SELECT * FROM mail_wake_attempts"), [("pane1", None, "a-hash")])
                self.assertEqual(self.query(stage / "orchestration.db", "SELECT id, apiKey != '' FROM strict_ones"), [(7, 1), (8, 1)])
        self.assertEqual(self.query(self.orca / "orchestration.db", "SELECT launch_token FROM mail_wake_attempts"), [(f"{LAUNCH}-1",)])

    def test_older_agent_state_snapshots_keep_their_group(self):
        self.check(self.run_script("backup.sh"), "")
        old = self.snapshots("local", "agent-state")[0]
        self.assertEqual(old["paths"], sorted([*(f"{self.home}/{d}" for d in (".hermes", ".omp", ".pi", "workspace", "data", "services")),
                                               str(self.t / "stage-agent")]))

    def test_retention(self):
        for _ in range(3):  # restic keeps the newest of a day, and the oldest of all
            self.orca_backup()
        for repo in ("local", "drive"):
            self.assertEqual(len(self.tags(repo)), 2)

    def test_database_in_use_with_a_large_wal(self):
        con = self.database("agent-session-domain.db")
        con.execute("PRAGMA journal_mode=WAL"); con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("CREATE TABLE chat (n INTEGER, text TEXT)")
        for n in range(20):
            con.executemany("INSERT INTO chat VALUES (?, ?)", [(n, "x" * 1000)] * 1000)
        self.assertGreater((self.orca / "agent-session-domain.db-wal").stat().st_size, 20 * 2**20)
        con.execute("BEGIN IMMEDIATE"); con.execute("INSERT INTO chat VALUES (99, 'not committed')")  # a writer in the middle of its work
        self.orca_backup()
        con.execute("COMMIT")
        copy = self.restored()[1] / "agent-session-domain.db"
        self.assertEqual(self.query(copy, "SELECT count(*), max(n) FROM chat"), [(20000, 19)])
        self.assertEqual(self.query(copy, "PRAGMA integrity_check"), [("ok",)])

    def test_waits_for_a_locked_database(self):
        con = self.database("bot-items.sqlite")
        con.execute("BEGIN EXCLUSIVE")
        timer = threading.Timer(2, lambda: con.execute("COMMIT"))
        timer.start(); self.addCleanup(timer.join)
        self.orca_backup(ORCA_WAIT="30")

    def test_chat_that_grows_during_the_run(self):
        chat, stop = self.home / PROJECTS / f"-made-up-token-link/{CHAT}.jsonl", threading.Event()

        def grow():
            while not stop.is_set():
                with open(chat, "a") as f:
                    f.write('{"chat": "more"}\n')
                time.sleep(0.001)
        t = threading.Thread(target=grow, daemon=True)
        t.start()
        try:
            self.orca_backup()
        finally:
            stop.set(); t.join()
        saved = (self.restored()[0] / chat.relative_to(self.home)).read_text()
        self.assertTrue(chat.read_text().startswith(saved) and saved)

    def vanishing(self, times):
        """restic says so many times that a file could not be read, as when one is deleted under its hands."""
        self.stand_in("restic", f"""#!/bin/sh
{shutil.which("restic")} "$@"; rc=$?
case "$*" in *--dry-run*) ;; backup*) echo x >> {self.t}/count; [ "$(wc -l < {self.t}/count)" -gt {times} ] || exit 3 ;; esac
exit $rc
""")

    def test_file_that_disappears_during_the_run(self):
        self.vanishing(1)
        self.orca_backup()
        self.assertEqual(self.tags(), ["bad", "good"])  # the first try misses a file, so it must not pass for a good one


class NotSaved(OrcaBase):
    def assertRestSaved(self, *missing):
        home, stage = self.restored(tag="orca-bots-bad")
        self.assertEqual((home / BOT / "MEMORY.md").read_text(), "made-up memory\n")
        self.assertEqual(sorted(p.name for p in stage.iterdir()), sorted({*DATABASES, "orca-records.json"} - set(missing)))
        self.assertEqual(self.tags(), ["bad"])

    def test_database_that_stays_locked(self):  # the rest is saved, the run ends and alerts
        self.database("bot-items.sqlite").execute("BEGIN EXCLUSIVE")
        self.orca_backup(fails="bot-items.sqlite: not saved", ORCA_WAIT="2")
        self.assertRestSaved("bot-items.sqlite")

    def test_damaged_or_missing_database(self):
        write(self.orca / "bot-items.sqlite", "not a database, but " + SECRET)
        (self.orca / "bot-work.sqlite").unlink()
        self.orca_backup(fails="bot-work.sqlite: not saved")
        self.assertIn("bot-items.sqlite: not saved", self.out)
        self.assertRestSaved("bot-items.sqlite", "bot-work.sqlite")
        self.assertFalse((self.orca / "bot-work.sqlite").exists())

    def test_folder_missing_or_a_link(self):
        shutil.rmtree(self.orca / "bot-memory-history")
        chats = self.home / PROJECTS
        chats.rename(self.home / "moved"); chats.symlink_to(self.home / "moved")
        self.orca_backup(fails="bot-memory-history: not saved")
        self.assertIn("projects: not saved", self.out)
        self.assertRestSaved()

    def test_bad_snapshots_take_no_place_of_good_ones(self):
        self.orca_backup()
        (self.orca / "bot-work.sqlite").rename(self.orca / "away")
        for _ in range(2):
            self.orca_backup(fails="not saved")
        self.assertEqual(self.tags("drive"), ["good", "bad", "bad"])
        (self.orca / "away").rename(self.orca / "bot-work.sqlite")
        self.orca_backup()
        self.assertEqual(self.tags("drive"), ["good", "bad", "bad", "good"])

    def test_files_keep_disappearing(self):
        self.vanishing(9)
        self.orca_backup(fails="some files could not be read")
        self.assertEqual(self.tags(), ["bad", "bad"])  # both tries

    def test_named_pipes_do_not_hang_the_run(self):
        (self.orca / "bot-work.sqlite").unlink(); os.mkfifo(self.orca / "bot-work.sqlite")
        (self.home / STATE).unlink(); os.mkfifo(self.home / STATE)
        os.mkfifo(self.home / BOT / "memory/pipe.md")
        begin = time.monotonic()
        self.orca_backup(fails="bot-work.sqlite: not saved")
        self.assertIn("orca-records.json: not saved", self.out)
        self.assertLess(time.monotonic() - begin, 30)
        home = self.restored(tag="orca-bots-bad")[0]
        self.assertEqual((home / BOT / "MEMORY.md").read_text(), "made-up memory\n")

    def test_links_are_not_followed(self):
        """To another database, to a folder above one, and to folders above the files."""
        private = self.t / "outside"
        with sqlite3.connect(private / "other.sqlite") as con:
            con.execute("CREATE TABLE t (x)"); con.execute("INSERT INTO t VALUES ('outside-the-database')")
        con.close()
        (self.orca / "bot-work.sqlite").unlink(); (self.orca / "bot-work.sqlite").symlink_to(private / "other.sqlite")
        self.orca_backup(fails="bot-work.sqlite: not saved")
        self.assertRestSaved("bot-work.sqlite")
        for name in (".config", ".orca", ".claude"):
            (self.home / name).rename(private / name); (self.home / name).symlink_to(private / name)
        self.orca_backup(fails="orchestration.db: not saved")
        for name in ("bots", "projects", "agent-session-attachments", "bot-memory-history"):
            self.assertIn(f"{name}: not saved", self.out)
        listing = self.restic("local", "ls", "latest", "--tag", "orca-bots-bad")
        self.assertNotRegex(listing, r"outside|\.sqlite|\.db|MEMORY|jsonl|png")

    def test_cleaning_step_is_killed(self):  # by the system when memory is short: no database with the tokens may stay
        self.stand_in("python3", f"""#!/bin/sh
case "$*" in *orchestration.db*) ;; *) exec {shutil.which("python3")} "$@" ;; esac
{shutil.which("python3")} "$@" & p=$!
while kill -0 $p 2>/dev/null; do
  for f in {self.t}/stage-orca*/orchestration.db* {self.t}/stage-orca*/*/orchestration.db*; do [ -s "$f" ] && kill -9 $p 2>/dev/null; done
done
wait $p
""")
        self.orca_backup(fails="orchestration.db: not saved")
        self.assertRestSaved("orchestration.db")

    def test_old_bad_snapshots_go_when_a_new_one_is_made(self):
        old = (datetime.datetime.now() - datetime.timedelta(days=9)).strftime("%Y-%m-%d %H:%M:%S")
        self.restic("local", "backup", "-q", "--host", "vps", "--tag", "orca-bots-bad", "--time", old, str(self.home / "data"))
        (self.orca / "bot-work.sqlite").unlink()
        self.orca_backup(fails="not saved")
        self.assertEqual(len(self.snapshots("local", "orca-bots-bad")), 1)

    def test_file_name_with_a_line_break_stays_out_of_the_log(self):
        (self.home / BOT / "memory/a\nprivate-name.md").write_text("x")
        (self.home / BOT / "memory/b\nFatal: private-name.md").write_text("x")
        for p in (self.home / BOT / "memory").glob("*private-name*"):
            p.chmod(0)
        self.orca_backup(fails="some files could not be read")

    def test_folder_with_a_name_that_orca_does_not_use(self):
        write(self.home / ".orca/bots/A private-name [x]/MEMORY.md", "x")
        self.orca_backup(fails="bots: 1 folder with an unexpected name: not saved")
        self.assertRestSaved()

    def test_secrets_of_the_backup_are_not_given_to_the_other_user(self):
        self.stand_in("python3", f"""#!/bin/sh
env >> {self.t}/environment
exec {shutil.which("python3")} "$@"
""")
        self.orca_backup(AWS_SECRET_ACCESS_KEY="made-up-remote-key")
        self.assertNotRegex((self.t / "environment").read_text(), "made-up-remote-key|RESTIC")

    vanishing = Saved.vanishing

    def df(self, first, later):
        """The free space that the script sees, in MiB: at its first look and after that."""
        self.stand_in("df", f"""#!/bin/sh
echo x >> {self.t}/looks; echo Avail
[ "$(wc -l < {self.t}/looks)" -gt 1 ] && echo {later * 2**20} || echo {first * 2**20}
""")

    def test_too_little_space_stops_only_this_part(self):
        self.df(1000, 1000)
        self.check(self.run_script("backup.sh"), "not enough free space")
        self.assertIn("agent state: exit 0; hivestash: exit 0; orca: exit 1", self.out)
        self.assertAgentStateSaved(); self.assertBadTag(False)
        self.assertEqual(self.tags(), [])

    def test_space_for_what_is_new(self):  # 1 GiB and what the snapshot adds; what the repository has already does not count
        chat = self.home / PROJECTS / f"-made-up/{CHAT}.jsonl"
        chat.write_bytes(os.urandom(30 * 2**20))
        self.df(5000, 1024 + 20)
        self.orca_backup(fails="not enough free space")
        self.assertEqual(self.tags(), [])
        self.df(5000, 1024 + 40)
        self.orca_backup()
        self.df(5000, 1024 + 20)
        self.orca_backup()

    def test_saved_when_the_other_parts_fail(self):
        shutil.rmtree(self.db)
        (self.home / "workspace/file.txt").chmod(0)
        self.check(self.run_script("backup.sh"), "agent state: exit 3; hivestash: exit 1; orca: exit 0")
        self.assertEqual(self.tags("drive"), ["good"])


class Stopped(OrcaBase):
    """The real restic, stopped while it writes. Its lock must not keep the next night from running."""
    def stop_during(self, command, how, everything=True):
        """Runs backup.sh and stops it, or only restic, when restic does this, slowed down, and has its lock."""
        (self.home / ".hermes/big").write_bytes(os.urandom(6 * 2**20))
        (self.home / PROJECTS / f"-made-up/{CHAT}.jsonl").write_bytes(os.urandom(6 * 2**20))
        real = shutil.which("restic")
        self.stand_in("restic", f"""#!/bin/sh
case "$*" in *--dry-run*) ;; {command}) exec {real} --limit-upload 500 "$@" ;; esac
exec {real} "$@"
""")
        repo = self.t / ("drive" if command.startswith("copy") else "local")
        with open(self.t / "out", "w+") as out:
            run = subprocess.Popen(["fakeroot", str(SCRIPTS / "backup.sh")], stdout=out, stderr=out, start_new_session=True,
                                   env={**self.env, "RESTIC_PASSWORD_FILE": str(self.t / "cfg/backup.pass")})
            restic, end = None, time.monotonic() + 60
            while not restic or not list((repo / "locks").iterdir()):
                self.assertLess(time.monotonic(), end, (self.t / "out").read_text())
                for p in pathlib.Path("/proc").glob("[0-9]*"):
                    try:
                        if f"{real}\0--limit-upload\0" in (p / "cmdline").read_text() and os.getsid(int(p.name)) == run.pid: restic = int(p.name)
                    except OSError:
                        pass
                time.sleep(0.02)
            time.sleep(0.5)
            os.killpg(run.pid, how) if everything else os.kill(restic, how)
            self.assertNotEqual(run.wait(90), 0)
        self.out = (self.t / "out").read_text()
        (self.t / "bin/restic").unlink()
        return repo

    def next_night(self):
        self.check(self.run_script("backup.sh"), "")
        self.assertIn("agent state: exit 0; hivestash: exit 0; orca: exit 0", self.out)
        for repo in ("local", "drive"):
            self.assertEqual(list((self.t / repo / "locks").iterdir()), [])
            for tag in ("agent-state", "hivestash", "orca-bots"):
                self.assertTrue(self.snapshots(repo, tag), (repo, tag))

    def test_agent_state_killed(self):
        repo = self.stop_during('"backup --tag agent-state"*', signal.SIGKILL)
        self.assertTrue(list((repo / "locks").iterdir()), "no lock was left, so this shows nothing")
        self.next_night()

    def test_copy_to_drive_killed(self):
        repo = self.stop_during("copy*--tag*orca-bots*", signal.SIGKILL)
        self.assertTrue(list((repo / "locks").iterdir()), "no lock was left, so this shows nothing")
        self.next_night()

    def test_stopped_by_systemd(self):
        unit = (SCRIPTS.parent / "systemd/backup.service").read_text()
        how = signal.Signals[re.search(r"(?m)^KillSignal=(\w+)$", unit)[1]]
        self.stop_during("backup*--tag*orca-bots*", how)
        self.assertEqual(list((self.t / "local/locks").iterdir()), [])
        self.assertFalse((self.t / "stage-orca").exists() or (self.t / "stage-orca.work").exists())
        self.next_night()

    def test_only_restic_stopped(self):  # the parts after it, and the next night, are not held up
        self.stop_during('"backup --tag agent-state"*', signal.SIGTERM, everything=False)
        self.assertIn("hivestash: exit 0; orca: exit 0", self.out)
        self.next_night()

    def test_a_lock_in_use_is_left_alone(self):
        text = "".join((SCRIPTS / n).read_text() for n in ("backup.sh", "backup-orca.sh", "backup-hivestash.sh"))
        self.assertNotIn("remove-all", text)


class Restore(OrcaBase):
    """restore-orca.sh, called as README.md says."""
    def restore(self, *args, fails=""):
        readme = (SCRIPTS.parent / "README.md").read_text()
        self.assertIn("scripts/restore-orca.sh ID --bot NAME\n" if args else "scripts/restore-orca.sh ID\n", readme)
        self.stand_in("systemctl", f"#!/bin/sh\necho \"$@\" >> {self.t}/systemctl\n")
        env = {**self.env, "RESTIC_REPOSITORY": str(self.t / "drive"), "RESTIC_PASSWORD_FILE": str(self.t / "cfg/backup.pass"), "TMPDIR": str(self.t),
               "BASH_XTRACEFD": "9", "PS4": "+ "}
        snapshot = self.snapshots("drive", "orca-bots")[-1]["id"]
        # -x writes down each command of the script itself, which runs as root.
        r = subprocess.run(["fakeroot", "bash", "-c", f'exec 9>{self.t}/trace; exec bash -x "$0" "$@"', str(SCRIPTS / "restore-orca.sh"), snapshot, *args],
                           env=env, capture_output=True, text=True, timeout=60)
        self.out = r.stdout + r.stderr
        self.assertEqual(r.returncode != 0, bool(fails), self.out)
        self.assertIn(fails, self.out)
        for word in (SECRET, CHAT, "Traceback"):
            self.assertNotIn(word, self.out)
        self.assertEqual([p for p in self.t.glob("orca-restore.*")] + list(self.home.glob("orca-restore-new.*")), [])
        as_root = [line for line in (self.t / "trace").read_text().splitlines() if re.match(r"\++ (?!env -i |home=|restic |as_owner |printf )", line)]
        self.assertGreater(len(as_root), 5)
        for line in as_root:
            self.assertNotRegex(line, rf"(?:^|[\s'\"=]){re.escape(str(self.home))}", "root uses a path that the other user controls")

    def before(self, name):
        found = [p for p in self.home.glob("orca-before-restore.*") if (p / name).exists()]
        self.assertEqual(len(found), 1, name)
        return found[0] / name

    def test_one_bot(self):
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(self.home / BOT))
        kept, lost = (self.home / PROJECTS / slug / f"{n}{CHAT[1:]}.jsonl" for n in "12")
        write(kept, "one\n"); write(lost, "two\n")
        write(self.home / PROJECTS / slug / f"1{CHAT[1:]}/tool-results/out.txt", "result\n")
        self.orca_backup()
        memory = self.home / BOT / "memory/tea.md"
        write(memory, "spoiled"); lost.unlink(); write(kept, "one\nnewer\n")
        shutil.rmtree(kept.with_suffix(""))
        write(self.home / OTHER / "MEMORY.md", "newer, other bot\n")
        self.restore("--bot", "tester")
        self.assertEqual(memory.read_text(), "likes tea\n")
        self.assertEqual((self.home / BOT / ".claude/skills").readlink(), self.home / BOT / "skills")
        self.assertEqual(lost.read_text(), "two\n")
        self.assertEqual(kept.read_text(), "one\nnewer\n")
        self.assertEqual((kept.with_suffix("") / "tool-results/out.txt").read_text(), "result\n")
        self.assertEqual((self.home / OTHER / "MEMORY.md").read_text(), "newer, other bot\n")
        self.assertEqual((self.before("tester") / "memory/tea.md").read_text(), "spoiled")
        self.assertFalse((self.t / "systemctl").exists())
        for bad in ("../x", "nobody"):
            self.restore("--bot", bad, fails="no such bot")

    def new_server(self):
        with self.database("bot-items.sqlite") as con:
            con.execute("INSERT INTO made_up VALUES ('an item')")
        self.orca_backup()
        for d in (".orca", ".claude", ".config"):
            shutil.rmtree(self.home / d)
        self.make_state({"bots": [], "settings": {"new": True}, "folderWorkspaces": []})  # Orca was started once
        write(self.orca / "bot-items.sqlite", "a new, empty one"); write(self.orca / "bot-items.sqlite-wal", "stale")

    def test_everything_on_a_new_server(self):
        self.new_server()
        self.restore()
        for name, text in SAVED.items():
            self.assertEqual((self.home / name).read_text(), text)
        self.assertEqual(self.query(self.orca / "bot-items.sqlite", "SELECT * FROM made_up"), [("an item",)])
        self.assertFalse((self.orca / "bot-items.sqlite-wal").exists())
        for name in DATABASES:
            self.assertEqual((self.orca / name).stat().st_mode & 0o777, 0o600)
        state = self.records(self.home / STATE)
        for domain in RECORDS:
            self.assertEqual([r["id"] for r in state[domain]], [r["id"] for r in RECORDS[domain]])
        self.assertEqual(state["settings"], {"new": True})
        # As Orca checks them: no revision above that of the profile, and the hash of the text.
        for payload, revision, digest in self.query(self.home / STATE, "SELECT payload, revision, content_hash FROM profile_state_documents"):
            self.assertLessEqual(revision, int(self.query(self.home / STATE, "SELECT value FROM profile_state_meta WHERE key = 'revision'")[0][0]))
            self.assertEqual(digest, hashlib.sha256(payload.encode()).hexdigest())
        self.assertEqual(self.before("bot-items.sqlite").read_text(), "a new, empty one")
        self.assertEqual(self.records(self.before("profile-state.db"))["bots"], [])
        self.assertEqual((self.t / "systemctl").read_text(), "stop orca-server.service\nstart orca-server.service\n")

    def test_planted_links(self):
        self.new_server()
        outside = self.t / "outside"
        for name in (".config", ".claude", ".orca", ".config/orca", ".config/orca/profiles"):
            with self.subTest(name):
                there, aside = self.home / name, self.home / "aside"
                (self.home / name).parent.mkdir(exist_ok=True)
                if there.exists():
                    there.rename(aside)
                there.symlink_to(outside)
                before = files(outside), outside.stat().st_mode
                self.restore(fails="is a link")
                self.assertEqual((files(outside), outside.stat().st_mode), before)
                self.assertEqual(self.records(next(self.home.rglob("profile-state.db")))["bots"], [])
                there.unlink()
                if aside.exists():
                    aside.rename(there)
        self.assertTrue((self.t / "systemctl").read_text().endswith("start orca-server.service\n"))
        # A link in place of what is put back is moved aside, not followed.
        write(self.orca / "x", ""); (self.orca / "bot-work.sqlite").symlink_to(outside / "private.txt")
        (self.home / ".claude").mkdir(exist_ok=True); (self.home / PROJECTS).symlink_to(outside)
        before = files(outside)
        self.restore()
        self.assertEqual(files(outside), before)
        self.assertFalse((self.home / PROJECTS).is_symlink() or (self.orca / "bot-work.sqlite").is_symlink())

    def unchanged(self, why):
        before = files(self.home)
        self.restore(fails=why)
        self.assertIn("nothing was changed", self.out)
        self.assertEqual({k: v for k, v in files(self.home).items() if not k.endswith("-shm")}, before)
        self.assertTrue((self.t / "systemctl").read_text().endswith("start orca-server.service\n"))

    def test_profile_that_cannot_take_the_records(self):  # found before anything is moved
        self.new_server()
        con = sqlite3.connect(self.home / STATE); con.execute("DROP TABLE profile_state_meta"); con.commit(); con.close()
        self.unchanged("profile-state.db")

    def test_damaged_database_in_the_snapshot(self):
        self.new_server()
        target = pathlib.Path(tempfile.mkdtemp(dir=self.t))
        self.restic("drive", "restore", "latest", "--tag", "orca-bots", "--target", str(target))
        root = target / str(self.t / "stage-orca").lstrip("/")
        shutil.copytree(root, self.t / "stage-orca"); write(self.t / "stage-orca/bot-work.sqlite", "broken")
        self.restic("drive", "backup", "-q", "--tag", "orca-bots", str(self.t / "stage-orca"), str(self.home))
        self.unchanged("bot-work.sqlite")

    def test_fails_half_way(self):
        """A folder that cannot be replaced: Orca stays stopped, and it says where the old files are."""
        self.new_server()
        write(self.home / BOT / "MEMORY.md", "the new one")
        history = self.orca / "bot-memory-history/x"
        write(history, "x"); history.parent.chmod(0o500)  # renaming a folder needs the right to write in it
        self.addCleanup(lambda: [p.chmod(0o700) for p in self.home.rglob("bot-memory-history")])
        self.restore(fails="Orca was not started")
        self.assertEqual((self.t / "systemctl").read_text(), "stop orca-server.service\n")
        old = self.before("bots")
        self.assertEqual((old / "tester/MEMORY.md").read_text(), "the new one")
        self.assertIn(f"~/{old.parent.name}", self.out)

    def test_orca_was_never_started(self):
        self.new_server()
        (self.home / STATE).unlink()
        self.restore(fails="start Orca once")
        self.assertFalse((self.home / ".orca").exists())


if __name__ == "__main__":
    unittest.main()
