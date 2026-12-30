"""An explicitly requested local catalogue projection cannot reveal raw export fields."""
import hashlib
import json
from pathlib import Path
import sys
import subprocess
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_session_index as fixture
import migrate


class SessionView(unittest.TestCase):
    def setUp(self):
        lab = fixture.TestSessionIndex()
        lab.setUp()
        self.addCleanup(lab.doCleanups)
        self.lab = lab
        self.journal = lab.root.parent / "journal"
        self.journal.mkdir()
        opts = dict(lab.options, presentation="html", operation="list")
        self.plan = dict(schema=1, journal=str(self.journal), owner=opts.pop("owner"), sessionIndex=opts)

    def test_ui(self):
        result = migrate.request("review", self.plan)
        html = result["html"]
        self.assertEqual(hashlib.sha256(html.encode("utf8")).hexdigest(), result["htmlSha256"])
        self.assertEqual((result["shown"], result["total"], result["writes"]), (2, 2, False))
        self.assertEqual(html.count("<details"), 2)
        self.assertIn('class="review"', html)
        self.assertIn('class="clear"', html)
        self.assertIn("Wiederherstellung", html)
        self.assertIn("default-src 'none'", html)
        self.assertNotIn("items", result)
        self.assertNotIn("diagnostics", result)
        for token in (self.lab.codex, self.lab.claude, str(self.lab.root), "model-1", "Straße",
                      "/alpha", ".jsonl", "omit", "http://", "https://", "<script", "src="):
            self.assertNotIn(token, json.dumps(result, ensure_ascii=False))
        plan = self.journal.parent / "plan.json"
        raw = json.dumps(self.plan).encode()
        plan.write_bytes(raw)
        command = [sys.executable, "-I", "-B", fixture.session_index.__file__, plan,
                   "--html-plan-sha256", hashlib.sha256(raw).hexdigest()]
        proc = subprocess.run(command, capture_output=True, check=True, timeout=20)
        self.assertEqual(proc.stdout, html.encode("utf8"))
        self.assertFalse(proc.stderr)
        plan.write_bytes(raw + b" ")
        rejected = subprocess.run(command, capture_output=True, timeout=20)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertFalse(rejected.stdout)
        self.assertFalse(any(self.journal.iterdir()))

    def test_scope_and_integrity(self):
        opts = self.plan["sessionIndex"]
        opts.update(limit=1)
        result = migrate.request("review", self.plan)
        self.assertEqual((result["shown"], result["total"], result["next"]), (1, 2, 1))
        self.assertNotIn("Export 02", result["html"])
        opts.update(offset=2)
        self.assertIn("Keine Einträge", migrate.request("review", self.plan)["html"])
        for change in (dict(operation="history"), dict(presentation="script"), dict(includeText=True)):
            with self.assertRaises(ValueError):
                migrate.request("review", dict(self.plan, sessionIndex=dict(opts, **change)))
        opts["sources"][0]["sha256"] = "0"*64
        with self.assertRaises(ValueError):
            migrate.request("review", self.plan)
        self.assertFalse(any(self.journal.iterdir()))


if __name__ == "__main__":
    unittest.main()
