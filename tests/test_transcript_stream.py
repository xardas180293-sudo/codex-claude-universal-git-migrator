"""Synthetic, closed sources only. No clients or optional binaries."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import transcript_stream as stream
import migrate

REVIEW = "transcript-archive-review"
STAGE = "transcript-archive-stage"


class Stream(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(stream, "PART", 110))
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        self.source = base/"copy"
        self.journal = base/"journal"
        for root in (self.source, self.journal):
            root.mkdir(mode=0o700)
        (self.source/".megahub-owner").write_text("reader")
        self.path = self.source/"closed.jsonl"
        self.dest = self.journal/"transcript"

    def prepare(self, source, records):
        self.raw = b"\r\n".join(stream._dump(r) for r in records)
        self.path.write_bytes(self.raw)
        cfg = dict(root=str(self.source), file=self.path.name, source=source,
                   target="stream", closed=True, sha256=stream.sha(self.path))
        self.plan = dict(schema=1, journal=str(self.journal), owner="reader", transcriptArchive=cfg)

    def test_codex_exact_recovery_and_order(self):
        self.prepare("codex", [
            dict(type="session_meta", payload=dict(id="demo")),
            dict(type="response_item", payload=dict(type="function_call", call_id="abc",
                                                    name="NEVER_EXECUTE", arguments="{}")),
            dict(type="response_item", payload=dict(type="function_call_output", call_id="abc",
                                                    output="Grüße aus dem Labor")),
        ])
        result = stream.run(self.plan, REVIEW)
        self.assertFalse(any(self.journal.iterdir()))
        self.assertFalse(result["verifiedSegments"])
        result = stream.run(self.plan, STAGE)
        self.assertEqual((result["records"], result["segments"]), (3, 3))
        self.assertTrue(result["verifiedSegments"] and result["exactRestore"])
        self.assertEqual(result["projection"], "archive-only")
        self.assertNotIn("NEVER_EXECUTE", json.dumps(result))
        restored = self.dest/"source.jsonl"
        self.assertEqual(restored.read_bytes(), self.raw)
        self.assertFalse(stream.run(self.plan, STAGE)["writes"])
        self.path.rename(self.source/"retained")
        restored.rename(self.journal/"retained")
        self.assertFalse(stream.run(self.plan, REVIEW)["exactRestore"])
        self.assertTrue(stream.run(self.plan, STAGE)["exactRestore"])
        self.assertEqual(restored.read_bytes(), self.raw)
        restored.rename(self.journal/"retained2")
        a, b = [self.dest/f"part-{n:04d}.bin" for n in (1, 2)]
        one, two = a.read_bytes(), b.read_bytes()
        a.write_bytes(two)
        b.write_bytes(one)
        with self.assertRaises(ValueError):
            stream.run(self.plan, STAGE)
        self.assertFalse(restored.exists())

    def test_claude_cross_segment_identity_and_manifest(self):
        first = dict(type="user", sessionId="a", uuid="id1", message=dict(content="x"*96))
        last = dict(type="assistant", sessionId="a", uuid="id2", message=dict(content="done"))
        for bad in (dict(last, sessionId="b"), dict(last, uuid="id1")):
            self.prepare("claude", [first, bad])
            with self.assertRaises(ValueError):
                stream.run(self.plan, STAGE)
            self.assertFalse(any(self.journal.iterdir()))
        self.prepare("claude", [first, last])
        self.assertTrue(stream.run(self.plan, STAGE)["exactRestore"])
        manifest = self.dest/"stream.json"
        doc = json.loads(manifest.read_bytes())
        doc["parts"][1]["first"] = 1
        manifest.write_bytes(stream._dump(doc))
        with self.assertRaises(ValueError):
            stream.run(self.plan, REVIEW)
    def test_detached_journal_with_lost_root(self):
        self.prepare("codex", [dict(type="session_meta", payload=dict(id="demo"))])
        token = migrate.request(REVIEW, self.plan)["plan"]
        migrate.request(STAGE, self.plan, confirm=token)
        restored = self.dest/"source.jsonl"
        restored.rename(self.journal/"prior")
        self.path.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            migrate.request(STAGE, self.plan, confirm=token)
        self.source.rename(self.journal.parent/"saved")
        changed = dict(self.plan, transcriptArchive=dict(self.plan["transcriptArchive"],
                                                          root=str(self.journal.parent/"other")))
        with self.assertRaises(ValueError):
            migrate.request(REVIEW, changed)
        self.assertFalse(restored.exists())
        self.assertEqual(migrate.request(REVIEW, self.plan)["plan"], token)
        self.assertTrue(migrate.request(STAGE, self.plan, confirm=token)["exactRestore"])
        self.assertEqual(restored.read_bytes(), self.raw)
        self.assertFalse(self.source.exists())

    def test_strict_line_reader(self):
        self.prepare("codex", [dict(type="session_meta", payload=dict(id="demo"))])
        for bad in (b'{"x":0,"x":1}', b'1e9999', b'NaN', bytes([34,255,34]),
                    b'['*48 + b'0' + b']'*48):
            self.path.write_bytes(self.raw[:-1] + b',"extra":' + bad + b'}')
            self.plan["transcriptArchive"]["sha256"] = stream.sha(self.path)
            with self.assertRaises(ValueError):
                stream.run(self.plan, REVIEW)
