#!/usr/bin/env bash
# Orca part of the nightly backup: the bots' memories, items and chats, as their own restic snapshot (tag orca-bots) in
# the same encrypted repositories. backup.sh runs this as root, last, and passes the RESTIC_* settings.
# Only what is listed here is saved, so that a new kind of file, maybe a secret, stays out by itself.
# Writes nothing in the sources. Output names no bot, chat or file inside them: the end of the log goes to Telegram.
set -euo pipefail

[ -n "${RESTIC_REPOSITORY:-}" ] && [ -s "${RESTIC_PASSWORD_FILE:-}" ] || { echo "run this through backup.sh" >&2; exit 1; }
home=${BACKUP_HOME:-/home/agentops}
owner=${ORCA_OWNER:-agentops}
stage=${ORCA_STAGE:-/var/tmp/orca-backup-stage}
work=$stage.work # beside what is saved
tag=orca-bots    # a snapshot that misses something gets the tag orca-bots-bad instead
bots=$home/.orca/bots chats=$home/.claude/projects orca=$home/.config/orca
databases=(bot-items.sqlite bot-work.sqlite orchestration.db agent-session-domain.db)
[ "$EUID" -eq 0 ] || { echo "run as root" >&2; exit 1; }

trap 'rm -rf "$stage" "$work"' EXIT
trap 'exit 143' TERM INT
rm -rf "$stage" "$work"; mkdir -m 700 "$stage"; mkdir -m 711 "$work" # not -p: fails if somebody else just made it
mkdir -m 700 "$work/owner" "$work/root"; chown "$owner" "$work/owner"
rc=0
spare=$((2 ** 30)) # what always stays free on the disk

need() { # need <bytes> <folder>: there is room for so much, and the spare
  local free
  free=$(df --output=avail -B1 "$2" | tail -1)
  [ $(($1 + spare)) -le "$free" ] ||
    { echo "orca: not enough free space: needs $((($1 + spare) / 2 ** 20)) MiB, has $((free / 2 ** 20)) MiB; nothing was saved" >&2; exit 1; }
}

# Databases: copied with the online-backup API, like those of the agent state, and cleaned, by orca-data.py. That runs as
# the owner of the files, without the settings of the backup in its environment, and hands over each finished file.
# Room for three times the size: the copy, a second one to clean it, and the one that is saved.
size=0
for f in "${databases[@]}"; do
  for p in "$orca/$f" "$orca/$f-wal"; do size=$((size + $(stat -c %s "$p" 2>/dev/null || echo 0))); done
done
need $((3 * size)) "$stage"
program=$(<"$(dirname "$0")/orca-data.py")
wait=${ORCA_WAIT:-60}
for f in "${databases[@]}" orca-records.json; do
  got=0
  env -i PATH="$PATH" LANG=C.UTF-8 timeout --foreground -k 5 $((wait + 240)) setpriv --reuid="$owner" --regid="$owner" --clear-groups --no-new-privs -- \
    python3 -I -c "$program" save "$home" "$work/owner" "$wait" "$f" </dev/null >"$work/root/$f" || got=$?
  rm -f "$work/owner/$f"*
  if [ "$got" = 0 ]; then mv "$work/root/$f" "$stage/$f"; continue; fi
  [ "$got" = 1 ] || echo "orca: $f: not saved (stopped: exit $got)" >&2
  rc=1
done

paths=("$stage")
for p in "$bots" "$chats" "$orca/agent-session-attachments" "$orca/bot-memory-history"; do
  if [ -d "$p" ] && [ "$(realpath "$p")" = "$(realpath "$home")${p#"$home"}" ]; then paths+=("$p"); else
    echo "orca: ${p##*/}: not saved (no such folder, or a link)" >&2; rc=1
  fi
done

# What to take from these folders. The last line that fits a path counts; "!" takes it and everything below it.
# Of the folders directly in the first two each one is named, so that a file there stays out.
folders() { # folders <in> <characters in their names>
  local d odd=0
  for d in "$1"/*/; do
    d=${d%/}
    if [[ ! -d $d || -L $d ]]; then continue; fi
    if [[ ${d##*/} =~ ^[$2]+$ ]]; then echo "!$d"; else odd=$((odd + 1)); fi
  done
  [ "$odd" = 0 ] || { echo "orca: ${1##*/}: $odd folder$([ "$odd" = 1 ] || echo s) with an unexpected name: not saved" >&2; return 1; }
}
{ echo "$bots/*"; folders "$bots" a-z0-9-; } >"$work/root/allow" || rc=1
{ echo "$chats/*"; folders "$chats" A-Za-z0-9-; } >>"$work/root/allow" || rc=1
id='????????-????-????-????-????????????'
cat >>"$work/root/allow" <<EOF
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
!$chats/*/$id/subagents/agent-*.jsonl
!$chats/*/$id/subagents/agent-*.meta.json
$orca/agent-session-attachments/*
!$orca/agent-session-attachments/$id
$orca/agent-session-attachments/$id/*
$orca/bot-memory-history/*
!$orca/bot-memory-history/*.json
EOF
for kind in png jpg jpeg gif webp heic heif avif tiff bmp svg pdf md txt html csv json docx xlsx pptx zip mp4 mov mp3 wav m4a; do
  printf "!$orca/agent-session-attachments/$id/*.%s\n" "$kind" "${kind^^}" >>"$work/root/allow"
done
# And never these, wherever they are and in any case: a sign-in that someone put into a folder that is saved.
cat >"$work/root/never" <<'EOF'
*.key
*.pem
*.p12
*.pfx
*.ppk
*.jks
*.kdbx
*.token
*.env
.env.*
endpoint.curl
.netrc
_netrc
.npmrc
.pypirc
.git-credentials
credentials
cookies.txt
token.json
id_rsa*
id_ecdsa*
id_ed25519*
auth.json
*credentials*.json
*secret*.json
*keypair*.json
*devices*.json
EOF

save() { # exit 3: saved, but a file could not be read, as when it was deleted meanwhile
  restic backup --json --host vps --group-by host,tags --one-file-system --exclude-file "$work/root/allow" --iexclude-file "$work/root/never" "$@" "${paths[@]}"
}
value() { sed -n "s/.*\"message_type\":\"summary\".*\"$1\":\"\{0,1\}\([0-9a-f]*\).*/\1/p" "$work/root/out" | tail -1; }
[ "$rc" = 0 ] || tag=$tag-bad
if [ -d "$RESTIC_REPOSITORY" ]; then
  save --tag "$tag" --dry-run >"$work/root/out" 2>/dev/null || true
  new=$(value data_added)
  [ -n "$new" ] || { echo "orca: restic could not tell the size of the snapshot; nothing was saved" >&2; exit 1; }
  need "$new" "$RESTIC_REPOSITORY" # before compression
  echo "orca: new since the last snapshot: $((new / 2 ** 20)) MiB before compression"
fi
for try in 1 2; do
  saved=0
  save --tag "$tag" >"$work/root/out" 2>"$work/root/errors" || saved=$?
  [ "$saved" = 3 ] || break
  id=$(value snapshot_id)
  restic tag --quiet --set orca-bots-bad "${id:?}" >/dev/null # it misses something, also when the next try does not
done
if [ "$saved" = 3 ]; then
  echo "orca: some files could not be read; the rest is saved" >&2
  rc=1
elif [ "$saved" != 0 ]; then
  # Only the kind of trouble: the names of files are in the rest, and they can hold line breaks.
  why=$(grep -oiE 'already locked|no space left|wrong password|permission denied|killed' "$work/root/errors" | tail -1) || true
  echo "orca: nothing was saved: restic failed (exit $saved${why:+, $why})" >&2
  exit 1
fi

# Good and bad snapshots are counted apart, so a bad one never takes the place of a good one. backup.sh prunes on Sundays.
# By host only: snapshots with other paths are counted together.
forget() {
  restic forget --quiet --tag orca-bots --group-by host --keep-daily 7 --keep-weekly 4 --keep-monthly 6
  restic forget --quiet --tag orca-bots-bad --group-by host --keep-within 7d # counted back from the newest bad one
}
forget
if [ -n "${REMOTE_RESTIC_REPOSITORY:-}" ]; then
  # restic copy decrypts here and encrypts again with the other repository's key before rclone gets anything.
  export RESTIC_FROM_REPOSITORY=$RESTIC_REPOSITORY RESTIC_FROM_PASSWORD_FILE=$RESTIC_PASSWORD_FILE
  export RESTIC_REPOSITORY=$REMOTE_RESTIC_REPOSITORY
  restic copy --quiet --tag orca-bots --tag orca-bots-bad
  forget
fi
[ "$rc" = 0 ]
