"""Local inventory never runs tools, package managers or shell wrappers."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import host_discovery as hd


class Discovery(unittest.TestCase):
    def test_isolated_paths_and_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            first, second = root / "bin one", root / "bin two"
            first.mkdir()
            second.mkdir()
            name = "node.exe" if hd.WINDOWS else "node"
            canary = root / "side-effect"
            raw = b"#!/bin/sh\nexit 1\n"
            for directory, data in ((first, b"old"), (second, raw)):
                path = directory / name
                path.write_bytes(data)
                path.chmod(0o755)
            if hd.WINDOWS:
                (first/"claude.cmd").write_text('echo unsafe > "' + str(canary) + '"')
            old = os.getcwd()
            try:
                os.chdir(root)
                entries = ["", ".", "bin one", str(root / ".." / "bin"), str(first), str(first)]
                with patch.dict(os.environ, {"PATH": os.pathsep.join(entries), "USERPROFILE": "",
                                              "HOME": "", "LOCALAPPDATA": "", "APPDATA": ""}), \
                     patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")), \
                     patch("os.system", side_effect=AssertionError("unexpected shell")):
                    info = hd.detect(pins={"node": hashlib.sha256(raw).hexdigest()}, extra_dirs=[second])
            finally:
                os.chdir(old)
            self.assertFalse(canary.exists())
            self.assertFalse(info["executed"] or info["writes"])
            self.assertGreaterEqual(info["path"]["skipped"]["unsafe"], 4)
            self.assertEqual(info["tools"]["node"]["stage"], "verified")
            self.assertTrue(info["tools"]["node"]["multiple"])
            relevant = [c for c in info["tools"]["node"]["candidates"] if Path(c["path"]).is_relative_to(root)]
            self.assertEqual([x["stage"] for x in relevant], ["verified", "changed"])
            if hd.WINDOWS:
                self.assertEqual(info["tools"]["claude"]["stage"], "wrapper")
            self.assertNotIn("side-effect", json.dumps(info))
            with self.assertRaises(ValueError):
                hd.detect(pins={"node":"not a hash"})

    def test_local_runtime_and_namespaces(self):
        for unsafe in ("", ".", "node", "C:node", r"\\server\bin", r"\\?\C:\bin",
                       r"C:\bin\..\other", r"C:\bin:stream", "C:\\nul", "D:\\bin."):
            self.assertFalse(hd._absolute(unsafe, windows=True), unsafe)
        self.assertTrue(hd._absolute(r"D:\Program Files\bin", windows=True))
        self.assertFalse(hd._absolute("//network/bin", windows=False))
        info = hd.detect()
        self.assertEqual(info["python"]["version"], sys.version.split()[0])
        self.assertEqual(info["system"]["platform"], sys.platform)
        self.assertIn(info["sqlite"]["stage"], ("available", "missing"))
        self.assertIn("PIL", info["modules"])
        self.assertIn("cryptography", info["modules"])
        self.assertIn("codex", info["tools"])
        for name, tool in info["tools"].items():
            if tool["stage"] == "missing":
                self.assertTrue(any(x["component"] == name and x["action"] for x in info["diagnostics"]))
        self.assertEqual(info, json.loads(json.dumps(info)))


if __name__ == "__main__":
    unittest.main()
