#!/usr/bin/env bash
# Orca part of the nightly backup: the bots' memories, items and chats, as their own restic snapshot (tag orca-bots) in
# the same encrypted repositories. backup.sh runs this as root, last, and passes the RESTIC_* settings.
# Only what is listed here is saved, so that a new kind of file, maybe a secret, stays out by itself.
# Writes nothing in the sources. Output names no bot, chat or file inside them: the end of the log goes to Telegram.
set -euo pipefail

[ -n "${RESTIC_REPOSITORY:-}" ] && [ -s "${RESTIC_PASSWORD_FILE:-}" ] || { echo "run this through backup.sh" >&2; exit 1; }
home=${BACKUP_HOME:-/home/agentops}
stage=${ORCA_STAGE:-/var/tmp/orca-backup-stage}
tag=orca-bots
bots=$home/.orca/bots chats=$home/.claude/projects orca=$home/.config/orca
databases=(bot-items.sqlite bot-work.sqlite orchestration.db agent-session-domain.db)
[ "$EUID" -eq 0 ] || { echo "run as root" >&2; exit 1; }

rm -rf "$stage"; mkdir -m 700 "$stage" # not -p: fails if somebody else just made it
lists=$(mktemp -d)
trap 'rm -rf "$stage" "$lists"' EXIT
trap 'exit 143' TERM INT
rc=0
spare=$((2 ** 30)) # what always stays free on the disk

need() { # need <bytes> <folder>: there is room for so much, and the spare
  local free
  free=$(df --output=avail -B1 "$2" | tail -1)
  [ $(($1 + spare)) -le "$free" ] ||
    { echo "orca: not enough free space: needs $((($1 + spare) / 2 ** 20)) MiB, has $((free / 2 ** 20)) MiB; nothing was saved" >&2; exit 1; }
}

# Databases: copied with the online-backup API, like those of the agent state. Twice the size: one copy, and one to clean it.
size=0
for f in "${databases[@]}"; do
  for p in "$orca/$f" "$orca/$f-wal"; do size=$((size + $(stat -c %s "$p" 2>/dev/null || echo 0))); done
done
need $((2 * size)) "$stage"
python3 -I - "$orca" "$stage" "${ORCA_WAIT:-60}" "${databases[@]}" <<'PY' || rc=1
import os, re, sqlite3, sys, time
orca, stage, wait, names = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4:]
# Columns with a sign-in by their name. Hashes (..._hash) cannot be used to sign in and stay.
SECRET = re.compile(r"(token|secret|password|credentials?|api_?key|private_?key)$", re.I)
quote = lambda name: '"' + name.replace('"', '""') + '"'

def copy(name):
    end = time.monotonic() + wait
    def progress(status, remaining, total):  # without this, backup() waits for a locked database for ever
        if remaining or status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            if time.monotonic() > end: raise TimeoutError
    src = sqlite3.connect(f"file:{orca}/{name}?mode=ro", uri=True, timeout=1)
    dst = sqlite3.connect(os.path.join(stage, name), isolation_level=None)
    try:
        src.backup(dst, progress=progress)
        dst.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        dst.execute("PRAGMA journal_mode=DELETE")  # one file, no -wal beside it; Orca sets its own mode again
        blanked = []
        for (table,) in dst.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            for _, column, _, notnull, _, _ in dst.execute(f"PRAGMA table_info({quote(table)})").fetchall():
                if SECRET.search(column):
                    dst.execute(f"UPDATE {quote(table)} SET {quote(column)} = {chr(39) * 2 if notnull else 'NULL'}")
                    blanked.append(f"{table}.{column}")
        if blanked:
            dst.execute("VACUUM")  # old values also stay in pages that are free
            print(f"orca: {name}: left empty: {', '.join(blanked)}")
    finally:
        dst.close(); src.close()

failed = False
for name in names:
    try:
        copy(name)
    except Exception as e:
        failed = True
        for end in ("", "-journal", "-wal", "-shm"):
            if os.path.exists(os.path.join(stage, name + end)): os.remove(os.path.join(stage, name + end))
        print(f"orca: {name}: not saved ({'locked' if isinstance(e, TimeoutError) else type(e).__name__})", file=sys.stderr)
sys.exit(failed)
PY

paths=("$stage")
for p in "$bots" "$chats" "$orca/agent-session-attachments" "$orca/bot-memory-history"; do
  if [ -d "$p" ] && [ ! -L "$p" ]; then paths+=("$p"); else echo "orca: ${p##*/}: not saved (no such folder)" >&2; rc=1; fi
done

# What to take from these folders. The last line that fits a path counts; "!" takes it and everything below it.
id='????????-????-????-????-????????????'
cat >"$lists/allow" <<EOF
$bots/*/*
!$bots/*/SOUL.md
!$bots/*/MEMORY.md
!$bots/*/AGENTS.md
!$bots/*/CLAUDE.md
!$bots/*/bot.json
!$bots/*/memory
!$bots/*/skills
!$bots/*/import
!$bots/*/.agents
!$bots/*/.claude
$bots/*/.agents/*
$bots/*/.claude/*
!$bots/*/.agents/skills
!$bots/*/.claude/skills
$chats/*/*
!$chats/*/*.jsonl
!$chats/*/memory
$chats/*/memory/*
!$chats/*/memory/*.md
!$chats/*/$id
$chats/*/$id/*
!$chats/*/$id/tool-results
!$chats/*/$id/subagents
$chats/*/$id/subagents/*
!$chats/*/$id/subagents/agent-*
$orca/bot-memory-history/*
!$orca/bot-memory-history/*.json
EOF
# And never these, wherever they are and in any case: a sign-in that someone put into a folder that is saved.
cat >"$lists/never" <<'EOF'
*.key
*.pem
*.p12
*.pfx
*.token
.env
.env.*
id_rsa*
id_ecdsa*
id_ed25519*
auth.json
*credentials*.json
*secret*.json
*keypair*.json
*devices*.json
EOF

tags=(--tag "$tag")
[ "$rc" = 0 ] || tags+=(--tag "$tag-bad")
nameless() { grep -vF -e "$home" -e "$stage" || true; } # drops lines that name a file
save() { # exit 3: saved, but a file could not be read, as when it was deleted meanwhile
  restic backup --host vps --group-by host,tags --one-file-system --exclude-file "$lists/allow" --iexclude-file "$lists/never" "$@" "${paths[@]}"
}
if [ -d "$RESTIC_REPOSITORY" ]; then
  new=$(save "${tags[@]}" --dry-run --json 2>/dev/null | sed -n 's/.*"data_added":\([0-9]*\).*/\1/p' | tail -1) || true
  [ -n "$new" ] || { echo "orca: restic could not tell the size of the snapshot; nothing was saved" >&2; exit 1; }
  need "$new" "$RESTIC_REPOSITORY" # before compression
  echo "orca: new since the last snapshot: $((new / 2 ** 20)) MiB before compression"
fi
saved=0
save "${tags[@]}" --quiet 2>&1 | nameless || saved=$?
if [ "$saved" = 3 ]; then
  saved=0
  save "${tags[@]}" --quiet 2>&1 | nameless || saved=$?
  if [ "$saved" = 3 ]; then
    echo "orca: some files could not be read; the rest is saved" >&2
    restic tag --quiet --tag "$tag" --add "$tag-bad" latest 2>&1 | nameless
    rc=1 saved=0
  fi
fi
[ "$saved" = 0 ] || exit 1

# As in the Hivestash part, a bad run forgets nothing. backup.sh prunes on Sundays. By host only: snapshots with other
# paths or with the tag -bad are counted together.
forget() { [ "$rc" != 0 ] || restic forget --quiet --tag "$tag" --group-by host --keep-daily 7 --keep-weekly 4 --keep-monthly 6; }
forget
if [ -n "${REMOTE_RESTIC_REPOSITORY:-}" ]; then
  # restic copy decrypts here and encrypts again with the other repository's key before rclone gets anything.
  export RESTIC_FROM_REPOSITORY=$RESTIC_REPOSITORY RESTIC_FROM_PASSWORD_FILE=$RESTIC_PASSWORD_FILE
  export RESTIC_REPOSITORY=$REMOTE_RESTIC_REPOSITORY
  restic copy --quiet --tag "$tag"
  forget
fi
[ "$rc" = 0 ]
