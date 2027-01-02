#!/usr/bin/env bash
# Hivestash part of the nightly backup: the notes repository and serve's approvals and proposals, as their own restic
# snapshot (tag hivestash) in the same encrypted repositories. backup.sh runs this as root and passes the RESTIC_* settings.
# Takes no lock and writes nothing in the sources. Output names no note: the end of the log goes to Telegram.
set -euo pipefail

[ -n "${RESTIC_REPOSITORY:-}" ] && [ -s "${RESTIC_PASSWORD_FILE:-}" ] || { echo "run this through backup.sh" >&2; exit 1; }
db=${HIVESTASH_DB:-/home/ubuntu/services/hivestash-db}
state=${HIVESTASH_STATE_DIR:-/var/lib/docker/volumes/butler-iac_hivestash_state/_data}
stage=${HIVESTASH_STAGE:-/var/tmp/hivestash-backup-stage} # the path of the snapshot: another one starts a new retention group
tag=hivestash
[ "$EUID" -eq 0 ] || { echo "run as root" >&2; exit 1; }
cd / # not inside a repository whose settings Git would read

rm -rf "$stage"; mkdir -m 700 "$stage" # not -p: fails if somebody else just made it
check=$(mktemp -d)
trap 'rm -rf "$stage" "$check"' EXIT
trap 'exit 143' TERM INT

# Copy, and keep the copy only if nothing changed from before it to after it (inode, size, mtime, ctime of every file)
# and no Git lock was there. Otherwise try again. Exit 3: copied unchanged, but a lock stayed for the whole wait.
rc=0
python3 -I - "$db" "$state" "$stage" "${HIVESTASH_WAIT:-60}" <<'PY' || rc=$?
import os, re, shutil, stat, sys, time
db, state, stage, wait = *sys.argv[1:4], float(sys.argv[4])

class Changed(Exception): pass
class Refused(Exception): pass

def keep_note(rel):  # .env files are no notes (the database's .gitignore lists them) and hold secrets
    name = os.path.basename(rel)
    return rel.startswith(".git/") or not (name == ".env" or name.startswith(".env."))

def keep_state(rel):  # a list of what to take, so that a new kind of secret file stays out by itself
    return re.fullmatch(r"approved-skills\.json|skill-proposals(/[0-9a-f]{32}\.json)?", rel) is not None

def fail(e): raise e

def walk(top, keep, out=None):
    """What is under top, by path; with out, also copied there. Links are never followed."""
    seen, dirs, size = {}, [], 0
    if not stat.S_ISDIR(os.lstat(top).st_mode): raise Refused("not a folder")
    dev = os.lstat(top).st_dev
    for d, subdirs, names, fd in os.fwalk(top, onerror=fail, follow_symlinks=False):
        rel = lambda n: os.path.normpath(os.path.join(os.path.relpath(d, top), n))
        here = os.fstat(fd)
        if here.st_dev != dev: raise Refused("another disk is mounted inside")
        if out:
            os.makedirs(os.path.join(out, rel(".")), mode=0o700, exist_ok=True)
            dirs.append((os.path.join(out, rel(".")), here))
        seen[rel(".")] = (here.st_mode, here.st_uid, here.st_gid)
        found = [n for n in subdirs + names if keep(rel(n))]
        subdirs[:] = [n for n in subdirs if n in found]
        for n in found:
            r, s = rel(n), os.stat(n, dir_fd=fd, follow_symlinks=False)
            kind = stat.S_IFMT(s.st_mode)
            if kind == stat.S_IFDIR: continue
            if kind not in (stat.S_IFREG, stat.S_IFLNK): continue  # a socket or pipe has no content
            if kind == stat.S_IFLNK and (keep is keep_state or r == ".git" or r.startswith(".git/") and not r.startswith(".git/hooks/")):
                raise Refused("a link stands where a file or folder should be")
            key = lambda s: (s.st_mode, s.st_uid, s.st_gid, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            seen[r] = key(s); size += s.st_size
            if not out: continue
            to = os.path.join(out, r)
            if kind == stat.S_IFLNK:
                os.symlink(os.readlink(n, dir_fd=fd), to); os.lchown(to, s.st_uid, s.st_gid)
                continue
            with open(os.open(n, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as src, open(to, "xb") as dst:
                if key(os.fstat(src.fileno())) != key(s): raise Changed
                shutil.copyfileobj(src, dst)
                os.fchown(dst.fileno(), s.st_uid, s.st_gid); os.fchmod(dst.fileno(), stat.S_IMODE(s.st_mode))
            os.utime(to, ns=(s.st_atime_ns, s.st_mtime_ns))
    for p, s in reversed(dirs):
        os.chown(p, s.st_uid, s.st_gid); os.chmod(p, stat.S_IMODE(s.st_mode)); os.utime(p, ns=(s.st_atime_ns, s.st_mtime_ns))
    return seen, size

def locked(notes): return any(p.startswith(".git/") and p.endswith(".lock") for p in notes)

def attempt(last):
    global where
    where = "state"
    if not os.path.lexists(os.path.join(state, "private.db")): raise Refused("this is not serve's state folder (no private.db)")
    s1, size2 = walk(state, keep_state)
    where = "notes"
    n1, size = walk(db, keep_note)
    if not {".git/HEAD", ".git/objects", ".git/refs"} <= n1.keys(): raise Refused("not a Git repository of its own")
    if ".git/objects/info/alternates" in n1: raise Refused("part of its history is in another folder")
    if locked(n1) and not last: raise Changed
    for part in ("notes", "state"): shutil.rmtree(os.path.join(stage, part), ignore_errors=True)  # of the last attempt
    # Twice: the plain copy, and a first snapshot of nearly the same size in the local repository on the same disk.
    if 2 * (size + size2) > shutil.disk_usage(stage).free - 2**30: raise Refused("not enough free space (twice the size and 1 GiB)")
    time.sleep(0.05)  # longer than a tick of the file times, so that any later change shows
    n2 = walk(db, keep_note, os.path.join(stage, "notes"))[0]
    where = "state"
    s2 = walk(state, keep_state, os.path.join(stage, "state"))[0]
    if not n1 == n2 == walk(db, keep_note)[0] or not s1 == s2 == walk(state, keep_state)[0]: raise Changed
    return n1, s1, size + size2

end = time.monotonic() + wait
while True:
    last = time.monotonic() > end
    try:
        for top in (db, state):
            where = "notes" if top == db else "state"
            os.lstat(top)
    except OSError as e:
        sys.exit(f"hivestash {where}: {e.strerror}")
    try:
        notes, kept, size = attempt(last)
        break
    except (Changed, FileNotFoundError):  # a file went away while walking
        if last: sys.exit("hivestash: the files kept changing; nothing was copied")
        time.sleep(0.5)
    except Refused as e: sys.exit(f"hivestash {where}: {e}")
    except OSError as e: sys.exit(f"hivestash {where}: {e.strerror}")
print(f"hivestash: copied {len(notes)} entries of the notes and {sum(p.endswith('.json') for p in kept)} state files, {size / 2**20:.1f} MiB")
if "approved-skills.json" not in kept: print("hivestash: no approved-skills.json (normal only if no skill was ever approved)")
if locked(notes):
    print("hivestash: a Git lock stayed in the notes for the whole wait: a commit may be stuck", file=sys.stderr)
    sys.exit(3)
PY
[ "$rc" = 0 ] || [ "$rc" = 3 ] || exit 1

# Check the history with an empty Git folder of our own that borrows the copied objects and refs. The settings and
# hooks of the notes belong to another user and are never used as root.
history_ok() {
  local format
  format=$(safe_git config --no-includes --file "$stage/notes/.git/config" extensions.objectformat || echo sha1)
  safe_git init -q --bare --template= --object-format="$format" "$check/git" || return 1
  for f in HEAD refs packed-refs shallow; do
    [ ! -e "$stage/notes/.git/$f" ] || { rm -rf "$check/git/$f"; cp -R "$stage/notes/.git/$f" "$check/git/$f"; } || return 1
  done
  safe_git --git-dir="$check/git" rev-parse -q --verify 'HEAD^{commit}' && safe_git --git-dir="$check/git" fsck --full --no-dangling
}
safe_git() {
  env -i PATH="$PATH" HOME="$check" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
    GIT_OBJECT_DIRECTORY="$stage/notes/.git/objects" git "$@"
}
history_ok >/dev/null 2>&1 || { echo "hivestash: git fsck found damage in the notes; the copy is saved as it is" >&2; rc=1; }

tags=(--tag "$tag")
[ "$rc" = 0 ] || tags+=(--tag "$tag-bad") # so that a restore can pass it over
nameless() { grep -vF -- "$stage" || true; } # drops lines that name a file
restic backup --quiet "${tags[@]}" --host vps "$stage" 2>&1 | nameless

# A bad run forgets nothing, so good snapshots stay for as long as runs keep failing. The next good run counts the bad
# ones like any other, and they can then take the place of good ones. backup.sh prunes on Sundays.
forget() { [ "$rc" != 0 ] || restic forget --quiet --tag "$tag" --keep-daily 7 --keep-weekly 4 --keep-monthly 6; }
forget
if [ -n "${REMOTE_RESTIC_REPOSITORY:-}" ]; then
  # restic copy decrypts here and encrypts again with the other repository's key before rclone gets anything.
  export RESTIC_FROM_REPOSITORY=$RESTIC_REPOSITORY RESTIC_FROM_PASSWORD_FILE=$RESTIC_PASSWORD_FILE
  export RESTIC_REPOSITORY=$REMOTE_RESTIC_REPOSITORY
  restic copy --quiet --tag "$tag"
  forget
fi
[ "$rc" = 0 ]
