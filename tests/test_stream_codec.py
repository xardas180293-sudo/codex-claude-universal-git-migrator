"""Offline cross-client projections and recovery across interrupted checkpoints."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import claude_chain
import migrate
import stream_codec
import thread_identity
import transcript_stream as stream


class Projection(unittest.TestCase):
    def test_production_chunk_boundary_and_overlong_line(self):
        # The normal fixture uses 165-byte parts. Exercise the production
        # threshold with a multi-byte message and a tool pair spanning parts.
        with patch.object(stream, "PART", 8 << 20):
            rows = [self.rows[0], self.rows[1], self.rows[3]]
            text = "ä" * (4 << 20)
            result_row = self.rows[6]
            rows.extend([dict(result_row, payload=dict(result_row["payload"], output=text)), self.rows[7]])
            self.raw.write_bytes(b"".join(stream._dump(r)+b"\n" for r in rows))
            plan = self.plan(self.raw, "codex", "large")
            check = migrate.request("transcript-archive-review", plan)
            result = migrate.request("transcript-archive-stage", plan, confirm=check["plan"])["conversion"]
            self.assertTrue(result["verified"])
            self.assertGreaterEqual(result["segments"], 3)
            self.assertEqual((result["tools"]["calls"], result["tools"]["errors"]), (1, 1))
            self.assertEqual(stream.sha(self.base/"large"/"transcript"/"source.jsonl"), stream.sha(self.raw))
            with (self.base/"large"/result["artifact"]).open("rb") as f:
                self.assertEqual(json.loads(list(f)[2])["message"]["content"][0]["content"], text)
            self.assertFalse(migrate.request("transcript-archive-stage", plan, confirm=check["plan"])["writes"])

        # Refuse a valid JSON record over the local 32 MiB line limit.
        with self.raw.open("wb") as f:
            f.write(stream._dump(self.rows[0])+b"\n")
            f.write(stream._dump(self.rows[1])+b"\n")
            f.write(b'{"type":"turn_context","payload":{"text":"')
            for _ in range(32):
                f.write(b"x" * (1 << 20))
            f.write(b'"}}\n')
        with self.assertRaisesRegex(ValueError, "stream limit"):
            for _ in stream._lines(self.raw, stream.MAX_BYTES):
                pass
        guard = self.plan(self.raw, "codex", "overlong")
        with self.assertRaisesRegex(ValueError, "invalid or changed transcript"):
            migrate.request("transcript-archive-review", guard)
        self.assertFalse(any((self.base/"overlong").iterdir()))


    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        self.enterContext(patch.object(stream, "PART", 165))
        self.sid = str(uuid.uuid4())
        self.cwd = str(self.base/"detached")
        self.raw = self.base/"closed.jsonl"
        items = [
            dict(type="message", role="user", content=[
                dict(type="input_text", text="Karte prüfen"),
                dict(type="input_image", image_url="https://offline.invalid/map")]),
            dict(type="function_call", call_id="a", name="read_data",
                 arguments='{"flag":false,"id":2,"scale":1.0}'),
            dict(type="function_call", call_id="b", name="inspect", arguments="{}"),
            dict(type="function_call_output", call_id="b", output=[
                dict(type="input_image", image_url="data:image/png;base64,QUJD")]),
            dict(type="function_call_output", call_id="a", output="offline", is_error=True),
            dict(type="message", role="assistant", content=[dict(type="output_text", text="Erledigt")])]
        self.rows = [dict(type="session_meta", payload=dict(id=self.sid, cwd=self.cwd)),
                     *[dict(type="response_item", payload=i) for i in items]]
        self.rows.insert(2, dict(type="turn_context", payload=dict(model="offline")))
        for i, row in enumerate(self.rows):
            row["timestamp"] = f"2026-03-16T00:00:0{i}.000Z"
        self.raw.write_bytes(b"".join(stream._dump(r)+b"\n" for r in self.rows))

    def plan(self, path, source, name):
        root, j = self.base/(name+"-input"), self.base/name
        root.mkdir(mode=0o700)
        j.mkdir(mode=0o700)
        (root/".megahub-owner").write_text("reader")
        (root/path.name).write_bytes(path.read_bytes())
        cfg = dict(root=str(root), file=path.name, source=source, closed=True, target="stream",
                   convertTo="claude" if source == "codex" else "codex", sha256=stream.sha(path))
        return dict(owner="reader", schema=1, journal=str(j), transcriptArchive=cfg)

    def test_roundtrip(self):
        plan = self.plan(self.raw, "codex", "one")
        review = migrate.request("transcript-archive-review", plan)
        self.assertFalse(any((self.base/"one").iterdir()))
        self.assertFalse(review["conversion"]["verified"])
        a = migrate.request("transcript-archive-stage", plan, confirm=review["plan"])["conversion"]
        self.assertEqual(a["media"], 2)
        self.assertEqual(a["archiveOnly"], 1)
        self.assertEqual((a["tools"]["calls"], a["tools"]["errors"]), (2,1))
        self.assertGreater(a["segments"], 3)
        target = self.base/"one"/a["artifact"]
        rows = [json.loads(r) for r in target.read_bytes().splitlines()]
        self.assertEqual([r["timestamp"] for r in rows], [r["timestamp"] for r in self.rows
                                                          if r["type"] == "response_item"])
        index = dict(entries=[dict(sessionId=self.sid, projectPath=self.cwd)])
        dialogue = claude_chain.reconcile(rows, index, self.cwd)
        self.assertEqual(dialogue["status"], "ok")
        self.assertEqual({r["sessionId"] for r in rows}, {self.sid})
        second = self.plan(target, "claude", "two")
        b = migrate.request("transcript-archive-stage", second, confirm=migrate.digest(second))["conversion"]
        back = self.base/"two"/b["artifact"]
        self.assertEqual(thread_identity.load_first_session_meta(back)["payload"]["id"], self.sid)
        self.assertEqual(b["tools"], a["tools"])
        self.assertEqual(b["media"], 2)
        self.assertNotIn("read_data", json.dumps(b))
        target.write_bytes(target.read_bytes().replace(b"false", b"true", 1))
        with self.assertRaises(ValueError):
            migrate.request("transcript-archive-review", plan)

    def test_resume_torn_tail_and_refuse_changed_checkpoint(self):
        plan = self.plan(self.raw, "codex", "partial")
        token = migrate.digest(plan)
        real = stream_codec._save
        def stop(folder, path, pieces):
            if path.name == "0002.part":
                path.write_bytes(pieces[0][:17])
                raise OSError("interruption")
            real(folder, path, pieces)
        with patch.object(stream_codec, "_save", stop), self.assertRaises(OSError):
            migrate.request("transcript-archive-stage", plan, confirm=token)
        dest = self.base/"partial"/"transcript"
        self.assertFalse((dest/"target.jsonl").exists())
        part = self.base/"partial"/"stream-conversion"/"0002.part"
        prefix = part.read_bytes()
        part.write_bytes(prefix[::-1])
        with self.assertRaises(ValueError):
            migrate.request("transcript-archive-stage", plan, confirm=token)
        part.write_bytes(prefix)
        report = migrate.request("transcript-archive-stage", plan, confirm=token)["conversion"]
        self.assertTrue(report["verified"] and report["partialCheckpoint"])
        self.assertEqual(report["reusedSegments"], 2)
        self.assertEqual(part.read_bytes(), prefix)
        self.assertEqual((dest/"source.jsonl").read_bytes(), self.raw.read_bytes())
        repeat = migrate.request("transcript-archive-stage", plan, confirm=token)
        self.assertFalse(repeat["writes"])
    def test_project_and_tool_guards(self):
        rows = [dict(type="user", sessionId=self.sid, message=dict(role="user", content="one")),
                dict(type="assistant", sessionId=self.sid, cwd=self.cwd,
                     message=dict(role="assistant", content="two"))]
        self.raw.write_bytes(b"".join(stream._dump(r)+b"\n" for r in rows))
        plan = self.plan(self.raw, "claude", "later")
        result = migrate.request("transcript-archive-stage", plan, confirm=migrate.digest(plan))
        header = thread_identity.load_first_session_meta(self.base/"later"/result["conversion"]["artifact"])
        self.assertEqual(header["payload"]["cwd"], self.cwd)
        rows[0]["cwd"] = self.cwd+"-other"
        for name, source, broken in (("foreign", "claude", rows),
                                     ("unknown", "codex", self.rows),
                                     ("orphan", "codex", self.rows[:5])):
            if name == "unknown":
                broken[5]["payload"]["status"] = "unconfirmed"
            self.raw.write_bytes(b"".join(stream._dump(r)+b"\n" for r in broken))
            with self.assertRaises(ValueError):
                migrate.request("transcript-archive-review", self.plan(self.raw, source, name))
            self.assertFalse(any((self.base/name).iterdir()))

    def test_native_error_status_and_reverse_envelope(self):
        for result in ('{"metadata":{"exit_code":7}}', "Exit code: 127\nfailed", '{"timed_out":true}',
                       {"metadata": {"exit_code": 7}}, {"timed_out": True, "metadata": {"exit_code": 0}}):
            event = stream_codec._tool(dict(type="function_call_output", call_id="a", output=result))
            self.assertTrue(event["is_error"])
        for raw in ("plain failure", [dict(type="text", text="failure")]):
            event = stream_codec._tool(dict(type="tool_result", tool_use_id="a",
                                            content=raw, is_error=True))
            native = stream_codec._codex_item(event)
            self.assertEqual(stream_codec._tool(native), event)

    def test_event_mirrors_preserve_unmatched_occurrences(self):
        mirror = dict(type="event_msg", payload=dict(type="user_message", message="Karte prüfen"))
        rows = [self.rows[0], mirror, self.rows[1], mirror,
                dict(type="event_msg", payload=dict(type="agent_message", message="done"))]
        self.raw.write_bytes(b"".join(stream._dump(r)+b"\n" for r in rows))
        plan = self.plan(self.raw, "codex", "mixed")
        result = migrate.request("transcript-archive-stage", plan, confirm=migrate.digest(plan))
        report = result["conversion"]
        self.assertEqual((report["mirroredMessages"], report["records"]), (1, 3))


    def test_typed_custom_calls_and_document_roundtrip(self):
        doc = dict(type="input_file", filename="packet.pdf",
                   file_data="data:application/pdf;base64,JVBERg==")
        ref = dict(type="input_file", file_url="https://offline.invalid/never-fetch")
        original = {"flag": False, "score": 1.0, "data": [None, 42, "plain"]}
        self.rows[1]["payload"]["content"].append(doc)
        image = self.rows[1]["payload"]["content"][1]
        image["image_url"] = {"url": image["image_url"], "detail": "low"}
        self.rows[3]["payload"] = dict(type="custom_tool_call", call_id="a", name="custom",
                                       input="historical text\n--help")
        self.rows[5]["payload"]["output"].append(ref)
        self.rows[6]["payload"] = dict(type="custom_tool_call_output", call_id="a",
                                       output=original, is_error=True)
        self.raw.write_bytes(b"".join(stream._dump(r)+b"\n" for r in self.rows))
        first = self.plan(self.raw, "codex", "documents")
        result = migrate.request("transcript-archive-stage", first, confirm=migrate.digest(first))
        report = result["conversion"]
        self.assertEqual(result["toolsExecuted"], 0)
        self.assertEqual(report["attachments"]["references"], 2)
        self.assertEqual(report["attachments"]["documents"], 2)
        self.assertEqual(report["attachments"]["images"], 2)
        self.assertEqual(report["attachments"]["fetched"], 0)
        self.assertNotIn("offline.invalid", json.dumps(result))
        self.assertNotIn("historical text", json.dumps(result))
        folder = self.base/"documents"
        self.assertEqual((folder/"transcript/source.jsonl").read_bytes(), self.raw.read_bytes())
        target = folder/report["artifact"]
        second = self.plan(target, "claude", "reverse")
        back = migrate.request("transcript-archive-stage", second,
                               confirm=migrate.digest(second))["conversion"]
        self.assertEqual(back["attachments"], report["attachments"])
        self.assertEqual(back["tools"], report["tools"])
        items = [json.loads(r)["payload"] for r in (self.base/"reverse"/back["artifact"]).read_bytes().splitlines()]
        self.assertIn(self.rows[3]["payload"], items)
        out = next(i for i in items if i.get("type") == "custom_tool_call_output")
        decoded = stream_codec._tool(out)
        self.assertTrue(decoded["is_error"])
        self.assertEqual(stream._dump(decoded["output"]), stream._dump(original))
        self.assertEqual(items[2]["content"][0]["detail"], "low")
        self.assertEqual(items[3]["content"], [doc])
        self.assertTrue(any(ref in item.get("output", []) for item in items))

    def test_refuse_mutated_attachment_after_projection(self):
        rows = [dict(type="user", sessionId=self.sid, cwd=self.cwd,
                     message=dict(role="user", content=[
                         dict(type="document", source=dict(type="url", url="https://offline.invalid/x"))]))]
        self.raw.write_bytes(stream._dump(rows[0])+b"\n")
        plan = self.plan(self.raw, "claude", "drift")
        with patch.object(stream_codec, "_codex_block", return_value=dict(
                type="input_file", file_url="https://offline.invalid/y")), self.assertRaises(ValueError):
            migrate.request("transcript-archive-stage", plan, confirm=migrate.digest(plan))
        self.assertFalse((self.base/"drift/transcript/target.jsonl").exists())
        self.assertEqual((self.base/"drift/transcript/source.jsonl").read_bytes(), self.raw.read_bytes())

    def test_ambiguous_blocks_and_bad_typed_markers(self):
        for block in (dict(type="input_file", file_data="data:application/pdf;base64,!!"),
                      dict(type="input_file", file_url="a", file_data="data:text/plain;base64,QQ=="),
                      dict(type="input_image", image_url={"url":"x", "detail":"low"}, detail="high")):
            with self.assertRaises(ValueError):
                stream_codec._block(block)
        for raw in ('{"x":1,"x":2}', '"text"', 'NaN'):
            with self.assertRaises(ValueError):
                stream_codec._tool(dict(type="tool_result", tool_use_id="c", content=raw,
                                        offlineResultEncoding="json-v1"))
        for raw in (False, None, 1, 1.0, [0, False]):
            item = dict(kind="tool_result", call_id="c", output=raw, is_error=True)
            for render in (stream_codec._codex_item, stream_codec._claude_block):
                observed = stream_codec._tool(render(item))
                self.assertEqual(stream._dump(observed), stream._dump(item))

    def test_plain_text_attachment_is_reversible_and_never_resolved(self):
        for text in ("", "文書 ä\r\n--help", "  unchanged  "):
            doc = dict(type="document", title="../inert.txt",
                       source=dict(type="text", media_type="text/plain", data=text))
            projected = stream_codec._codex_block(stream_codec._block(doc), "user")
            self.assertEqual(stream_codec._block(projected), doc)
            self.assertTrue(projected["file_data"].startswith("data:text/plain;base64,"))
            projected["offlineTextEncoding"] = "unknown"
            with self.assertRaises(ValueError):
                stream_codec._block(projected)
