"""Rollback after native Git reads, interrupted moves and genuine changes."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_git_recovery import fixture, git, transfer


class RollbackAfterRead(unittest.TestCase):
    def checkout(self, version=2, linked=False, clean=False):
        tmp = tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        src, dst, journal = base / "src", base / "dst", base / "journal"
        journal.mkdir(mode=0o700)
        fixture(src)
        (src / "tracked-long").write_bytes(b"second\n")
        git(src, "add", "tracked-long")
        if clean:
            git(src, "commit", "-qm", "clean checkout")
        git(src, "update-index", "--index-version", str(version))
        worktrees = {}
        if linked:
            git(src, "worktree", "add", "-qb", "side", str(base / "side"))
            worktrees[str(base / "side")] = str(base / "linked")
        plan = dict(owner="fixture", repository=str(src), target=str(dst),
                    journal=str(journal), worktrees=worktrees)
        transfer.transfer(plan)
        return plan, dst

    def test_reads_then_rollback(self):
        for version in (2, 4):
            with self.subTest(version=version):
                plan, dst = self.checkout(version, clean=True)
                index = dst / ".git/index"
                before = index.read_bytes()
                os.utime(dst / "tracked", (1600000000, 1600000000))
                git(dst, "status", "--short")
                self.assertNotEqual(before, index.read_bytes())
                git(dst, "log", "-1")
                git(dst, "diff", "--stat")
                self.assertTrue(transfer.verify(plan)["verified"])
                self.assertTrue(transfer.transfer(plan)["reused"])
                self.assertEqual(transfer.rollback(plan)["isolated"], 1)
                self.assertFalse(dst.exists())
                saved, = dst.parent.glob("dst.aborted-*")
                self.assertEqual((saved / "tracked").read_bytes(), b"initial\n")
                self.assertTrue(transfer.transfer(plan)["verified"])
                self.assertTrue(saved.exists())

    def test_writes_are_protected(self):
        edits = {
            "branch": lambda d: git(d, "branch", "keep"),
            "commit": lambda d: git(d, "commit", "-qm", "keep"),
            "stash": lambda d: git(d, "stash", "push", "-q"),
            "untracked": lambda d: (d / "index").write_bytes(b"new"),
            "modified": lambda d: (d / "tracked").write_bytes(b"changed\n"),
            "stage": lambda d: git(d, "reset", "-q", "--", "tracked-long"),
            "flags": lambda d: git(d, "update-index", "--assume-unchanged", "tracked"),
            "undo": lambda d: git(d, "update-index", "--skip-worktree", "tracked"),
        }
        for kind, change in edits.items():
            with self.subTest(change=kind):
                plan, dst = self.checkout()
                git(dst, "status", "--short")
                change(dst)
                observed = transfer._scan([dst])
                with self.assertRaisesRegex(ValueError, "destination content changed"):
                    transfer.rollback(plan)
                self.assertEqual(observed, transfer._scan([dst]))

    def test_regenerated_hooks_require_exact_originals_and_pins(self):
        for pins in transfer._LFS_DEFAULTS:
            entries = {(0, ".git/hooks"): None}
            for name, pin in zip(transfer._LFS_HOOKS, pins, strict=True):
                value = (350, 0o755, pin)
                entries[0, ".git/hooks/" + name] = value
                entries[0, ".git/hooks.megahub-inactive/" + name] = value
            original = {k: v for k, v in entries.items() if "inactive" in k[1]}
            baseline = transfer._hash(original)
            def same(values, lfs=True):
                return transfer._recovery_digest([], values, [], lfs=lfs) == baseline
            self.assertTrue(same(entries))
            self.assertFalse(same(entries, False))
            active = (0, ".git/hooks/pre-push")
            hidden = (0, ".git/hooks.megahub-inactive/pre-push")
            changed = (350, 0o755, "f" * 64)
            self.assertFalse(same({**entries, (0, ".git/hooks/user"): changed}))
            self.assertFalse(same({k: v for k, v in entries.items() if k != active}))
            self.assertFalse(same({**entries, active: changed}))
            self.assertFalse(transfer._regenerated_hooks({**entries, active: changed, hidden: changed}))

    def test_interrupted_rollback_after_refresh(self):
        import hub_install
        plan, dst = self.checkout(linked=True)
        other = dst.parent / "linked"
        for root in (dst, other):
            os.utime(root / "tracked", (1600000000, 1600000000))
            git(root, "status", "--short")
        move = hub_install._move
        def interrupt(source, target):
            if source == other:
                raise InterruptedError()
            move(source, target)
        with patch.object(hub_install, "_move", interrupt), self.assertRaises(InterruptedError):
            transfer.rollback(plan)
        self.assertFalse(dst.exists())
        self.assertTrue(other.is_dir())
        path = other / "tracked"
        original = path.read_bytes()
        path.write_bytes(b"keep me\n")
        with self.assertRaisesRegex(ValueError, "destination content changed"):
            transfer.rollback(plan)
        self.assertEqual(path.read_bytes(), b"keep me\n")
        path.write_bytes(original)
        self.assertEqual(transfer.rollback(plan)["isolated"], 2)
        self.assertTrue(transfer.transfer(plan)["verified"])


if __name__ == "__main__":
    unittest.main()
