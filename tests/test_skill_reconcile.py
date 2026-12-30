# test_skill_reconcile.py
import unittest
from hashlib import sha256

import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from skill_reconcile import reconcile_skills


def h(text):
    return sha256(text.encode()).hexdigest()


class ReconcileTests(unittest.TestCase):
    def apply(self, state, plan):
        """Simulierter Ausführer auf einem Manifest."""
        result = dict(state)
        for op in plan:
            if result.get(op["path"]) == op["sha256"]:
                continue
            self.assertEqual(result.get(op["path"]), op["expect"])
            result[op["path"]] = op["sha256"]
        return result

    def setUp(self):
        self.before = {"s/a": h("a1"), "s/b": h("b1")}
        self.desired = {"s/a": h("a2"), "s/b": h("b2"), "s/c": h("c2")}
        self.partial = {"s/a": h("a2"), "s/b": h("b1")}

    def test_interrupted_resume_and_restore(self):
        original = dict(self.partial)
        r = reconcile_skills(self.before, self.desired, self.partial)
        self.assertEqual(r["state"], "resume")
        self.assertTrue(r["incomplete"])
        self.assertEqual([o["path"] for o in r["copy_plan"]], ["s/b", "s/c"])
        self.assertEqual(self.partial, original)

        done = self.apply(self.partial, r["copy_plan"])
        self.assertEqual(done, r["expected_after_copy"])
        self.assertEqual(self.apply(done, r["copy_plan"]), done)
        again = reconcile_skills(self.before, self.desired, done)
        self.assertEqual((again["state"], again["copy_plan"]), ("complete", []))

        back = self.apply(done, r["restore_plan"])
        self.assertEqual(back, self.before | {"s/c": h("c2")})
        self.assertEqual(r["retained_after_restore"], ["s/c"])

    def test_conflict_blocks_everything(self):
        actual = self.partial | {"s/b": h("lokal")}
        r = reconcile_skills(self.before, self.desired, actual)
        self.assertEqual(r["state"], "blocked")
        self.assertEqual((r["copy_plan"], r["restore_plan"]), ([], []))
        self.assertTrue(r["rollback_required"])
        self.assertEqual(r["rollback_candidates"], ["s/a"])
        self.assertEqual(r["expected_after_copy"], actual)

    def test_preserved_obsolete_unexpected_missing(self):
        before = {"keep": h("1"), "old": h("2"), "gone": h("3")}
        desired = {"keep": h("1"), "gone": h("3")}
        actual = {"keep": h("lokal"), "old": h("2"), "extra": h("4")}
        r = reconcile_skills(before, desired, actual)
        self.assertEqual(r["locally_modified"], ["keep"])
        self.assertEqual(r["obsolete"], ["old"])
        self.assertEqual(r["unexpected"], ["extra"])
        self.assertEqual(r["missing"], ["gone"])
        self.assertEqual([o["path"] for o in r["copy_plan"]], ["gone"])
        self.assertEqual(r["expected_after_copy"], actual | {"gone": h("3")})

    def test_collisions(self):
        cases = [
            ({"x": h("new")}, {"x": h("fremd")}, "target_collision"),
            ({"A/x": h("1")}, {"a/y": h("2")}, "case_collision"),
            ({"A": h("1"), "a": h("2")}, {}, "case_collision"),
            ({"a/b": h("1")}, {"a": h("2")}, "file_directory"),
            ({"a": h("1")}, {"a/b": h("2")}, "file_directory"),
        ]
        for desired, actual, reason in cases:
            with self.subTest(reason=reason, desired=list(desired)):
                r = reconcile_skills({}, desired, actual)
                self.assertEqual(r["state"], "blocked")
                self.assertIn(reason, {c["reason"] for c in r["conflicts"]})
                self.assertEqual(r["copy_plan"], [])

    def test_case_sensitive(self):
        r = reconcile_skills({}, {"A": h("1"), "a": h("2")}, {},
                             case_sensitive=True)
        self.assertEqual(r["state"], "pending")

    def test_invalid_input(self):
        bad = ["", "/x", "../x", "a/../x", "a//b", "./a", "a\\b", "C:/x",
               "a:stream", "nul", "Com1.txt", "LPT¹", "a.", "a ", "a?b",
               "a\x00b", "e\u0301", "\ud800", "x" * 256]
        for position in range(3):
            for path in bad:
                with self.subTest(position=position, path=repr(path)):
                    args = [{}, {}, {}]
                    args[position] = {path: h("x")}
                    with self.assertRaises(ValueError):
                        reconcile_skills(*args)
        for digest in ("", "g" * 64, "a" * 63, None):
            with self.subTest(digest=digest), self.assertRaises(ValueError):
                reconcile_skills({}, {"x": digest}, {})


if __name__ == "__main__":
    unittest.main()
