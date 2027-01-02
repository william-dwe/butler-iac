"""Reads and writes Orca's files for backup-orca.sh and restore-orca.sh, which run this as the user that owns them, never
as root: that user can put a link or a pipe anywhere in the home folder. Messages name no bot, chat or value."""
import hashlib, json, os, re, shutil, sqlite3, stat, sys, tarfile, tempfile, time

STATE = ".config/orca/profiles/local-default/profile-state.db"
# Columns and keys with a sign-in by their name. Hashes (..._hash) cannot be used to sign in and stay.
SECRET = re.compile(r"(token|secret|password|passphrase|credentials?|cookie|api_?key|private_?key)$", re.I)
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
    """Without keys that hold sign-ins by their name, and without user, password and query in web addresses."""
    if isinstance(value, dict): return {k: scrub(v) for k, v in value.items() if not SECRET.search(k)}
    if isinstance(value, list): return [scrub(v) for v in value]
    if not isinstance(value, str): return value
    value = re.sub(r"\b(https?://)[^/@\s]+@", r"\1", value)
    value = re.sub(r"\b([a-z+]+://)[^/@\s:]+:[^/@\s]+@", r"\1", value)
    return re.sub(r"\b(https?://[^\s?]+)\?\S*(?i:token|secret|password|key)=\S*", r"\1", value)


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
    new = tempfile.mkdtemp(prefix="orca-restore-new.", dir=home)
    try:
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as tar: tar.extractall(new, filter="tar")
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
            stage = f"{new}/databases"
            for name in sorted(os.listdir(stage)):
                target = f"{home}/.config/orca/{name}"
                if name == "orca-records.json":
                    for end in ("", "-wal", "-shm"):
                        if os.path.exists(state + end): shutil.copy2(state + end, old)
                    with open(f"{stage}/{name}") as f: put_records(state, json.load(f))
                    continue
                for end in ("-wal", "-shm"):  # an old one would spoil the restored database
                    if os.path.lexists(target + end): os.rename(target + end, os.path.join(old, name + end))
                put(f"{stage}/{name}", target); os.chmod(target, 0o600)
        print(f"Restored. What was there before is in ~/{os.path.basename(old)}: delete that when all is well.")
    finally:
        shutil.rmtree(new, ignore_errors=True)


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    if command == "restore": restore(*args)
    else:
        try: save(*args)
        except Exception as e: sys.exit(f"orca: {args[-1]}: not saved ({'locked' if isinstance(e, TimeoutError) else e if type(e) is ValueError and ' ' in str(e) and len(str(e)) < 20 else type(e).__name__})")
