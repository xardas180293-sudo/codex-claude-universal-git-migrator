"""Synthetic, fully local recovery exercises for linked worktrees and older stashes."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import subprocess
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import transfer

def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")
    p = subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", "-c", "core.longpaths=true", *args],
                       cwd=root, env=env, capture_output=True)
    if p.returncode:
        raise AssertionError(p.stderr.decode(errors="replace"))
    return p.stdout


def fixture(root):
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "tracked").write_bytes(b"initial\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")


class GitRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.src, self.dst = self.base / "source", self.base / "destination"
        fixture(self.src)
        journal = self.base / "journal"
        journal.mkdir(mode=0o700)
        self.plan = dict(repository=str(self.src), target=str(self.dst),
                         journal=str(journal), owner="isolated recovery", worktrees={})
        self.content = b"local data\x00\xff\n"
        self.oid = hashlib.sha256(self.content).hexdigest()
        self.asset = Path(".git/lfs/objects") / self.oid[:2] / self.oid[2:4] / self.oid

    def test_shared_clone_of_previously_dissociated_store(self):
        # The first restored repository must itself work as the source of a new,
        # explicitly approved shared clone, even without the original upstream.
        first = self.base / "first shared"
        git(self.base, "clone", "--shared", str(self.src), str(first))
        plan = dict(self.plan, repository=str(first), gitAlternate=str(self.src / ".git/objects"))
        self.assertTrue(transfer.transfer(plan)["verified"])
        self.src.rename(self.base / "retained original")
        second = self.base / "second shared"
        final = self.base / "independent"
        git(self.base, "clone", "--shared", str(self.dst), str(second))
        (second / "tracked").write_bytes(b"work in progress")
        journal = self.base / "second journal"
        journal.mkdir(mode=0o700)
        store = self.dst / ".git/objects"
        again = dict(plan, repository=str(second), target=str(final),
                     gitAlternate=str(store), journal=str(journal))
        self.assertTrue(transfer.transfer(again)["verified"])
        # A near miss must not allow arbitrary pack sidecars from the store.
        bogus = store / "pack" / ("pack-umh-bad-" + "0" * 40 + ".idx")
        bogus.write_bytes(b"not an object index")
        with self.assertRaisesRegex(ValueError, "unsupported alternate"):
            transfer.verify_origins(again)
        self.dst.rename(self.base / "retained first copy")
        self.assertTrue(transfer.verify(again)["verified"])
        self.assertEqual(git(final, "show", "HEAD:tracked"), b"initial\n")
        self.assertEqual((final / "tracked").read_bytes(), b"work in progress")
        git(final, "fsck", "--full", "--no-dangling")

    def pointer(self, size):
        return (f"version https://git-lfs.github.com/spec/v1\n"
                f"oid sha256:{self.oid}\nsize {size}\n").encode()

    def test_older_stash_untracked_tree_requires_verified_local_asset(self):
        pointer = self.pointer(len(self.content))
        (self.src / "binary").write_bytes(pointer)
        git(self.src, "stash", "push", "-uqm", "untracked pointer")
        (self.src / "tracked").write_bytes(b"second stash")
        git(self.src, "stash", "push", "-qm", "newest")
        self.assertEqual(git(self.src, "show", "stash@{1}^3:binary"), pointer)
        order = git(self.src, "stash", "list", "--format=%H")
        self.assertEqual(len(order.splitlines()), 2)
        with self.assertRaisesRegex(ValueError, "LFS"):
            transfer.inventory(self.plan)
        self.assertFalse(self.dst.exists())
        blob = self.src / self.asset
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(b"x" * len(self.content))
        with self.assertRaisesRegex(ValueError, "LFS"):
            transfer.transfer(self.plan)
        self.assertFalse(self.dst.exists())
        blob.write_bytes(self.content)
        report = transfer.transfer(self.plan)
        self.assertEqual((report["stashes"], report["lfs"]), (2, 1))
        self.src.rename(self.base / "retained original")
        self.assertTrue(transfer.verify(self.plan)["verified"])
        self.assertEqual(git(self.dst, "stash", "list", "--format=%H"), order)
        self.assertEqual(git(self.dst, "show", "stash@{1}^3:binary"), pointer)
        self.assertEqual((self.dst / self.asset).read_bytes(), self.content)
        git(self.dst, "fsck", "--full", "--no-dangling")

    def test_conflicting_pointer_sizes_cannot_depend_on_object_iteration_order(self):
        for size in (len(self.content), len(self.content) + 1):
            (self.src / str(size)).write_bytes(self.pointer(size))
        git(self.src, "add", ".")
        blob = self.src / self.asset
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(self.content)
        with self.assertRaisesRegex(ValueError, "conflicting sizes for the same LFS object"):
            transfer.inventory(self.plan)

    def test_detached_conflict_stages_survive_source_move_and_changed_copy_blocks_rollback(self):
        side, restored = self.base / "detached", self.base / "restored"
        git(self.src, "worktree", "add", "-q", "--detach", str(side))
        self.plan["worktrees"][str(side)] = str(restored)
        (side / "tracked").write_bytes(b"detached change")
        git(side, "commit", "-qam", "detached")
        (self.src / "tracked").write_bytes(b"main change")
        git(self.src, "commit", "-qam", "main")
        with self.assertRaisesRegex(RuntimeError, r"failed \(1\)"):
            transfer._git(side, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                          "merge", "main")
        stages = git(side, "ls-files", "-u", "-z")
        self.assertEqual(stages.count(b"\x00"), 3)
        (side / "local").write_bytes(self.content)
        (self.src / "tracked").write_bytes(b"staged")
        git(self.src, "add", "tracked")
        (self.src / "tracked").write_bytes(b"working")
        head = git(side, "rev-parse", "HEAD", "MERGE_HEAD")
        result = transfer.transfer(self.plan)
        self.assertTrue(result["verified"] and result["fsck"])
        self.assertEqual(result["states"][1]["untracked"], 1)
        self.src.rename(self.base / "retained main")
        side.rename(self.base / "retained side")
        self.assertTrue(transfer.verify(self.plan)["verified"])
        self.assertTrue(transfer.transfer(self.plan)["reused"])
        self.assertEqual(git(restored, "ls-files", "-u", "-z"), stages)
        self.assertEqual(git(restored, "rev-parse", "HEAD", "MERGE_HEAD"), head)
        self.assertEqual(git(restored, "branch", "--show-current"), b"")
        self.assertEqual(git(self.dst, "show", ":tracked"), b"staged")
        self.assertEqual((self.dst / "tracked").read_bytes(), b"working")
        self.assertEqual((restored / "local").read_bytes(), self.content)
        (restored / "new").write_bytes(b"must remain")
        with self.assertRaisesRegex(ValueError, "destination content changed"):
            transfer.rollback(self.plan)
        self.assertEqual((restored / "new").read_bytes(), b"must remain")
        self.assertTrue(self.dst.is_dir())


if __name__ == "__main__":
    unittest.main()
