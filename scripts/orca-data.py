"""Reads and writes Orca's files for backup-orca.sh and restore-orca.sh, which run this as the user that owns them, never
as root: that user can put a link or a pipe anywhere in the home folder. Messages name no bot, chat or value."""
import hashlib, json, os, re, shutil, sqlite3, stat, sys, tarfile, tempfile, time

STATE = ".config/orca/profiles/local-default/profile-state.db"
# Columns and keys with a sign-in by their name. Hashes (..._hash) cannot be used to sign in and stay.
WORD = r"(?:token|secret|password|passphrase|passwd|credential|cookie|authorization|api[_-]?key|access[_-]?key|private[_-]?key)s?"
SECRET = re.compile(rf"({WORD}|webhook([_-]?url)?s?)$", re.I)
OPEN = re.compile(r"(env|environment|env_?vars|environment_?variables|headers|auth)$", re.I)  # of a record: any name can be in there
# Sign-ins inside text, as in the command or the prompt of an automation. What goes is replaced by [removed]. A short number stays (--max-tokens 500).
VALUE = r"""(?!\d{1,7}(?:\s|$))(?:"[^"]*"|'[^']*'|[^\s"'&]+)"""
IN_TEXT = [(re.compile(pattern, re.I), by) for pattern, by in (
    (r"\b(https?://)[^/@\s]+@", r"\1"),
    (r"\b([a-z][a-z+]*://)[^/@\s:]+:[^/@\s]+@", r"\1"),
    (r"\b(https?://)([^/\s\"']*hook[^/\s\"']*)/[^\s\"']*", r"\1\2/[removed]"),       # an address that is itself the sign-in
    (r"\b(https?://[^/\s\"']+)/[^\s\"']*hook[^\s\"']*", r"\1/[removed]"),
    (rf"([?&][\w.-]*(?:{WORD}|key|sig|signature|auth|code)=)[^&\s\"']*", r"\1[removed]"),
    (rf"(\bauthorization\b[\"']?\s*[:=]\s*)(?:[\"'][^\"']*|(?:bearer|basic|token)\s+[^\s\"']+|[^\s\"']+)", r"\1[removed]"),
    (r"(\bbearer\s+)[^\s\"']{6,}", r"\1[removed]"),
    (rf"((?<![\w-])--?[\w-]*{WORD}(?:\s+|=))(?!-){VALUE}", r"\1[removed]"),                # --api-key x, --auth-token=x
    (rf"(\b[\w-]*{WORD}[\"']?\s*[=:]\s*){VALUE}", r"\1[removed]"),                        # API_KEY=x, "password": "x"
    (r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[a-z]-|sk-)[\w-]{16,}", "[removed]"),
)]
# Record sets of Orca's profile, and the keys saved of each record. settings, ui, sshTargets and all others stay out.
# Connections to Slack, Linear and GitHub, and who a bot is shared with, have to be made again.
BOT = """id name hostId folder folderWorkspaceId projectId agent avatar avatarColor avatarOutfit generatedOverMascot avatarRevision
    avatarRevisionEpoch paused permissionMode homePermissionFollowed launch launchRevision notifications chatSessionId chatAgent chatStartedAt
    sidebarOrder importedFrom offerAnswers itemsSeen itemsSeenBy cancelledWaits tidyUp skillProjects templateId createdAt updatedAt"""
REPO = "displayName badgeColor repoIcon kind gitRemoteIdentity gitUsername createdAt updatedAt"
RECORDS = {
    "bots": BOT, "botsNewerAgents": BOT, "botsOverLimits": BOT,
    "folderWorkspaces": """id projectGroupId projectId name folderPath connectionId creatorProvenance botOwner linkedTask comment isArchived isUnread
        isPinned sortOrder createdWithAgent taskFolderMembers taskFolderExtraRoots lastActivityAt createdAt updatedAt""",
    "projectGroups": "id name parentPath connectionId parentGroupId createdFrom tabOrder isCollapsed color createdAt updatedAt",  # without it Orca drops folder workspaces
    "automations": """id name prompt precheck agentId runContext sourceContext bot once projectId executionTargetType executionTargetId schedulerOwner
        workspaceMode workspaceId baseBranch reuseSession timezone rrule dtstart enabled nextRunAt missedRunPolicy missedRunGraceMinutes createdAt updatedAt""",
    "projects": f"id providerIdentity sourceRepoIds {REPO}",
    "projectHostSetups": f"id projectId hostId repoId path setupState setupMethod {REPO}",
    "repos": f"id path addedAt externalWorktreeVisibilityLegacy upstream {REPO}",
}
FLAGS = ("botsPermissionDefaultMigrated", "botOrder")  # without the first, Orca takes "ask first" away from bots
EMPTY = {"slack": None, "linear": None, "github": None, "members": []}
quote = lambda name: '"' + name.replace('"', '""') + '"'


def plain(path, home):
    """path, if it is a real file with no link above it."""
    if os.path.realpath(path) != os.path.join(os.path.realpath(home), os.path.relpath(path, home)): raise ValueError("a link")
    for p in (path, path + "-wal", path + "-shm"):
        if os.path.lexists(p) and not stat.S_ISREG(os.lstat(p).st_mode): raise ValueError("not a file")
    return path


def copy(path, to, wait):
    """A consistent copy of a database that is in use, with the online-backup API."""
    end = time.monotonic() + wait
    def progress(status, remaining, total):  # without this, backup() waits for a locked database for ever
        if (remaining or status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)) and time.monotonic() > end: raise TimeoutError
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
    dst = sqlite3.connect(to, isolation_level=None)
    try: src.backup(dst, progress=progress)
    except BaseException: dst.close(); raise
    finally: src.close()
    return dst


def clean(db):
    """Empties the columns with sign-ins and says which."""
    db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
    db.execute("PRAGMA ignore_check_constraints=ON")
    db.execute("PRAGMA journal_mode=DELETE")  # one file, no -wal beside it; Orca sets its own mode again
    blanked = []
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for _, column, _, notnull, _, key in db.execute(f"PRAGMA table_info({quote(table)})").fetchall():
            if SECRET.search(column):  # a random value where it must not be empty, and may have to be unique
                db.execute(f"UPDATE {quote(table)} SET {quote(column)} = {'hex(randomblob(16))' if notnull or key else 'NULL'}")
                blanked.append(f"{table}.{column}")
    if blanked: db.execute("VACUUM")  # old values also stay in pages that are free
    return blanked


def scrub(value):
    """Without keys that hold sign-ins by their name, and without what looks like one in text."""
    if isinstance(value, dict): return {k: scrub(v) for k, v in value.items() if not SECRET.search(k) and not OPEN.match(k)}
    if isinstance(value, list): return [scrub(v) for v in value]
    if isinstance(value, str):
        for pattern, by in IN_TEXT: value = pattern.sub(by, value)
    return value


def records(db):
    saved, left_out = {}, set()
    for name, payload, version in db.execute("SELECT domain, payload, domain_version FROM profile_state_documents").fetchall():
        value = json.loads(payload)
        if name in RECORDS:
            keep = set(RECORDS[name].split())
            left_out |= {f"{name}.{k}" for r in value for k in r.keys() - keep - EMPTY.keys()}
            value = [{k: scrub(v) for k, v in r.items() if k in keep} | {k: v for k, v in EMPTY.items() if k in r} for r in value]
        elif name not in FLAGS: continue
        saved[name] = {"version": version, "value": value}
    if "bots" not in saved: raise ValueError("no list of bots")
    return saved, [n for n in sorted(left_out) if re.fullmatch(r"[A-Za-z.]{1,60}", n)]


def save(home, work, wait, name):
    """One database, or orca-records.json, to the standard output. The uncleaned copy never leaves work."""
    source = os.path.join(home, STATE if name == "orca-records.json" else f".config/orca/{name}")
    db = copy(plain(source, home), os.path.join(work, name), float(wait))
    if name == "orca-records.json":
        found, left_out = records(db)
        db.close()
        sys.stdout.write(json.dumps(found))
        if left_out: print(f"orca: {name}: not saved of a record: {', '.join(left_out)}", file=sys.stderr)
        return
    blanked = clean(db)
    db.close()
    if blanked: print(f"orca: {name}: left empty: {', '.join(blanked)}", file=sys.stderr)
    with open(os.path.join(work, name), "rb") as f: shutil.copyfileobj(f, sys.stdout.buffer)


def check(path):
    db = sqlite3.connect(path)
    try:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]: raise ValueError("damaged")
        db.execute("PRAGMA journal_mode=DELETE")  # one file, no -wal beside it
    finally: db.close()


def put_records(path, saved):
    """Into the profile of an Orca that was started once and is stopped; its settings stay."""
    db = sqlite3.connect(path, timeout=5)
    with db:
        now = int(time.time() * 1000)
        revision = 1 + int(db.execute("SELECT value FROM profile_state_meta WHERE key = 'revision'").fetchone()[0])
        db.execute("UPDATE profile_state_meta SET value = ? WHERE key = 'revision'", (str(revision),))
        for name, r in saved.items():
            if name not in RECORDS and name not in FLAGS: continue
            text = json.dumps(r["value"], ensure_ascii=False, separators=(",", ":"))
            for table in ("parts", "parts_meta"): db.execute(f"DELETE FROM profile_state_document_{table} WHERE domain = ?", (name,))
            db.execute("INSERT OR REPLACE INTO profile_state_documents VALUES (?, ?, ?, ?, ?, ?)",
                       (name, text, int(r["version"]), revision, now, hashlib.sha256(text.encode()).hexdigest()))
    db.close()


def restore(home, bot):
    """Puts back what comes as a tar file on the standard input. What was there is moved to orca-before-restore.*"""
    os.umask(0o077)
    above = [".orca", ".orca/bots", ".claude"] if bot else [".orca", ".claude", ".config", ".config/orca", os.path.dirname(os.path.dirname(STATE)), os.path.dirname(STATE)]
    for p in above + ([".claude/projects"] if bot else []):
        if os.path.islink(os.path.join(home, p)): sys.exit(f"~/{p} is a link; nothing was changed")
    state = os.path.join(home, STATE)
    if not bot and not os.path.isfile(state): sys.exit("start Orca once on this server and stop it, then run this again; nothing was changed")
    new, old = tempfile.mkdtemp(prefix="orca-restore-new.", dir=home), None
    what = "the snapshot"
    try:
        # First everything that can go wrong, beside the files in use. After that only names change.
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as tar: tar.extractall(new, filter="tar")
        databases = []
        if not bot:
            for what in sorted(set(os.listdir(f"{new}/databases")) - {"orca-records.json"}):
                check(f"{new}/databases/{what}")
                databases.append((f"{new}/databases/{what}", f"{home}/.config/orca/{what}"))
            what = "profile-state.db"
            copy(state, f"{new}/profile", 30).close()
            with open(f"{new}/databases/orca-records.json") as f: put_records(f"{new}/profile", json.load(f))
            check(f"{new}/profile")
            databases.append((f"{new}/profile", state))
            for path, _ in databases: os.chmod(path, 0o600)
        what = "the files"
        old = tempfile.mkdtemp(prefix="orca-before-restore.", dir=home)
        def put(source, target):
            if os.path.lexists(target): os.rename(target, os.path.join(old, os.path.basename(target)))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.rename(source, target)
        if bot:
            put(f"{new}/.orca/bots/{bot}", f"{home}/.orca/bots/{bot}")
            for d, _, names in os.walk(f"{new}/.claude/projects"):  # chats: only files that are missing
                for name in names:
                    target = os.path.join(home, os.path.relpath(os.path.join(d, name), new))
                    if not os.path.lexists(target): os.makedirs(os.path.dirname(target), exist_ok=True); os.rename(os.path.join(d, name), target)
        else:
            for p in (".orca/bots", ".claude/projects", ".config/orca/agent-session-attachments", ".config/orca/bot-memory-history"):
                if os.path.lexists(f"{new}/{p}"): put(f"{new}/{p}", f"{home}/{p}")
            for source, target in databases:
                for end in ("-wal", "-shm"):  # an old one would spoil the restored database
                    if os.path.lexists(target + end): os.rename(target + end, os.path.join(old, os.path.basename(target) + end))
                put(source, target)
    except Exception as e:
        print(f"{what}: {type(e).__name__}{'; nothing was changed' if not old else ''}", file=sys.stderr)
        if old: print(f"What was already replaced is in ~/{os.path.basename(old)}", file=sys.stderr)
        sys.exit(4 if old else 1)
    finally:
        shutil.rmtree(new, ignore_errors=True)
    print(f"Restored. What was there before is in ~/{os.path.basename(old)}: delete that when all is well.")


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    if command == "restore": restore(*args)
    else:
        try: save(*args)
        except Exception as e: sys.exit(f"orca: {args[-1]}: not saved ({'locked' if isinstance(e, TimeoutError) else e if type(e) is ValueError and ' ' in str(e) and len(str(e)) < 20 else type(e).__name__})")
