"""RC5: local Git programs stay inert throughout migration and ordinary first use."""
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import transfer


class ConfigSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rc5 markers ", dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.marker = self.root / "invoked"
        profile = self.root / "fixture.gitconfig"
        profile.write_bytes(b"[user]\nname = Fixture\nemail = fixture@example.invalid\n")
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(profile),
                   GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        journal = self.root / "journal"
        journal.mkdir(mode=0o700)
        self.plan = dict(repository=str(self.source), target=str(self.target),
                         journal=str(journal), owner="fixture", worktrees={})
        self.unknown = "tool" + uuid.uuid4().hex + ".layout"

    def git(self, repo, *args):
        # No safety overrides: normal Git must be safe even after MegaHub exits.
        return subprocess.run(["git", *args], cwd=repo, check=True, timeout=30,
                              stdin=subprocess.DEVNULL, capture_output=True).stdout

    def project(self, repo, husky):
        repo.mkdir()
        self.git(repo, "init", "-q", "-b", "main")
        (repo / ".gitattributes").write_bytes(b"sample filter=fixture diff=fixture -text\n")
        (repo / "sample").write_bytes(b"base\n")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-qm", "base")
        (repo / "sample").write_bytes(b"local edits\n")
        marker = shlex.quote(self.marker.as_posix())

        def program(path, label, action=":"):
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(f"#!/bin/sh\necho {label} >> {marker}\n{action}\n".encode())
            path.chmod(0o755)
            return shlex.quote(path.as_posix())

        program(repo / ".git/hooks/post-checkout", "ordinary")
        program(repo / ".husky/_/post-checkout", "husky")
        monitor = program(self.root / "monitor", "monitor", "exit 1")
        clean = program(self.root / "clean", "clean", "cat")
        diff = program(self.root / "diff", "diff")
        helper = program(self.root / "helper", "helper")
        (repo / ".git/extra").write_bytes(b"[fixture]\n included = yes\n")
        (repo / ".git/conditional").write_bytes(b"[fixture]\n conditional = yes\n")
        config = repo / ".git/config"
        settings = {
            "core.fsmonitor": monitor, "filter.fixture.clean": clean,
            "filter.fixture.smudge": clean, "diff.external": diff,
            "diff.fixture.textconv": helper, "credential.helper": "!" + helper,
            "core.sshCommand": helper, "core.askPass": helper,
            "alias.fixture": "!" + helper, "include.path": "extra",
            "includeIf.onbranch:main.path": "conditional",
            "remote.local.url": "https://fixture.invalid/repo",
            "remote.local.uploadpack": helper,
            "url.ssh://redirect.invalid/.insteadOf": "https://fixture.invalid/",
            "url.ssh://redirect.invalid/.pushInsteadOf": "https://fixture.invalid/",
            self.unknown: "panel-3",
        }
        if husky:
            settings["core.hooksPath"] = ".husky/_"
        for key, value in settings.items():
            self.git(repo, "config", "--file", str(config), key, value)
        return config.read_bytes()

    def ordinary_use(self, repo):
        self.assertIn(b"sample", self.git(repo, "status", "--porcelain"))
        self.git(repo, "diff", "--", "sample")
        self.git(repo, "add", "sample")
        self.git(repo, "checkout", "-qb", "feature/first-use")

    def test_controls_fire_in_disposable_repositories(self):
        for husky in (False, True):
            with self.subTest(husky=husky):
                repo = self.root / ("control-" + str(husky))
                self.project(repo, husky)
                self.assertEqual(self.git(repo, "config", "--get", "fixture.conditional"), b"yes\n")
                self.assertEqual(self.git(repo, "remote", "get-url", "local"),
                                 b"ssh://redirect.invalid/repo\n")
                self.marker.write_bytes(b"")
                self.ordinary_use(repo)
                marks = set(self.marker.read_text().splitlines())
                self.assertTrue({"monitor", "clean", "diff", "husky" if husky else "ordinary"} <= marks, marks)

    def test_husky_and_helpers_inactive_on_first_use(self):
        original = self.project(self.source, husky=True)
        self.assertFalse(self.marker.exists())
        self.assertTrue(transfer.transfer(self.plan)["verified"])
        self.assertFalse(self.marker.exists())
        self.ordinary_use(self.target)
        self.assertFalse(self.marker.exists())
        self.assertEqual((self.source / ".git/config").read_bytes(), original)
        self.assertEqual((self.target / ".git/config.megahub-inactive").read_bytes(), original)
        self.assertEqual((self.target / ".husky/_/post-checkout").read_bytes(),
                         (self.source / ".husky/_/post-checkout").read_bytes())
        active = self.git(self.target, "config", "--includes", "--name-only", "--list").lower().splitlines()
        for prefix in (b"include.", b"includeif.", b"fixture.", b"filter.", b"diff.", b"credential.",
                       b"core.sshcommand", b"core.askpass", b"alias.", b"url.", b"remote.local.",
                       self.unknown.encode()):
            self.assertFalse(any(key.startswith(prefix) for key in active), prefix)
        # Inspect URL expansion locally. No transport command is started.
        self.git(self.target, "config", "remote.probe.url", "https://fixture.invalid/repo")
        for args in ((), ("--push",)):
            self.assertEqual(self.git(self.target, "remote", "get-url", *args, "probe"),
                             b"https://fixture.invalid/repo\n")

    def test_inventory_verify_and_rollback_keep_original(self):
        original = self.project(self.source, husky=False)
        before = transfer._scan([self.source])
        preview = transfer.inventory(self.plan)["gitConfig"]
        self.assertGreater(preview["inactive"], 0)
        self.assertEqual(preview["files"], 1)
        self.assertFalse(self.target.exists())
        self.assertEqual(transfer.transfer(self.plan)["gitConfig"], preview)
        self.assertFalse((self.target / ".git/hooks/post-checkout").exists())
        self.assertEqual((self.target / ".git/hooks.megahub-inactive/post-checkout").read_bytes(),
                         (self.source / ".git/hooks/post-checkout").read_bytes())
        saved = self.target / ".git/config.megahub-inactive"
        self.assertEqual(saved.read_bytes(), original)
        self.assertTrue(transfer.verify(self.plan)["verified"])
        saved.write_bytes(original + b"# changed\n")
        with self.assertRaises(ValueError):
            transfer.rollback(self.plan)
        self.assertTrue(self.target.exists())
        saved.write_bytes(original)
        self.assertEqual(transfer.rollback(self.plan)["isolated"], 1)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.marker.exists())
        self.assertEqual(transfer._scan([self.source]), before)


if __name__ == "__main__":
    unittest.main()
