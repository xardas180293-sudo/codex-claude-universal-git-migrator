"""Real Git config round trips, including metadata unknown to the migration tool."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_transfer import fixture, git, transfer


class DeveloperConfig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src, self.dst = self.root / "source", self.root / "target"
        self.journal = self.root / "journal"
        self.journal.mkdir(mode=0o700)
        self.plan = dict(repository=str(self.src), target=str(self.dst),
                         journal=str(self.journal), owner="local fixture", worktrees={})
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                                     GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL=""))
        fixture(self.src)

    def preview(self, roots, files, count):
        before = transfer._scan(roots)
        summary = transfer.inventory(self.plan)["gitConfig"]
        self.assertEqual(summary["files"], files)
        self.assertGreaterEqual(summary["inactive"], count)
        self.assertEqual(transfer._scan(roots), before)
        self.assertFalse(self.dst.exists())
        self.assertFalse(any(self.journal.iterdir()))
        copied = transfer.transfer(self.plan)
        self.assertTrue(copied["verified"])
        self.assertEqual(copied["gitConfig"], summary)
        self.assertEqual(transfer._scan(roots), before)
        return before, summary

    def check_recovery(self, path, values):
        original = self.src / ".git" / path
        inactive = self.dst / ".git" / (str(path) + ".megahub-inactive")
        self.assertEqual(inactive.read_bytes(), original.read_bytes())
        for key, expected in values.items():
            raw = git(self.dst, "config", "--no-includes", "--file", str(inactive),
                      "--null", "--get-all", key)
            self.assertEqual(raw, b"".join(v.encode() + b"\0" for v in expected))
        return inactive

    def finish(self, roots, before, summary):
        self.assertEqual(transfer.verify(self.plan)["gitConfig"], summary)
        self.assertEqual(transfer.rollback(self.plan)["isolated"], len(roots))
        self.assertFalse(self.dst.exists())
        self.assertEqual(transfer._scan(roots), before)

    def test_branch_remotes_lfs_and_editor(self):
        branch = "Feature/Grüße.v2+RC#17@Team"
        remote = "Team.EU-2"
        git(self.src, "switch", "-qc", branch)
        for name in ("origin", remote):
            git(self.src, "remote", "add", name, f"https://example.invalid/{name}.git")
        git(self.src, "config", f"branch.{branch}.remote", remote)
        git(self.src, "config", f"branch.{branch}.merge", "refs/heads/main")
        endpoint = "https://example.invalid/Team.EU-2.git/info/lfs"
        values = {f"branch.{branch}.vscode-merge-base": [remote + "/main"],
                  f"remote.{remote}.gh-resolved": ["base"],
                  f"lfs.{endpoint}.access": ["basic"],
                  f"lfs.{endpoint}.locksverify": ["true"],
                  "lfs.locksverify": ["false"]}
        for key, (value,) in values.items():
            git(self.src, "config", key, value)
        before, summary = self.preview([self.src], 1, len(values))
        self.check_recovery("config", values)
        active = git(self.dst, "config", "--local", "--null", "--name-only", "--list").split(b"\0")
        for key in values:
            self.assertNotIn(key.encode(), active)
        self.assertEqual(git(self.dst, "branch", "--show-current").strip(), branch.encode())
        self.assertEqual(git(self.dst, "config", f"branch.{branch}.remote").strip(), remote.encode())
        self.assertEqual(git(self.dst, "config", f"branch.{branch}.merge").strip(), b"refs/heads/main")
        for name in ("origin", remote):
            self.assertEqual(git(self.dst, "config", f"remote.{name}.fetch"),
                             git(self.src, "config", f"remote.{name}.fetch"))
        self.finish([self.src], before, summary)

    def test_new_tool_and_worktree_overrides(self):
        extra, link = self.root / "side old", self.root / "side new"
        git(self.src, "worktree", "add", "-qb", "review/issue#7", str(extra))
        self.plan["worktrees"][str(extra)] = str(link)
        git(self.src, "config", "extensions.worktreeConfig", "true")
        admin = Path(git(extra, "rev-parse", "--absolute-git-dir").decode().strip())
        relative = admin.relative_to(self.src / ".git") / "config.worktree"
        key = f"tool{uuid.uuid4().hex}.Board.View-4.label"
        cases = [(self.src, "config.worktree", ["  Alpha #1  ", "zweite\nZeile"]),
                 (extra, relative, ["Überblick", "", "Übersicht"])]
        for root, _, values in cases:
            for value in values:
                git(root, "config", "--worktree", "--add", key, value)
        roots = [self.src, extra]
        before, summary = self.preview(roots, 2, 5)
        for (_, path, values), target in zip(cases, [self.dst, link], strict=True):
            recovery = self.check_recovery(path, {key: values})
            names = git(target, "config", "--null", "--name-only", "--list").split(b"\0")
            self.assertNotIn(key.encode(), names)
        self.assertEqual(git(link, "branch", "--show-current").strip(), b"review/issue#7")
        saved = recovery.read_bytes()
        recovery.write_bytes(saved + b"\n# edited after migration\n")
        for operation in (transfer.verify, transfer.rollback):
            with self.assertRaises(ValueError):
                operation(self.plan)
            self.assertTrue(self.dst.exists() and link.exists())
        recovery.write_bytes(saved)
        self.finish(roots, before, summary)
        self.assertFalse(link.exists())


if __name__ == "__main__":
    unittest.main()
