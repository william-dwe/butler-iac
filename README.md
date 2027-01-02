# butler-iac

VPS infrastructure for Hermes Agent dashboard, Butler dashboard and API, 9router LLM router, and Headroom prompt-compression sidecar.

![personal-agent-infra architecture](docs/architecture.svg)

Interactive version with summary cards: [docs/architecture.html](docs/architecture.html). Ownership and agent rules live in [AGENTS.md](AGENTS.md).

## Hermes is stopped

The four Hermes services have `replicas: 0` in `manifests/hermes/compose.yml`, so GitOps removes their containers and does not start them. `~/.hermes`, the volumes, the images, the `.env` keys and the backup are kept. The rest of this file still describes Hermes as running.

- **Gone for now:** the dashboard (`hermes.` answers 502), WebUI and Hermex (`chat.` answers 502), chat with the agents over Telegram and Lark, and the librarian. Butler review decisions stay "Queued — not delivered".
- **Review queue:** the timer still runs and the script exits at once. The Hermes probes in Grafana are red; nothing alerts on them.
- **Alerts:** Telegram Bot API only. The Hermes fallback cannot work, so a message whose Bot API call fails is logged as `NOT delivered`. The disk/memory alert is retried every 5 minutes and a GitOps failure alerts again on the next failed run. A backup, Docker cleanup, browser watchdog, task reminder or deploy success message is lost.
- **Start it again:** revert the commit that added this section.

## Components

| Component | Runs as / network | Reach it at |
|---|---|---|
| Hermes gateway + dashboard | Docker containers `hermes-gateway`, `hermes-dashboard` (`manifests/hermes/compose.yml`) | `http://<tailscale-ip>:9119` |
| Hermes WebUI (Hermex Android client) | Docker container `hermes-webui` (`manifests/hermes/compose.yml`); loopback `:8787`, proxied by Caddy | `https://chat.williamwibowo.com` |
| Streamed Chromium | Docker container `browser` (`manifests/browser/compose.yml`); loopback `:3010`, proxied by Caddy; profile volume `browser_config` holds logged-in cookies; CDP `:9222` unpublished | `https://browser.williamwibowo.com` (basic auth `browser` / `BROWSER_PASSWORD`) |
| 9router | Docker container (`manifests/9router/compose.yml`); published host port | `http://<tailscale-ip>:20128` |
| Headroom | `manifests/headroom/compose.yml`; Docker `app-network` only | `http://headroom:8787` |
| Butler dashboard + API | `manifests/butler/compose.yml` (GHCR digests); backend joins `app-network` for 9router | Caddy `https://butler.williamwibowo.com` -> host loopback `:3100` (Caddy sets the `Tailscale-User-Login` identity header) |
| Website (william-portfolio) | Docker container `portfolio` (`manifests/portfolio/compose.yml`, public GHCR image pinned by digest; CI in the site repo bumps it); loopback `:3200`, proxied by Caddy on the NIC address; apex/www records proxied by Cloudflare, UFW admits only Cloudflare ranges | `https://williamwibowo.com` (`www` redirects) |
| Env editor API | systemd `env-set-api.service` (`scripts/env-set-api.py`, loopback `:8791`, user `ubuntu`); Caddy routes `butler.williamwibowo.com/_env/*` to it; writes via `dotenvx set` (public key only) commits `.env`, then pushes it through `scripts/git-sync.sh --push-env`; GitOps applies it within about a minute. A new key is registered by committing `KEY=` to `.env.example` and a `${KEY}` reference in the compose file: no allowlist edit or manual render | Butler dashboard page (see `docs/butler-env-page.md`) |
| Orca server | systemd `orca-server.service` (role `orca`, `init.yml --tags orca`), user `agentops`, port `6768`; UFW keeps it tailnet-only | Orca desktop/mobile apps: `sudo -u agentops -H orca-ide pair --address <tailscale-ip>` |
| Caddy (reverse proxy) | Docker container (`manifests/caddy/`, host network, custom build with the Cloudflare DNS plugin); one block per service in `manifests/caddy/Caddyfile`, private = bound to the Tailscale IP; DNS from Terraform (`terraform/stacks/cloudflare`; `*.williamwibowo.com` -> Tailscale IP) | `https://<name>.williamwibowo.com` |

## Quick start (new VPS)

> **Prerequisite:** Install Git and configure GitHub SSH access before cloning or deploying.
>
> ```bash
> sudo apt update && sudo apt install -y git openssh-client
> ssh-keygen -t ed25519 -C "you@example.com"
> cat ~/.ssh/id_ed25519.pub
> # Add output at https://github.com/settings/ssh/new, then verify:
> ssh -T git@github.com
> ```

Install Ansible and Git on the control node. Run locally from the new VPS, or target it over SSH from a laptop:

```bash
sudo apt-get install -y ansible git
```

Create the vault on the old VPS. `ansible/secret.txt` is one git-ignored line; store it in a password manager. `vault.yml` is ciphertext safe to commit.

```bash
cd ansible
(umask 077; openssl rand -base64 32 > secret.txt)
sudo cat ~/.config/butler-iac/dotenvx.keys | python3 -c 'import json,sys; print("vault_dotenvx_private_key: " + json.dumps(sys.stdin.read()))' | ansible-vault encrypt --output group_vars/all/vault.yml
```

On the new VPS, clone this repo, write same one-line `ansible/secret.txt` with mode `0600`, then initialize host and deploy services. `butler-deploy` requires Hermes SSH access authorized for private Butler repo.

```bash
cd ansible
ansible-playbook playbooks/init.yml
ansible-playbook playbooks/services.yml
ansible-playbook playbooks/services.yml --tags butler-deploy
```

From a laptop:

```bash
ansible-playbook -i '<host>,' -u ubuntu playbooks/init.yml
ansible-playbook -i '<host>,' -u ubuntu playbooks/services.yml
ansible-playbook -i '<host>,' -u ubuntu playbooks/services.yml --tags butler-deploy
```

Add `-K` when sudo needs password. `init.yml` pauses for interactive Tailscale login. `services.yml` prepares hosts for Hermes and renders `~/.config/butler-iac/stack.env`; containers (including 9router and Headroom) are started by the `gitops-pull-apply` timer from the root `docker-compose.yml`. `--tags butler-deploy` renders `stack.env` and extracts the Butler CLI. Use `--tags <name>` to run another area.

`ansible/inventory.yml` holds environment-specific non-secret values (`admin_user`, `agent_user`, dashboard user, checkout path, repo URL, runtime env path). It also defines `butler_repo_url`, `butler_dir`, `butler_deploy_ref`, `wiki_repo_url`, and `wiki_dir`. Override them in another inventory for a different VPS. `init.yml` orders host prerequisites: `common`, `tailscale`, `hermes`, `devtools`, then `dotenvx`. `services.yml --tags butler-deploy` renders `stack.env` and extracts the Butler CLI for Butler at `butler_deploy_ref`. `main` deploys latest upstream `main`; use a tag or commit for repeatable deployment. `backup.yml` and `restore.yml` own migration orchestration.
`init.yml` installs `omp` at `/home/<admin_user>/.local/bin/omp` and links it at `/usr/local/bin/omp`.


Redeploy configured Butler ref:

```bash
ansible-playbook playbooks/services.yml --tags butler-deploy
```

Then enable the review timer manually (Hermes itself runs as Compose; start it with `ansible-playbook playbooks/services.yml --tags hermes`):

```bash
systemctl enable --now butler-review-queue.timer
```

## Scripts

| Script | Purpose |
|---|---|
| `scripts/hermes-sudo.sh on\|off\|status` | Manage Hermes passwordless sudo grant. |
| `scripts/butler.sh restart\|down\|status\|logs` | Scoped Butler Compose control. Deploy through `ansible-playbook playbooks/services.yml --tags butler-deploy`. |
| `scripts/dotenv-env.sh render\|status` | Decrypt committed `.env` into `~/.config/butler-iac/runtime.env`, or report setup status without values. |
| `scripts/docker-cleanup.sh --dry-run` | Shows what the weekly Docker cleanup would remove. See [Disk cleanup](#disk-cleanup). |
| `scripts/browser-watchdog.sh` | Closes Chrome tabs whose renderer stopped answering (`BROWSER_WATCHDOG_DRY=1` only reports) and alerts through Hermes. Run by `browser-watchdog.timer` every 10 min. |
| `scripts/gh-secrets-sync.sh [--dry-run] [owner/repo ...]` | Push `vault_butler_iac_app_id/key` from Ansible Vault to the repo's `BUTLER_IAC_APP_ID/KEY` Actions secrets (needed by the `bump` job). Run as `ubuntu`. |

## Playwright MCP troubleshooting

Hermes reaches the shared Chrome only through `http://playwright-mcp:8931/mcp`. `172.30.50.10:9223` (CDP) is on `browser-net` and unreachable from Hermes by design; a timeout there says nothing about the browser.

**Uploads.** `playwright-mcp` reads upload files from its own filesystem, so `job-apply-agent/assets/upload` is mounted read-only into it twice:

| Client | Allowed upload path |
|---|---|
| Declares MCP roots (Claude Code sends its working directory) | `<client root>/assets/upload/...`; the client must run in `/home/agentops/workspace/repos/job-apply-agent`, which is mounted at the same path |
| Declares no roots | `/home/node/files/...` |

`outside allowed roots` means the path is not under the client's first root. Only `assets/upload` is visible to the server, not the rest of the repo.

| Symptom | Meaning | Action |
|---|---|---|
| `initializeServer: Timeout 30000ms exceeded` on every tool call | A tab's renderer is hung (often after Chrome hit the 2 GB cap); `playwright-mcp` attaches to every tab and waits for all of them | Close the hung tab: `browser-watchdog.timer` does it within ~10 min, or `BROWSER_WATCHDOG_DRY=1 scripts/browser-watchdog.sh` to look, or close it in `https://browser.williamwibowo.com`. Restarting `playwright-mcp` does not help |
| Connection refused / DNS failure for `playwright-mcp` | The MCP container is down | `docker restart playwright-mcp` |
| `https://browser.williamwibowo.com` is dead | Chrome is down | Restart `browser` and `browser-cdp-bridge` (tabs are lost, the `browser_config` profile and logins stay) |

After bumping the `playwright-mcp` or Chrome digest, run a real `browser_tabs list`; a running container does not prove the tools work.

## Migration (existing VPS)

State migration stops Hermes, review timer, and all containers while archiving. Archives contain plaintext secrets from Hermes `.env`, librarian token, OMP user state, and 9router state; keep only in git-ignored `ansible/backups/`, then delete after migration.

```bash
# Old VPS
cd ansible && ansible-playbook playbooks/backup.yml

# New VPS, after init.yml and services.yml
ansible-playbook playbooks/restore.yml -e backup_file=backups/<name>.tar.zst
```

## Secrets

`.env` at repo root IS committed to this public repo, and that is intentional: it holds [dotenvx](https://dotenvx.com)-encrypted values (`KEY=encrypted:...`), not plaintext. The only secret-bearing runtime file is private key `~/.config/butler-iac/dotenvx.keys`, root-owned mode `0600`, generated once on VPS; its only copy outside VPS is Ansible Vault ciphertext `ansible/group_vars/all/vault.yml`, decryptable only with git-ignored one-line `ansible/secret.txt`. The `dotenvx` Ansible role installs the dotenvx CLI and a global (machine-level) git clean filter (`dotenvx protect`) that blocks committing plaintext `.env*` on this machine as a safety net.

`scripts/dotenv-env.sh render` (root only) decrypts `.env` using the private key, drops stale `TAILSCALE_IP`/`BUTLER_ORIGIN`/`BUTLER_WEB_ORIGIN` lines, injects current host-derived values for those three, and atomically installs root-owned `~/.config/butler-iac/runtime.env` mode `0600`. It never prints secret values. The `dotenvx` and `butler` Ansible roles call it automatically. `scripts/dotenv-env.sh status` reports CLI/key/render state without values.

### Hivestash GPG key

`hivestash-db` is pushed to a private GitHub repository encrypted with `git-remote-gcrypt`. Its key lives in `~/.config/butler-iac/gnupg-hivestash` (`ubuntu`, `0700`); the copy off this VPS is `vault_hivestash_gpg_private_key` in Ansible Vault. Keep `ansible/secret.txt` in a password manager: without it, or the key, the GitHub copy is unreadable.

- **Once, as administrator:** `scripts/hivestash-key.sh` creates the key if missing and stores it in the vault without printing it. Then commit `vault.yml`.
- **New VPS:** `init.yml` (tag `hivestash`) imports the key from the vault, clones `hivestash` and builds the command. Then run `scripts/hivestash-key.sh --clone <dir>` to restore `hivestash-db`.

### Restore key from old VPS

Transferring `~/.config/butler-iac/dotenvx.keys` from an old VPS to a new one is an administrator-only, guided console action; it requires a manual authorization step on the old VPS and is not automated by Ansible or any script in this repo.

To add or rotate a secret, an administrator with the encrypted `.env` checked out runs, on a trusted terminal, never in chat:

```bash
dotenvx set SOME_KEY 'the-value' -f .env
```

This re-encrypts in place using the public key already embedded in `.env`'s header; it does not require the private key and does not decrypt anything else in the file. Commit the updated ciphertext normally, then request an approved `scripts/dotenv-env.sh render` run on the VPS. Keep `TAILSCALE_IP`, `BUTLER_ORIGIN`, and `BUTLER_WEB_ORIGIN` out of manual edits; the renderer supplies them from live host state.

To inspect decrypted values locally (admin only, never for agents):

```bash
dotenvx decrypt -f .env -fk ~/.config/butler-iac/dotenvx.keys --stdout
```

## Backups

A daily encrypted [restic](https://restic.net) backup of agent state runs from `backup.timer` (03:30, role `backup`, `scripts/backup.sh`, root). It covers `/home/agentops/{.hermes,.omp,.pi,workspace,data,services}` minus regenerable bulk (`hermes-agent`, caches, logs, `node_modules`, models). Live SQLite DBs are snapshotted with the online-backup API first. Control-plane secrets are not included: they re-render from the committed `.env` plus the dotenvx key in Ansible Vault. Retention: 7 daily, 4 weekly, 6 monthly; weekly prune and a 2% integrity check.

- **Repository:** `/home/ubuntu/backups/restic` (local, same disk: protects against mistakes, NOT disk loss). Password: `~/.config/butler-iac/backup.pass` (root 0600). It is installed from Ansible Vault (`vault_backup_password` in `ansible/group_vars/all/vault.yml`, like the dotenvx key) so backups stay readable if the host is lost; if that variable is undefined the role generates a password once on the host and reminds you to add it to the vault. Add it with `cd ansible && ansible-vault edit group_vars/all/vault.yml` (new line `vault_backup_password: "<contents of backup.pass>"`), then re-run `--tags backup`.
- **Off-box (Google Drive via rclone):** after each local backup, new snapshots are `restic copy`'d to the Drive folder `agent-state` with the same retention (scope `drive.file`: the token only sees files the backup created; Drive trash is disabled so prunes free quota). **First-time login, on the VPS:** `sudo scripts/gdrive-relogin.sh --setup` asks for the OAuth client id/secret (Cloud Console → Credentials; the Drive API must be enabled in that project, the consent screen should be **In production** or tokens expire after 7 days, and a Web-application client must list `http://127.0.0.1:53682/` as a redirect URI), prints a consent link, and takes the address you paste back (it ends on a 'site can't be reached' page; copy it from the address bar). It writes root-only `rclone.conf` + `backup.env`; the next backup initialises the Drive repo. Optionally seed the same values from Ansible Vault (`vault_gdrive_client_id`, `vault_gdrive_client_secret`, `vault_gdrive_token`) so a rebuilt host starts logged in; the role only creates `rclone.conf`, never overwrites the live token.
- **Failure alerts:** `backup.service` has `OnFailure=backup-notify.service`, which sends a [Telegram message](#telegram-alerts) (no LLM involved) with the last log lines (token-shaped strings masked). If the failure looks like Google login trouble (`invalid_grant`, expired or revoked), the message also contains the OAuth relogin link and the exact command: `sudo scripts/gdrive-relogin.sh '<address from the browser bar>'`, then `sudo systemctl start backup.service`.
- **Store the secrets in the vault (disaster recovery):** `scripts/vault-seed-backup.sh` (run as `ubuntu`) copies the restic password and the Drive client id/secret from the host into `ansible/group_vars/all/vault.yml` via `ansible-vault edit` without printing any value, then re-reads the vault to verify. `--dry-run` only reports, `--yes` skips the prompt, `--commit` commits locally. Idempotent.
- **Run now / status:** `sudo systemctl start backup.service`; `journalctl -u backup.service`; `sudo restic -r /home/ubuntu/backups/restic -p ~/.config/butler-iac/backup.pass snapshots`.
- **Hivestash:** `scripts/backup-hivestash.sh`, run by `backup.sh` at the end (also when the agent-state part failed), saves the notes repository and serve's approvals and proposals as a separate snapshot, tag `hivestash`, in the same two repositories with the same retention. See [Hivestash notes and approvals](#hivestash-notes-and-approvals).
- **Orca bots:** `scripts/backup-orca.sh`, run by `backup.sh` after that, saves the bots' memories, items and chats as a third snapshot, tag `orca-bots`, in the same way. See [Orca bots: memories, items and chats](#orca-bots-memories-items-and-chats).
- **Restore** (stop the affected containers first, restore into a scratch dir, then copy back):

```bash
export RESTIC_REPOSITORY=/home/ubuntu/backups/restic RESTIC_PASSWORD_FILE=$HOME/.config/butler-iac/backup.pass
sudo -E restic snapshots
sudo -E restic restore latest --tag agent-state --target /var/tmp/restore --include /home/agentops/data
# SQLite DBs are in the same snapshot under /var/tmp/agent-backup-stage/home/agentops/...; copy those over the live paths.
```

### Hivestash notes and approvals

- **Saved:** all of `/home/ubuntu/services/hivestash-db` with `.git` and files not committed, and from the volume `butler-iac_hivestash_state` only `approved-skills.json` and `skill-proposals/<id>.json`.
- **Left out:** `.env` files in the notes folder, and everything else in the volume, above all `private.db` (agent sign-ins, Hivestash keys and the key that signs tokens). Serve makes a new one at its next start. After a restore onto an empty volume, sign the agents in again and make new keys on the dashboard.
- **Consistent without a lock:** the files are copied to a root-only folder, and the copy counts only if no file changed meanwhile and no Git lock was there. Otherwise it tries again for a minute. The committer is never held up. `git fsck` then checks the copy, without the settings or hooks of the notes.
- **The run fails, and alerts,** if the notes or the state cannot be copied (no Hivestash snapshot that night), or if a Git lock stays or `git fsck` finds damage (the snapshot is made anyway, with the extra tag `hivestash-bad`, and no older one is forgotten that night). The agent-state backup is made in every case.
- **Disk space:** needs twice the size of the notes plus 1 GiB free, for the plain copy and a first snapshot; otherwise it fails as above.
- **Known limit:** if `approved-skills.json` disappears, the run only logs it and succeeds, because the file is also missing before the first approval. Older snapshots still have it until they are forgotten.
- **Encrypted:** restic encrypts contents and file names here, before rclone sends anything to Drive.

Restore, in a root shell (`sudo -i`). The Hivestash containers and their volume must exist, so deploy first on a new VPS. GitOps would start the containers again, so its timer is stopped too.

```bash
export RESTIC_REPOSITORY=/home/ubuntu/backups/restic RESTIC_PASSWORD_FILE=/home/ubuntu/.config/butler-iac/backup.pass
# From Drive instead: export RESTIC_REPOSITORY=rclone:gdrive:agent-state RCLONE_CONFIG=/home/ubuntu/.config/butler-iac/rclone.conf
db=/home/ubuntu/services/hivestash-db
vol=$(docker volume inspect -f '{{.Mountpoint}}' butler-iac_hivestash_state)
restic snapshots --tag hivestash
snapshot=ID                  # from that list: the newest one without the tag hivestash-bad (plain "latest" may be a bad one)
tmp=$(mktemp -d /var/tmp/hivestash-restore.XXXXXX)          # readable by root only
restic restore "$snapshot" --target "$tmp"
from=$tmp/var/tmp/hivestash-backup-stage

systemctl stop gitops-pull-apply.timer gitops-pull-apply.service
docker stop butler-iac-hivestash-serve-1 butler-iac-hivestash-committer-1

# Notes. The committer runs as uid 1000 (ubuntu). The folder there now is kept beside it.
[ ! -e "$db" ] || mv "$db" "$db.before-restore"
cp -a "$from/notes" "$db"
chown -R 1000:1000 "$db"
sudo -u ubuntu git -C "$db" fsck --full
# Locks, normally none. Git refuses to commit while one is there, so all go but an index.lock that says
# "Writer":"hivestash": with that one the committer finishes its commit when it starts.
find "$db/.git" -name '*.lock'
find "$db/.git" -name '*.lock' ! \( -path "$db/.git/index.lock" -exec grep -q '"Writer":"hivestash"' {} \; \) -print -delete

# Approvals and proposals. Serve runs as uid 1000 too; private.db in the volume is left alone.
[ ! -e "$from/state/approved-skills.json" ] || install -o 1000 -g 1000 -m 600 "$from/state/approved-skills.json" "$vol/approved-skills.json"
install -d -o 1000 -g 1000 -m 700 "$vol/skill-proposals"
find "$from/state" -path '*/skill-proposals/*.json' -exec install -o 1000 -g 1000 -m 600 -t "$vol/skill-proposals" {} +

docker start butler-iac-hivestash-committer-1 butler-iac-hivestash-serve-1
systemctl start gitops-pull-apply.timer
rm -rf "$tmp"                # plain text
```

Then check on the dashboard that notes, approved skills and waiting proposals are there, and delete `hivestash-db.before-restore`. A proposal decided after the snapshot waits again; decide on it once more.

### Orca bots: memories, items and chats

- **Saved** (an allow list in `scripts/backup-orca.sh`; anything new stays out until it is added there):
  - Memories: from `~/.orca/bots/<bot>` the files `SOUL.md`, `MEMORY.md`, `AGENTS.md`, `CLAUDE.md`, `bot.json` and the folders `memory`, `skills`, `import`; and `~/.config/orca/bot-memory-history`.
  - Items and work: `bot-items.sqlite`, `bot-work.sqlite` and `orchestration.db` in `~/.config/orca`.
  - Chats: Claude's files in `~/.claude/projects` (chats, subagents, tool results, project memories), Orca's own record `agent-session-domain.db`, and the files attached to chats, `agent-session-attachments`. Chats of OMP and Pi are in the agent-state snapshot (`.omp`, `.pi`). Codex had none on this server.
- **Left out:** all sign-ins (`*.key`, `orca-e2ee-keypair.json`, `orca-devices.json`, `.credentials.json`, the secret store in `~/.orca`, hook and daemon tokens), `chat-scratch`, `agent-runtimes`, caches, logs, and `profiles`, because Orca's settings in there can hold keys. Files named like a sign-in are skipped inside the saved folders too, and columns named like one (`launch_token`) are emptied in the copy of a database. What someone wrote or pasted into a chat is saved as it is.
- **Databases** are copied with the online-backup API while Orca runs. One that stays locked for a minute is left out of that snapshot.
- **The run fails, and alerts,** if a database or folder is missing or cannot be copied, or if files still cannot be read at a second try. The rest is saved, with the extra tag `orca-bots-bad`, and no older snapshot is forgotten that night. The other two parts are made in every case.
- **Disk space:** needs twice the size of the databases, then the size of what is new, each plus 1 GiB free. Otherwise this part stops, saves nothing, and alerts.

Restore in a root shell (`sudo -i`). Take the newest snapshot without the tag `orca-bots-bad` (plain `latest` may be a bad one): `restic snapshots --tag orca-bots` with the same two `RESTIC_` settings lists them.

**One bot's memory and its chats.** Close the bot's chats in Orca first. Chats are found by the folder they ran in, so this brings back those from the bot's own folder; chats of its helpers in other workspaces are in other folders of `~/.claude/projects`. Chat files that are still there are not touched. Orca's own view of a chat is in a database that all bots share, and only the steps for all bots bring that back.

```bash
export RESTIC_REPOSITORY=/home/ubuntu/backups/restic RESTIC_PASSWORD_FILE=/home/ubuntu/.config/butler-iac/backup.pass
# From Drive instead: export RESTIC_REPOSITORY=rclone:gdrive:agent-state RCLONE_CONFIG=/home/ubuntu/.config/butler-iac/rclone.conf
home=/home/agentops owner=agentops
snapshot=ID                  # from the list
bot=NAME                     # the name of its folder in ~/.orca/bots
chats=.claude/projects/$(printf %s "$home/.orca/bots/$bot" | tr -c 'A-Za-z0-9' -)
tmp=$(mktemp -d /var/tmp/orca-restore.XXXXXX)               # readable by root only
restic restore "$snapshot" --target "$tmp" --include "$home/.orca/bots/$bot" --include "$home/$chats"
from=$tmp$home

# Memory. The folder there now is kept in ~/orca-before-restore.*; delete that when all is well.
old=$(mktemp -d "$home/orca-before-restore.XXXXXX")
[ ! -e "$home/.orca/bots/$bot" ] || mv "$home/.orca/bots/$bot" "$old/"
mkdir -p "$home/.orca/bots"
cp -a "$from/.orca/bots/$bot" "$home/.orca/bots/"
chown -R "$owner:$owner" "$home/.orca/bots/$bot" "$old"

# Chats: only files that are missing.
if [ -d "$from/$chats" ]; then
  mkdir -p "$home/$chats"
  cp -a --update=none "$from/$chats/." "$home/$chats/"
  chown -R "$owner:$owner" "$home/$chats"
fi
rm -rf "$tmp"                # plain text
```

**All bots, on a new server.** Install Orca and start it once, then sign in to Claude and pair the devices again, because sign-ins are not saved. These steps replace the databases and folders there now, and keep them in `~/orca-before-restore.*`.

```bash
export RESTIC_REPOSITORY=/home/ubuntu/backups/restic RESTIC_PASSWORD_FILE=/home/ubuntu/.config/butler-iac/backup.pass
# From Drive instead: export RESTIC_REPOSITORY=rclone:gdrive:agent-state RCLONE_CONFIG=/home/ubuntu/.config/butler-iac/rclone.conf
home=/home/agentops owner=agentops
snapshot=ID                  # from the list
tmp=$(mktemp -d /var/tmp/orca-restore.XXXXXX)               # readable by root only
restic restore "$snapshot" --target "$tmp"
systemctl stop orca-server.service

old=$(mktemp -d "$home/orca-before-restore.XXXXXX")
install -d -o "$owner" -g "$owner" -m 700 "$home/.orca" "$home/.claude" "$home/.config" "$home/.config/orca"
for p in .orca/bots .claude/projects .config/orca/agent-session-attachments .config/orca/bot-memory-history; do
  [ -e "$tmp$home/$p" ] || continue
  [ ! -e "$home/$p" ] || mv "$home/$p" "$old/"
  cp -a "$tmp$home/$p" "$home/$p"
  chown -R "$owner:$owner" "$home/$p"
done
# Databases, each with its -wal and -shm: an old one of those would spoil the restored file.
for p in "$tmp"/var/tmp/orca-backup-stage/*; do
  f=${p##*/}
  for end in "" -wal -shm; do
    [ ! -e "$home/.config/orca/$f$end" ] || mv "$home/.config/orca/$f$end" "$old/"
  done
  install -o "$owner" -g "$owner" -m 600 "$p" "$home/.config/orca/$f"
done
chown -R "$owner:$owner" "$old"

systemctl start orca-server.service
rm -rf "$tmp"                # plain text
```

Then check in Orca that the bots, their items and their chats are there. `scripts/test_backup_orca.py` runs both sets of steps with made-up files, but a real Orca has never been started on restored ones. Orca keeps more about bots and workspaces in `profiles`, which is not saved, so a bot may have to be set up again; its name and id are in its `bot.json`.

## Telegram alerts

All server alerts (backup, GitOps, Docker cleanup, review queue, disk/memory, browser watchdog) and the daily task reminder (`task-reminder.timer`, 17:00 Asia/Jakarta) go through `scripts/telegram-send.sh`, which calls the Bot API.

- **Settings:** `ALERT_TELEGRAM_BOT_TOKEN` and `ALERT_TELEGRAM_CHAT_ID`, set on the Butler Secrets page (paste without quotes or spaces; a value with unexpected characters is left out and logged by `gitops-pull-apply.service`). GitOps copies them to `~/.config/butler-iac/stack.env` (`ubuntu` 0600); the script reads them there, so no unit needs reinstalling and both `root` and `ubuntu` units work.
- **Hermes fallback (temporary):** if a setting is missing or the Bot API call fails, the message goes through `hermes send` and the journal says so (`journalctl -u <unit>`, lines starting `telegram:`). A timed-out request that Telegram did accept can arrive twice.
- **Later step, before stopping Hermes:** once the journal shows `sent via Telegram Bot API`, remove `via_hermes` from the script. The Butler review queue still runs its librarian inside Hermes and needs its own replacement.
- **Reminder timer on an existing host:** `cd ~/services/butler-iac/ansible && ansible-playbook playbooks/init.yml --tags repository`. It links and enables the reminder, resource alert and browser watchdog timers (new hosts get them from the `common` role).

## Disk cleanup

`docker-cleanup.timer` (Saturday 12:00, role `cleanup`, `scripts/docker-cleanup.sh`, user `ubuntu`) removes build cache not used for 48 hours (also entries shared with images; the images stay), untagged images, and images that no container uses and that arrived here more than 14 days ago. It never touches containers, volumes or networks. Each run also logs how much disk each step (image removal, cache prune) freed. If the connection to Docker drops during the cache prune, the run waits a minute, checks whether anything old is left, and tries at most twice more.

- **Kept for a rollback:** for each service built by us (`butler-iac/*`, `ghcr.io/william-dwe/*`) the version before the one in use. After a rollback that can mean two or three images. Images named in `manifests/` and images it cannot read also stay. The header of the script has the exact rules.
- **Hivestash images are tagged by commit,** so the version before stays. See [Hivestash image tags](#hivestash-image-tags).
- **Lock:** `flock` on the checkout's `.git` directory. `gitops-pull-apply.sh` holds it shared and retries a minute later if the cleanup is running. If deploys are skipped like that for 2 hours, one run fails, which sends the GitOps alert. If the lock itself is broken, it deploys without it. The cleanup holds the lock exclusively. Anything else that builds, pulls or recreates containers should take it shared: `flock -s ~/services/butler-iac/.git <command>`. Backups are kept apart by systemd instead: the cleanup waits for a running `backup.service`, and `Before=backup.service` makes a backup that comes due wait for the cleanup. Running `backup.sh` or `docker-cleanup.sh` by hand skips that, so start the units.
- **Logs:** the same role limits the journal to 200 MB (`/etc/systemd/journald.conf.d/50-size.conf`) and rotates `btmp` early at 25 MB.
- **Install:** `cd ansible && ansible-playbook playbooks/services.yml --tags cleanup`. This restarts `systemd-journald` once and nothing else.
- **Look first, run now, read the log:** `scripts/docker-cleanup.sh --dry-run`; `sudo systemctl start docker-cleanup.service`; `journalctl -u docker-cleanup.service`. A failure alerts through `docker-cleanup-notify.service`.
- **Undo** (before reverting the commit, because the units are links into this checkout):

```bash
sudo systemctl disable --now docker-cleanup.timer
sudo rm -f /etc/systemd/system/docker-cleanup{.service,.timer,-notify.service} /etc/systemd/journald.conf.d/50-size.conf
sudo sed -i '/maxsize 25M/d' /etc/logrotate.d/btmp
sudo systemctl daemon-reload && sudo systemctl restart systemd-journald
```

Removed images and old journal entries do not come back; images are pulled or built again when needed.

### Known limits

- **These do not take the lock:** the `butler-deploy`, `backup.yml` and `restore.yml` playbooks and `scripts/butler.sh restart`. Don't run them, or a build by hand, during a cleanup. Images are removed by name, so a tag that moves between listing and removal can cost the new image, unless a container uses it.
- **These are not recognised as in use** and can be removed after 14 days if no container uses them: a manifest image written with `docker.io/` or without a tag, an image named only in the root `docker-compose.yml` or in a `compose.yaml`, and an image used only as a `type: image` mount. The repo has none of these today.
- **hivellama, hivestash and caddy use `pull_policy: build`,** so going back to an old commit runs the build again even when the old image is still here.

### Hivestash image tags

`manifests/hivestash/compose.yml` tags both images with the first 12 characters of the pinned commit, so a new version does not take over the tag of the one before. For every new version, set the full commit in both `build` lines and the short one in both `image` lines. The first such deploy leaves the build from `99c668d` under the tag `:local`.

## Security

- UFW denies incoming traffic by default; it allows `tailscale0` and TCP `22`.
- SSH is key-only and root cannot log in (`common` role, `tasks/ssh.yml`).
- Dashboard uses `--insecure` on `0.0.0.0`; safety relies on UFW.
- Port 443 is open to Cloudflare's IPv4 ranges only (UFW rules from `cloudflare_ipv4_ranges` in the `common` role), for the public website; the cloud security group must allow it too.
- 9router is published only on `TAILSCALE_IP`; Docker-published ports bypass UFW, so never bind `0.0.0.0`.
- Headroom must not publish host port or Tailscale Serve rule; 9router calls `/v1/compress` without token. Verify with `docker port headroom` (must be empty) and `tailscale serve status`.
- `scripts/hermes-sudo.sh` grant and `docker` group membership are root-equivalent.
- Butler host ports remain loopback. Backend joins `app-network` for 9router; frontend stays private.
- `/home/agentops/data/butler` (mounted as `/var/lib/butler` in containers) is shared through named ACLs by `agentops` and `ubuntu`. Butler container runs as root only for portable bind-mount ownership; do not add `hermes` to Docker group.

## GitOps manifests

Image digests for auto-deployed services live in `manifests/` in this same repo. A systemd
timer (`gitops-pull-apply`, running as `ubuntu`, who owns the docker group) runs
`git pull --ff-only` on this checkout, then `docker compose --env-file ~/.config/butler-iac/stack.env
-f docker-compose.yml pull` and `up -d --remove-orphans` on the root file, which `include:`s every
`manifests/<service>/compose.yml`. Only the repo owner commits manifest changes; nothing
else gets docker-group access.

### Polling and alerts
- **Gate:** the timer fires every minute but each run only does `git fetch` (`scripts/gitops-pull-apply.sh`). The full apply runs when the remote has new commits, when HEAD differs from the last applied revision, 30 min after the last full run (picks up image tag updates; `GITOPS_FULL_INTERVAL`), or 5 min after a failed one (`GITOPS_RETRY_INTERVAL`). `GITOPS_FORCE=1` skips the gate. State: `~/.local/state/butler-iac/gitops-last-full`.
- **Failure alert:** `gitops-pull-apply.service` has `OnFailure=gitops-pull-notify.service`, which sends a [Telegram message](#telegram-alerts) (`🚨 GitOps deploy FAILED`, last 10 log lines in a code block). The same error is re-sent at most hourly (`GITOPS_NOTIFY_REPEAT`).
- **Success alert:** after a full apply that changed the repo revision or any container/image, or that recovers from an alerted failure, `✅ GitOps deploy succeeded` lists the revision change and recreated containers. Unchanged runs stay silent.
- `scripts/gitops-pull-notify.sh` is generic: `NOTIFY_UNIT`, `NOTIFY_TITLE`, `NOTIFY_WHAT`, `NOTIFY_STATE_NAME` select the unit; `butler-review-queue-notify.service` reuses it (`OnFailure=` of `butler-review-queue.service`). Test without sending: `GITOPS_NOTIFY_DRY=1 scripts/gitops-pull-notify.sh`.

### Layout
- `docker-compose.yml` -- root file (project `butler-iac`); only `include:`s manifests.
- `manifests/<service>/compose.yml` -- one file per service.
- Digest bumps: service repos call `.github/workflows/bump-digest.yml` after `build-push` on `main` (see `templates/publish.yml`); it runs `scripts/bump-digest.sh` and pushes to `main` using a GitHub App installed only on this repo (Contents write; secrets `BUTLER_IAC_APP_ID`, `BUTLER_IAC_APP_KEY` in the service repos). Manual: `scripts/bump-digest.sh manifests/butler/compose.yml <image> sha256:<digest>`.
- Image references use `@sha256:...` digests, never `:latest` tags, so a bump is a
  real, auditable file diff.

### Scope
Only butler-backend and butler-frontend are pulled from William's private GHCR (the `butler` role runs `docker login ghcr.io` as `ubuntu` from `GHCR_USERNAME` + `GHCR_PULL_TOKEN` in the encrypted `.env`: a classic PAT with only `read:packages`); every
other image here is a public upstream vendor image (nousresearch/hermes-agent,
prom/*, grafana/grafana, gcr.io/cadvisor/cadvisor).

Services applied by the timer: butler, hermes (incl. hermes-webui), browser, 9router, headroom, node-exporter, cadvisor, blackbox,
prometheus, grafana (dashboard `Hermes stack` from `manifests/grafana/dashboards/`). Secrets come from `~/.config/butler-iac/stack.env` (`ubuntu 0600`), rendered by
the `butler` role; the timer fails if it is missing. All services share the project default network
`butler_default`. One failing service fails `config` for the whole stack.

### Hivellama (local models on other devices)

The hub from [william-dwe/hivellama](https://github.com/william-dwe/hivellama) runs as container `hivellama`, built from a pinned commit.
Assign models in `manifests/hivellama/hive.yaml` and commit. Keys live in `/home/agentops/data/hivellama` (in the daily backup and `backup.yml`).
On a new host, run `ansible-playbook playbooks/services.yml --tags hivellama` before the timer starts the stack.

The dashboard and the API are at `https://hivellama.williamwibowo.com` (Caddy, tailnet only) and still at `http://<tailscale-ip>:11600`.
Workers can use either. From v1.3.0 they accept an `https` hub URL whose name has a Tailscale address and a valid certificate; check-ins through it also depend on Caddy.
Before using `https` on a device that already has an older version, run `git pull` in its `hivellama` folder (on a Mac worker, also remove `bin/hive-worker`). An older `./hive` can replace the worker's key and then stop at the `https` URL.
The limits of 10 wrong sign-ins and 5 join requests a minute count each device's own address, through Caddy too, because the hub trusts the address Caddy connects from (`HIVE_TRUSTED_PROXIES`, the server's Tailscale address). Programs on the server share that address and can choose the address they are counted under.

```bash
docker exec hivellama /hive hub add-worker <name>   # prints that worker's key, once
docker exec hivellama /hive hub client-key          # for the 9router provider, base URL http://hivellama:11600/v1
docker exec hivellama /hive hub admin-key           # password for http://<tailscale-ip>:11600/status
```

On a Mac worker, with Tailscale up (both commands ask for the worker key):

```bash
curl -fu <name> http://<tailscale-ip>:11600/hive/download/darwin-arm64 -o hive && chmod +x hive
./hive worker up --hub http://<tailscale-ip>:11600 --name <name>
```

### Architecture diagram
`docs/architecture.{svg,html}` are maintained by Hermes and may lag behind this README. Current layout: one root `docker-compose.yml` including every `manifests/<service>/compose.yml`, all services on the shared `butler_default` network (Headroom still has no host port), secrets from `~/.config/butler-iac/stack.env`.
