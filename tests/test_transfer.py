"""Real, disposable Git repositories. Set MIGRATION_TEST_TARGET for a second disk."""
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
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


class Migration(unittest.TestCase):
    def setUp(self):
        old = tempfile.TemporaryDirectory(prefix="git-test-source ")
        self.addCleanup(old.cleanup)
        new = tempfile.TemporaryDirectory(prefix="git-test-target ", dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(new.cleanup)
        self.old = old
        self.src, self.dst = Path(old.name).resolve(strict=True) / "main old", Path(new.name).resolve(strict=True) / "main new"
        self.extra, self.link = Path(old.name).resolve(strict=True) / "side old", Path(new.name).resolve(strict=True) / "side new"
        self.journal = Path(new.name).resolve(strict=True) / "journal"
        self.journal.mkdir(mode=0o700)
        fixture(self.src)
        self.plan = dict(repository=str(self.src), target=str(self.dst), worktrees={},
                         owner="isolated fixture", journal=str(self.journal))

    def linked(self):
        git(self.src, "worktree", "add", "-qb", "feature", str(self.extra))
        self.plan["worktrees"][str(self.extra)] = str(self.link)

    def test_streamed_index_exact_limit_and_overflow(self):
        blob = git(self.src, "rev-parse", "HEAD:tracked").strip()
        rows = b"".join(b"100644 " + blob + b"\tfile-%05d\n" % n for n in range(5000))
        transfer._git(self.src, "update-index", "--index-info", data=rows)
        args = ("ls-files", "--stage", "-z")
        expected = git(self.src, *args)
        self.assertGreater(len(expected), 65536)
        with patch.object(transfer, "_READBACK_BYTES", len(expected)):
            self.assertEqual(transfer._git_readback(self.src, *args), expected)
        with patch.object(transfer, "_READBACK_BYTES", 65536):
            with self.assertRaisesRegex(ValueError, "byte limit"):
                transfer._git_readback(self.src, *args)
            self.assertEqual(transfer._git(self.src, *args), expected)
        self.assertFalse((self.src/".git/index.lock").exists())

    def test_inventory_refuses_oversized_registration_and_stages(self):
        before = transfer._scan([self.src])
        with patch.object(transfer, "_READBACK_BYTES", 8):
            with self.assertRaisesRegex(ValueError, "byte limit"):
                transfer.inventory(self.plan)
        readback = transfer._git_readback
        def restrict_index(root, *args):
            if args[0] == "ls-files":
                with patch.object(transfer, "_READBACK_BYTES", 8):
                    return readback(root, *args)
            return readback(root, *args)
        with patch.object(transfer, "_git_readback", side_effect=restrict_index):
            with self.assertRaisesRegex(ValueError, "byte limit"):
                transfer.inventory(self.plan)
        self.assertEqual(before, transfer._scan([self.src]))
        self.assertFalse(self.dst.exists())
        self.assertFalse(any(self.journal.iterdir()))

    def test_windows_direct_readback(self):
        actual = subprocess.Popen
        launched = []
        def launch(cmd, **kwargs):
            launched.append(Path(cmd[0]))
            return actual(cmd, **kwargs)
        with patch.object(subprocess,"Popen",side_effect=launch):
            self.assertIn(b"tracked",transfer._git_readback(self.src,"ls-files","-z"))
        default = Path(shutil.which("git"))
        direct = Path("C:/Program Files/Git/ucrt64/bin/git.exe")
        if (default == Path("C:/Program Files/Git/cmd/git.exe") and direct.is_file() and
                hashlib.sha256(direct.read_bytes()).hexdigest() ==
                "9c75f3f41eb5686bacde4b7c4fdfcd7970e8b699ee05c8d7a0cc9c8a7ddaffe8"):
            self.assertEqual(launched,[direct])

    def test_silent_readback_timeout_reaps_process(self):
        popen = subprocess.Popen
        children = []
        def launch(*args, **kwargs):
            children.append(popen(*args, **kwargs))
            return children[-1]
        command = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(20)"]
        with patch.object(transfer, "_git_command", return_value=(command, os.environ.copy())), \
                patch.object(transfer, "_READBACK_SECONDS", 0.1), \
                patch.object(subprocess, "Popen", side_effect=launch):
            with self.assertRaisesRegex(ValueError, "timed out"):
                transfer._git_readback(self.src, "ls-files", "-z")
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)
        self.assertTrue(children[0].stdout.closed)

    def test_conflict_inventory(self):
        self.linked()
        git(self.extra,"checkout","-q","--detach")
        git(self.extra,"commit","--allow-empty","-qm","ahead")
        blob = git(self.src, "rev-parse", "HEAD:tracked").strip()
        rows = b"".join(b"100644 " + blob + b" " + stage + b"\ttracked\n" for stage in (b"1",b"2",b"3"))
        git(self.src, "update-index", "--force-remove", "tracked")
        transfer._git(self.src, "update-index", "--index-info", data=rows)
        details = transfer.inventory(self.plan)["worktreeDetails"]
        self.assertEqual(details[0]["indexStages"]["bothModified"],1)
        self.assertEqual(details[0]["aheadOfMain"],0)
        self.assertFalse(details[0]["detached"])
        self.assertTrue(details[1]["detached"])
        self.assertEqual((details[1]["aheadOfMain"], details[1]["behindMain"]), (1,0))

    def test_private_copy_creation(self):
        # Observe the destination before a single byte is copied, not just
        # after copystat restores the intended source permissions.
        source = self.src / "nested"
        source.mkdir(mode=0o700)
        original = source / "data.bin"
        original.write_bytes(b"synthetic copy")
        target = self.dst / "nested/data.bin"
        if os.name == "posix":
            original.chmod(0o644)
        seen = []
        copy = shutil.copyfileobj

        def observe(reader, writer, size):
            if Path(reader.name) == original:
                seen.append(Path(writer.name))
                self.assertEqual(os.fstat(writer.fileno()).st_size, 0)
                if os.name == "posix":
                    self.assertEqual(os.fstat(writer.fileno()).st_mode & 0o777, 0o600)
                    for folder in (self.dst, target.parent):
                        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            return copy(reader, writer, size)

        with patch.object(shutil, "copyfileobj", side_effect=observe):
            transfer.transfer(self.plan)
        self.assertEqual(seen, [target])
        self.assertEqual(target.read_bytes(), original.read_bytes())
        self.assertEqual(target.stat().st_mode & 0o777, original.stat().st_mode & 0o777)

    def test_real_copy_repair_and_recover_without_source(self):
        self.linked()
        (self.src / "tracked").write_bytes(b"saved work")
        git(self.src, "stash", "push", "-qm", "keep me")
        (self.src / "tracked").write_bytes(b"index state")
        git(self.src, "add", "tracked")
        (self.src / "tracked").write_bytes(b"working state")
        (self.extra / "untracked file").write_bytes(b"\x00untracked")
        (self.src / ".git/info/exclude").write_text("ignored/\n")
        (self.src / "ignored").mkdir()
        (self.src / "ignored/data").write_bytes(b"private build")
        (self.extra / "empty").mkdir()
        before = transfer._scan([self.src, self.extra])
        report = transfer.inventory(self.plan)
        self.assertEqual((report["worktrees"], report["stashes"]), (2, 1))
        self.assertEqual(report["states"][1]["untracked"], 1)
        result = transfer.transfer(self.plan)
        self.assertTrue(result["verified"] and not result["reused"])
        self.assertEqual(before, transfer._scan([self.src, self.extra]))
        self.old.cleanup()
        self.assertFalse(self.src.exists())
        self.assertTrue(transfer.verify(self.plan)["verified"])
        self.assertTrue(transfer.transfer(self.plan)["reused"])
        self.assertEqual(git(self.link, "branch", "--show-current").strip(), b"feature")
        self.assertEqual(git(self.dst, "show", ":tracked"), b"index state")
        self.assertEqual(git(self.dst, "show", "stash:tracked"), b"saved work")
        self.assertEqual((self.dst / "tracked").read_bytes(), b"working state")
        self.assertEqual((self.dst / "ignored/data").read_bytes(), b"private build")
        self.assertEqual((self.link / "untracked file").read_bytes(), b"\x00untracked")
        self.assertTrue((self.link / "empty").is_dir())
        self.assertTrue(Path(git(self.link, "rev-parse", "--path-format=absolute",
                                 "--git-common-dir").decode().strip()).samefile(self.dst / ".git"))
        print(json.dumps({"recovery": "source removed", "drives": [self.src.drive, self.dst.drive],
                          "files": result["files"], "bytes": result["bytes"], "digest": result["digest"],
                          "worktrees": result["worktrees"], "refs": result["refs"],
                          "stashes": result["stashes"], "fsck": result["fsck"]}))

    def test_nonlocal_links_and_missing_mapping(self):
        self.linked()
        with self.assertRaisesRegex(ValueError, "registered"):
            transfer.inventory(dict(self.plan, worktrees={}))
        with (self.extra / ".git").open("r+b") as handle:
            handle.write(b"gitdir: ../other/.git/worktrees/mystery\n")
            handle.truncate()
        with self.assertRaisesRegex(ValueError, "foreign"):
            transfer.inventory(self.plan)
        self.assertFalse(self.dst.exists())

    def test_absolute_common_pointer_must_not_reach_repair(self):
        self.linked()
        common = next((self.src / ".git/worktrees").glob("*/commondir"))
        common.write_bytes((self.src / ".git").as_posix().encode() + b"\n")
        before = transfer._scan([self.src, self.extra])
        with self.assertRaisesRegex(ValueError, "nonportable common"):
            transfer.transfer(self.plan)
        self.assertEqual(transfer._scan([self.src, self.extra]), before)
        self.assertFalse(self.dst.exists() or self.link.exists())

    def test_guards(self):
        protected = transfer.PROTECTED_WORKTREES or ("locked-root", "locked-secondary")
        self.enterContext(patch.object(transfer, "PROTECTED_WORKTREES", protected))
        for bad in (dict(owner=" "), dict(target=str(self.src / "nested")),
                    dict(repository=str(self.src.parent / protected[0] / "repo")),
                    dict(repository=str(self.src.parent / protected[1] / "repo")),
                    dict(target="relative"), dict(journal=str(self.dst))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                transfer.inventory(dict(self.plan, **bad))
        with patch.object(transfer, "_owned", return_value=False), self.assertRaisesRegex(ValueError, "owner"):
            transfer.inventory(self.plan)
        with patch.object(shutil, "disk_usage", return_value=type("Usage", (), {"free": 1})):
            with self.assertRaisesRegex(ValueError, "capacity"):
                transfer.transfer(self.plan)
        (self.src / ".git/index.lock").touch()
        with self.assertRaisesRegex(ValueError, "lock"):
            transfer.transfer(self.plan)
        self.dst.mkdir()
        (self.dst / "existing").write_bytes(b"safe")
        with self.assertRaisesRegex(ValueError, "already exists"):
            transfer.transfer(self.plan)
        self.assertEqual((self.dst / "existing").read_bytes(), b"safe")

    def test_indirect_objects_and_external_filters(self):
        external = self.src / ".git/objects/info/alternates"
        external.write_text("../outside")
        with self.assertRaisesRegex(ValueError, "external"):
            transfer.inventory(self.plan)
        external.unlink()
        git(self.src, "config", "filter.untrusted.clean", "must-not-run")
        self.assertGreaterEqual(transfer.inventory(self.plan)['gitConfig']['sensitive'], 1)

    def test_directory_permissions_are_bound(self):
        folder = self.src / "userdocs"
        folder.mkdir()
        if os.name != "nt":
            folder.chmod(0o755)
        transfer.transfer(self.plan)
        self.assertTrue(transfer.verify(self.plan)["verified"])
        target = self.dst / folder.name
        if os.name == "nt":
            subprocess.run(["icacls", str(target), "/grant", "*S-1-1-0:(M)"],
                           check=True, stdout=subprocess.DEVNULL)
        else:
            self.assertEqual(target.stat().st_mode & 0o777, 0o755)
            target.chmod(0o750)
        for action in (transfer.verify, transfer.rollback):
            with self.assertRaisesRegex(ValueError, "directory permissions"):
                action(self.plan)
        self.assertTrue(target.is_dir())

    def test_explicit_caches_and_custom_venv(self):
        folder = self.src / "env"
        (folder / "bin").mkdir(parents=True)
        (folder / "bin/python").touch()
        (folder / "pyvenv.cfg").write_text("home = python\ninclude-system-site-packages = false\n")
        cache = self.src / "__pycache__"
        cache.mkdir()
        (cache / "file.pyc").touch()
        self.plan.update(venvPolicy="regenerate", excludeRegenerable=[cache.name])
        (cache / "work.txt").touch()
        with self.assertRaises(ValueError):
            transfer.inventory(self.plan)
        (cache / "work.txt").unlink()
        self.assertEqual(len(transfer.inventory(self.plan)["venvRegeneration"]), 2)
        git(self.src, "add", "-f", "__pycache__/file.pyc")
        with self.assertRaisesRegex(ValueError, "tracked"):
            transfer.inventory(self.plan)

    def test_hardlink_and_protected_parent(self):
        protected = transfer.PROTECTED_WORKTREES or ("locked-root", "locked-secondary")
        self.enterContext(patch.object(transfer, "PROTECTED_WORKTREES", protected))
        other = self.src.parent / "other"
        other.write_bytes(b"foreign")
        os.link(other, self.src / "link")
        transfer.transfer(self.plan)
        self.assertFalse(os.path.samefile(other, self.dst / "link"))
        self.assertEqual((self.dst / "link").read_bytes(), b"foreign")
        transfer.rollback(self.plan)
        (self.src / "link").unlink()
        (self.src / protected[0]).mkdir()
        with self.assertRaisesRegex(ValueError, "protected"):
            transfer.inventory(self.plan)
        self.assertEqual(other.read_bytes(), b"foreign")

    def test_concurrent_writer_aborts_without_losing_work(self):
        copy = transfer._copy

        def edit(*args):
            copy(*args)
            (self.src / "live").write_bytes(b"new work")

        with patch.object(transfer, "_copy", side_effect=edit), self.assertRaisesRegex(ValueError, "source changed"):
            transfer.transfer(self.plan)
        self.assertFalse(self.dst.exists())
        self.assertEqual((self.src / "live").read_bytes(), b"new work")
        self.assertEqual(len(list(self.dst.parent.glob("*.aborted-*"))), 1)

    def test_interruption_quarantine_rollback_retry(self):
        self.linked()
        before = transfer._scan([self.src, self.extra])
        with patch.object(transfer, "_copy", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            transfer.transfer(self.plan)
        self.assertFalse(self.dst.exists() or self.link.exists())
        self.assertEqual(len(list(self.dst.parent.glob("*.aborted-*"))), 2)
        transfer.transfer(self.plan)
        with self.assertRaisesRegex(ValueError, "coordinator"):
            transfer.transfer(dict(self.plan, owner="other"))
        self.assertEqual(transfer.rollback(self.plan)["isolated"], 2)
        self.assertEqual(transfer.rollback(self.plan)["isolated"], 2)
        self.assertFalse(self.dst.exists() or self.link.exists())
        self.assertEqual(transfer._scan([self.src, self.extra]), before)
        self.assertTrue(transfer.transfer(self.plan)["verified"])

    def test_resumed_rollback_rechecks_local_changes_in_remaining_worktree(self):
        import hub_install
        self.linked()
        transfer.transfer(self.plan)
        move = hub_install._move

        def pause(source, target):
            if source == self.link:
                raise KeyboardInterrupt
            move(source, target)

        with patch.object(hub_install, "_move", side_effect=pause), self.assertRaises(KeyboardInterrupt):
            transfer.rollback(self.plan)
        self.assertFalse(self.dst.exists())
        self.assertTrue(self.link.exists())
        saved = self.link / "tracked"
        original = saved.read_bytes()
        saved.write_bytes(b"edited after interrupted rollback")
        for operation in (transfer.rollback, transfer.transfer):
            with self.assertRaisesRegex(ValueError, "destination content changed"):
                operation(self.plan)
            self.assertEqual(saved.read_bytes(), b"edited after interrupted rollback")
        saved.write_bytes(original)
        self.assertEqual(transfer.rollback(self.plan)["isolated"], 2)

    def test_never_quarantine_new_work(self):
        transfer.transfer(self.plan)
        self.assertTrue(transfer.transfer(self.plan)["reused"])
        (self.src / "later work").write_bytes(b"new")
        with self.assertRaisesRegex(ValueError, "source changed since"):
            transfer.transfer(self.plan)
        (self.dst / "active work").write_bytes(b"new")
        with self.assertRaisesRegex(ValueError, "content changed"):
            transfer.rollback(self.plan)
        self.assertEqual((self.dst / "active work").read_bytes(), b"new")

    def test_lfs_history_and_local_payload(self):
        content = b"example payload"
        oid = hashlib.sha256(content).hexdigest()
        pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(content)}\n"
        (self.src / "asset.bin").write_bytes(pointer.encode())
        example = pointer.replace(oid, "0" * 64)
        (self.src / "README").write_bytes(("Example only\n" + example).encode())
        git(self.src, "add", "README")
        git(self.src, "add", "asset.bin")
        git(self.src, "commit", "-qm", "pointer")
        git(self.src, "rm", "-q", "asset.bin")
        git(self.src, "commit", "-qm", "historical only")
        with self.assertRaisesRegex(ValueError, "LFS object"):
            transfer.inventory(self.plan)
        blob = self.src / ".git/lfs/objects" / oid[:2] / oid[2:4] / oid
        blob.parent.mkdir(parents=True)
        blob.write_bytes(content)
        self.assertEqual(transfer.transfer(self.plan)["lfs"], 1)

    def test_initialized_submodule_and_untracked_work(self):
        module = self.src.parent / "upstream"
        fixture(module)
        git(self.src, "submodule", "add", "-q", module.as_uri(), "child")
        git(self.src, "commit", "-qm", "submodule")
        (self.src / "child" / "file").write_bytes(b"local only")
        result = transfer.transfer(self.plan)
        self.assertEqual(result["submodules"], 1)
        self.old.cleanup()
        self.assertTrue(transfer.verify(self.plan)["verified"])
        self.assertIn(b"?? file", git(self.dst / "child", "status", "--porcelain"))



    @unittest.skipUnless(os.name == "nt", "Windows ACLs")
    def test_project_inherited_modify(self):
        import secure_io
        parent = Path(os.environ.get("MEGAHUB_ACL_ROOT", self.old.name))
        with tempfile.TemporaryDirectory(dir=parent, prefix="hub-acl-") as folder:
            base = Path(folder)
            def grant(path, access):
                subprocess.run(["icacls", str(path), "/grant", "*S-1-5-11:" + access],
                               check=True, capture_output=True)
            grant(base, "(OI)(CI)(M)")
            work = base / "projects"
            work.mkdir()
            src = work / "repo"
            fixture(src)
            plan = dict(self.plan, repository=str(src), target=str(work / "copy"))
            with self.assertRaises(ValueError):
                secure_io.private_directory(work)
            self.assertFalse(secure_io.owned(src))
            import migrate
            for operation in ("copy", "verify", "rollback"):
                args = [operation, str(src), plan["target"], "--journal", str(self.journal)]
                preview = migrate.project_cli(args)
                if operation == "copy":
                    self.assertIn("S-1-5-11", str(preview["inventory"]["warnings"]))
                migrate.project_cli(args + ["--confirm", preview["confirm"]])
            self.assertFalse(Path(plan["target"]).exists())
            grant(src, "M")
            with self.assertRaises(ValueError):
                transfer.inventory(dict(plan, target=str(work / "other")))

    @unittest.skipIf(os.name == "nt", "POSIX mode")
    def test_group_shared_transfer(self):
        git(self.src, "init", "--shared=group")
        folder = self.src / "group"
        folder.mkdir()
        folder.chmod(0o2775)
        self.src.chmod(0o2775)
        self.assertIn("setgid", str(transfer.inventory(self.plan)["warnings"]))
        transfer.transfer(self.plan)
        self.assertEqual((self.dst / "group").stat().st_mode & 0o7777, 0o775)
        self.assertFalse(self.dst.stat().st_mode & 0o2000)
        self.assertEqual(folder.stat().st_mode & 0o7777, 0o2775)
        self.assertTrue(transfer.verify(self.plan)["verified"])

    def test_legacy_commit_and_object_integrity(self):
        tree = git(self.src, "rev-parse", "HEAD^{tree}").strip()
        who = b"Fixture <fixture@example.invalid> 1234567890 +0000"
        data = b"tree " + tree + b"\nauthor " + who[:-5] + b"UTC\ncommitter " + who + b"\n\nold\n"
        raw = self.src / "raw"
        raw.write_bytes(data)
        oid = git(self.src, "hash-object", "--literally", "-w", "-t", "commit", "raw").strip()
        git(self.src, "update-ref", "refs/heads/legacy", oid.decode())
        for label, author in (("zeroPaddedDate", who.replace(b"1234567890", b"01234567890")),
                              ("missingSpaceBeforeEmail", who.replace(b" <", b"<"))):
            raw.write_bytes(data.replace(who[:-5] + b"UTC", author))
            ref = git(self.src, "hash-object", "--literally", "-w", "-t", "commit", "raw").strip()
            git(self.src, "update-ref", "refs/heads/" + label, ref.decode())
        warnings = str(transfer.inventory(self.plan)["warnings"])
        for label in ("badTimezone", "zeroPaddedDate", "missingSpaceBeforeEmail"):
            self.assertIn(label, warnings)
        transfer.transfer(self.plan)
        self.assertTrue(transfer.verify(self.plan)["verified"])
        blob = git(self.src, "rev-parse", "HEAD:tracked").strip().decode()
        obj = self.src / ".git/objects" / blob[:2] / blob[2:]
        saved = self.src / "saved"
        obj.rename(saved)
        for damage in (False, True):
            if damage:
                obj.write_bytes(b"damaged")
            with self.assertRaisesRegex(RuntimeError, "fsck"):
                transfer.inventory(dict(self.plan, target=str(self.dst.parent / "other")))

    def test_optional_venv_flag(self):
        env = self.src / ".venv"
        (env / "bin").mkdir(parents=True)
        (env / "bin/python").touch()
        cfg = env / "pyvenv.cfg"
        cfg.write_bytes(b"home = /usr/bin\n")
        self.assertTrue(transfer.inventory(dict(self.plan, venvPolicy="regenerate"))["venvRegeneration"])
        cfg.write_bytes(b"home = /usr/bin\ninclude-system-site-packages = invalid\n")
        with self.assertRaises(ValueError):
            transfer._venv(env)

    def test_prose_credentials(self):
        import configuration
        for line in ("password hunter2", "The password for staging is hunter2", "token abcdefghijklmnop"):
            with self.subTest(line=line.split()[0]):
                self.assertFalse(configuration._safe_prose(line))
        for line in ("design tokens", "https://example.org/docs#intro"):
            self.assertTrue(configuration._safe_prose(line))

    def test_public_imports(self):
        scripts = Path(transfer.__file__).parent
        for name in ("resume_"+"probe", "windows_"+"lab", "jour"+"ney", "import "+"distribution", "RUNTIMES"+".json"):
            with self.subTest(name=name):
                self.assertFalse(any(name in f.read_text(encoding="utf-8") for f in scripts.glob("*.py")))

    def test_previous_copy_guidance(self):
        notes = (Path(transfer.__file__).parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertRegex(notes, r"RC5 copies.*verify.*rollback.*RC5")

if __name__ == "__main__":
    unittest.main(verbosity=2)
