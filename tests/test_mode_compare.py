import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import unittest

from mode_compare import compare_modes


def record(record_id, app="codex", current=False, tiers=None, name="private-name"):
    return {
        "id": record_id,
        "app_type": app,
        "name": name,
        "is_current": current,
        "is_official": False,
        "tier_models": {} if tiers is None else tiers,
    }


class CompareModesRegressionTests(unittest.TestCase):
    def test_substitution_is_order_independent_and_does_not_leak(self):
        before = [
            record("secret-a", current=True,
                   tiers={"haiku": "secret-h", "opus": "secret-old"}),
            record("secret-b"),
        ]
        after = [
            record("secret-a", current=True, name="secret-renamed",
                   tiers={"opus": "secret-new"}),
            record("secret-b"),
        ]

        result = compare_modes(before, after)

        self.assertEqual(result, compare_modes(before[::-1], after[::-1]))
        self.assertEqual(result["codex"]["renamed"], 1)
        self.assertEqual(result["codex"]["tier_mappings_changed"], 2)
        self.assertEqual(result["codex"]["current"], "unchanged")
        self.assertEqual(result["codex"]["current_tiers_removed"], ["haiku"])
        self.assertEqual(
            result["codex"]["current_tiers_changed"], ["haiku", "opus"]
        )
        self.assertNotIn("secret", repr(result))
        self.assertNotIn("private", repr(result))

    def test_lost_current_is_distinct_from_absent_current(self):
        before = [record("x", app="claude", current=True,
                         tiers={"sonnet": "model"})]
        after = [record("x", app="claude", tiers={"sonnet": "model"})]

        result = compare_modes(before, after)

        self.assertEqual(result["claude"]["current"], "lost")
        self.assertIsNone(result["claude"]["current_tiers_removed"])
        self.assertIsNone(result["claude"]["current_tiers_changed"])
        self.assertEqual(result["claude"]["tier_mappings_changed"], 0)
        self.assertEqual(result["codex"]["current"], "absent")


if __name__ == "__main__":
    unittest.main()
