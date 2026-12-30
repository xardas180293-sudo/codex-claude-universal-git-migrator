"""Exercise an actual Git LFS installation entirely inside isolated, offline profiles."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import transfer


class LocalLFS(unittest.TestCase):
    def setUp(self):
        lab = self.enterContext(tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET")))
        self.base = Path(lab).resolve()
        self.src, self.dst = self.base / "source", self.base / "target"
        self.src.mkdir()
        journal = self.base / "journal"
        journal.mkdir(mode=0o700)
        self.plan = dict(repository=str(self.src), target=str(self.dst),
                         journal=str(journal), owner="local LFS lab", worktrees={})
        self.exe = shutil.which("git")
        if not self.exe or not shutil.which("git-lfs"):
            self.skipTest("Git and Git LFS are required for the local LFS acceptance suite")
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(HOME=lab, USERPROFILE=lab, XDG_CONFIG_HOME=str(self.base / '.config'),
                   GIT_CONFIG_GLOBAL=str(self.base / "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                   GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.git("lfs", "install", "--skip-repo")
        self.git("config", "--global", "core.autocrlf", "true")
        self.git("init", "-q", "-b", "main")
        self.git("lfs", "track", "*.bin")
        self.original = b"\0\xff\r\n" + bytes(range(256)) * 20
        self.asset = self.src / "my asset.bin"
        self.asset.write_bytes(self.original)
        self.git("add", ".")
        self.git("commit", "-qm", "LFS base")
        self.pointer = self.git("show", "HEAD:my asset.bin")
        self.assertIn(b"oid sha256:" + self.oid(self.original).encode(), self.pointer)
        self.assertEqual(self.object(self.original).read_bytes(), self.original)

    def git(self, *args, root=None):
        p = subprocess.run([self.exe, "-c", "core.hooksPath=" + os.devnull,
                            "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            *args], cwd=root or self.src, capture_output=True, timeout=60)
        if p.returncode:
            raise AssertionError(p.stderr.decode(errors="replace"))
        return p.stdout

    @staticmethod
    def oid(data):
        return hashlib.sha256(data).hexdigest()

    def object(self, data, root=None):
        oid = self.oid(data)
        return (root or self.src) / ".git/lfs/objects" / oid[:2] / oid[2:4] / oid

    def migrate(self, plan=None):
        before = transfer._hash(transfer._scan([self.src]))
        result = transfer.transfer(plan or self.plan)
        self.assertTrue(result["verified"])
        self.assertEqual(before, transfer._hash(transfer._scan([self.src])))
        return result

    def test_eight_clean_checkouts(self):
        for i in range(8):
            with self.subTest(attempt=i):
                content = self.original + bytes([i])
                self.asset.write_bytes(content)
                self.git("add", self.asset.name)
                self.git("commit", "-qm", f"asset {i}")
                self.assertEqual(self.git("status", "--porcelain"), b"")
                journal = self.base / f"journal-{i}"
                journal.mkdir(mode=0o700)
                dst = self.base / f"copy-{i}"
                plan = dict(self.plan, journal=str(journal), target=str(dst))
                self.assertEqual(self.migrate(plan)["lfs"], i + 2)
                self.assertEqual((dst / self.asset.name).read_bytes(), content)
                self.assertEqual(self.object(content, dst).read_bytes(), content)
                self.assertEqual(self.git("--no-optional-locks", "status", "--porcelain", root=dst), b"")
                self.assertEqual(transfer.rollback(plan)["isolated"], 1)
                self.assertFalse(dst.exists())

    def test_pointer_checkout_and_local_rehydration(self):
        self.asset.write_bytes(self.pointer)
        self.migrate()
        asset = self.dst / self.asset.name
        self.assertEqual(asset.read_bytes(), self.pointer)
        self.assertEqual(self.object(self.original, self.dst).read_bytes(), self.original)
        self.git("lfs", "checkout", self.asset.name, root=self.dst)
        self.assertEqual(asset.read_bytes(), self.original)
        with self.assertRaises(ValueError):
            transfer.rollback(self.plan)
        self.assertEqual(asset.read_bytes(), self.original)

    def test_stage_and_same_length_dirty_content(self):
        staged = self.original + b"\x00"
        dirty = self.original + b"\xbb"
        self.asset.write_bytes(staged)
        self.git("add", self.asset.name)
        self.asset.write_bytes(dirty)
        before_index = self.git("show", ":" + self.asset.name)
        self.assertEqual(self.migrate()["lfs"], 2)
        self.assertEqual(self.git("show", ":" + self.asset.name, root=self.dst), before_index)
        self.assertEqual(self.object(staged, self.dst).read_bytes(), staged)
        self.assertEqual((self.dst / self.asset.name).read_bytes(), dirty)
        self.assertTrue(self.git("status", "--porcelain", root=self.dst).startswith(b"MM "))

    def test_branch_index_and_older_stash(self):
        side = self.base / "side"
        restored = self.base / "restored"
        self.git("worktree", "add", "-qb", "side", str(side))
        self.plan["worktrees"][str(side)] = str(restored)
        content = [self.original + bytes([i]) for i in range(4)]
        path = side / self.asset.name
        path.write_bytes(content[0])
        self.git("add", self.asset.name, root=side)
        self.git("commit", "-qm", "side only", root=side)
        path.write_bytes(content[1])
        self.git("add", self.asset.name, root=side)
        for data in content[2:]:
            self.asset.write_bytes(data)
            self.git("add", self.asset.name)
            self.git("stash", "push", "-q")
        old = self.object(content[2])
        retained = self.base / "stash-only"
        old.rename(retained)
        with self.assertRaisesRegex(ValueError, "missing or truncated local LFS object"):
            transfer.transfer(self.plan)
        self.assertFalse(self.dst.exists() or restored.exists())
        retained.rename(old)
        result = self.migrate()
        self.assertEqual((result["stashes"], result["lfs"], result["worktrees"]), (2, 5, 2))
        for data in content:
            self.assertEqual(self.object(data, self.dst).read_bytes(), data)
        self.assertEqual((restored / path.name).read_bytes(), content[1])
        self.assertEqual(self.git("rev-parse", "HEAD", root=restored),
                         self.git("rev-parse", "HEAD", root=side))
        self.assertEqual(transfer.rollback(self.plan)["isolated"], 2)

    def test_missing_truncated_and_corrupt_object(self):
        obj = self.object(self.original)
        obj.rename(self.base / "retained")
        for payload, reason in [(None, "missing or truncated"), (b"a", "missing or truncated"),
                                (b"x" * len(self.original), "corrupt")]:
            with self.subTest(reason=reason):
                if payload is not None:
                    obj.write_bytes(payload)
                with self.assertRaisesRegex(ValueError, reason + ".*LFS object"):
                    transfer.transfer(self.plan)
                self.assertFalse(self.dst.exists())
                self.assertEqual(self.asset.read_bytes(), self.original)
        obj.write_bytes(self.original)
        self.assertTrue(self.migrate()["verified"])

if __name__ == "__main__":
    unittest.main()
