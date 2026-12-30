# test_mcp_compare.py
import copy
import unittest
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from mcp_compare import compare

def j(**servers):
    return {"mcpServers": servers}

def t(**servers):
    return {"mcp_servers": servers}

class CompareTest(unittest.TestCase):
    def one(self, source, target=None, available=("srv",)):
        result = compare(source, t() if target is None else target, list(available))
        return result, result["findings"][0]

    def test_add_both_directions_without_mutation(self):
        entry = {"command": "srv", "args": ["--stdio"]}
        for source, target, key in ((j(a=entry), t(), "mcp_servers"),
                                    (t(a=entry), j(), "mcpServers")):
            before = copy.deepcopy((source, target))
            result, finding = self.one(source, target)
            self.assertEqual(finding["status"], "addable")
            self.assertEqual(result["proposal"], {key: {"a": entry}})
            self.assertEqual((source, target), before)

    def test_blocks_unsafe_missing_and_disabled(self):
        cases = [
            ({"command": "python3.12"}, "command-unsafe"),
            ({"command": "cmd.exe"}, "command-unsafe"),
            ({"command": "./srv"}, "command-unsafe"),
            ({"command": "srv", "args": ["evil.py"]}, "args-not-allowed"),
            ({"command": "absent"}, "program-missing"),
            ({"command": "srv", "disabled": True}, "disabled"),
        ]
        available = ["srv", "python3.12", "cmd.exe", "./srv"]
        for entry, code in cases:
            with self.subTest(code=code, entry=entry):
                result, finding = self.one(j(a=entry), available=available)
                self.assertIn(code, finding["codes"])
                self.assertEqual(result["proposal"], {})

    def test_values_never_leak(self):
        source = j(
            a={"command": "srv", "env": {"TOKEN": "hidden1"}},
            b={"type": "http", "url": "https://x.test/hidden2",
               "headers": {"X": "hidden3"}},
            c={"command": "srv", "args": ["hidden4"], "hidden5": 1})
        result, finding = self.one(source)
        self.assertNotIn("hidden", repr(result))
        self.assertEqual(finding["env"], ["TOKEN"])
        self.assertEqual(result["proposal"], {})

    def test_cross_format_equivalence(self):
        source = j(a={"command": "srv", "env": {"K": "${K}"}},
                   b={"type": "streamable-http", "url": "https://x.test",
                      "headers": {"Authorization": "Bearer ${T}"}})
        target = t(a={"command": "srv", "env_vars": ["K"]},
                   b={"url": "https://x.test", "bearer_token_env_var": "T"})
        result, _ = self.one(source, target)
        self.assertEqual([f["status"] for f in result["findings"]], ["same", "same"])

    def test_conflict_and_aliases(self):
        _, finding = self.one(j(a={"command": "srv"}),
                              t(a={"command": "srv", "args": ["stdio"]}))
        self.assertEqual(finding["status"], "conflict")
        self.assertIn("diff-args", finding["codes"])
        for target in (t(other={"command": "srv"}), t(A={"command": "x"})):
            result, finding = self.one(j(a={"command": "srv"}), target)
            self.assertEqual(finding["status"], "alias")
            self.assertEqual(result["proposal"], {})

    def test_fail_closed(self):
        good = {"command": "srv"}
        for source, target in (
                (j(a=good), t(z={"command": "x", "cwd": "."})),
                (j(a=good, b=good), t()),
                (j(**{"a-b": good, "a_b": good}), t()),
                (j(a={"url": "https://x.test"}), t()),
                (t(a={"command": "${X}"}), j())):
            self.assertEqual(self.one(source, target)[0]["proposal"], {})
        both = {"mcpServers": {}, "mcp_servers": {}}
        self.assertFalse(compare(both, t(), [])["ok"])
        self.assertFalse(compare(j(), {}, [])["ok"])

if __name__ == "__main__":
    unittest.main()
