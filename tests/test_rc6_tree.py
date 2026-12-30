"""V9/V12: only disposable repositories, synthetic homes and local file transports."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_git_recovery import fixture, git, transfer
import portable_layout as layout


class GitTree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="t-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.src, self.dst = self.base / "source", self.base / "copy"
        self.home = self.base / "h"
        self.home.mkdir()
        self.journal = self.base / "journal"
        self.journal.mkdir(mode=0o700)
        self.plan = dict(schema=1, repository=str(self.src), target=str(self.dst),
                         journal=str(self.journal), owner="local fixture", worktrees={})
        self.env = dict(HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_HOME=str(self.home / ".codex"), CLAUDE_CONFIG_DIR=str(self.home / ".claude"))
        self.enterContext(patch.dict(os.environ, self.env))
        fixture(self.src)

    def cli(self, operation, confirm=None, deny=False):
        entry = Path(transfer.__file__).with_name("migrate.py")
        args = [sys.executable, "-I", "-B", str(entry), "project", operation,
                self.plan["repository"], self.plan["target"], "--journal", self.plan["journal"]]
        for src, dst in self.plan["worktrees"].items():
            args.extend(["--worktree", src, dst])
        if confirm:
            args.extend(["--confirm", confirm])
        proc = subprocess.run(args, capture_output=True, timeout=180)
        self.assertEqual(proc.returncode, 2 if deny else 0, proc.stderr[:400])
        if not deny:
            return json.loads(proc.stdout)

    def add_module(self):
        upstream = self.base / "upstream"
        fixture(upstream)
        git(self.src, "submodule", "add", "-q", upstream.as_posix(), "child")
        git(self.src, "commit", "-qm", "module")

    def test_nested_and_external_worktrees_scan_once(self):
        nested = self.src / ".claude/worktrees/feat"
        sibling = self.base / "sibling"
        git(self.src, "worktree", "add", "-qb", "nested", str(nested))
        git(self.src, "worktree", "add", "-qb", "other", str(sibling))
        (nested / "notes").write_bytes(b"local only")
        other = self.base / "other copy"
        self.plan["worktrees"][str(sibling)] = str(other)
        copied = self.dst / ".claude/worktrees/feat"
        before = transfer._scan([self.src, sibling])
        preview = transfer.inventory(self.plan)
        self.assertEqual(preview["files"], sum(info is not None for info in before.values()))
        self.assertEqual(len(preview["worktreeDetails"]), 3)
        self.assertEqual(preview["worktreeDetails"][2]["indexStages"]["bothModified"], 0)
        self.assertEqual(transfer.transfer(self.plan)["worktrees"], 3)
        self.assertEqual((copied / "notes").read_bytes(), b"local only")
        self.assertTrue(transfer.verify(self.plan)["verified"])
        for root in (copied, other):
            common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
            self.assertEqual(Path(common.decode().strip()), self.dst / ".git")
        old = git(nested, "rev-parse", "HEAD")
        git(copied, "commit", "--allow-empty", "-qm", "target only")
        self.assertNotEqual(old, git(copied, "rev-parse", "HEAD"))
        self.assertEqual(old, git(nested, "rev-parse", "HEAD"))
        self.assertEqual(before, transfer._scan([self.src, sibling]))
        with self.assertRaises(ValueError):
            transfer.rollback(self.plan)

    def test_explicit_nested_mapping_and_cold_rollback(self):
        nested = self.src / "local/one"
        git(self.src, "worktree", "add", "-qb", "inside", str(nested))
        wrong = dict(self.plan, worktrees={str(nested): str(self.dst / "moved")})
        with self.assertRaises(ValueError):
            transfer.inventory(wrong)
        self.plan["worktrees"][str(nested)] = str(self.dst / "local/one")
        self.assertTrue(transfer.transfer(self.plan)["verified"])
        self.src.rename(self.base / "retained")
        self.assertTrue(transfer.verify(self.plan)["verified"])
        self.assertEqual(transfer.rollback(self.plan)["isolated"], 1)
        self.assertFalse(self.dst.exists())

    def test_orphan_and_foreign_backlink_stop_before_copy(self):
        nested = self.src / "local/one"
        git(self.src, "worktree", "add", "-qb", "inside", str(nested))
        nested.rename(self.base / "retained")
        with self.assertRaisesRegex(ValueError, "registered.*(missing|orphan)"):
            transfer.inventory(self.plan)
        self.assertFalse(self.dst.exists())
        self.assertFalse(any(self.journal.iterdir()))

    def test_uninitialized_in_fresh_clone(self):
        self.add_module()
        clone = self.base / "clean clone"
        git(self.base, "clone", "-q", self.src.as_uri(), str(clone))
        self.plan.update(repository=str(clone))
        result = transfer.transfer(self.plan)
        self.assertEqual(result["uninitializedSubmodules"], 1)
        self.assertFalse((self.dst / "child/.git").exists())
        self.assertTrue(transfer.verify(self.plan)["verified"])
        self.assertEqual(git(self.dst, "submodule", "status")[:1], b"-")

    def test_initialized_side_module_moves_without_original(self):
        self.add_module()
        side = self.base / "feature"
        git(self.src, "worktree", "add", "-qb", "feature", str(side))
        target = self.base / "different depth/feature copy"
        target.parent.mkdir()
        self.plan["worktrees"][str(side)] = str(target)
        self.assertEqual(transfer.inventory(self.plan)["uninitializedSubmodules"], 1)
        git(side, "submodule", "update", "--init", "-q")
        (side / "child/notes").write_bytes(b"uncommitted")
        before = transfer._scan([self.src, side], allow_links=True)
        self.assertEqual(transfer.transfer(self.plan)["submodules"], 2)
        self.assertEqual(before, transfer._scan([self.src, side], allow_links=True))
        self.src.rename(self.base / "retained main")
        side.rename(self.base / "retained feature")
        self.assertTrue(transfer.verify(self.plan)["verified"])
        child = target / "child"
        self.assertEqual(Path(git(child, "rev-parse", "--show-toplevel").decode().strip()), child)
        self.assertEqual((child / "notes").read_bytes(), b"uncommitted")
        self.assertTrue(Path(git(child, "rev-parse", "--absolute-git-dir").decode().strip())
                        .is_relative_to(self.dst / ".git/worktrees"))
        git(child, "commit", "--allow-empty", "-qm", "only in copy")

    def test_cli_client_worktrees_and_source_only(self):
        for label, rel in enumerate((".codex" + "/worktrees/slot", ".claude/worktrees", ".gemini/antigravity/scratch")):
            root = self.home / rel / ("p" + str(label))
            git(self.src, "worktree", "add", "-qb", "feature-" + str(label), str(root))
            self.plan["worktrees"][str(root)] = str(self.base / ("copy-" + str(label)))
        (self.home / ".codex/auth.json").write_bytes(b"synthetic unrelated file")
        preview = self.cli("copy")
        self.assertEqual(preview["inventory"]["worktrees"], 4)
        self.assertFalse(any(self.journal.iterdir()))
        self.assertTrue(self.cli("copy", preview["confirm"])["result"]["verified"])
        self.assertFalse(any(self.dst.rglob("auth.json")))
        self.assertTrue(self.cli("verify", self.cli("verify")["confirm"])["result"]["verified"])

    def test_client_main_must_be_a_git_root_and_cannot_be_a_destination(self):
        for rel in (".codex" + "/worktrees", ".claude/worktrees", ".gemini/antigravity/scratch"):
            with self.subTest(root=rel):
                base = self.home / rel
                base.mkdir(parents=True)
                root = base / "independent"
                fixture(root)
                self.plan.update(repository=str(root))
                self.assertEqual(self.cli("copy")["inventory"]["worktrees"], 1)
                for bad in (base, base.parent, root / "not-git"):
                    bad.mkdir(exist_ok=True)
                    self.plan.update(repository=str(bad))
                    self.cli("copy", deny=True)
                for field in ("target", "journal", "gitAlternate"):
                    with self.assertRaises(ValueError):
                        transfer._plan(dict(self.plan, repository=str(self.src), **{field: str(base / "forbidden")}))
                with self.assertRaises(ValueError):
                    layout.check_plan(dict(self.plan, repository=str(root), configuration=dict(target=str(root))))
        self.assertFalse(any(self.journal.iterdir()))
        self.assertFalse(self.dst.exists())

    def test_profile_siblings_and_external_registration_are_not_inputs(self):
        for rel in (".codex", ".claude", ".gemini", ".config", ".ssh"):
            profile = self.home / rel
            profile.mkdir(exist_ok=True)
            fixture(profile / "private")
            with self.assertRaises(ValueError):
                transfer.inventory(dict(self.plan, repository=str(profile / "private")))
        external = self.home / ".codex" / "worktrees/slot/client"
        external.mkdir(parents=True)
        (external / ".git").write_text("gitdir: ../elsewhere\n")
        self.plan["worktrees"][str(external)] = str(self.base / "side")
        with patch.object(transfer, "_scan", side_effect=AssertionError("foreign checkout was scanned")):
            with self.assertRaises(ValueError):
                transfer.inventory(self.plan)


if __name__ == "__main__":
    unittest.main()
