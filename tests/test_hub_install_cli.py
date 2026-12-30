"""Run the public install entry from a freshly unpacked standalone archive."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import hub_install as hub
import package_release


def candidate():
    return package_release._sources()


class InstallerCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET"))
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.first = cls.root / "source 1"
        cls.second = cls.root / "source 2"
        files = candidate()
        for source in (cls.first, cls.second):
            if source == cls.second:
                # A disposable second build changes only documentation. No new code is run.
                files["README.md"] += b"\nSynthetic second build for installation tests.\n"
                index = json.loads(files["RELEASE.json"])
                index["files"]["README.md"] = hashlib.sha256(files["README.md"]).hexdigest()
                files["RELEASE.json"] = (json.dumps(index, sort_keys=True, indent=2) + "\n").encode()
            archive = package_release.release_archive(files)
            with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
                bundle.extractall(source)

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=self.root))
        self.target = self.base / "program"
        self.journal = self.base / "journal"
        self.journal.mkdir(mode=0o700)

    def cli(self, action, *, source=None, journal=None, previous=None, token=None, error=None):
        source = source or self.first
        cmd = [sys.executable, "-I", "-B", str(source / "scripts/hub_install.py"), action,
               "--target", str(self.target), "--journal", str(journal or self.journal)]
        if previous:
            cmd.extend(["--previous", str(previous)])
        if token:
            cmd.extend(["--confirm", token])
        run = subprocess.run(cmd, cwd=self.base, capture_output=True, timeout=90)
        if error:
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertIn(error, json.loads(run.stderr)["error"])
            return
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def checked(self, action, **opts):
        preview = self.cli(action, **opts)
        self.assertFalse(preview["writes"])
        result = self.cli(action, token=preview["plan"], **opts)
        self.assertTrue(result["writes"])
        self.assertEqual(result["plan"], preview["plan"])
        return result["result"]

    def test_install_repeat_missing_file_and_withdraw(self):
        preview = self.cli("install")
        self.assertEqual(preview["operation"], "install")
        if (self.first / "LICENSE").is_file():
            self.assertEqual(preview["license"], "MIT")
        self.cli("install", token="0" * 64, error="confirmation")
        self.assertFalse(self.target.exists())
        self.assertFalse(any(self.journal.iterdir()))
        installed = self.cli("install", token=preview["plan"])["result"]
        self.assertEqual(installed, self.cli("install", token=preview["plan"])["result"])
        self.cli("uninstall", token=preview["plan"], error="confirmation")
        self.assertEqual(hub._tree(self.target), hub._tree(self.first))
        subprocess.run([sys.executable, "-I", "-B", str(self.target / "scripts/migrate.py"), "portable"],
                       capture_output=True, cwd=self.base, timeout=90, check=True)
        repair = self.base / "repair"
        repair.mkdir(mode=0o700)
        options = dict(previous=self.journal, journal=repair)
        (self.target / "README.md").rename(self.base / "missing")
        self.cli("install", error="repair")
        before = self.cli("repair", **options)
        self.assertEqual(before["missing"], 1)
        (self.target / "SKILL.md").rename(self.base / "also missing")
        self.cli("repair", token=before["plan"], error="confirmation", **options)
        self.assertFalse(any(repair.iterdir()))
        self.assertEqual(self.checked("repair", **options)["operation"], "repair")
        self.assertEqual(hub._tree(self.target), hub._tree(self.first))
        self.cli("rollback", journal=repair, error="complete previous release")
        removed = self.checked("uninstall", journal=repair)
        self.assertFalse(self.target.exists())
        self.assertEqual(hub._tree(Path(removed["retained"])), hub._tree(self.first))
        self.assertFalse((Path(removed["previousCopy"]) / "README.md").exists())

    def test_update_rollback_and_edit_protection(self):
        self.checked("install")
        next_journal = self.base / "next"
        next_journal.mkdir(mode=0o700)
        options = dict(previous=self.journal, journal=next_journal, source=self.second)
        self.cli("repair", error="different release", **options)
        approval = self.cli("update", **options)["plan"]
        note = self.target / "README.md"
        original = note.read_bytes()
        note.write_bytes(b"personal note")
        self.cli("update", token=approval, error="later edits", **options)
        self.cli("uninstall", error="later edits")
        self.assertEqual(note.read_bytes(), b"personal note")
        note.write_bytes(original)
        self.cli("update", token=approval, **options)
        self.assertEqual(hub._tree(self.target), hub._tree(self.second))
        options.pop("previous")
        retained = self.checked("rollback", **options)
        self.assertTrue(retained["restoredPrevious"])
        self.assertEqual(hub._tree(self.target), hub._tree(self.first))
        self.assertEqual(hub._tree(Path(retained["retained"])), hub._tree(self.second))
        extra = self.target / "my folder"
        extra.mkdir()
        self.cli("uninstall", error="empty directory")
        self.assertTrue(extra.exists())
        extra.rename(self.base / "keep")
        self.checked("uninstall")
        self.assertFalse(self.target.exists())

    def test_withdrawal_preview_binds_retained_path(self):
        self.checked("install")
        saved = self.journal / "install-result.json"
        pending = self.journal / "install-pending.json"
        original = pending.read_bytes()
        preview = self.cli("uninstall")
        changed = json.loads(original)
        changed["ticket"] = "1" * 32
        pending.write_text(json.dumps(changed), encoding="utf-8")
        self.cli("uninstall", token=preview["plan"], error="journal changed")
        self.assertEqual(hub._tree(self.target), hub._tree(self.first))
        # Also exercise a legacy receipt without the additional pending digest.
        receipt = json.loads(saved.read_bytes())
        receipt.pop("pendingDigest")
        saved.write_text(json.dumps(receipt), encoding="utf-8")
        pending.write_bytes(original)
        preview = self.cli("uninstall")
        pending.write_text(json.dumps(changed), encoding="utf-8")
        self.cli("uninstall", token=preview["plan"], error="confirmation")
        self.assertTrue(self.target.is_dir())
        self.assertFalse(Path(preview["retained"]).exists())
        pending.write_bytes(original)
        withdrawn = self.cli("uninstall", token=preview["plan"])["result"]
        self.assertEqual(withdrawn["retained"], preview["retained"])

    def test_unsafe_targets_are_rejected_before_journaling(self):
        for name in ("..", "bad:stream", "private.", "bad "):
            self.target = self.base / name / "install"
            self.cli("install", error="path")
        if os.name == "nt":
            for name in ("con.txt", "LPT¹.log", "AUX", "dubious?"):
                self.target = self.base / name
                self.cli("install", error="reserved Windows name")
        self.assertFalse(any(self.journal.iterdir()))

    def test_foreign_journal_and_target(self):
        note = self.journal / "personal.txt"
        note.write_bytes(b"personal")
        self.cli("install", error="empty journal")
        self.assertEqual(note.read_bytes(), b"personal")
        note.rename(self.base / "kept")
        self.target.mkdir()
        self.cli("install", error="target in use")
        self.assertFalse(any(self.journal.iterdir()))


if __name__ == "__main__":
    unittest.main()
