#!/usr/bin/env python3
"""ansible/roles/hivestash, clone to build, against a local bare remote: old branch, dirty tree, diverged main, already current."""
import os, pathlib, re, subprocess, tempfile, unittest
import yaml

ROLE = pathlib.Path(__file__).resolve().parent.parent / "ansible" / "roles" / "hivestash" / "tasks" / "main.yml"
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "ANSIBLE_NOCOLOR": "1", "ANSIBLE_FORCE_COLOR": "0"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=ENV, capture_output=True, text=True, check=True).stdout.strip()


class HivestashBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.t = pathlib.Path(self.tmp.name)
        self.origin, self.repo, self.other, self.built = t / "origin.git", t / "checkout", t / "other", t / "built"
        git(t, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(t, "clone", "-q", str(self.origin), str(self.other))
        self.commit(self.other, "app.txt", "v1\n")
        self.commit(self.other, ".gitignore", "local.cfg\n")
        self.push()
        git(t, "clone", "-q", str(self.origin), str(self.repo))
        # The role's own tasks from the clone on; only the Go call is swapped for a record of what would be built.
        tasks = yaml.safe_load(ROLE.read_text())
        tasks = tasks[[x["name"] for x in tasks].index("Clone hivestash"):]
        tasks[-1]["ansible.builtin.command"]["cmd"] = f"cp app.txt {self.built}"
        play = [{"hosts": "localhost", "gather_facts": False, "tasks": tasks,
                 "vars": {"admin_user": "nobody-used", "hivestash_repo_url": str(self.origin), "hivestash_dir": str(self.repo)}}]
        (t / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, repo, name, text):
        (repo / name).write_text(text); git(repo, "add", "-f", name); git(repo, "commit", "-q", "-m", f"{name} {text.strip()}")

    def push(self):
        git(self.other, "push", "-q", "origin", "HEAD:main")

    def release(self, text="v2\n"):
        self.commit(self.other, "app.txt", text); self.push()

    def play(self, *args):
        return subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", "play.yml", *args],
                              cwd=self.t, env=ENV, capture_output=True, text=True)

    def state(self):
        return (git(self.repo, "branch", "--show-current"), git(self.repo, "rev-parse", "HEAD"),
                git(self.repo, "status", "--porcelain"))

    def assert_built(self, r, text, changed):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.built.read_text(), text, "built from the wrong code")
        self.assertEqual(int(re.search(r"changed=(\d+)", r.stdout)[1]), changed, r.stdout)

    def assert_refused(self, message):
        before = self.state()
        r = self.play()
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn(message, r.stdout)
        self.assertEqual(self.state(), before)
        self.assertFalse(self.built.exists(), "built although the checkout was refused")

    def test_old_branch_is_switched_to_current_main(self):
        git(self.repo, "switch", "-q", "-c", "phase-2-web")
        self.commit(self.repo, "app.txt", "old\n")
        old = git(self.repo, "rev-parse", "HEAD")
        self.release()
        self.assert_built(self.play(), "v2\n", changed=1)
        self.assertEqual(self.state()[0], "main")
        self.assertEqual(git(self.repo, "rev-parse", "phase-2-web"), old)

    def test_already_current_changes_nothing(self):
        self.release()
        self.assert_built(self.play(), "v2\n", changed=1)
        self.assert_built(self.play(), "v2\n", changed=0)

    def test_missing_checkout_is_cloned(self):
        subprocess.run(["rm", "-rf", str(self.repo)], check=True)
        self.assert_built(self.play(), "v1\n", changed=1)

    def test_missing_local_main_is_created(self):
        git(self.repo, "switch", "-q", "-c", "phase-2-web")
        git(self.repo, "branch", "-q", "-D", "main")
        self.release()
        self.assert_built(self.play(), "v2\n", changed=1)

    def test_modified_file_is_refused(self):
        self.release()
        (self.repo / "app.txt").write_text("edited\n")
        self.assert_refused("has local changes")
        self.assertEqual((self.repo / "app.txt").read_text(), "edited\n")

    def test_untracked_file_is_refused(self):
        (self.repo / "notes.txt").write_text("mine\n")
        self.assert_refused("has local changes")

    def test_diverged_main_is_refused(self):
        self.commit(self.repo, "local.txt", "mine\n")
        self.release()
        self.assert_refused("not on origin/main")

    def test_unpushed_commit_on_main_is_refused(self):
        self.commit(self.repo, "local.txt", "mine\n")
        self.assert_refused("not on origin/main")

    def test_detached_commit_on_no_branch_is_refused(self):
        git(self.repo, "switch", "-q", "--detach")
        self.commit(self.repo, "local.txt", "mine\n")
        self.assert_refused("no branch or tag")

    def test_ignored_file_is_not_overwritten(self):
        (self.repo / "local.cfg").write_text("mine\n")
        self.commit(self.other, "local.cfg", "theirs\n"); self.push()
        r = self.play()
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertEqual((self.repo / "local.cfg").read_text(), "mine\n")
        self.assertFalse(self.built.exists())

    def test_check_mode_touches_nothing(self):
        git(self.repo, "switch", "-q", "-c", "phase-2-web")
        self.release()
        before = self.state()
        r = self.play("--check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.state(), before)
        self.assertFalse(self.built.exists())


if __name__ == "__main__":
    unittest.main()
