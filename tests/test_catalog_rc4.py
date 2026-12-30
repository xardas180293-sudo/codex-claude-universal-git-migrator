"""Audit shipped route counts and each release-local evidence pointer."""
import ast
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import migrate
import original_matrix


@unittest.skipUnless(migrate.layout.STANDALONE, "standalone catalogue projection")
class ReleaseInventory(unittest.TestCase):
    def setUp(self):
        self.catalogue = json.loads((ROOT / "FUNCTIONS.json").read_bytes())
        self.delivery = self.catalogue["distribution"]

    def test_route_inventory(self):
        actions = set(migrate.READ) | set(migrate.WRITE)
        actions.update(migrate.layout.READ_CORE + migrate.layout.WRITE_CORE)
        result = original_matrix.availability(actions)
        self.assertFalse(result["writes"])
        rows = result["groups"]
        self.assertEqual(len({(v["source"], v["group"]) for v in rows}), 245)
        self.assertEqual(len(rows), 245)
        unique = {}
        for state, counts in [("standalone", (64, 11)), ("optional", (175, 29))]:
            group = [v for v in rows if v["state"] == state]
            unique[state] = {v["action"] for v in group}
            self.assertTrue(unique[state] <= actions)
            actual = len(group), len(unique[state])
            self.assertEqual(actual, counts)
            self.assertEqual(self.delivery[state], dict(groups=actual[0], actions=actual[1]))
        self.assertEqual(len(unique["standalone"] & unique["optional"]), 5)
        self.assertEqual(self.delivery["distinctActions"], 35)
        self.assertEqual(len(unique["standalone"] | unique["optional"]), 35)
        self.assertEqual(self.delivery["otherGroups"], dict(partial=1, blocked=4, excluded=1))
        for state, count in self.delivery["otherGroups"].items():
            self.assertEqual(sum(v["state"] == state for v in rows), count)

    def test_shipped_controls(self):
        def references(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in ("positive", "negative", "inventoryTest") and value is not None:
                        self.assertIsInstance(value, str)
                        self.assertTrue(value.startswith("tests/"))
                    yield from references(value)
            elif isinstance(node, list):
                for value in node:
                    yield from references(value)
            elif isinstance(node, str) and node.startswith("tests/"):
                yield node

        refs = set(references(self.catalogue))
        self.assertIn("tests/test_catalog_rc4.py#test_route_inventory", refs)
        # Keep all thirteen distinct product test methods already shipped in RC3.
        self.assertGreaterEqual(len(refs - {self.delivery["inventoryTest"]}), 13)
        methods = {}
        for ref in sorted(refs):
            with self.subTest(reference=ref):
                self.assertRegex(ref, r"^tests/test_[a-z0-9_]+\.py#test_[a-z0-9_]+$")
                path, _, name = ref.partition("#")
                if path not in methods:
                    file = ROOT / path
                    self.assertTrue(file.is_file() and not file.is_symlink())
                    tree = ast.parse(file.read_bytes())
                    methods[path] = {
                        fn.name for cls in tree.body if isinstance(cls, ast.ClassDef)
                        for fn in cls.body if isinstance(fn, ast.FunctionDef)
                    }
                self.assertIn(name, methods[path])
