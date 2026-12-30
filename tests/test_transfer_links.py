"""Project symlink tests run on isolated local Git repositories."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_git_recovery import fixture, git, transfer


class TransferLinks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.src, self.dst = base / "source", base / "copy"
        fixture(self.src)
        journal = base / "journal"
        journal.mkdir(mode=0o700)
        self.plan = dict(repository=str(self.src), target=str(self.dst),
                         journal=str(journal), owner="local fixture")

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlink semantics")
    def test_internal_links_remain_relative_and_rollback_protects_edits(self):
        package = self.src / "node_modules" / "tool"
        package.mkdir(parents=True)
        (package / "run").write_bytes(b"synthetic")
        binaries = package.parent / ".bin"
        binaries.mkdir()
        (binaries / "tool").symlink_to("../tool/run")
        (self.src / "launch").symlink_to("node_modules/.bin/tool")
        (self.src / "package").symlink_to("node_modules/tool")
        (self.src / "through").symlink_to("package/../tool/run")
        git(self.src, "add", "launch")
        with self.assertRaisesRegex(ValueError, "symbolic link unsupported"):
            transfer._scan([self.src])
        before = transfer._scan([self.src], allow_links=True)
        self.assertTrue(transfer.transfer(self.plan)["verified"])
        self.assertEqual(transfer._scan([self.src], allow_links=True), before)
        self.assertEqual(os.readlink(self.dst / "launch"), "node_modules/.bin/tool")
        self.assertEqual((self.dst / "through").read_bytes(), b"synthetic")
        self.assertEqual((self.dst / "launch").resolve(), self.dst / "node_modules/tool/run")
        self.assertTrue(transfer.verify(self.plan)["verified"])
        link = self.dst / "launch"
        link.unlink()
        link.symlink_to("tracked")
        with self.assertRaises(ValueError):
            transfer.rollback(self.plan)
        self.assertTrue(link.is_symlink())
        link.unlink()
        link.symlink_to("node_modules/.bin/tool")
        transfer.rollback(self.plan)
        self.assertFalse(self.dst.exists())
        self.assertEqual((self.src / "launch").read_bytes(), b"synthetic")

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlink semantics")
    def test_unsafe_targets_are_rejected_before_destination_creation(self):
        (self.src.parent / "outside").write_bytes(b"never copied")
        for target, reason in [
                ("../outside", "external"), (str(self.src / "tracked"), "absolute"),
                ("missing", "broken"), ("tracked/..", "non-directory"),
                (".git/config", "metadata"), (".", "directory cycle"),
                ("bad", "cyclic")]:
            with self.subTest(target=target):
                bad = self.src / "bad"
                bad.symlink_to(target)
                with self.assertRaisesRegex(ValueError, reason):
                    transfer.transfer(self.plan)
                self.assertFalse(self.dst.exists())
                bad.unlink()
        (self.src / ".git" / "bad").symlink_to("../tracked")
        with self.assertRaisesRegex(ValueError, "metadata link"):
            transfer.transfer(self.plan)
        self.assertFalse(self.dst.exists())

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlink semantics")
    def test_directory_cycle_and_escape_after_intermediate_expansion(self):
        a, b = self.src / "a", self.src / "b"
        a.mkdir()
        b.mkdir()
        (a / "sibling").symlink_to("../b")
        (b / "sibling").symlink_to("../a")
        with self.assertRaisesRegex(ValueError, "directory cycle"):
            transfer.inventory(self.plan)
        (b / "sibling").unlink()
        (a / "escape").symlink_to("sibling/../../outside")
        with self.assertRaisesRegex(ValueError, "external"):
            transfer.inventory(self.plan)
        self.assertFalse(self.dst.exists())

    def make_environment(self, source=None):
        root = (source or self.src) / ".venv"
        root.mkdir()
        (root / "pyvenv.cfg").write_bytes(
            b"home = /not-a-real-venv\ninclude-system-site-packages = false\n")
        binary = root / "Scripts/python.exe"
        binary.parent.mkdir()
        binary.write_bytes(b"synthetic, never execute")
        return root

    def test_explicit_omission_receipt_and_rollback(self):
        env = self.make_environment()
        (self.src / "requirements.txt").write_bytes(b"# reviewed input\n")
        git(self.src, "mv", "tracked", "? staged" if os.name == "posix" else "staged")
        with self.assertRaisesRegex(ValueError, "venvPolicy"):
            transfer.inventory(self.plan)
        with self.assertRaisesRegex(ValueError, "venvPolicy"):
            transfer.transfer(dict(self.plan, venvPolicy=True))
        plan = dict(self.plan, venvPolicy="regenerate")
        for result in (transfer.inventory(plan), transfer.transfer(plan), transfer.transfer(plan)):
            self.assertEqual(result["venvRegeneration"], [{"worktree": 0, "path": ".venv"}])
        self.assertFalse((self.dst / ".venv").exists())
        self.assertTrue((self.dst / "requirements.txt").is_file())
        with self.assertRaisesRegex(ValueError, "different plan"):
            transfer.verify(self.plan)
        created = self.make_environment(self.dst)
        with self.assertRaisesRegex(ValueError, "venvPolicy"):
            transfer.rollback(plan)
        self.assertTrue(created.is_dir())
        created.rename(self.dst.parent / "retained")
        transfer.rollback(plan)
        self.assertFalse(self.dst.exists())
        self.assertTrue((env / "Scripts/python.exe").is_file())

    def test_unknown_tracked_or_nested_environment_is_not_discarded(self):
        env = self.make_environment()
        plan = dict(self.plan, venvPolicy="regenerate")
        cfg = env / "pyvenv.cfg"
        original = cfg.read_bytes()
        cfg.write_bytes(b"not a virtual environment")
        with self.assertRaisesRegex(ValueError, "pyvenv.cfg"):
            transfer.transfer(plan)
        cfg.write_bytes(original)
        git(self.src, "add", "-f", ".venv/pyvenv.cfg")
        with self.assertRaisesRegex(ValueError, "tracked .venv"):
            transfer.transfer(plan)
        (env / ".git").mkdir()
        with self.assertRaisesRegex(ValueError, "nested repository"):
            transfer.transfer(plan)
        self.assertFalse(self.dst.exists())

    def test_linked_worktree_ignored_environment(self):
        other, copy = self.src.parent / "second tree", self.src.parent / "second copy"
        git(self.src, "worktree", "add", "-q", "-b", "second", str(other))
        (other / ".gitignore").write_bytes(b".venv/\n")
        nested = other / "module"
        nested.mkdir()
        self.make_environment(nested)
        plan = dict(self.plan, venvPolicy="regenerate", worktrees={str(other): str(copy)})
        self.assertEqual(transfer.transfer(plan)["venvRegeneration"],
                         [{"worktree": 1, "path": "module/.venv"}])
        self.assertFalse((copy / "module/.venv").exists())
        self.assertTrue(transfer.verify(plan)["verified"])
        transfer.rollback(plan)
        self.assertTrue((nested / ".venv").is_dir())

    def test_real_venv_is_left_at_source(self):
        env = self.src / ".venv"
        subprocess.run([sys.executable, "-I", "-m", "venv", "--without-pip",
                        "--symlinks" if os.name == "posix" else "--copies",
                        str(env)], check=True)
        links = {}
        plan = dict(self.plan, venvPolicy="regenerate")
        if os.name == "posix":
            links = {p: os.readlink(p) for p in (env / "bin").iterdir() if p.is_symlink()}
            self.assertTrue(any(os.path.isabs(target) for target in links.values()))
            alias = self.src / "python"
            alias.symlink_to(".venv/bin/python")
            with self.assertRaisesRegex(ValueError, "broken symbolic link"):
                transfer.transfer(plan)
            alias.unlink()
        self.assertTrue(transfer.transfer(plan)["verified"])
        self.assertFalse((self.dst / ".venv").exists())
        self.assertEqual({p: os.readlink(p) for p in links}, links)
        transfer.rollback(plan)

    @unittest.skipUnless(os.name == "nt", "requires a Windows junction")
    def test_windows_junction(self):
        inner = self.src / "real"
        inner.mkdir()
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", "alias", "real"],
                       cwd=self.src, capture_output=True, check=True)
        # Detach the exact test junction before its target is removed by
        # TemporaryDirectory (Windows may otherwise leave a dangling entry).
        alias = self.src / "alias"
        self.assertTrue(alias.is_junction())
        self.assertTrue(alias.samefile(inner))
        self.addCleanup(alias.rmdir)
        with self.assertRaisesRegex(ValueError, "junction or reparse"):
            transfer.transfer(self.plan)
        self.assertFalse(self.dst.exists())


if __name__ == "__main__":
    unittest.main()
