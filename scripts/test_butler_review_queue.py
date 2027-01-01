"""butler-review-queue.sh against a fake docker, through a symlink like the installed one. Never real Docker."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

try:
    import yaml
except ImportError:
    yaml = None

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPOSE = "manifests/hermes/compose.yml"
OFF = "  deploy: &hermes-off { replicas: 0 }\n"


class Queue(unittest.TestCase):
    def run_queue(self, off, docker):
        t = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, t)
        for d in ("repo/scripts", "repo/manifests/hermes", "bin", "installed"):
            (t / d).mkdir(parents=True)
        for f in ("butler-review-queue.sh", "butler-review-queue.prompt.md"):
            shutil.copy2(ROOT / "scripts" / f, t / "repo/scripts" / f)
        text = (ROOT / COMPOSE).read_text()
        (t / "repo" / COMPOSE).write_text(text if off else text.replace(OFF, ""))
        (t / "bin/docker").write_text(f'#!/bin/sh\necho "$*" >>"{t}/argv"\n{docker}\n')
        (t / "bin/docker").chmod(0o755)
        link = t / "installed/butler-review-queue.sh"
        link.symlink_to(t / "repo/scripts/butler-review-queue.sh")
        r = subprocess.run([link], capture_output=True, text=True, timeout=30,
                           env={"PATH": f"{t / 'bin'}:{os.environ['PATH']}", "HOME": str(t)})
        calls = (t / "argv").read_text() if (t / "argv").exists() else ""
        return r, calls

    def test_switched_off_exits_cleanly_without_docker(self):
        r, calls = self.run_queue(True, "echo 'No such container' >&2; exit 1")
        self.assertEqual((r.returncode, r.stderr, calls), (0, "", ""))
        self.assertIn("switched off", r.stdout)

    def test_not_switched_off_a_missing_gateway_still_fails(self):
        r, calls = self.run_queue(False, "echo 'No such container' >&2; exit 1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("hermes-gateway", calls)

    def test_not_switched_off_empty_queue_starts_no_librarian(self):
        r, calls = self.run_queue(False, "echo '{\"pending\": 0}'")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("librarian chat", calls)

    def test_not_switched_off_pending_packets_start_the_librarian(self):
        r, calls = self.run_queue(False, "echo '{\"pending\": 2}'")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("librarian chat", calls)

    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_every_hermes_service_is_switched_off(self):
        services = yaml.safe_load((ROOT / COMPOSE).read_text())["services"]
        self.assertEqual(sorted(services), ["agent-src", "dashboard", "gateway", "webui"])
        for name, service in services.items():
            self.assertEqual(service.get("deploy"), {"replicas": 0}, name)


if __name__ == "__main__":
    unittest.main()
