"""RC6 acceptance with disposable Git projects, local transports only."""
from pathlib import Path
import json
import os
import subprocess
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import git_config
import transfer


class ConfigRoundTrip(unittest.TestCase):
    def setUp(self):
        lab = self.enterContext(tempfile.TemporaryDirectory(
            prefix="Migration fixture long path ", dir=os.getenv("MIGRATION_TEST_TARGET")))
        self.base = Path(lab).resolve()
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(HOME=lab, USERPROFILE=lab, XDG_CONFIG_HOME=str(self.base / ".config"),
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.src = self.base / "A"
        self.git(self.base, "init", "-q", "-b", "main", "A")
        self.git(self.src, "config", "core.longpaths", "true")
        self.git(self.src, "config", "user.name", "Local Fixture")
        self.git(self.src, "config", "user.email", "local@example.invalid")
        (self.src / "tracked").write_bytes(b"fixture\n")
        self.git(self.src, "add", "tracked")
        self.git(self.src, "commit", "-qm", "base")

    @staticmethod
    def git(root, *args):
        return subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, *args],
                              cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                              check=True, timeout=60).stdout

    def plan(self, src, name, trees=None):
        journal = self.base / ("journal-" + name)
        journal.mkdir(mode=0o700)
        return dict(repository=str(src), target=str(self.base / name), journal=str(journal),
                    owner="fixture", worktrees=trees or {})

    def test_native_temp_alias(self):
        folder = self.base / "Temporary directory with spaces"
        folder.mkdir()
        if os.name == "nt":
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetShortPathNameW(str(folder), buf, len(buf))
            if not length or length >= len(buf) or Path(buf.value) == folder:
                self.skipTest("volume has no short path for the fixture")
            alias = Path(buf.value)
        else:
            alias = self.base / "redirect"
            alias.symlink_to(folder, target_is_directory=True)
        self.assertTrue(alias.samefile(folder))
        plan = self.plan(self.src, "B")
        with patch.object(tempfile, "tempdir", str(alias)):
            self.assertTrue(transfer.inventory(plan)["ok"])
            self.assertTrue(transfer.transfer(plan)["verified"])
            self.assertTrue(transfer.verify(plan)["verified"])
            self.assertEqual(transfer.rollback(plan)["isolated"], 1)

    def test_four_generations_with_live_local_remotes(self):
        bare = self.base / "local bare.git"
        self.git(self.base, "init", "-q", "--bare", "-b", "main", str(bare))
        self.git(bare, "config", "core.longpaths", "true")
        self.git(self.src, "remote", "add", "origin", bare.as_posix())
        self.git(self.src, "remote", "set-url", "--push", "origin", bare.as_uri())
        self.git(self.src, "push", "-qu", "origin", "main")
        self.git(self.src, "config", "pull.rebase", "false")
        src, side, saved = self.src, None, {}
        for n, label in enumerate(("B", "C", "D", "A-return")):
            with self.subTest(generation=n):
                self.git(src, "init", "-q")
                self.git(src, "config", "alias.review", f"status --short --branch -uno #{n}")
                self.git(src, "remote", "add", f"safe-{n}", "https://example.invalid/repo.git")
                hooks = src / ".git/hooks"
                hooks.mkdir(exist_ok=True)
                (hooks / "post-checkout").write_bytes(f"fixture {n}\n".encode())
                if n == 1:
                    side = self.base / "side-B"
                    self.git(src, "worktree", "add", "-qb", "side", str(side))
                    self.git(src, "config", "extensions.worktreeConfig", "true")
                next_side = self.base / ("side-" + label)
                if side:
                    self.git(side, "config", "--worktree", "alias.inspect", f"status #{n}")
                suffix = ".megahub-inactive" + (f".{n}" if n else "")
                for leaf in ("config", "hooks/post-checkout"):
                    first, sep, rest = leaf.partition("/")
                    saved[first + suffix + sep + rest] = (
                        src / ".git" / leaf).read_bytes()
                if os.name == "posix":
                    (src / ".git/config").chmod(0o664)
                plan = self.plan(src, label, {str(side): str(next_side)} if side else {})
                before = transfer._scan([src, side] if side else [src])
                self.assertTrue(transfer.transfer(plan)["verified"])
                self.assertEqual(transfer._scan([src, side] if side else [src]), before)
                self.assertTrue(transfer.verify(plan)["verified"])
                dst = Path(plan["target"])
                for rel, data in saved.items():
                    path = dst / ".git" / rel
                    self.assertEqual(path.read_bytes(), data)
                    if rel.startswith("config."):
                        if os.name == "posix":
                            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                        else:
                            import secure_io
                            secure_io.private_file(path)
                self.assertFalse((dst / ".git/hooks").exists())
                for key, expected in (("user.name", "Local Fixture"), ("user.email", "local@example.invalid"),
                                      ("pull.rebase", "false"), ("remote.origin.url", bare.as_posix()),
                                      ("remote.origin.pushurl", bare.as_uri())):
                    self.assertEqual(self.git(dst, "config", "--get", key).decode().strip(), expected)
                if side:
                    admin = Path(self.git(next_side, "rev-parse", "--absolute-git-dir").decode().strip())
                    self.assertEqual(len(list(admin.glob("config.worktree.megahub-inactive*"))), n)
                    side = next_side
                if n == 3:
                    for rel in ("config.megahub-inactive", "hooks.megahub-inactive.1/post-checkout"):
                        path = dst / ".git" / rel
                        path.write_bytes(saved[rel] + b"changed")
                        for op in (transfer.verify, transfer.rollback):
                            with self.assertRaises(ValueError):
                                op(plan)
                        path.write_bytes(saved[rel])
                    self.assertTrue(transfer.verify(plan)["verified"])
                self.git(dst, "fetch", "-q", "origin")
                self.git(dst, "pull", "-q", "--ff-only")
                self.git(dst, "branch", f"new-{n}")
                (dst / "tracked").write_bytes(f"committed {n}\n".encode())
                self.git(dst, "commit", "-qam", f"generation {n}")
                self.git(dst, "push", "-q", "origin", "main")
                self.assertEqual(self.git(dst, "rev-parse", "HEAD"), self.git(bare, "rev-parse", "main"))
                (dst / "tracked").write_bytes(b"uncommitted\n")
                self.git(dst, "stash", "push", "-qm", f"stash {n}")
                src = dst

    def test_safe_endpoints_and_redacted_preview(self):
        secret = "fixture-secret-never-print"
        settings = {"remote.safe.url": "https://example.invalid/repo.git",
                    "remote.safe.pushurl": "ssh://git@example.invalid:2222/team/repo.git",
                    "submodule.example.url": "git@example.invalid:team/sub.git",
                    "remote.bad.url": "https://example.invalid/repo.git",
                    "remote.bad.pushurl": "ext::forbidden",
                    "remote.auth.url": "https://user:" + secret + "@example.invalid/repo.git",
                    "remote.relative.url": "../another-repo",
                    "remote.unsafe.url": "fd::123",
                    "remote.redirect.url": "https://other.invalid/repo",
                    "remote.proxy.proxy": "!blocked",
                    "http.https://" + secret + ".invalid/.extraheader": "Authorization: " + secret,
                    "url.ssh://git@example.invalid/.insteadof": "https://other.invalid/"}
        for key, value in settings.items():
            self.git(self.src, "config", "--file", ".git/config", key, value)
        plan = self.plan(self.src, "B")
        report = transfer.inventory(plan)["gitConfig"]
        self.assertTrue(report["credentialsDetected"])
        self.assertNotIn(secret, json.dumps(report))
        self.assertIn("remote.*.pushurl", report["inactiveKeys"])
        self.assertIn("http.*.extraheader", report["inactiveKeys"])
        self.assertTrue(report["warnings"] and report["recovery"])
        copied = transfer.transfer(plan)
        self.assertTrue(copied["verified"])
        self.assertNotIn(secret, Path(copied["receipt"]).read_text())
        dst = Path(plan["target"])
        for key in ("remote.safe.url", "remote.safe.pushurl", "submodule.example.url"):
            self.assertEqual(self.git(dst, "config", "--get", key).decode().strip(), settings[key])
        active = self.git(dst, "config", "--local", "--name-only", "--list").decode().splitlines()
        for key in list(settings)[3:]:
            self.assertNotIn(key, active)
        self.assertNotIn(secret.encode(), (dst / ".git/config").read_bytes())

    def test_mixed_and_ambiguous_addresses(self):
        for url in (b"http://host/repo", b"git://host/repo", b"file://foreign/secret", b"//server/share", b"ssh://-oProxyCommand=bad/repo",
                    b"ext::bad", b"fd::123", b"https://host/repo?token=bad", b"../repo",
                    b"/tmp/repo\next::bad", b"ssh://user:pass@example.invalid/repo",
                    b"https://token@example.invalid/repo", b"git@-bad:repo",
                    b"file:///%2Fserver/share", b"ssh://host:99999/repo"):
            with self.subTest(url=url):
                self.assertNotEqual(git_config.classify(b"remote.example.url", url, None, None), "active")
        for url in (b"https://example.invalid/repo", b"ssh://git@example.invalid/repo",
                    b"git@example.invalid:project/repo", self.base.as_uri().encode(),
                    self.base.as_posix().encode()):
            with self.subTest(url=url):
                self.assertEqual(git_config.classify(b"remote.example.url", url, None, None), "active")

    def test_existing_rc5_backups_are_never_overwritten(self):
        admin = self.src / ".git"
        previous = admin / "config.megahub-inactive"
        previous.write_bytes(b"[http]\n\textraheader = Authorization: example\n")
        hooks = admin / "hooks.megahub-inactive"
        hooks.mkdir()
        (hooks / "pre-push").write_bytes(b"old")
        (admin / "hooks").mkdir(exist_ok=True)
        (admin / "hooks" / "pre-push").write_bytes(b"new")
        self.git(self.src, "config", "alias.review", "status")
        plan = self.plan(self.src, "B")
        old = previous.read_bytes()
        new = (admin / "config").read_bytes()
        result = transfer.transfer(plan)
        self.assertTrue(result["verified"])
        self.assertTrue(result["gitConfig"]["credentialsDetected"])
        copied = Path(plan["target"]) / ".git"
        self.assertEqual((copied / previous.name).read_bytes(), old)
        self.assertEqual((copied / (previous.name + ".1")).read_bytes(), new)
        self.assertEqual((copied / hooks.name / "pre-push").read_bytes(), b"old")
        self.assertEqual((copied / (hooks.name + ".1") / "pre-push").read_bytes(), b"new")
        self.assertEqual(transfer.rollback(plan)["isolated"], 1)

    def test_worktree_override_cannot_redirect_push(self):
        self.git(self.src, "remote", "add", "origin", "https://example.invalid/safe")
        self.git(self.src, "config", "extensions.worktreeConfig", "true")
        self.git(self.src, "config", "--worktree", "remote.origin.pushurl", "ext::forbidden")
        plan = self.plan(self.src, "B")
        self.assertTrue(transfer.transfer(plan)["verified"])
        dst = Path(plan["target"])
        self.assertNotIn(b"remote.origin.", self.git(dst, "config", "--name-only", "--list"))
        self.assertTrue((dst / ".git/config.megahub-inactive").is_file())
        self.assertTrue((dst / ".git/config.worktree.megahub-inactive").is_file())

    def test_lfs_regeneration_needs_one_matching_generation_and_fixed_program(self):
        # A packager can change the diagnostic but never the executed command.
        hooks = self.src / ".git/hooks"
        hooks.mkdir(exist_ok=True)
        for generation in (".megahub-inactive", ".megahub-inactive.1"):
            hooks.with_name(hooks.name + generation).mkdir()
        for name in transfer._LFS_HOOKS:
            raw = (b'#!/bin/sh\ncommand -v git-lfs >/dev/null 2>&1 || { printf >&2 "\\n%s\\n\\n" '
                   b'"This repository is configured for Git LFS but git-lfs is missing."; exit 2; }\n'
                   b'git lfs ' + name.encode() + b' "$@"\n')
            for folder in (hooks, hooks.with_name("hooks.megahub-inactive.1")):
                (folder / name).write_bytes(raw)
            (hooks.with_name("hooks.megahub-inactive") / name).write_bytes(b"earlier generation\n")
        entries = transfer._scan([self.src])
        ignore = transfer._regenerated_hooks(entries, self.src)
        self.assertEqual(len(ignore), 5)
        self.assertEqual(transfer._hash(entries, ignore),
                         transfer._recovery_digest([self.src], entries, [], lfs=True))
        for folder in (hooks, hooks.with_name("hooks.megahub-inactive.1")):
            path = folder / "pre-push"
            path.write_bytes(path.read_bytes().replace(b"missing", b"$(bad)"))
        self.assertFalse(transfer._regenerated_hooks(transfer._scan([self.src]), self.src))

    def test_local_lfs_after_a_second_migration(self):
        if not shutil.which("git-lfs"):
            self.fail("Git LFS is required for the local repeat migration check")
        # Local profile only, with hook execution disabled throughout the fixture.
        self.git(self.src, "lfs", "install", "--local", "--skip-repo")
        self.git(self.src, "lfs", "track", "*.bin")
        data = bytes(range(256)) * 20
        (self.src / "asset.bin").write_bytes(data)
        self.git(self.src, "add", ".")
        self.git(self.src, "commit", "-qm", "LFS fixture")
        self.assertIn(b"oid sha256:", self.git(self.src, "show", "HEAD:asset.bin"))
        for label in ("B", "C"):
            plan = self.plan(self.src, label)
            self.assertGreaterEqual(transfer.transfer(plan)["lfs"], 1)
            self.assertTrue(transfer.verify(plan)["verified"])
            self.src = Path(plan["target"])
            self.assertEqual((self.src / "asset.bin").read_bytes(), data)
            if label == "B":
                self.git(self.src, "lfs", "install", "--local", "--skip-repo")
                os.utime(self.src / "asset.bin", (1600000000, 1600000000))
                self.assertEqual(self.git(self.src, "status", "--porcelain"), b"")
        self.assertEqual(transfer.rollback(plan)["isolated"], 1)
