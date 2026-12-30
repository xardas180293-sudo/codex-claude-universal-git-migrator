"""RC6 local security boundaries. Only disposable data and synthetic approvals."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import delivery_review
import migrate
import rebuild
import secure_io
import transfer


class Security(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.journal = self.base / "journal"
        self.journal.mkdir(mode=0o700)

    @staticmethod
    def _grant(path, rights):
        # The ACL is changed only on a disposable, synthetic child.
        exe = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
        subprocess.run([exe, path, "/grant", "*S-1-1-0:(" + rights + ")"],
                       check=True, capture_output=True, timeout=30)

    @unittest.skipUnless(os.name == "nt", "Windows ACLs")
    def test_bundle_project_acl(self):
        from test_transfer import fixture, git

        def grant(path, access):
            exe = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
            subprocess.run([exe, path, "/grant", "*S-1-5-11:" + access],
                           check=True, capture_output=True, timeout=30)

        projects = self.base / "projects"
        projects.mkdir()
        grant(projects, "(OI)(CI)(M)")
        src, dst = projects / "source", projects / "recipient"
        fixture(src)
        dst.mkdir()
        (dst / ".megahub-owner").write_text("example", encoding="utf8")
        skill = src / ".agents/skills/example"
        skill.mkdir(parents=True)
        body = b"---\nname: example\ndescription: Example.\n---\nLocal example.\n"
        (skill / "SKILL.md").write_bytes(body)
        git(src, "add", ".agents")
        git(src, "commit", "-qm", "Example skill")
        commit = git(src, "rev-parse", "HEAD").decode().strip()
        archive = self.base / "example.zip"
        send = dict(schema=1, owner="example", journal=str(self.journal),
                    bundle=dict(source=str(src), client="codex", commit=commit,
                                archive=str(archive), skills=[dict(name="example")]))
        pins = migrate.request("review", send)
        self.assertIn("S-1-5-11", str(pins["warnings"]))
        send["bundle"].update(skills=pins["skills"], sha256=pins["sha256"])
        approved = migrate.request("review", send)["plan"]
        exported = migrate.request("bundle-export", send, confirm=approved)
        self.assertEqual(exported["warnings"], pins["warnings"])
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), pins["sha256"])

        journal = self.base / "import"
        journal.mkdir(mode=0o700)
        receive = dict(schema=1, owner="example", journal=str(journal),
                       bundle=dict(recipient=str(dst), client="claude", commit=commit,
                                   archive=str(archive), skills=pins["skills"], sha256=pins["sha256"]))
        preview = migrate.request("review", receive)
        self.assertIn("S-1-5-11", str(preview["warnings"]))
        imported = migrate.request("bundle-import", receive, confirm=preview["plan"])
        self.assertEqual(imported["warnings"], preview["warnings"])
        self.assertEqual((dst / ".claude/skills/example/SKILL.md").read_bytes(), body)
        secure_io.private_directory(dst / ".megahub-bundles")

        for project, plan in ((src, send), (dst, receive)):
            grant(project, "(W)")
            with self.assertRaisesRegex(ValueError, "without write access"):
                migrate.request("review", plan)

    def test_owner_and_actual_permissions(self):
        transfer._directory(self.journal)
        transfer._private_journal(self.journal)
        if os.name == "nt":
            self._grant(self.journal, "M")
            self.assertFalse(transfer._owned(self.journal))
            with self.assertRaises(ValueError):
                transfer._directory(self.journal)
        else:
            self.journal.chmod(0o750)
        with self.assertRaises(ValueError):
            transfer._private_journal(self.journal)

    def test_ordinary_creation_in_private_parent_and_legacy_evidence(self):
        journal = self.journal / "legacy"
        if os.name == "nt":
            journal.mkdir()  # Inherit the parent's normal, private Windows ACL.
        else:
            journal.mkdir(mode=0o700)
        transfer._directory(journal)
        transfer._private_journal(journal)
        receipt = journal / "approved-plan.json"
        receipt.write_bytes(b'{"plan":"synthetic"}')
        if os.name == "posix":
            receipt.chmod(0o644)
        self.assertEqual(secure_io.read_json(receipt, journal=True), {"plan": "synthetic"})
        with transfer._lock(journal, coordinator=True):
            with secure_io.append_text(journal / "steps.jsonl") as stream:
                stream.write("{}\\n")
        if os.name == "nt":
            # An inherit-only ACE grants no access to the parent itself but
            # would expose subsequently created evidence to other users.
            self._grant(journal, "OI)(CI)(IO)(R")
            with self.assertRaises(ValueError):
                transfer._private_journal(journal)
        else:
            journal.chmod(0o755)
            with self.assertRaises(ValueError):
                secure_io.read_json(receipt, journal=True)

    def test_private_creation_and_foreign_reader(self):
        key = self.base / "fixture.megahub-key"
        generated = rebuild._write_key(key, "test")
        self.assertTrue(rebuild._read_key(key, "test") == generated)
        with self.assertRaises(FileExistsError):
            rebuild._write_key(key, "other")
        with self.assertRaises(ValueError):
            rebuild._read_key(key, "wrong binding")
        if os.name == "nt":
            self._grant(key, "R")
        else:
            self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
            key.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private file"):
            rebuild._read_key(key, "test")

    def test_private_copy_is_private_before_first_byte(self):
        out = self.base / "config.megahub-inactive"
        with open(out, "xb", opener=transfer._private_copy) as stream:
            self.assertEqual(secure_io.private_file(out).st_size, 0)
            stream.write(b"synthetic config")
        self.assertEqual(secure_io.read_bytes(out, 64, private=True), b"synthetic config")
        with self.assertRaises(FileExistsError):
            with open(out, "xb", opener=transfer._private_copy):
                self.fail("overwrote a backup")

    def test_data_links_are_not_integrity_links(self):
        source, other = self.base / "data.bin", self.base / "other.bin"
        secure_io.create_json(source, {"plan": "test"})
        os.link(source, other)
        st = transfer._ordinary(source, data=True)
        with secure_io.reader(source, st, data=True) as stream:
            self.assertEqual(stream.read(), other.read_bytes())
        with self.assertRaises(ValueError):
            transfer._ordinary(source)
        with self.assertRaises(ValueError):
            secure_io.read_bytes(source, 128, private=True, data=True)
        with self.assertRaises(ValueError):
            transfer._load(source, "test")
        with self.assertRaises(ValueError):
            transfer._save(source, {"plan": "next"})
        self.assertTrue(source.samefile(other))

    def test_approval_and_log_links(self):
        for name in ("approved-plan.json", "steps.jsonl", "migration.lock", "git-transfer.lock"):
            with self.subTest(name=name):
                original = self.base / name
                secure_io.create_json(original, {"plan": "test"})
                linked = self.journal / name
                os.link(original, linked)
                before = original.read_bytes()
                if name == "approved-plan.json":
                    with self.assertRaises(ValueError):
                        delivery_review._receipt(linked)
                elif name == "steps.jsonl":
                    with self.assertRaises(ValueError), secure_io.append_text(linked):
                        self.fail("opened a linked journal for append")
                else:
                    with self.assertRaises(ValueError), secure_io.lock_file(linked):
                        self.fail("opened a linked lock")
                self.assertEqual(original.read_bytes(), before)

    def test_approval_rejected_before_execution(self):
        plan = {"owner": "synthetic"}
        token = migrate.digest(plan)
        original = self.base / "original"
        secure_io.create_json(original, dict(owner=plan["owner"], plan=token))
        os.link(original, self.journal / "approved-plan.json")
        with patch.object(migrate, "execute", return_value={}) as run:
            with self.assertRaises(ValueError):
                migrate.recorded(plan, self.journal, "files", token, False)
            run.assert_not_called()
        self.assertFalse((self.journal / "steps.jsonl").exists())

    def test_receipt_roundtrip_and_legacy_private_parent(self):
        path = self.journal / "receipt.json"
        for phase in ("copying", "verified"):
            value = {"plan": "test", "phase": phase}
            transfer._save(path, value)
            self.assertEqual(transfer._load(path, "test"), value)
        with self.assertRaises(ValueError):
            transfer._load(path, "different")
        if os.name == "posix":
            path.chmod(0o644)
            self.assertEqual(transfer._load(path, "test"), value)
            self.journal.chmod(0o755)
            with self.assertRaises(ValueError):
                transfer._load(path, "test")
            self.journal.chmod(0o700)
            path.chmod(0o660)
            with self.assertRaises(ValueError):
                transfer._load(path, "test")

    def _exchange(self, path, action):
        replacement = self.base / "swap"
        replacement.write_bytes(b"synthetic B")
        original = secure_io._open_fd

        def changed(name, *args, **kwargs):
            if Path(name) == path and replacement.exists():
                os.replace(replacement, path)
            return original(name, *args, **kwargs)

        with patch.object(secure_io, "_open_fd", changed), self.assertRaisesRegex(ValueError, "identity"):
            action()
        self.assertFalse(replacement.exists())

    def test_read_bound_rejects_swapped_file_even_with_matching_hash(self):
        path = self.base / "data"
        path.write_bytes(b"synthetic A")
        pin = hashlib.sha256(b"synthetic B").hexdigest()
        self._exchange(path, lambda: transfer.read_bound(path, pin, 32))

    def test_scan_rejects_swapped_handle(self):
        path = self.journal / "data"
        path.write_bytes(b"synthetic A")
        self._exchange(path, lambda: transfer._scan([self.journal]))

    def test_copy_rejects_swap_before_writing(self):
        src, dst = self.base / "source", self.base / "target"
        src.mkdir(mode=0o700)
        dst.mkdir(mode=0o700)
        path = src / "data"
        path.write_bytes(b"synthetic A")
        entries = transfer._scan([src])
        with patch.object(transfer, "_projection") as projection:
            projection.return_value.changed = {}
            self._exchange(path, lambda: transfer._copy([src], [dst], entries, {}))
        self.assertFalse((dst / "data").exists())

    def test_no_follow_for_changed_type(self):
        path = self.base / "data"
        path.write_bytes(b"initial")
        initial = transfer._ordinary(path)
        retained = self.base / "original"
        path.rename(retained)
        if os.name == "nt":
            path.mkdir()
        else:
            path.symlink_to(retained)
        with self.assertRaises((ValueError, OSError)), secure_io.reader(path, initial):
            self.fail("opened redirected data")

    def test_direct_and_coordinated_writers_conflict(self):
        def attempt(coordinator):
            with transfer._lock(self.journal, coordinator=coordinator):
                return True

        with self.assertRaises(ValueError), secure_io.coordinated(self.journal):
            self.fail("coordinator gate missing")
        with ThreadPoolExecutor(max_workers=1) as pool:
            for first in (False, True):
                with transfer._lock(self.journal, coordinator=first):
                    for other in (False, True):
                        with self.assertRaisesRegex(ValueError, "lock"):
                            pool.submit(attempt, other).result(timeout=10)
                    if first:
                        with secure_io.coordinated(self.journal):
                            self.assertTrue(attempt(False))
                            with self.assertRaisesRegex(ValueError, "lock"):
                                pool.submit(attempt, False).result(timeout=10)
            self.assertTrue(pool.submit(attempt, False).result(timeout=10))


if __name__ == "__main__":
    unittest.main()
