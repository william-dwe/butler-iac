#!/usr/bin/env bash
# Weekly Docker cleanup (docker-cleanup.timer, runs as ubuntu). Removes only images and build cache, never containers, volumes or networks.
#   scripts/docker-cleanup.sh --dry-run   print what would go and how much; changes nothing, takes no lock
#   sudo systemctl start docker-cleanup   real run. Not by calling the script: only the unit holds back a backup that comes due meanwhile
# Removed: build cache not used for 48 hours; untagged images; images no container uses that arrived here more than 14 days ago.
# Kept: every image a container (running or stopped) uses, every image named in manifests/, anything unreadable, and for each
#   service built by us the version before each one in use. "Ours" = butler-iac/*, ghcr.io/william-dwe/*, and the compose service
#   label, in case Docker still has an untagged older build. A rebuild with the same layers and config is not a version.
# Age: Docker's image "until" filter reads the creation date, so an image built long ago but pulled yesterday looks old. Here age
#   counts from the later of creation and last pull/build/tag on this host. For build cache, "until" already means last use.
# Lock: flock on .git (a directory, so root and ubuntu can both open it). Deploys hold it shared, this script exclusive.
set -euo pipefail
repo=${GITOPS_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
wait=${CLEANUP_WAIT:-1800}
dry=
case "$#:${1:-}" in 0:) ;; 1:--dry-run) dry=1 ;; *) echo "Usage: $0 [--dry-run]" >&2; exit 2 ;; esac

if [ -z "$dry" ]; then
  end=$((SECONDS + wait))
  # A oneshot unit is "activating" while it runs.
  until state=$(systemctl show -p ActiveState --value backup.service) && [[ $state =~ ^(inactive|failed)$ ]]; do
    [ "$SECONDS" -lt "$end" ] || { echo "backup.service is still '$state'; not cleaning up during a backup" >&2; exit 1; }
    sleep "${CLEANUP_POLL:-30}"
  done
  exec 9<"$repo/.git"
  flock -x -w "$wait" -E 75 9 || {
    rc=$?
    if [ "$rc" -eq 75 ]; then echo "a deploy still holds the lock; not cleaning up" >&2; else echo "flock failed (exit $rc); not cleaning up" >&2; fi
    exit 1
  }
fi

avail() { df -B1 --output=avail / | tail -n1 | tr -d ' '; }  # bytes
amount() { numfmt --to=iec-i --suffix=B --round=nearest -- "$1"; }
free_pretty() { df -h --output=avail,pcent / | tail -1 | awk '{print $1 " (" $2 " used)"}'; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# Prints "<count> <GB>" for the build cache entries the prune below would remove.
old_cache() {
  docker system df -v --format '{{json .BuildCache}}' >"$tmp/cache" || return 1
  python3 - "$tmp/cache" <<'PY'
import json, pathlib, re, sys
unit = {"B": 1, "kB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
records = {r["ID"].rstrip("*"): r for r in json.loads(pathlib.Path(sys.argv[1]).read_text() or "[]") or []}

def recent(age):  # Docker only prints e.g. "47 hours ago" or "2 days ago"; empty means never used
    m = re.match(r"(\d+) (day|week|month|year)s", age)
    return bool(age) and not (m and (m[2] != "day" or int(m[1]) >= 2))

# BuildKit keeps what is in use or recent, and every parent of what it keeps. --all: shared and internal entries go too.
kept, todo = set(), [i for i, r in records.items() if r["InUse"] == "true" or recent(r["LastUsedSince"])]
while todo:
    i = todo.pop()
    if i in records and i not in kept:
        kept.add(i)
        todo += filter(None, records[i].get("Parent", "").split(", "))
sizes = [float(m[1]) * unit[m[2]] for i, r in records.items()
         if i not in kept and (m := re.match(r"([\d.]+(?:e\+\d+)?)([kMGT]?B)$", r["Size"]))]
print(len(sizes), f"{sum(sizes) / 1e9:.2f}")
PY
}
before=$(avail)
echo "free before: $(free_pretty)"

docker image ls -a -q --no-trunc | sort -u >"$tmp/image-ids"
docker ps -a -q --no-trunc >"$tmp/container-ids"
[ -s "$tmp/container-ids" ] || { echo "Docker reports no containers at all; removing nothing" >&2; exit 1; }
xargs -r docker image inspect <"$tmp/image-ids" >"$tmp/images"
xargs -r docker container inspect <"$tmp/container-ids" >"$tmp/containers"
[ -z "$dry" ] || cache=$(old_cache)

# Writes one line per image to remove to $tmp/plan: its tags; without tags its digest names; without either its ID.
python3 - "$tmp" "$repo" <<'PY'
import collections, datetime, json, pathlib, re, sys
tmp, repo = map(pathlib.Path, sys.argv[1:3])
OURS = ("butler-iac/", "ghcr.io/william-dwe/")
now = datetime.datetime.now(datetime.timezone.utc).timestamp()

def load(name):  # xargs may have split the call, which gives several JSON arrays in a row
    text, out = (tmp / name).read_text().strip(), []
    while text:
        part, end = json.JSONDecoder().raw_decode(text)
        out += part; text = text[end:].lstrip()
    return out

def stamp(s):
    try: return datetime.datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError): return None

def repository(ref):
    ref = ref.split("@")[0]
    return ref.rsplit(":", 1)[0] if ":" in ref.rsplit("/", 1)[-1] else ref

images = load("images")
for i in images:
    cfg = i.get("Config") or {}
    labels = cfg.get("Labels") or {}
    i["refs"] = sorted({r for r in (i.get("RepoTags") or []) + (i.get("RepoDigests") or []) if "<none>" not in r})
    i["created"] = stamp(i.get("Created"))
    times = [i["created"], stamp((i.get("Metadata") or {}).get("LastTagTime"))]
    i["time"] = max((t for t in times if t is not None), default=None)
    layers = (i.get("RootFS") or {}).get("Layers")
    i["version"] = json.dumps([layers, {k: v for k, v in cfg.items() if k != "Labels"}], sort_keys=True)
    i["readable"] = bool(layers) and i["time"] is not None
    i["families"] = {repository(r) for r in i["refs"] if r.startswith(OURS)}
    if labels.get("com.docker.compose.project") == "butler-iac" and labels.get("com.docker.compose.service"):
        i["families"].add("service " + labels["com.docker.compose.service"])

keep = {}  # image ID -> reason
used, by_id = set(), {i["Id"]: i for i in images}
for c in load("containers"):
    ref = c["Config"]["Image"]
    # A cached rebuild can move a tag to a new ID and drop the one the container was made from; then go by name.
    hits = [by_id[c["Image"]]] if c["Image"] in by_id else [i for i in images if ref in i["refs"]]
    used |= {i["Id"] for i in hits}
    if not hits:
        keep.update({i["Id"]: f"container with unknown image {ref}" for i in images if repository(ref) in map(repository, i["refs"])})
keep.update({i: "used by a container" for i in used})

pinned = set()
for f in repo.glob("manifests/*/compose.yml"):
    pinned |= set(re.findall(r"^\s*image:\s*[\"']?([^\s\"'#]+)", f.read_text(), re.M))
for i in images:
    if pinned & set(i["refs"]): keep.setdefault(i["Id"], "named in manifests/")
    if not i["readable"]: keep.setdefault(i["Id"], "cannot read its age or layers")

families = collections.defaultdict(list)
for i in images:
    if i["readable"]:
        for f in i["families"]: families[f].append(i)
for name, members in sorted(families.items()):
    members.sort(key=lambda i: i["time"], reverse=True)
    current = [i for i in members if i["Id"] in used] or members[:1]
    for i in current: keep.setdefault(i["Id"], f"current {name}")
    others = [i for i in members if i["version"] not in {c["version"] for c in current}]
    previous = others[:1]
    # After a rollback "the one before" is ambiguous, so keep it for every image in use (also by a stopped container), both by
    # arrival and by creation: a rebuild for the rollback renews the arrival time.
    for c in current:
        for key in ("time", "created"):
            older = [i for i in others if None not in (i[key], c[key]) and i[key] <= c[key]]
            previous += sorted(older, key=lambda i: i[key])[-1:]
    for i in previous: keep.setdefault(i["Id"], f"previous {name}")
    if not others and not name.startswith("service "): print(f"note   no older version of {name} here to roll back to")

gone = [i for i in images if i["Id"] not in keep and (not i["refs"] or now - i["time"] > 14 * 86400)]
show = lambda i: " ".join(i["refs"]) or i["Id"]
day = lambda i: datetime.datetime.fromtimestamp(i["time"]).strftime("%Y-%m-%d")
for i in images:
    if keep.get(i["Id"], "").startswith(("previous", "cannot", "container with")): print(f"keep   {show(i)} ({keep[i['Id']]})")
for i in gone: print(f"remove {show(i)} (here since {day(i)}, {i['Size'] / 1e9:.2f} GB{'' if i['refs'] else ', untagged'})")
print(f"{len(gone)} images, up to {sum(i['Size'] for i in gone) / 1e9:.2f} GB (layers shared with kept images stay)")
# Removing the last tag also drops the digest names, so passing both would fail on the second.
(tmp / "plan").write_text("".join(" ".join([r for r in i["refs"] if "@" not in r] or i["refs"] or [i["Id"]]) + "\n" for i in gone))
PY

if [ -n "$dry" ]; then
  read -r count gb <<<"$cache"
  echo "$count build cache entries not used for 48 hours, up to $gb GB"
  echo "dry run: nothing removed"
  exit 0
fi

rc=0
removed=0
while read -r -a refs; do
  # Without --force Docker itself refuses an image that any container uses.
  if docker image rm "${refs[@]}" >/dev/null; then removed=$((removed + 1)); else echo "could not remove ${refs[*]}" >&2; rc=1; fi
done <"$tmp/plan"
images_after=$(avail)
echo "images: freed $(amount $((images_after - before))) ($removed images removed)"

# On a loaded host the connection to the daemon can drop and fail the prune. Wait, see whether it got done anyway, else retry.
for try in 1 2 3; do
  docker builder prune --force --all --filter until=48h >/dev/null 2>"$tmp/prune-error" && break
  cat "$tmp/prune-error" >&2
  grep -qE 'use of closed|code = Unavailable|connection reset by peer|broken pipe|unexpected EOF' "$tmp/prune-error" ||
    { rc=1; break; }
  sleep "${CLEANUP_RETRY_WAIT:-60}"
  if left=$(old_cache) && [ "${left%% *}" = 0 ]; then echo "build cache: nothing old is left, the prune finished all the same"; break; fi
  if [ "$try" -lt 3 ]; then echo "build cache: connection to Docker dropped, trying again"; else rc=1; fi
done
after=$(avail)
echo "build cache: freed $(amount $((after - images_after)))"
echo "free after: $(free_pretty)"
exit "$rc"
