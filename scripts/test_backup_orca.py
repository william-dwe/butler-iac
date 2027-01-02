#!/usr/bin/env python3
"""The Orca part of scripts/backup.sh (backup-orca.sh) and its restore steps in README.md. Same set-up as test_backup.py: made-up data only."""
import json, os, pathlib, re, shutil, sqlite3, subprocess, tempfile, threading, time, unittest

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
    f"{CONFIG}/codex-runtime-home/home/auth.json", f"{CONFIG}/profiles/local-default/profile-state.db", f"{CONFIG}/later.sqlite",
    ".orca/orcad-secret-store-0a0a.json", ".orca/composio-pending-cleanup.json", ".claude/.credentials.json", ".claude.json", ".claude/settings.json",
    ".codex/auth.json", f"{BOT}/.env", f"{BOT}/skills/brew/.env.local", f"{BOT}/skills/brew/auth.json", f"{BOT}/memory/Server.KEY",
    f"{BOT}/memory/id_ed25519", f"{BOT}/.claude/.credentials.json", f"{BOT}/.claude/settings.local.json", f"{BOT}/.agents/hook-secret",
    f"{BOT}/later-kind", f"{PROJECTS}/-made-up/.credentials.json", f"{PROJECTS}/-made-up/later.json", f"{PROJECTS}/-made-up/{CHAT}/later/x.txt",
    f"{PROJECTS}/-made-up/{CHAT}/tool-results/server.pem", f"{PROJECTS}/-made-up/{CHAT}/subagents/model-calls/calls.jsonl.record",
    f"{PROJECTS}/-made-up/memory/hook.token", f"{CONFIG}/bot-memory-history/orca-devices.json.bak",
    f"{CONFIG}/agent-session-attachments/{CHAT}/orca-devices.json", f"{CONFIG}/agent-session-attachments/{CHAT}/orca-e2ee-keypair.json",
]
BULK = [f"{CONFIG}/chat-scratch/x/big.md", f"{CONFIG}/agent-runtimes/claude/claude", f"{CONFIG}/logs/orca.log", ".claude/cache/x", ".claude/file-history/x"]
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
        with self.database("orchestration.db") as con:
            con.execute("PRAGMA secure_delete=OFF")  # Orca's SQLite may not wipe what is deleted, as Ubuntu's does
            con.execute("CREATE TABLE mail_wake_attempts (pane_key TEXT PRIMARY KEY, launch_token TEXT, launch_token_hash TEXT)")
            con.execute("CREATE TABLE strict_ones (id INTEGER PRIMARY KEY, apiKey TEXT NOT NULL)")
            con.execute("CREATE TRIGGER no_change BEFORE UPDATE ON mail_wake_attempts BEGIN SELECT made_up_function(); END")
            con.executemany("INSERT INTO mail_wake_attempts VALUES (?, ?, 'a-hash')", [(f"pane{n}", f"{LAUNCH}-{n}") for n in range(300)])
            con.execute("INSERT INTO strict_ones VALUES (7, ?)", (LAUNCH,))
            con.execute("DELETE FROM mail_wake_attempts WHERE pane_key != 'pane1'")
        self.assertIn(f"{LAUNCH}-200".encode(), (self.orca / "orchestration.db").read_bytes(), "no old token in the free pages")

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
        for word in (SECRET, LAUNCH, CHAT, "tester", "-made-up", "tea.md"):  # the end of the log goes to Telegram
            self.assertNotIn(word, self.out)

    def tags(self, repo="local"):
        return [s["tags"] for s in self.snapshots(repo, "orca-bots")]

    def restored(self, repo="local", snapshot="latest"):
        target = pathlib.Path(tempfile.mkdtemp(dir=self.t))
        self.restic(repo, "restore", snapshot, "--tag", "orca-bots", "--target", str(target))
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
                self.assertEqual(self.tags(repo), [["orca-bots"]])
                home, stage = self.restored(repo)
                links = {f"{BOT}/{kind}/skills": str(self.home / BOT / "skills") for kind in (".agents", ".claude")}
                self.assertEqual(files(home), {**{k: v.encode() for k, v in SAVED.items()}, **links})
                self.assertEqual(sorted(p.name for p in stage.iterdir()), sorted(DATABASES))
                everything = [*files(home).values(), *files(stage).values()]
                for word in (SECRET, LAUNCH, "bulk-not-wanted"):
                    self.assertFalse([1 for v in everything if word.encode() in (v if isinstance(v, bytes) else v.encode())], word)
                # Blanked, and nothing else changed.
                self.assertEqual(self.query(stage / "orchestration.db", "SELECT * FROM mail_wake_attempts"), [("pane1", None, "a-hash")])
                self.assertEqual(self.query(stage / "orchestration.db", "SELECT * FROM strict_ones"), [(7, "")])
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
        self.assertEqual(self.tags()[-1], ["orca-bots"])


class NotSaved(OrcaBase):
    def assertRestSaved(self, *missing):
        home, stage = self.restored()
        self.assertEqual((home / BOT / "MEMORY.md").read_text(), "made-up memory\n")
        self.assertEqual(sorted(p.name for p in stage.iterdir()), sorted(set(DATABASES) - set(missing)))
        self.assertEqual(self.tags()[-1], ["orca-bots", "orca-bots-bad"])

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

    def test_bad_runs_forget_nothing(self):
        for _ in range(2):
            self.orca_backup()
        (self.orca / "bot-work.sqlite").unlink()
        self.orca_backup(fails="not saved")
        self.assertEqual(self.tags(), [["orca-bots"], ["orca-bots"], ["orca-bots", "orca-bots-bad"]])

    def test_files_keep_disappearing(self):
        self.vanishing(9)
        self.orca_backup(fails="some files could not be read")
        self.assertEqual(self.tags()[-1], ["orca-bots", "orca-bots-bad"])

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
        self.assertEqual(self.tags("drive"), [["orca-bots"]])


class Restore(OrcaBase):
    """Runs the steps from README.md, with only the settings at their top changed."""
    def steps(self, title, **settings):
        readme = (SCRIPTS.parent / "README.md").read_text()
        code = re.search(rf"\*\*{title}.*?```bash\n(.*?)```", readme, re.S)[1]
        for name, value in settings.items():
            code, n = re.subn(rf"(?m)\b{name}=\S+", lambda _: f"{name}={value}", code, count=1)
            self.assertEqual(n, 1, name)
        code = code.replace('"$tmp"/var/tmp/orca-backup-stage', f'"$tmp"{self.t}/stage-orca').replace("/var/tmp/", f"{self.t}/")
        self.assertNotIn("/home/", re.sub(r"#.*", "", code))
        self.stand_in("systemctl", f"#!/bin/sh\necho \"$@\" >> {self.t}/systemctl\n")
        r = subprocess.run(["fakeroot", "bash", "-euc", code], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(list(self.t.glob("orca-restore.*")), [])

    def settings(self):
        return dict(RESTIC_REPOSITORY=self.t / "drive", RESTIC_PASSWORD_FILE=self.t / "cfg/backup.pass", home=self.home, owner=os.getuid(),
                    snapshot=self.snapshots("drive", "orca-bots")[-1]["id"])

    def test_one_bot(self):
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(self.home / BOT))
        kept, lost = (self.home / PROJECTS / slug / f"{n}{CHAT[1:]}.jsonl" for n in "12")
        write(kept, "one\n"); write(lost, "two\n")
        self.orca_backup()
        memory = self.home / BOT / "memory/tea.md"
        write(memory, "spoiled"); lost.unlink(); write(kept, "one\nnewer\n")
        write(self.home / OTHER / "MEMORY.md", "newer, other bot\n")
        self.steps("One bot", bot="tester", **self.settings())
        self.assertEqual(memory.read_text(), "likes tea\n")
        self.assertEqual(lost.read_text(), "two\n")
        self.assertEqual(kept.read_text(), "one\nnewer\n")
        self.assertEqual((self.home / OTHER / "MEMORY.md").read_text(), "newer, other bot\n")
        self.assertEqual([p.read_text() for p in self.home.glob("orca-before-restore.*/tester/memory/tea.md")], ["spoiled"])

    def test_everything_on_a_new_server(self):
        with self.database("bot-items.sqlite") as con:
            con.execute("INSERT INTO made_up VALUES ('an item')")
        self.orca_backup()
        for d in (".orca", ".claude", ".config"):
            shutil.rmtree(self.home / d)
        write(self.orca / "bot-items.sqlite", "a new, empty one"); write(self.orca / "bot-items.sqlite-wal", "stale")
        self.steps("All bots", **self.settings())
        for name, text in SAVED.items():
            self.assertEqual((self.home / name).read_text(), text)
        self.assertEqual(self.query(self.orca / "bot-items.sqlite", "SELECT * FROM made_up"), [("an item",)])
        self.assertFalse((self.orca / "bot-items.sqlite-wal").exists())
        for name in DATABASES:
            self.assertEqual((self.orca / name).stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.t / "systemctl").read_text(), "stop orca-server.service\nstart orca-server.service\n")


if __name__ == "__main__":
    unittest.main()
