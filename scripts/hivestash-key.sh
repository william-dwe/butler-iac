#!/usr/bin/env bash
# Key for the encrypted GitHub copy of hivestash-db. Run as ubuntu (administrator action); never prints the key.
#   scripts/hivestash-key.sh               create the key if missing, store it in Ansible Vault, set up the remote
#   scripts/hivestash-key.sh --clone DIR   restore hivestash-db from GitHub (after the key is imported)
set -euo pipefail
umask 077

repo=$(cd "$(dirname "$0")/.." && pwd)
cfg=${BUTLER_IAC_CONFIG:-/home/ubuntu/.config/butler-iac}
home=$cfg/gnupg-hivestash
vault=${VAULT_FILE:-$repo/ansible/group_vars/all/vault.yml}
db=${HIVESTASH_DB:-$(dirname "$repo")/hivestash-db}
url=${HIVESTASH_REMOTE:-gcrypt::git@github.com:william-dwe/hivestash-db.git}
var=vault_hivestash_gpg_private_key

[ "$EUID" -ne 0 ] || { echo "run as ubuntu, not root" >&2; exit 1; }
mkdir -p "$home"
g() { gpg --homedir "$home" --batch "$@"; }
fingerprint() { g --list-secret-keys --with-colons | awk -F: '$1=="fpr"{print $10; exit}'; }
settings() { # repo dir: point gcrypt at this key only
  git -C "$1" config gcrypt.gpg-args "--homedir $home"
  git -C "$1" config remote.origin.gcrypt-participants "$fp"
  git -C "$1" config remote.origin.gcrypt-signingkey "$fp"
  git -C "$1" config remote.origin.gcrypt-publish-participants false
}

if [ "${1:-}" = --clone ]; then
  dir=${2:?usage: hivestash-key.sh --clone DIR}
  fp=$(fingerprint); [ -n "$fp" ] || { echo "no key; run: ansible-playbook playbooks/init.yml --tags hivestash" >&2; exit 1; }
  git -c "gcrypt.gpg-args=--homedir $home" clone -b main "$url" "$dir"
  settings "$dir"
  printf '#!/bin/sh\nexec hivestash pre-commit\n' > "$dir/.git/hooks/pre-commit"; chmod +x "$dir/.git/hooks/pre-commit"
  exit 0
fi
[ $# -eq 0 ] || { echo "usage: $0 [--clone DIR]" >&2; exit 2; }

[ -f "$vault" ] || { echo "missing $vault" >&2; exit 1; }
command -v ansible-vault >/dev/null || { echo "ansible-vault not found" >&2; exit 1; }
fp=$(fingerprint)
if [ -z "$fp" ]; then
  # No passphrase, like the other host keys: pushes run unattended. The vault protects the copy.
  g --passphrase '' --quick-generate-key 'hivestash-db' default default never
  fp=$(fingerprint)
fi

tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
# The key travels in the environment, never in argv. An existing, different vault value is never overwritten.
cat > "$tmp/edit.py" <<'PY'
import json, os, sys
path, name = sys.argv[1], os.environ["HS_VAR"]
new = f"{name}: {json.dumps(os.environ['HS_KEY'])}"
lines = open(path).read().splitlines()
old = [l for l in lines if l.startswith(name + ":")]
if not old:
    open(path, "w").write("\n".join(lines + [new]) + "\n")
PY
printf '#!/bin/sh\nexec python3 -I "%s/edit.py" "$@"\n' "$tmp" > "$tmp/editor.sh"; chmod +x "$tmp/editor.sh"
view() { (cd "$repo/ansible" && ansible-vault view "$vault"); }
# Compare by fingerprint, so a re-export of the same key still matches.
stored_fp() {
  view | python3 -I -c 'import json,sys
for l in sys.stdin:
    if l.startswith(sys.argv[1] + ":"): print(json.loads(l.split(":",1)[1]), end="")' "$var" |
    g --show-keys --with-colons 2>/dev/null | awk -F: '$1=="fpr"{print $10; exit}'
}
if ! view | grep -q "^$var:"; then
  HS_VAR=$var HS_KEY=$(g --armor --export-secret-keys "$fp") bash -c \
    'cd "$1" && EDITOR="$2" ansible-vault edit "$3"' _ "$repo/ansible" "$tmp/editor.sh" "$vault"
fi
[ "$(stored_fp)" = "$fp" ] || { echo "VERIFY FAILED: the vault holds a different key, or none" >&2; exit 1; }
echo "key $fp is stored in the vault"

if [ -d "$db/.git" ]; then
  git -C "$db" remote get-url origin >/dev/null 2>&1 || git -C "$db" remote add origin "$url"
  settings "$db"
  echo "remote set on $db; after your first commit: git -C $db push origin main"
fi
echo "next: review and commit ansible/group_vars/all/vault.yml"
