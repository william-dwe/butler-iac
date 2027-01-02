#!/usr/bin/env bash
# Encrypted restic backup of agent state (everything under /home/agentops that is not regenerable).
# Runs as root from backup.timer. Control-plane secrets are NOT backed up: they re-render from .env + the
# dotenvx key in Ansible Vault. Live SQLite DBs are snapshotted with the online-backup API first.
# Primary repo is LOCAL (fast restores, same disk). If REMOTE_RESTIC_REPOSITORY is set (e.g. Cloudflare R2 via
# ~/.config/butler-iac/backup.env, rendered by the backup role from Ansible Vault), new snapshots are also
# `restic copy`'d there with the same retention: that is the disaster-recovery copy.
# Last, and also when something above failed, backup-hivestash.sh saves the Hivestash notes as their own snapshot,
# and after it backup-orca.sh the memories, items and chats of the Orca bots as another one.
set -euo pipefail

cfg=${BUTLER_IAC_CONFIG:-/home/ubuntu/.config/butler-iac}
[ ! -f "$cfg/backup.env" ] || { set -a; . "$cfg/backup.env"; set +a; }
export RESTIC_REPOSITORY=${RESTIC_REPOSITORY:-/home/ubuntu/backups/restic}
export RESTIC_PASSWORD_FILE=${RESTIC_PASSWORD_FILE:-$cfg/backup.pass}
home=${BACKUP_HOME:-/home/agentops}
stage=${BACKUP_STAGE:-/var/tmp/agent-backup-stage}
tag=agent-state

[ "$EUID" -eq 0 ] || { echo "run as root" >&2; exit 1; }
[ -s "$RESTIC_PASSWORD_FILE" ] || { echo "missing restic password file: $RESTIC_PASSWORD_FILE" >&2; exit 1; }
# A restic that is killed leaves its lock, and then every later forget fails. Plain "unlock" removes only locks that are
# stale (their process is gone, or older than 30 minutes), so a restic that somebody runs by hand keeps its own.
unlock() {
  local r
  for r in "$RESTIC_REPOSITORY" ${REMOTE_RESTIC_REPOSITORY:+"$REMOTE_RESTIC_REPOSITORY"}; do
    RESTIC_REPOSITORY=$r timeout -s INT -k 10 120 restic unlock >/dev/null 2>&1 || true # fails if there is no repository yet
  done
}
unlock
restic cat config >/dev/null 2>&1 || { echo "initialising repository $RESTIC_REPOSITORY"; restic init; }

# Any part failing fails the run (and alerts), and none keeps the others from running.
local_repo=$RESTIC_REPOSITORY
finish() {
  local rc=$? hive=0 orca=0
  trap - EXIT
  rm -rf "$stage" || rc=1
  export RESTIC_REPOSITORY=$local_repo
  [ "$rc" = 0 ] || unlock
  if [ -z "${stopped:-}" ]; then
    "$(dirname "$0")/backup-hivestash.sh" || { hive=$?; unlock; }
    "$(dirname "$0")/backup-orca.sh" || { orca=$?; unlock; }
    echo "agent state: exit $rc; hivestash: exit $hive; orca: exit $orca"
  fi
  [ "$rc" != 0 ] || rc=$hive
  [ "$rc" != 0 ] || rc=$orca
  exit "$rc"
}
trap finish EXIT
trap 'stopped=1; exit 143' TERM INT
rm -rf "$stage"; mkdir -p -m 700 "$stage"

# Consistent copies of every SQLite DB under the backed-up roots; originals (and -wal/-shm) are then excluded.
python3 - "$home" "$stage" <<'PY'
import os, sqlite3, sys
home, stage = sys.argv[1:3]
roots = [".hermes", ".omp", ".pi", "workspace", "data", "services"]
skip = {"hermes-agent", "cache", "logs", "node_modules", "models"}
done, failed = [], []
for r in roots:
    for d, dirs, files in os.walk(os.path.join(home, r)):
        dirs[:] = [x for x in dirs if x not in skip]
        for f in files:
            p = os.path.join(d, f)
            if not f.endswith((".db", ".sqlite", ".sqlite3")) or os.path.islink(p):
                continue
            try:
                with open(p, "rb") as fh:
                    if fh.read(16) != b"SQLite format 3\x00":
                        continue
                out = os.path.join(stage, os.path.relpath(p, "/"))
                os.makedirs(os.path.dirname(out), exist_ok=True)
                src = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=30)
                dst = sqlite3.connect(out)
                src.backup(dst)
                dst.close(); src.close()
                done.append(p)
            except Exception as e:
                failed.append((p, str(e)))
with open(os.path.join(stage, ".excluded"), "w") as ex:
    for p in done:
        ex.write("\n".join((p, p + "-wal", p + "-shm")) + "\n")
print(f"sqlite snapshots: {len(done)} ok, {len(failed)} failed (failed ones are backed up as plain files)")
for p, e in failed:
    print(f"  FAILED {p}: {e}", file=sys.stderr)
PY

restic backup --tag "$tag" --host vps --one-file-system --exclude-file "$stage/.excluded" \
  --exclude "$home/.hermes/hermes-agent" --exclude "$home/.hermes/cache" --exclude "$home/.hermes/logs" \
  --exclude "$home/.hermes/models_dev_cache.json" \
  --exclude '**/node_modules' --exclude "$stage/.excluded" \
  "$home/.hermes" "$home/.omp" "$home/.pi" "$home/workspace" "$home/data" "$home/services" "$stage"

# Retention; prune and a light integrity check once a week.
forget=(forget --tag "$tag" --keep-daily 7 --keep-weekly 4 --keep-monthly 6)
sunday=0; [ "$(date +%u)" = 7 ] && sunday=1
if [ "$sunday" = 1 ]; then restic "${forget[@]}" --prune; restic check --read-data-subset=2%; else restic "${forget[@]}"; fi
restic snapshots --tag "$tag" --latest 1 --compact

# Off-box copy (same password file for both repos; chunker params copied so dedup works across them).
if [ -n "${REMOTE_RESTIC_REPOSITORY:-}" ]; then
  export RESTIC_FROM_REPOSITORY=$RESTIC_REPOSITORY RESTIC_FROM_PASSWORD_FILE=$RESTIC_PASSWORD_FILE
  export RESTIC_REPOSITORY=$REMOTE_RESTIC_REPOSITORY
  restic cat config >/dev/null 2>&1 || { echo "initialising remote repository"; restic init --copy-chunker-params; }
  restic copy --tag "$tag"
  if [ "$sunday" = 1 ]; then restic "${forget[@]}" --prune; restic check --read-data-subset=1%; else restic "${forget[@]}"; fi
  restic snapshots --tag "$tag" --latest 1 --compact
fi
