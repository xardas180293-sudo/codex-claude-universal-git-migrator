# test_claude_chain.py
import copy
import unittest

import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from claude_chain import reconcile

SESSION = "11111111-2222-3333-4444-555555555555"
PROJECT = r"C:\Work\Demo"


def row(uid, parent, kind, content, **extra):
    return {"uuid": uid, "parentUuid": parent, "sessionId": SESSION,
            "cwd": PROJECT, "type": kind,
            "message": {"role": kind, "content": content}, **extra}


def index(count=2, path=PROJECT):
    return {"entries": [{"sessionId": SESSION, "projectPath": path,
                         "messageCount": count}]}


def dialog():
    return [row("1", None, "user", "Hallo"), row("2", "1", "assistant", "Hi")]


class ReconcileTests(unittest.TestCase):
    def assertBlocked(self, result, code):
        self.assertEqual((result["status"], result["diagnostics"]), ("blocked", [code]))
        self.assertEqual(result["pairs"], [])
        self.assertIsNone(result["index_proposal"])

    def test_windows_paths_and_no_mutation(self):
        rows, idx = dialog(), index(path="c:/work/demo/")
        before = copy.deepcopy((rows, idx))
        result = reconcile(rows, idx, PROJECT)
        self.assertEqual(result["pairs"], [{"user": "Hallo", "assistant": "Hi"}])
        self.assertIsNone(result["index_proposal"])
        self.assertEqual((rows, idx), before)

    def test_posix_is_case_sensitive(self):
        rows = [dict(r, cwd="/srv/Demo") for r in dialog()]
        self.assertEqual(reconcile(rows, index(path="/srv/Demo/"), "/srv/Demo")["status"], "ok")
        self.assertBlocked(reconcile(rows, index(), "/srv/demo"), "foreign_project")

    def test_hidden_content(self):
        rows = [
            row("1", None, "user", "<system-reminder>GEHEIM</system-reminder>Frage"),
            row("2", "1", "assistant", [
                {"type": "thinking", "thinking": "PRIVAT"},
                {"type": "tool_use", "input": "WERKZEUG"},
                {"type": "text", "text": "Antwort"}]),
            row("3", "2", "user", [{"type": "tool_result", "content": "ERGEBNIS"}]),
            row("4", "3", "system", "SYSTEM"),
            row("5", "4", "user", "META", isMeta=True),
            row("6", "5", "assistant", "SIDE", isSidechain=True),
        ]
        result = reconcile(rows, index(), PROJECT)
        self.assertEqual(result["pairs"], [{"user": "Frage", "assistant": "Antwort"}])

    def test_unbalanced_system_tag_drops_text(self):
        rows = dialog()
        rows[0]["message"]["content"] = "<system-reminder>GEHEIM"
        result = reconcile(rows, index(1), PROJECT)
        self.assertEqual(result["pairs"], [])
        self.assertNotIn("GEHEIM", repr(result))

    def test_redacts_ids_and_paths(self):
        rows = dialog()
        rows[1]["message"]["content"] = (
            f"ID {SESSION}\nSiehe C:\\Example\\a.txt\nUnd /sample/b")
        answer = reconcile(rows, index(), PROJECT)["pairs"][0]["assistant"]
        self.assertEqual(answer, "ID [ID]\nSiehe [Pfad entfernt]\nUnd [Pfad entfernt]")

    def test_main_branches_block(self):
        rows = dialog() + [row("3", "1", "assistant", "Andere")]
        self.assertBlocked(reconcile(rows, index(), PROJECT), "multiple_branches")

    def test_technical_branch_is_ignored(self):
        result_block = [{"type": "tool_result", "content": "x"}]
        rows = [row("1", None, "user", "Los"),
                row("2", "1", "assistant", "Ich prüfe."),
                row("3", "2", "user", result_block),
                row("4", "2", "user", result_block),
                row("5", "4", "assistant", "Fertig.")]
        result = reconcile(rows, index(3), PROJECT)
        self.assertEqual(result["pairs"][0]["assistant"], "Ich prüfe.\n\nFertig.")
        self.assertIn("technical_branch_ignored", result["diagnostics"])
        self.assertIsNone(result["index_proposal"])

    def test_broken_chains(self):
        missing = dialog()
        missing[1]["parentUuid"] = "fehlt"
        self.assertBlocked(reconcile(missing, index(), PROJECT), "missing_parent")
        cycle = [row("1", None, "user", "a"), row("2", "3", "assistant", "b"),
                 row("3", "2", "user", "c")]
        self.assertBlocked(reconcile(cycle, index(), PROJECT), "parent_cycle")
        roots = dialog()
        roots[1]["parentUuid"] = None
        self.assertBlocked(reconcile(roots, index(), PROJECT), "main_root_count")

    def test_duplicates(self):
        rows = dialog()
        result = reconcile(rows + [copy.deepcopy(rows[1])], index(), PROJECT)
        self.assertEqual(len(result["pairs"]), 1)
        self.assertIn("exact_duplicate_removed", result["diagnostics"])
        changed = rows + [row("2", "1", "assistant", "anders")]
        self.assertBlocked(reconcile(changed, index(), PROJECT), "conflicting_duplicate")

    def test_foreign_assignments(self):
        rows = dialog()
        rows[1]["sessionId"] = "andere"
        self.assertBlocked(reconcile(rows, index(), PROJECT), "foreign_session")
        self.assertBlocked(reconcile(dialog(), index(path=r"C:\Other"), PROJECT),
                           "foreign_index_project")

    def test_index_proposals(self):
        self.assertEqual(
            reconcile(dialog(), index(9), PROJECT)["index_proposal"],
            {"action": "update_entry", "entry_position": 0, "messageCount": 2})
        added = reconcile(dialog(), {"entries": []}, PROJECT)["index_proposal"]
        self.assertEqual(added["action"], "add_entry")
        self.assertNotIn("Work", repr(added))
        double = {"entries": index()["entries"] * 2}
        self.assertBlocked(reconcile(dialog(), double, PROJECT), "duplicate_index_entry")

    def test_many_rows(self):
        rows = [row(str(i), str(i - 1) if i else None,
                    "assistant" if i % 2 else "user", f"Text {i}")
                for i in range(20_000)]
        result = reconcile(rows, index(20_000), PROJECT)
        self.assertEqual(len(result["pairs"]), 10_000)
        self.assertEqual(result["pairs"][-1]["assistant"], "Text 19999")


if __name__ == "__main__":
    unittest.main()
