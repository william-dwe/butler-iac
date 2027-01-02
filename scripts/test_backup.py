#!/usr/bin/env python3
"""scripts/backup.sh with its Hivestash part: real restic, throwaway repositories and password, made-up data, fakeroot for root."""
import hashlib, json, os, pathlib, re, shutil, signal, sqlite3, subprocess, tempfile, threading, time, unittest

SCRIPTS = pathlib.Path(__file__).resolve().parent
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
PROPOSAL = "skill-proposals/" + "ab" * 16 + ".json"
# What serve keeps beside the approvals. Each holds this word, which must never reach a repository.
SECRET = "made-up-signing-key"
SECRET_FILES = ["private.db", "private.db-journal", "private.db-wal", "public.db", "approved-skills.json.lock",
                "approved-skills.json.new", "skill-proposals/lock", "skill-proposals/" + "ab" * 16 + ".json.new", "later.key"]

# Stands in for restic and then runs it: HOLD stops the agent-state backup for a moment, COMPLAIN names a note as restic would.
RESTIC = f"""#!/bin/sh
case "$*" in
  "backup --tag agent-state "*) [ -z "$HOLD" ] || {{ echo $PPID > "$HOLD"; sleep 2; }} ;;
  "backup "*"--tag hivestash "*) [ -z "$COMPLAIN" ] || printf 'error: open %s/notes/wiki/tea.md: bad\\nFatal: made up\\n' "$HIVESTASH_STAGE" >&2 ;;
esac
exec {shutil.which("restic")} "$@"
"""
# Put in front of the copying program: FREE is the free space it sees; the file REWRITE changes, once, when half of it is read.
PRELUDE = """
import collections, os, shutil
if os.environ.get("FREE"):
    shutil.disk_usage = lambda path: collections.namedtuple("usage", "free")(int(os.environ["FREE"]))
def copy(src, dst, plain=shutil.copyfileobj, todo=[os.environ.get("REWRITE")]):
    if os.readlink(f"/proc/self/fd/{src.fileno()}") == todo[0]:
        todo.clear(); todo.append(None)
        size = os.fstat(src.fileno()).st_size
        dst.write(src.raw.read(size // 2))
        with open(os.environ["REWRITE"], "r+b") as f:
            f.write(b"n" * size)
    plain(src, dst)
shutil.copyfileobj = copy
"""


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, text=True, check=True).stdout.strip()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def files(root):
    """Every file and link under root, with its content."""
    return {str(p.relative_to(root)): os.readlink(p) if p.is_symlink() else p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_symlink() or p.is_file()}


@unittest.skipUnless(all(map(shutil.which, ("restic", "fakeroot", "git"))), "needs restic, fakeroot and git")
class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.seed.cleanup)
        t = pathlib.Path(cls.seed.name)
        write(t / "cfg/backup.pass", "made-up password\n")
        env = {**os.environ, "RESTIC_PASSWORD_FILE": str(t / "cfg/backup.pass"), "RESTIC_CACHE_DIR": str(t / "cache")}
        subprocess.run(["restic", "init", "-q", "-r", str(t / "local")], env=env, check=True)
        subprocess.run(["restic", "init", "-q", "-r", str(t / "drive"), "--from-repo", str(t / "local"), "--from-password-file",
                        str(t / "cfg/backup.pass"), "--copy-chunker-params"], env=env, check=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = t = pathlib.Path(tmp.name)
        shutil.copytree(self.seed.name, t, dirs_exist_ok=True)
        write(t / "cfg/backup.env", f"REMOTE_RESTIC_REPOSITORY={t}/drive\n")
        self.home, self.db, self.state, self.pwned = t / "home", t / "db", t / "state", t / "pwned"
        for d in (".hermes", ".omp", ".pi", "workspace", "data", "services"):
            write(self.home / d / "file.txt", f"agent {d}\n")
        write(self.home / ".orca/bots/tester/MEMORY.md", "made-up memory\n")  # test_backup_orca.py adds the rest
        write(self.home / ".claude/projects/-made-up/memory/MEMORY.md", "made-up\n")
        (self.home / ".config/orca/agent-session-attachments").mkdir(parents=True)
        (self.home / ".config/orca/bot-memory-history").mkdir()
        for name in ("bot-items.sqlite", "bot-work.sqlite", "orchestration.db", "agent-session-domain.db"):
            with sqlite3.connect(self.home / ".config/orca" / name) as con:
                con.execute("CREATE TABLE made_up (word TEXT)")
            con.close()

        self.db.mkdir()
        git(self.db, "init", "-q", "-b", "main")
        write(self.db / ".gitignore", ".env\n.env.*\n")
        write(self.db / "wiki/tea.md", "Tea v1\n")
        git(self.db, "add", "."); git(self.db, "commit", "-q", "-m", "one")
        write(self.db / "wiki/tea.md", "Tea v2\n")
        git(self.db, "commit", "-q", "-a", "-m", "two")
        write(self.db / "wiki/tea.md", "Tea v3, not committed\n")
        write(self.db / "wiki/staged.md", "staged only\n"); git(self.db, "add", "wiki/staged.md")
        write(self.db / "inbox/01.md", "captured, untracked: plum-lantern-teapot\n")
        write(self.db / "inbox/01.md.meta.json", '{"source": "test"}')
        write(self.db / ".env", SECRET)
        write(t / "outside/private.txt", "outside-the-database\n")
        (self.db / "wiki/link.md").symlink_to(t / "outside/private.txt")
        (self.db / "wiki/linkdir").symlink_to(t / "outside")

        write(self.state / "approved-skills.json", '{"tea-making": {"Version": "v1"}}\n')
        write(self.state / PROPOSAL, '{"Name": "coffee-making"}')
        for name in SECRET_FILES:
            write(self.state / name, SECRET)
        self.env = {**os.environ, "BUTLER_IAC_CONFIG": str(t / "cfg"), "RESTIC_REPOSITORY": str(t / "local"),
                    "RESTIC_CACHE_DIR": str(t / "cache"), "BACKUP_HOME": str(self.home), "BACKUP_STAGE": str(t / "stage-agent"),
                    "HIVESTASH_DB": str(self.db), "HIVESTASH_STATE_DIR": str(self.state),
                    "HIVESTASH_STAGE": str(t / "stage-hivestash"), "HIVESTASH_WAIT": "2",
                    "ORCA_STAGE": str(t / "stage-orca"), "ORCA_WAIT": "5"}
        self.env["ORCA_OWNER"] = str(os.getuid())
        # The real one drops root for the given user. Here it only leaves fakeroot.
        self.stand_in("setpriv", "#!/bin/sh\n"
                      "while [ \"$1\" != -- ]; do shift; done; shift; unset LD_PRELOAD FAKEROOTKEY; exec \"$@\"\n")
        self.make_state({"bots": []})

    def make_state(self, records):
        """Orca's profile database, with its real tables."""
        state = self.home / ".config/orca/profiles/local-default/profile-state.db"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.unlink(missing_ok=True)
        con = sqlite3.connect(state)
        con.executescript("""CREATE TABLE profile_state_meta (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL);
            CREATE TABLE profile_state_documents (domain TEXT PRIMARY KEY NOT NULL, payload TEXT NOT NULL, domain_version INTEGER NOT NULL,
                revision INTEGER NOT NULL, updated_at INTEGER NOT NULL, content_hash TEXT NOT NULL);
            CREATE TABLE profile_state_document_parts_meta (domain TEXT PRIMARY KEY NOT NULL, domain_version INTEGER NOT NULL, revision INTEGER NOT NULL,
                updated_at INTEGER NOT NULL, content_hash TEXT NOT NULL, legacy_revision INTEGER);
            CREATE TABLE profile_state_document_parts (domain TEXT NOT NULL, part_key TEXT NOT NULL, ordinal INTEGER NOT NULL, payload TEXT NOT NULL,
                content_hash TEXT NOT NULL, PRIMARY KEY (domain, part_key));
            PRAGMA user_version=3; INSERT INTO profile_state_meta VALUES ('profile_id', 'local-default'), ('revision', '5');""")
        for domain, value in records.items():
            payload = json.dumps(value)
            con.execute("INSERT INTO profile_state_documents VALUES (?, ?, 1, 5, 1, ?)", (domain, payload, hashlib.sha256(payload.encode()).hexdigest()))
        con.commit(); con.close()

    def stand_in(self, name, text):
        """Puts a program in front of the real one on PATH."""
        write(self.t / "bin" / name, text)
        (self.t / "bin" / name).chmod(0o755)
        self.env["PATH"] = f"{self.t}/bin:{os.environ['PATH']}"

    def patch_copying(self):
        write(self.t / "prelude.py", PRELUDE)
        self.stand_in("python3", f'#!/bin/sh\ncat "{self.t}/prelude.py" - | {shutil.which("python3")} "$@"\n')

    def run_script(self, script, **env):
        r = subprocess.run(["fakeroot", str(SCRIPTS / script)], capture_output=True, text=True, timeout=120,
                           env={**self.env, "RESTIC_PASSWORD_FILE": str(self.t / "cfg/backup.pass"), **env})
        self.out = r.stdout + r.stderr
        return r

    def backup(self, fails="", script="backup.sh", **env):
        """fails: it must fail, and say this. script="backup-hivestash.sh" runs that part alone, as backup.sh would."""
        r = self.run_script(script, **env)
        self.assertEqual(r.returncode != 0, bool(fails), self.out)
        self.assertIn(fails, self.out)
        self.assertFalse((self.t / "stage-hivestash").exists(), "the plain copy was left behind")
        for name in ("tea.md", "01.md", "teapot", SECRET):  # the end of the log goes to Telegram
            self.assertNotIn(name, self.out)

    def restic(self, repo, *args):
        env = {**self.env, "RESTIC_PASSWORD_FILE": str(self.t / "cfg/backup.pass")}
        return subprocess.run(["restic", "-r", str(self.t / repo), *args], env=env, capture_output=True, text=True, check=True).stdout

    def snapshots(self, repo, tag):
        return json.loads(self.restic(repo, "snapshots", "--json", "--tag", tag) or "[]") or []

    def restore(self, repo="local"):
        target = pathlib.Path(tempfile.mkdtemp(dir=self.t))
        self.restic(repo, "restore", "latest", "--tag", "hivestash", "--target", str(target))
        root = target / str(self.t / "stage-hivestash").lstrip("/")
        self.assertEqual(sorted(p.name for p in root.iterdir()), ["notes", "state"])
        return root

    def assertAgentStateSaved(self):
        for repo in ("local", "drive"):
            self.assertEqual(len(self.snapshots(repo, "agent-state")), 1, repo)
            self.assertIn(f"{self.home}/data/file.txt", self.restic(repo, "ls", "latest", "--tag", "agent-state"))

    def assertBadTag(self, *bad):
        """Which Hivestash snapshots, oldest first, are marked bad, in both repositories."""
        for repo in ("local", "drive"):
            self.assertEqual([("hivestash-bad" in s["tags"]) for s in self.snapshots(repo, "hivestash")], list(bad), repo)

    def assertNothingSaved(self):
        for repo in ("local", "drive"):
            self.assertEqual(self.snapshots(repo, "hivestash"), [], repo)


class GoodRun(Base):
    def test_restores_everything_from_both_repositories_and_nothing_secret(self):
        before, state_before = files(self.db), files(self.state)
        self.backup()
        self.assertAgentStateSaved()
        self.assertBadTag(False)
        self.assertEqual(files(self.db), before)
        self.assertEqual(files(self.state), state_before)
        expected = {k: v for k, v in before.items() if k != ".env"}
        for repo in ("local", "drive"):
            with self.subTest(repo):
                root = self.restore(repo)
                notes = root / "notes"
                self.assertEqual(files(notes), expected)
                self.assertEqual(files(root / "state"), {k: state_before[k] for k in ("approved-skills.json", PROPOSAL)})
                git(notes, "fsck", "--full", "--strict")
                self.assertEqual(git(notes, "log", "--format=%s"), "two\none")
                self.assertEqual(git(notes, "show", "HEAD~1:wiki/tea.md"), "Tea v1")
                self.assertEqual(git(notes, "status", "--porcelain", "-uall"), git(self.db, "status", "--porcelain", "-uall"))
                self.assertTrue((notes / "wiki/link.md").is_symlink() and (notes / "wiki/linkdir").is_symlink())
                listing = self.restic(repo, "ls", "latest", "--tag", "hivestash")
                for name in [".env", *SECRET_FILES]:
                    self.assertNotRegex(listing, rf"(?m)/{re.escape(name)}$")
                raw = b"".join(p.read_bytes() for p in (self.t / repo).rglob("*") if p.is_file())
                for word in (b"plum-lantern-teapot", b"tea-making", b"approved-skills", b"inbox"):
                    self.assertNotIn(word, raw)

    def test_git_settings_and_hooks_of_the_notes_never_run(self):
        run = f"touch {self.pwned}"
        for hook in ("pre-commit", "post-checkout", "post-index-change", "reference-transaction", "pre-auto-gc"):
            write(self.db / ".git/hooks" / hook, f"#!/bin/sh\n{run}\n")
            (self.db / ".git/hooks" / hook).chmod(0o755)
        write(self.t / "more.cfg", f'[core]\n\tfsmonitor = "{run}"\n')
        with open(self.db / ".git/config", "a") as f:
            f.write(f'[include]\n\tpath = {self.t}/more.cfg\n[core]\n\tfsmonitor = "{run}"\n\tpager = "{run}"\n\tsshCommand = "{run}"\n'
                    f'[filter "x"]\n\tclean = "{run}"\n\tsmudge = "{run}"\n[alias]\n\tfsck = "!{run}"\n')
        write(self.db / ".gitattributes", "* filter=x\n")
        self.backup(script="backup-hivestash.sh")
        self.assertFalse(self.pwned.exists())

    def test_no_approvals_and_proposals_yet(self):
        (self.state / "approved-skills.json").unlink()
        shutil.rmtree(self.state / "skill-proposals")
        self.backup(script="backup-hivestash.sh")
        self.assertIn("no approved-skills.json", self.out)
        self.assertEqual(files(self.restore() / "state"), {})

    def test_files_that_change_during_the_copy(self):
        names = ["first.txt"] + [f"many/{n}.txt" for n in range(400)]
        for n in names:
            write(self.db / n, "old")
        changed = threading.Event()

        def change():
            while not (self.t / "stage-hivestash/notes/first.txt").exists():
                time.sleep(0.001)
            for n in names:
                (self.db / n).write_text("new")
            changed.set()
        t = threading.Thread(target=change, daemon=True)
        t.start()
        self.backup(script="backup-hivestash.sh", HIVESTASH_WAIT="30")
        self.assertTrue(changed.is_set())
        notes = self.restore() / "notes"
        self.assertEqual({(notes / n).read_text() for n in names}, {"new"})

    def test_file_rewritten_while_it_is_read(self):
        self.patch_copying()
        for path, saved in ((self.db / "inbox/big.md", "notes/inbox/big.md"), (self.state / "approved-skills.json", "state/approved-skills.json")):
            with self.subTest(saved):
                write(path, "o" * 200_000)
                self.backup(script="backup-hivestash.sh", HIVESTASH_WAIT="30", REWRITE=str(path))
                self.assertEqual(path.read_text(), "n" * 200_000)
                self.assertEqual(set((self.restore() / saved).read_text()), {"n"})

    def test_old_snapshots_are_forgotten_in_both_repositories(self):
        for _ in range(3):  # restic keeps the newest of a day, and the oldest of all
            self.backup(script="backup-hivestash.sh", REMOTE_RESTIC_REPOSITORY=str(self.t / "drive"))
        self.assertBadTag(False, False)

    def test_free_space(self):  # room for the copy and for as much again in the repository, and 1 GiB
        self.patch_copying()
        write(self.db / "inbox/big.md", "x" * 10 * 2**20)
        self.backup(fails="not enough free space", script="backup-hivestash.sh", FREE=str(2**30 + 15 * 2**20))
        self.assertNothingSaved()
        self.backup(script="backup-hivestash.sh", FREE=str(2**30 + 25 * 2**20))

    def test_waits_for_a_commit_in_progress(self):  # index.lock there, committed, not yet in place; see hivestashdb_commit.go
        git(self.db, "commit", "-q", "-a", "-m", "three")
        write(self.db / ".git/index.lock", '{"Writer":"hivestash","Changes":[]}')
        note = self.db / "wiki/tea.md"
        note.rename(self.db / "wiki/.hivestash-new-0")

        def finish():
            (self.db / "wiki/.hivestash-new-0").rename(note)
            (self.db / ".git/index.lock").unlink()
        timer = threading.Timer(3, finish)
        timer.start(); self.addCleanup(timer.join)
        self.backup(script="backup-hivestash.sh", HIVESTASH_WAIT="30")
        notes = self.restore() / "notes"
        self.assertFalse((notes / ".git/index.lock").exists())
        self.assertEqual((notes / "wiki/tea.md").read_text().strip(), git(notes, "show", "HEAD:wiki/tea.md"))


class BadRun(Base):
    def test_no_notes(self):
        shutil.rmtree(self.db)
        self.backup(fails="hivestash notes: No such file")
        self.assertAgentStateSaved(); self.assertNothingSaved()

    def test_no_state(self):
        shutil.rmtree(self.state)
        self.backup(fails="hivestash state: No such file", script="backup-hivestash.sh")
        self.assertNothingSaved()

    def test_empty_state_volume(self):  # a volume recreated under another name: "nothing there" must not pass for "backed up"
        shutil.rmtree(self.state); self.state.mkdir()
        self.backup(fails="no private.db", script="backup-hivestash.sh")
        self.assertNothingSaved()

    def test_copy_fails_part_way(self):
        (self.db / "wiki/staged.md").chmod(0)
        self.backup(fails="hivestash notes: Permission denied")
        self.assertAgentStateSaved(); self.assertNothingSaved()

    def test_links_in_place_of_what_is_backed_up(self):
        link, folder = "a link stands where", "not a folder"
        for path, why in ((self.state / "approved-skills.json", link), (self.state / "skill-proposals", link),
                          (self.db / ".git/objects", link), (self.db / ".git", link), (self.db, folder)):
            with self.subTest(path.name):
                real = path.with_name("moved-away")
                path.rename(real); path.symlink_to(real)
                self.backup(fails=why, script="backup-hivestash.sh")
                self.assertNothingSaved()
                path.unlink(); real.rename(path)

    def test_lock_that_stays_is_saved_with_its_journal_but_reported(self):
        journal = '{"Writer":"hivestash","Changes":[]}'
        write(self.db / ".git/index.lock", journal)
        self.backup(fails="a Git lock stayed")
        self.assertAgentStateSaved()
        self.assertBadTag(True)
        self.assertEqual((self.db / ".git/index.lock").read_text(), journal)
        self.assertEqual((self.restore("drive") / "notes/.git/index.lock").read_text(), journal)

    def test_damaged_history_is_saved_but_reported_and_old_snapshots_stay(self):
        for _ in range(2):
            self.backup(script="backup-hivestash.sh", REMOTE_RESTIC_REPOSITORY=str(self.t / "drive"))
        blob = git(self.db, "rev-parse", "HEAD~1:wiki/tea.md")
        (self.db / ".git/objects" / blob[:2] / blob[2:]).unlink()
        self.backup(fails="git fsck found damage", script="backup-hivestash.sh", REMOTE_RESTIC_REPOSITORY=str(self.t / "drive"))
        self.assertBadTag(False, False, True)  # forget would drop the second

    def test_history_kept_elsewhere(self):
        write(self.db / ".git/objects/info/alternates", "/somewhere/else\n")
        self.backup(fails="history is in another folder", script="backup-hivestash.sh")
        self.assertNothingSaved()

    def test_hivestash_is_saved_when_agent_state_fails(self):
        shutil.rmtree(self.home / "data")
        (self.home / "workspace/file.txt").chmod(0)
        self.backup(fails="agent state: exit 3; hivestash: exit 0")
        self.restore("drive")

    def test_what_restic_says_about_a_note_is_not_shown(self):
        self.stand_in("restic", RESTIC)
        self.backup(script="backup-hivestash.sh", COMPLAIN="1")  # looks for names of notes in the output
        self.assertIn("Fatal: made up", self.out)

    def test_stopped_during_agent_state(self):  # as at the unit's time limit: the Hivestash part must not start then
        self.stand_in("restic", RESTIC)
        hold = self.t / "hold"

        def stop():
            while not (hold.exists() and hold.read_text().strip()):
                time.sleep(0.01)
            os.kill(int(hold.read_text()), signal.SIGTERM)
        threading.Thread(target=stop, daemon=True).start()
        self.assertEqual(self.run_script("backup.sh", HOLD=str(hold)).returncode, 143, self.out)
        self.assertNotIn("hivestash:", self.out)
        self.assertNothingSaved()
        self.assertFalse((self.t / "stage-agent").exists())

    def test_stopped_while_copying(self):  # the plain copy is deleted after the copying ended, not under its hands
        write(self.db / ".git/index.lock", "")  # keeps it waiting
        alive = []

        def stop():
            copying = None
            while not copying:
                time.sleep(0.01)
                for p in pathlib.Path("/proc").glob("[0-9]*"):
                    try:
                        if f"\0{self.t}/stage-hivestash\0" in (p / "cmdline").read_text():
                            copying, parent = p, int(re.search(r"PPid:\s+(\d+)", (p / "status").read_text())[1])
                    except OSError:
                        pass
            os.kill(parent, signal.SIGTERM)
            while pathlib.Path(f"/proc/{parent}").exists():
                time.sleep(0.01)
            alive.append(copying.exists())
        t = threading.Thread(target=stop, daemon=True)
        t.start()
        self.assertEqual(self.run_script("backup-hivestash.sh").returncode, 143, self.out)
        t.join(10)
        self.assertEqual(alive, [False])
        self.assertFalse((self.t / "stage-hivestash").exists())
        self.assertNothingSaved()

    def test_drive_fails(self):
        shutil.rmtree(self.t / "drive"); write(self.t / "drive", "not a repository")
        self.backup(fails="hivestash: exit 1")
        self.assertEqual(len(self.snapshots("local", "agent-state")), 1)
        self.restore("local")


if __name__ == "__main__":
    unittest.main()
