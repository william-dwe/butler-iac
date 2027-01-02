#!/usr/bin/env bash
# Restores what backup-orca.sh saved: restore-orca.sh <snapshot> [--bot <folder name>]. Run as root, with RESTIC_REPOSITORY
# and RESTIC_PASSWORD_FILE set. See README "Orca bots". Root writes only to a private folder. Everything in the home folder is
# done by orca-data.py as the user who owns it, so a link planted there leads to nothing that user could not change anyway.
set -euo pipefail

[ "$EUID" -eq 0 ] || { echo "run as root" >&2; exit 1; }
[ $# = 1 ] || { [ $# = 3 ] && [ "$2" = --bot ]; } || { echo "usage: $0 <snapshot> [--bot <folder name>]" >&2; exit 1; }
home=${BACKUP_HOME:-/home/agentops}
owner=${ORCA_OWNER:-agentops}
stage=${ORCA_STAGE:-/var/tmp/orca-backup-stage}
snapshot=$1 bot=${3:-}
[ $# = 1 ] || [[ $bot =~ ^[a-z0-9-]+$ ]] || { echo "no such bot" >&2; exit 1; }

tmp=$(mktemp -d "${TMPDIR:-/var/tmp}/orca-restore.XXXXXX") # readable by root only: plain text
stopped= half=
finish() {
  rm -rf "$tmp"
  if [ -n "$half" ]; then echo "The restore stopped half way. What it had already replaced is in ~/orca-before-restore.* (the newest)." >&2; fi
  if [ -n "$stopped" ] && [ -n "$half" ]; then
    echo "Orca was not started. Run this again, or move the old files back; then: systemctl start orca-server.service" >&2
  elif [ -n "$stopped" ]; then systemctl start orca-server.service; fi
}
trap finish EXIT
trap 'exit 143' TERM INT

as_owner() { env -i PATH="$PATH" LANG=C.UTF-8 setpriv --reuid="$owner" --regid="$owner" --clear-groups --no-new-privs -- "$@"; }
program=$(<"$(dirname "$0")/orca-data.py")

only=()
if [ -n "$bot" ]; then
  folder=$(printf %s "$home/.orca/bots/$bot" | tr -c 'A-Za-z0-9' -) # Claude's folder for chats that ran in the bot's folder
  only=(--include "$home/.orca/bots/$bot" --include "$home/.claude/projects/$folder")
fi
restic restore "$snapshot" --target "$tmp/all" "${only[@]}" >/dev/null
if [ -n "$bot" ]; then
  [ -d "$tmp/all$home/.orca/bots/$bot" ] || { echo "no such bot in this snapshot" >&2; exit 1; }
else
  [ -d "$tmp/all$stage" ] || { echo "this is not a snapshot of the Orca bots" >&2; exit 1; }
  mv "$tmp/all$stage" "$tmp/databases"
  stopped=1
  systemctl stop orca-server.service
fi
parts=()
for p in .orca .claude .config; do [ ! -d "$tmp/all$home/$p" ] || parts+=("$p"); done
[ -n "$bot" ] || parts+=(-C "$tmp" databases)
half=1 code=0
tar -cf - -C "$tmp/all$home" "${parts[@]}" | as_owner python3 -I -c "$program" restore "$home" "$bot" || code=$?
case $code in 0 | 1) half= ;; esac # 1: it found a problem before it changed anything
exit "$code"
