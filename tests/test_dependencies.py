"""Use only synthetic files, no tools from the test directories may run."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import host_discovery
import migrate
import original_matrix
import rebuild
import runtime_backup


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Dependencies(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.catalog = set(migrate.READ) | set(migrate.WRITE) | set(migrate.layout.READ_CORE + migrate.layout.WRITE_CORE)

    def check_route(self, source, group, root=None):
        result = original_matrix.dependencies(self.catalog, source, group, root)
        self.assertFalse(result["writes"])
        self.assertFalse(result["installationAuthorized"])
        self.assertEqual(result["executedOriginals"], 0)
        return result

    def test_scoped_backup_and_license(self):
        with patch.object(rebuild, "_TOOLS", self.root):
            for engine, group in (("restic", "init"), ("kopia", "filesystem-create"), ("chezmoi", "diff")):
                repo = rebuild._SOURCES[engine][0]
                exe, license_file = self.root / (engine + ".exe"), self.root / (engine + ".LICENSE")
                def check():
                    result = self.check_route(repo, group)
                    self.assertEqual(list(result["components"]), [engine])
                    return result["components"][engine]["stage"]
                self.assertNotEqual(check(), "verified")
                exe.write_bytes(b"synthetic " + engine.encode())
                license_file.write_bytes(b"license")
                self.assertNotEqual(check(), "verified")
                fixture = (rebuild._PINS[engine][0], digest(exe.read_bytes()), digest(license_file.read_bytes()))
                with patch.dict(rebuild._PINS, {engine: fixture}):
                    self.assertEqual(check(), "verified")
                    license_file.write_bytes(b"changed")
                    self.assertNotEqual(check(), "verified")

    def test_optional_runtime_and_checkout_are_independent(self):
        data = original_matrix._catalogue()
        source = "runkids/skillshare"
        spec = data["sources"][source]["runtime"]
        target = self.root / spec["file"]
        target.parent.mkdir(parents=True)
        spec["sha256"] = digest(b"inert")
        with patch.object(original_matrix, "_catalogue", return_value=data), \
                patch.object(runtime_backup, "ROOT", self.root), patch.object(migrate.layout, "RUNTIME", self.root):
            def check():
                result = self.check_route(source, "project-init", self.root)
                self.assertEqual(result["original"]["stage"], "missing")
                self.assertNotEqual(result["state"], "components-verified")
                return result["components"][source]["stage"]
            self.assertNotEqual(check(), "verified")
            target.write_bytes(b"inert")
            self.assertEqual(check(), "verified")
            target.write_bytes(b"tamper")
            self.assertNotEqual(check(), "verified")

    def test_no_inventory_for_standalone_or_unknown_group(self):
        with patch.object(host_discovery, "selected_tools", side_effect=AssertionError):
            self.assertEqual(self.check_route("skillsynchq/txcript", "query")["components"], {})
            with self.assertRaises(ValueError):
                self.check_route("skillsynchq/txcript", "../query")
            with self.assertRaises(ValueError):
                self.check_route("runkids/skillshare", "project-init", "../originals")

    def test_codec_selection_is_not_execution(self):
        with patch.dict(os.environ, {"MEGAHUB_NODE": str(self.root / "node"), "MEGAHUB_NODE_SHA256": "0"*64}), \
                patch.object(migrate.layout, "RUNTIME", self.root):
            result = self.check_route("skillsynchq/txcript", "harnesses")
            self.assertIn("cryptography", result["components"])
            self.assertNotEqual(result["components"]["node"]["stage"], "verified")
            self.assertEqual(result["state"], "needs-review")


if __name__ == "__main__":
    unittest.main()
