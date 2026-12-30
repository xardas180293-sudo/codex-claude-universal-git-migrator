"""Exercise real checkout conversion and an ordinary first use without project helpers."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import transfer


class GitPolicy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.profile = self.root / "isolated.gitconfig"
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(self.profile),
                   GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.settings("false", "native")
        self.up = self.root / "upstream"
        self.run_git(self.root, "init", "-q", "-b", "main", "upstream")
        for name, data in {
            ".gitattributes": b"forced-lf text eol=lf\nforced-crlf text eol=crlf\nblob -text\n",
            "forced-lf": b"alpha\nbeta\n", "forced-crlf": b"gamma\ndelta\n",
            "plain": b"one\ntwo\n", "mixed": b"one\r\ntwo\n", "blob": b"\x00\xffA\r\nB\n"
        }.items():
            (self.up / name).write_bytes(data)
        self.run_git(self.up, "add", ".")
        self.run_git(self.up, "commit", "-qm", "base")

    def settings(self, mode, eol):
        self.profile.write_text("[user]\nname = Fixture\nemail = fixture@example.invalid\n"
                                f"[core]\nautocrlf = {mode}\neol = {eol}\n", encoding="utf-8")

    def run_git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                              timeout=30, stdin=subprocess.DEVNULL).stdout

    def project(self, name):
        base = self.root / name
        base.mkdir()
        (base / "journal").mkdir(mode=0o700)
        self.run_git(base, "clone", "-q", self.up.as_uri(), "source")
        return (base / "source", base / "target",
                dict(repository=str(base / "source"), target=str(base / "target"),
                     journal=str(base / "journal"), owner="lab", worktrees={}))

    def test_checkout_and_local_work(self):
        for mode, eol, dirty in (("true", "lf", False), ("false", "crlf", True),
                                 ("input", "lf", True), ("true", "native", True)):
            with self.subTest(mode=mode, eol=eol, dirty=dirty):
                self.settings(mode, eol)
                source, target, plan = self.project(mode + eol)
                self.assertEqual(self.run_git(source, "status", "--porcelain"), b"")
                self.assertEqual((source / "plain").read_bytes(),
                                 b"one\r\ntwo\r\n" if mode == "true" else b"one\ntwo\n")
                self.assertEqual((source / "forced-lf").read_bytes(), b"alpha\nbeta\n")
                self.assertEqual((source / "forced-crlf").read_bytes(), b"gamma\r\ndelta\r\n")
                if dirty:
                    (source / "plain").write_bytes(b"stage\nfirst\n")
                    self.run_git(source, "add", "plain")
                    (source / "plain").write_bytes(b"stage\r\nsecond\n")
                    (source / "blob").write_bytes(b"\x00\xfd\r\n")
                    (source / "notes").write_bytes(b"untracked\r\n")
                status = self.run_git(source, "status", "--porcelain=v2", "-z")
                before = transfer._scan([source])
                self.assertTrue(transfer.transfer(plan)["verified"])
                self.assertEqual(transfer._scan([source]), before)
                self.assertEqual(status, self.run_git(target, "status", "--porcelain=v2", "-z"))
                self.assertEqual(self.run_git(source, "ls-files", "-s"), self.run_git(target, "ls-files", "-s"))
                for item in source.iterdir():
                    if item.is_file():
                        self.assertEqual(item.read_bytes(), (target / item.name).read_bytes())

    def test_hooks_are_kept_inactive_even_on_normal_use(self):
        source, target, plan = self.project("hook")
        hook = source / ".git/hooks/post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_bytes(b"#!/bin/sh\necho invoked > ../marker\n")
        hook.chmod(0o755)
        self.assertTrue(transfer.transfer(plan)["verified"])
        self.assertFalse((target / ".git/hooks/post-checkout").exists())
        self.assertEqual(hook.read_bytes(), (target / ".git/hooks.megahub-inactive/post-checkout").read_bytes())
        self.run_git(target, "status")
        self.run_git(target, "checkout", "-q", "-b", "probe")
        self.assertFalse((target.parent / "marker").exists())
        # Positive control in the disposable source proves the hook is live.
        self.run_git(source, "checkout", "-q", "-b", "control")
        self.assertTrue((source.parent / "marker").exists())

    def test_untrusted_config_is_inactive(self):
        for i, key in enumerate(("core.fsmonitor", "core.hooksPath", "filter.demo.clean",
                                 "filter.lfs.process", "core.sshCommand", "include.path",
                                 "diff.demo.textconv", "lfs.customtransfer.demo.path", "alias.review")):
            with self.subTest(setting=key):
                source, target, plan = self.project(str(i))
                with (source / ".gitattributes").open("ab") as attributes:
                    attributes.write(b"plain filter=demo diff=demo\n")
                self.run_git(source, "config", key, "echo called > ../marker")
                raw = (source / ".git/config").read_bytes()
                self.assertTrue(transfer.transfer(plan)["verified"])
                self.assertEqual(raw, (target / ".git/config.megahub-inactive").read_bytes())
                self.run_git(target, "status", "--porcelain")
                self.assertNotIn(b"echo called", (target / ".git/config").read_bytes())
                self.assertFalse((target.parent / "marker").exists())

    def test_integrity_blocker_is_specific_and_private(self):
        source, target, plan = self.project("blocker")
        secret = "private-invalid-value"
        self.run_git(source, "config", "core.autocrlf", secret)
        with self.assertRaisesRegex(ValueError, "core.autocrlf.*inspection.*review") as exc:
            transfer.transfer(plan)
        self.assertNotIn(secret, str(exc.exception))
        self.assertFalse(target.exists())

    def test_lfs_and_hook_mapping(self):
        from git_policy import destination_entries
        from git_config import classify
        for key in (b"filter.lfs.process", b"filter.LFS.process"):
            self.assertEqual(classify(key, b"git-lfs filter-process", None, None), "sensitive")
        admin = ".git/modules/demo"
        entries = {(0, admin + "/HEAD"): 1, (0, admin + "/hooks/post-checkout"): 2,
                   (0, ".git/refs/heads/hooks"): 3, (0, "assets/hooks"): 4}
        mapped = destination_entries(entries)
        self.assertEqual(mapped[0, admin + "/hooks.megahub-inactive/post-checkout"], 2)
        self.assertEqual(mapped[0, ".git/refs/heads/hooks"], 3)
        self.assertEqual(mapped[0, "assets/hooks"], 4)
        previous = ".git/hooks.megahub-inactive"
        mapped = destination_entries({(0, ".git/hooks"): None, (0, previous): None})
        self.assertEqual(set(mapped), {(0, previous), (0, previous + ".1")})

    def test_profile_filter_cannot_run_in_transfer(self):
        source, target, plan = self.project("ambient")
        (source / ".gitattributes").write_bytes(b"plain filter=demo\n")
        (source / "plain").write_bytes(b"modified\r\n")
        with self.profile.open("a", encoding="utf8") as file:
            file.write('[filter "demo"]\nclean = "echo called > ../marker; cat"\n')
        self.assertTrue(transfer.transfer(plan)["verified"])
        self.assertFalse((target.parent / "marker").exists())
        self.assertEqual((target / "plain").read_bytes(), b"modified\r\n")


if __name__ == "__main__":
    unittest.main()
