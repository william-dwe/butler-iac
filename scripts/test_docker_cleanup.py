#!/usr/bin/env python3
"""scripts/docker-cleanup.sh against a fake docker: what is kept, what is removed, what is never called, and the lock."""
import datetime, fcntl, json, os, pathlib, re, subprocess, tempfile, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "docker-cleanup.sh"
APPLY = ROOT / "scripts" / "gitops-pull-apply.sh"

# Answers only the calls listed here; anything else exits 99, so a new docker call has to be added on purpose.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, pathlib, sys
t = pathlib.Path(os.environ["FAKE"]); a = sys.argv[1:]
with open(t / "calls", "a") as f: f.write(json.dumps(a) + "\n")
s = json.loads((t / "state.json").read_text()); c = a[:2]
if os.environ.get("FAKE_FAIL") == " ".join(c): sys.exit("fake failure")
if a[0] == "ps": [print(x["Id"]) for x in s["containers"]]
elif c == ["image", "ls"]: [print(x["Id"]) for x in s["images"]]
elif c == ["image", "inspect"]: print(json.dumps([x for x in s["images"] if x["Id"] in a[2:]]))
elif c == ["container", "inspect"]: print(json.dumps([x for x in s["containers"] if x["Id"] in a[2:]]))
elif c == ["system", "df"]: print(json.dumps(s["cache"]))
elif c == ["image", "rm"]:
    if os.environ.get("FAKE_RM_FAIL", "-") in a: sys.exit("conflict")
elif c == ["builder", "prune"]: print("Total: 0B")
else: print("unexpected docker call", a, file=sys.stderr); sys.exit(99)
"""
READ_ONLY = [["ps"], ["image", "ls"], ["image", "inspect"], ["container", "inspect"], ["system", "df"]]


def ago(days):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def image(name, days, tags=(), digests=(), layers=None, created=None, service=None, cmd="run"):
    labels = {"com.docker.compose.project": "butler-iac", "com.docker.compose.service": service} if service else None
    return {"Id": "sha256:" + name, "RepoTags": list(tags), "RepoDigests": list(digests), "Size": 100_000_000,
            "Created": ago(days if created is None else created), "Metadata": {"LastTagTime": ago(days)},
            "RootFS": {"Type": "layers", "Layers": layers or ["layer-" + name]}, "Config": {"Cmd": [cmd], "Labels": labels}}


def container(image_id, ref, running=True):
    return {"Id": "c-" + image_id, "Image": "sha256:" + image_id, "Config": {"Image": ref}, "State": {"Running": running}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.t = pathlib.Path(tmp.name)
        self.repo = self.t / "repo"
        for d in ("bin", "repo/.git", "repo/manifests/x"): (self.t / d).mkdir(parents=True)
        self.tool("docker", FAKE_DOCKER)
        self.tool("systemctl", '#!/bin/sh\necho "${FAKE_BACKUP:-inactive}"\n')
        self.env = {**os.environ, "PATH": f"{self.t}/bin:{os.environ['PATH']}", "FAKE": str(self.t), "GITOPS_REPO": str(self.repo),
                    "CLEANUP_WAIT": "0", "CLEANUP_POLL": "1"}
        self.images, self.cache = [], []
        self.containers = [container("base", "base:1")]
        self.add(image("base", 90, ["base:1"]))

    def tool(self, name, text):
        p = self.t / "bin" / name; p.write_text(text); p.chmod(0o755)

    def add(self, *images): self.images += images

    def run_it(self, *args, **env):
        (self.t / "calls").write_text("")
        (self.t / "state.json").write_text(json.dumps({"images": self.images, "containers": self.containers, "cache": self.cache}))
        r = subprocess.run([str(SCRIPT), *args], env={**self.env, **env}, capture_output=True, text=True, timeout=60)
        self.calls = [json.loads(x) for x in (self.t / "calls").read_text().splitlines()]
        return r

    def removed(self): return sorted(ref for c in self.calls if c[:2] == ["image", "rm"] for ref in c[2:])

    def changes(self): return [c for c in self.calls if not any(c[:len(r)] == r for r in READ_ONLY)]


class SelectionTest(Base):
    def ok(self, *args, **env):
        r = self.run_it(*args, **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_unused_images_go_after_14_days_only(self):
        self.add(image("old", 15, ["vendor/a:1"]), image("young", 13, ["vendor/b:1"]))
        self.ok()
        self.assertEqual(self.removed(), ["vendor/a:1"])

    def test_age_counts_from_arrival_here_not_from_creation(self):
        self.add(image("fresh-pull", 2, ["vendor/a:1"], created=400))
        self.ok()
        self.assertEqual(self.removed(), [])

    def test_image_of_a_stopped_container_is_kept(self):
        self.add(image("stopped", 90, ["vendor/a:1"]))
        self.containers.append(container("stopped", "vendor/a:1", running=False))
        self.ok()
        self.assertEqual(self.removed(), [])

    def test_image_named_in_a_manifest_is_kept_without_a_container(self):
        (self.repo / "manifests/x/compose.yml").write_text("    image: vendor/a@sha256:aa # :latest\n    image: \"vendor/b:1\"\n")
        self.add(image("a", 90, digests=["vendor/a@sha256:aa"]), image("b", 90, ["vendor/b:1"]))
        self.ok()
        self.assertEqual(self.removed(), [])

    def test_hivellama_previous_commit_is_kept(self):
        r = "butler-iac/hivellama:"
        self.add(image("h1", 60, [r + "c1"], service="hivellama"), image("h2", 40, [r + "c2"], service="hivellama"),
                 image("h3", 0, [r + "c3"], service="hivellama"))
        self.containers.append(container("h3", r + "c3"))
        self.ok()
        self.assertEqual(self.removed(), [r + "c1"])

    def test_butler_and_portfolio_previous_digests_are_kept_per_image(self):
        for name in ("butler-backend", "butler-frontend", "portfolio"):
            repo = "ghcr.io/william-dwe/" + name
            # The containerd store also lists a digest pull under RepoTags.
            self.add(*[image(f"{name}{n}", days, [f"{repo}@sha256:{n}"], [f"{repo}@sha256:{n}"]) for n, days in ((1, 50), (2, 30), (3, 20))])
            self.containers.append(container(name + "3", f"{repo}@sha256:3"))
        self.ok()
        self.assertEqual(self.removed(), [f"ghcr.io/william-dwe/{n}@sha256:1" for n in ("butler-backend", "butler-frontend", "portfolio")])

    def test_hivestash_previous_build_is_kept_although_untagged(self):
        s = "hivestash-web"
        self.add(image("s1", 50, service=s), image("s2", 30, service=s), image("s3", 0, ["butler-iac/hivestash-web:local"], service=s))
        self.containers.append(container("s3", "butler-iac/hivestash-web:local"))
        self.ok()
        self.assertEqual(self.removed(), ["sha256:s1"])

    def test_identical_rebuild_does_not_count_as_the_previous_version(self):
        s = "hivestash-web"
        self.add(image("s1", 30, service=s), image("again", 1, service=s, layers=["same"]),
                 image("s3", 0, ["butler-iac/hivestash-web:local"], service=s, layers=["same"]))
        self.containers.append(container("s3", "butler-iac/hivestash-web:local"))
        self.ok()
        self.assertEqual(self.removed(), ["sha256:again"])

    def test_after_a_rollback_both_neighbours_are_kept(self):
        r = "butler-iac/hivellama:"
        self.add(*[image(f"h{n}", days, [f"{r}c{n}"], service="hivellama") for n, days in ((1, 70), (2, 60), (3, 50), (4, 40), (5, 30))])
        self.containers.append(container("h3", r + "c3"))
        self.ok()
        self.assertEqual(self.removed(), [r + "c1", r + "c4"])

    def test_service_without_container_keeps_its_two_newest(self):
        r = "butler-iac/hivellama:"
        self.add(*[image(f"h{n}", days, [f"{r}c{n}"], service="hivellama") for n, days in ((1, 70), (2, 60), (3, 50))])
        self.ok()
        self.assertEqual(self.removed(), [r + "c1"])

    def test_container_whose_image_id_is_gone_counts_by_name(self):
        r = "butler-iac/hivellama:"  # a cached rebuild moves the tag to a new ID while the container keeps the old one
        self.add(*[image(f"h{n}", days, [f"{r}c{n}"], service="hivellama") for n, days in ((1, 70), (2, 60), (3, 50))])
        self.containers.append(container("replaced", r + "c3"))
        self.ok()
        self.assertEqual(self.removed(), [r + "c1"])

    def test_container_that_matches_nothing_keeps_its_whole_repository(self):
        self.add(image("a", 90, ["vendor/a:1"]), image("b", 90, ["vendor/b:1"]))
        self.containers.append(container("unknown", "vendor/a:2"))
        self.ok()
        self.assertEqual(self.removed(), ["vendor/b:1"])

    def test_untagged_goes_at_any_age_and_unreadable_is_kept(self):
        broken = image("broken", 90, ["vendor/a:1"]); broken["RootFS"] = {}; broken["Config"] = None
        self.add(image("dangling", 1), broken)
        self.ok()
        self.assertEqual(self.removed(), ["sha256:dangling"])

    def test_all_names_of_an_image_go_together(self):
        self.add(image("a", 90, ["vendor/a:1", "registry:5000/vendor/a:1"]))
        self.ok()
        self.assertEqual(self.removed(), ["registry:5000/vendor/a:1", "vendor/a:1"])


class SafetyTest(Base):
    def setUp(self):
        super().setUp()
        self.add(image("a", 90, ["vendor/a:1"]), image("b", 90, ["vendor/b:1"]))

    def test_only_images_and_build_cache_are_ever_changed(self):
        self.assertEqual(self.run_it().returncode, 0)
        self.assertEqual(self.changes(), [["image", "rm", "vendor/a:1"], ["image", "rm", "vendor/b:1"],
                                          ["builder", "prune", "--force", "--filter", "until=168h"]])

    def test_script_text_has_no_other_docker_command(self):
        code = "\n".join(l for l in SCRIPT.read_text().splitlines() if not l.lstrip().startswith("#"))
        used = set(re.findall(r"\bdocker ((?:image|container|system|builder|volume|network|buildx|compose) \S+|(?!cleanup)[a-z]+\b)", code))
        self.assertEqual(used, {"ps", "image ls", "image inspect", "container inspect", "system df", "image rm", "builder prune"})
        for word in ("--volumes", "system prune", "image prune", "volume", "network", "rm -f", "rm --force"):
            self.assertNotIn(word, code)

    def test_dry_run_changes_nothing_and_says_how_much(self):
        self.cache = [{"Size": "1.5GB", "LastUsedSince": "3 weeks ago", "InUse": "false", "Shared": "false", "CacheType": "regular"},
                      {"Size": "500MB", "LastUsedSince": "7 days ago", "InUse": "false", "Shared": "false", "CacheType": "regular"},
                      {"Size": "9GB", "LastUsedSince": "6 days ago", "InUse": "false", "Shared": "false", "CacheType": "regular"},
                      {"Size": "9GB", "LastUsedSince": "2 months ago", "InUse": "false", "Shared": "true", "CacheType": "regular"}]
        r = self.run_it("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.changes(), [])
        self.assertIn("vendor/a:1", r.stdout)
        self.assertIn("2 images, up to 0.20 GB", r.stdout)
        self.assertIn("2 build cache records, up to 2.00 GB", r.stdout)

    def test_free_space_is_logged_before_and_after(self):
        out = self.run_it().stdout
        self.assertLess(out.index("free before:"), out.index("vendor/a:1"))
        self.assertGreater(out.index("free after:"), out.index("vendor/b:1"))

    def test_unknown_argument_is_refused(self):
        self.assertEqual(self.run_it("--dryrun").returncode, 2)
        self.assertEqual(self.calls, [])

    def test_docker_error_while_reading_removes_nothing(self):
        for call in ("image ls", "image inspect", "container inspect"):
            self.assertNotEqual(self.run_it(FAKE_FAIL=call).returncode, 0, call)
            self.assertEqual(self.changes(), [], call)

    def test_no_containers_at_all_removes_nothing(self):
        self.containers = []
        self.assertEqual(self.run_it().returncode, 1)
        self.assertEqual(self.changes(), [])

    def test_one_failed_removal_does_not_stop_the_rest_but_fails_the_run(self):
        r = self.run_it(FAKE_RM_FAIL="vendor/a:1")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(len(self.changes()), 3)
        self.assertIn("free after:", r.stdout)

    def test_does_not_run_during_a_backup(self):
        r = self.run_it(FAKE_BACKUP="activating")
        self.assertEqual(r.returncode, 1)
        self.assertIn("backup", r.stderr)
        self.assertEqual(self.calls, [])

    def test_does_not_run_during_a_deploy(self):
        fd = os.open(self.repo / ".git", os.O_RDONLY); self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_SH)
        r = self.run_it()
        self.assertEqual(r.returncode, 1)
        self.assertIn("deploy", r.stderr)
        self.assertEqual(self.calls, [])

    def test_units(self):
        unit = (ROOT / "systemd/docker-cleanup.service").read_text()
        self.assertIn("OnFailure=docker-cleanup-notify.service", unit)
        self.assertRegex(unit, r"(?m)^Before=backup\.service$")  # holds back a backup that comes due during the cleanup
        self.assertIn("NOTIFY_UNIT=docker-cleanup.service", (ROOT / "systemd/docker-cleanup-notify.service").read_text())


class DeployLockTest(Base):
    """gitops-pull-apply.sh takes the same lock, shared."""
    def setUp(self):
        super().setUp()
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True, cwd=self.t)
        git("init", "-q", "--bare", "-b", "main", "origin.git")
        self.repo = self.t / "checkout"
        git("clone", "-q", "origin.git", "checkout")
        (self.repo / "scripts").mkdir()
        sync = self.repo / "scripts/git-sync.sh"; sync.write_text("#!/bin/sh\n"); sync.chmod(0o755)
        for a in (["add", "."], ["commit", "-q", "-m", "init"], ["push", "-q", "-u", "origin", "HEAD:main"]): git("-C", "checkout", *a)
        (self.t / "stack.env").write_text("")
        self.tool("docker", '#!/bin/sh\necho "$*" >>"$FAKE/calls"\n'
                            '(flock -xn 8 || echo locked >>"$FAKE/calls") 8<"$GITOPS_REPO/.git"\n')
        self.stamp = self.t / "stamp"
        (self.t / "calls").write_text("")

    def apply(self):
        env = {**self.env, "GITOPS_REPO": str(self.repo), "STACK_ENV": str(self.t / "stack.env"), "GITOPS_STAMP": str(self.stamp),
               "GITOPS_NOTIFY_STATE": str(self.t / "notify")}
        r = subprocess.run([str(APPLY)], env=env, capture_output=True, text=True, timeout=60)
        return r, (self.t / "calls").read_text()

    def test_deploy_is_put_off_while_the_cleanup_runs(self):
        fd = os.open(self.repo / ".git", os.O_RDONLY); self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        r, calls = self.apply()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("cleanup", r.stdout)
        self.assertEqual(calls, "")
        self.assertFalse(self.stamp.exists(), "a stamp would delay the retry")

    def test_deploy_holds_the_lock_while_compose_runs(self):
        r, calls = self.apply()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(calls, r"up -d --remove-orphans\nlocked")


if __name__ == "__main__":
    unittest.main()
