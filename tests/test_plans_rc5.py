"""Reject invalid migration plans before reading a checkout or touching its journal."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import migrate
import transfer


class PlanValidation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.journal = self.root / "private"
        self.journal.mkdir(mode=0o700)
        self.plan = dict(schema=1, owner="fixture", journal=str(self.journal),
                         repository=str(self.root / "src"), target=str(self.root / "dst"))

    def tearDown(self):
        self.assertEqual(list(self.journal.iterdir()), [])
        self.assertFalse((self.root / "dst").exists())

    def test_api_stops_before_lock_even_with_matching_confirmation(self):
        for key in self.plan:
            plan = self.plan.copy()
            del plan[key]
            for action in ("files", "check-files", "rollback-files", "review"):
                with self.subTest(key=key, action=action), patch.object(
                        transfer, "_lock", side_effect=AssertionError("premature lock")):
                    with self.assertRaisesRegex(ValueError, action + " stopped.*" + key):
                        migrate.request(action, plan, confirm=migrate.digest(plan))

    def test_bad_types_and_conflicts(self):
        for changes, field in [
            (dict(owner=[]), "owner"), (dict(schema=True), "schema"),
            (dict(journal=None), "journal"), (dict(target=0), "target"),
            (dict(repository="PRIVATE_SENTINEL"), "repository"),
            (dict(worktrees=[]), "worktrees"), (dict(worktrees={1: None}), "worktrees.source"),
            (dict(worktrees={str(self.root / "other"): False}), "worktrees.target"),
            (dict(venvPolicy="PRIVATE_SENTINEL"), "venvPolicy"),
            (dict(gitAlternate="PRIVATE_SENTINEL", drill={}), "gitAlternate"),
            (dict(gitAlternate=self.plan["repository"]), "gitAlternate"),
            (dict(target=self.plan["repository"]), "overlapping"),
            (dict(target=str(self.journal / "nested")), "overlapping"),
            (dict(thread="PRIVATE_SENTINEL"), "cliSha256"),
        ]:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field) as caught:
                migrate.request("files", dict(self.plan, **changes))
            self.assertNotIn("PRIVATE_SENTINEL", str(caught.exception))

    def test_operation_specific_fields(self):
        for action, changes, field in [
            ("drill-backup", {"drill": {"reviewed": True, "quiescent": True}}, "drill.profile"),
            ("snapshot", {}, "attachments"),
            ("review", {"continuity": {"sessions": [False]}}, "continuity.sessions"),
            ("resources", {"resources": {}}, "resources.root"),
        ]:
            plan = dict(self.plan, **changes)
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, field):
                if action == "snapshot" and migrate.layout.STANDALONE:
                    migrate.validate_structure(plan, action)
                else:
                    migrate.request(action, plan, confirm=migrate.digest(plan))

    def test_direct_transfer_and_optional_schema(self):
        for fn in (transfer.inventory, transfer.transfer, transfer.verify,
                   transfer.verify_origins, transfer.rollback):
            with self.assertRaisesRegex(ValueError, "repository.*target.*journal"):
                fn({"owner": "example"})
        raw = self.plan.copy()
        del raw["schema"]
        self.assertEqual(transfer._plan(raw), transfer._plan(self.plan))
        self.assertEqual(migrate.validate(self.plan), self.journal)

    def test_cli_json_diagnostic(self):
        path = self.root / "plan.json"
        for text, field in [
            ('{"owner":"PRIVATE_SENTINEL","owner":0}', "duplicate JSON field"),
            ('{"owner":"PRIVATE_SENTINEL"', "valid JSON"),
            ('null', "JSON object"),
            (json.dumps(dict(self.plan, worktrees="PRIVATE_SENTINEL")), "worktrees"),
            (json.dumps(dict(schema=1, owner="PRIVATE_SENTINEL")), "journal"),
        ]:
            path.write_text(text, encoding="utf8")
            proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "migrate.py"), "files",
                                   str(path)], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertFalse(proc.stdout)
            self.assertNotIn("PRIVATE_SENTINEL", proc.stderr)
            result = json.loads(proc.stderr)
            self.assertEqual((result["action"], result["status"], result["error"]),
                             ("files", "stopped", "ValueError"))
            self.assertIn(field, result["reason"])
            self.assertIn("review again", result["reason"])


if __name__ == "__main__":
    unittest.main()
