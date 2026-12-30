"""Host gates for optional pinned binaries. No installed codecs or profiles needed."""
from pathlib import Path
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bridge_review
import build_reader
import capsule_export
import format_review
import loss_review
import native
import patch_review
import porter_review
import postgres_drill
import skill_compare
import tool_map
import transcript_archive


class RuntimePlatforms(unittest.TestCase):
    def test_windows_only_paths_before_execution(self):
        source = dict(originalRoot="unused", root="unused", closed=True,
                      file="export.jsonl", sha256="0" * 64)
        operations = {
            "bridge": lambda: bridge_review.run(
                {"bridgeReview": {"originalRoot": "unused", "exports": [{}]}}, "bridge-review"),
            "capsule": lambda: capsule_export.run(
                dict(owner="fixture", schema=1, journal="unused",
                     capsuleExport=dict(originalRoot="unused", root="unused", closed=True,
                                        session={}, images=[])), "capsule-export-stage"),
            "transcript": lambda: transcript_archive._invoke(None, None, "claude", "codex", b"fixture"),
            "postgres": lambda: postgres_drill._cluster(None, None).__enter__(),
            "reader": lambda: build_reader.build(None, None),
            "map": lambda: tool_map._invoke(None, []),
            "patch": lambda: patch_review.run(
                {"patchReview": dict(originalRoot="unused", root="unused", patch="x.patch",
                                     sha256="0" * 64, before={})}, "patch-review"),
            "skill": lambda: skill_compare._originals("unused", [], {}, {}, {}),
            "porter": lambda: porter_review.run(
                {"porterReview": dict(source, source="claude")}, "porter-review"),
            "loss": lambda: loss_review.run(
                {"resumeLoss": dict(source, windowTokens=100, budgetShare=.5, pinnedRecentTurns=0)},
                "loss-review"),
        }
        for host, env, error in [
            ("posix", {"SystemRoot": r"C:\Windows"}, "requires Windows"),
            ("posix", {}, "requires Windows"),
            ("nt", {}, "SystemRoot"),
        ]:
            with patch.object(native, "os", SimpleNamespace(name=host, environ=env)), \
                    patch("subprocess.run") as launch:
                for name, operation in operations.items():
                    with self.subTest(host=host, operation=name), self.assertRaisesRegex(ValueError, error):
                        operation()
                launch.assert_not_called()

    def test_windows_root(self):
        for value in ("", "relative", r"\Windows", r"\\server\share\Windows",
                      r"C:\fake\..\Windows", r"C:\Windows;D:\extra"):
            with patch.object(native, "os", SimpleNamespace(name="nt", environ={"SystemRoot": value})):
                with self.assertRaisesRegex(ValueError, "valid local SystemRoot"):
                    native.windows_root("sample")
        with patch.object(native, "os", SimpleNamespace(name="nt", environ={"SystemRoot": r"D:\Windows"})):
            self.assertEqual(native.windows_root("sample"), r"D:\Windows")
        if os.name == "nt":
            self.assertEqual(native.windows_root("sample"), os.environ["SystemRoot"])

    def test_portable_format_worker_ignores_foreign_root(self):
        with patch.object(format_review, "os", SimpleNamespace(name="posix", environ={})):
            self.assertEqual(format_review._worker_env(Path("fixture")), dict.fromkeys(
                ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"), "fixture"))


if __name__ == "__main__":
    unittest.main()
