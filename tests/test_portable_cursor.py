"""Exercise the selected-row handoff without a converter or a running Cursor."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import migrate
import resources
import transcript_archive as archive


@unittest.skipUnless(os.environ.get("HUB_TRANSCRIPT_ORIGINALS"), "pinned original tree required")
class CursorHandoff(unittest.TestCase):
    def test_native_archives(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = base/"closed"
        source.mkdir(mode=0o700)
        (source/resources._MARK).write_text("reader", encoding="utf8")
        gemini = dict(sessionId="g", messages=[dict(id="a", type="user", content="Start"),
                      dict(id="b", type="gemini", content="DISCARDED"), {"$rewindTo":"a"},
                      dict(id="c", type="gemini", content="Finish")])
        patch_text = "*** Begin Patch\n*** Add File: ../INERT\n+example\n*** End Patch"
        codex = [dict(type="session_meta", payload=dict(id="c")),
                 dict(type="response_item", payload=dict(type="custom_tool_call",
                      name="apply_patch", input=patch_text))]
        claude = dict(sessionId="h", type="user", message=dict(content="Hello"))
        ir = dict(ir_version="transession/v1", metadata=dict(session_id="i"),
                  events=[dict(kind="message", role="user", blocks=[dict(kind="text", text="Hello")])])
        for kind, raw in (("claude", archive._dump(claude)), ("ir", archive._dump(ir)),
                          ("gemini", archive._dump(gemini)),
                          ("codex", b"\r\n".join(map(archive._dump, codex)))):
            journal = base/kind
            journal.mkdir(mode=0o700)
            path = source/(kind+".txt")
            path.write_bytes(raw)
            cfg = dict(originalRoot=os.environ["HUB_TRANSCRIPT_ORIGINALS"], root=str(source),
                       source=kind, file=path.name, closed=True, target="native-archive",
                       sha256=archive.sha(path))
            plan = dict(schema=1, owner="reader", journal=str(journal), transcriptArchive=cfg)
            check = migrate.run(plan, "review")
            self.assertFalse(any(journal.iterdir()))
            result = migrate.run(plan, "transcript-archive-stage", check["plan"])
            folder = journal/result["folder"]
            self.assertEqual(next(folder.glob("source.*")).read_bytes(), raw)
            self.assertFalse(result["externalConversion"] or result["toolsExecuted"])
            if kind == "gemini":
                ir = json.loads((folder/"projected-ir.json").read_bytes())
                self.assertEqual([e["blocks"][0]["text"] for e in ir["events"]], ["Start", "Finish"])
            elif kind == "codex":
                self.assertEqual(result["hunks"], 1)
                self.assertIn(b"../INERT", (folder/"patches.json").read_bytes())
                self.assertFalse((journal/"INERT").exists())
            else:
                self.assertEqual(result["projection"], "archive-only")
                self.assertEqual(len(result["files"]), 1)

    def test_selected_restore(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source, copies, receiver = (base/name for name in ("source", "copies", "receiver"))
        for path in (source, copies, receiver):
            path.mkdir(mode=0o700)
        for path in (source, copies):
            (path/resources._MARK).write_text("reader", encoding="utf8")
        asset = source/"note.txt"
        asset.write_bytes(b"fixture")
        sid = str(uuid.uuid4())
        db = source/"closed.vscdb"
        header = [dict(bubbleId="a", type=1), dict(bubbleId="b", type=2)]
        rows = [("composerData:"+sid, json.dumps(dict(composerId=sid, createdAt=1700000000000,
                                                       fullConversationHeadersOnly=header))),
                ("bubbleId:"+sid+":a", json.dumps(dict(type=1, text="OFFLINE_TEXT",
                                                        attachedFiles=["inert-name"])).encode()),
                ("bubbleId:"+sid+":b", json.dumps(dict(type=2, text="ANSWER")))]
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE cursorDiskKV(key TEXT PRIMARY KEY,value BLOB)")
            conn.executemany("INSERT INTO cursorDiskKV VALUES(?,?)", [*rows, ("composerData:foreign", "other")])
        common = dict(originalRoot=os.environ["HUB_TRANSCRIPT_ORIGINALS"], closed=True)
        attachment = dict(file=asset.name, sha256=archive.sha(asset), bubbleId="a",
                          field="attachedFiles", index=0)
        cfg = dict(common, root=str(source), source="cursor", target="cursor-selected",
                   file=db.name, sha256=archive.sha(db), sessionId=sid,
                   cursorAssets=dict(attachments=[attachment]))
        plan = dict(schema=1, owner="reader", journal=str(copies), transcriptArchive=cfg)
        with patch.object(archive, "_invoke", side_effect=AssertionError("unexpected converter")):
            with self.assertRaises(ValueError):
                migrate.run(dict(plan, transcriptArchive=dict(cfg, runtime=str(asset))), "review")
            check = migrate.run(plan, "review")
            self.assertFalse(check["writes"] or check["readerPending"])
            self.assertEqual(list(copies.iterdir()), [copies/resources._MARK])
            staged = migrate.run(plan, "transcript-archive-stage", check["plan"])
        self.assertTrue(staged["cursor"]["selectionValidated"])
        self.assertFalse(staged["externalConversion"] or staged["profileWrites"])
        self.assertEqual(staged["cursor"]["selectedRecords"], 3)
        self.assertEqual(set(staged["files"]), {"cursor-selected.json", "cursor-assets.json", "projected-ir.json"})
        ir = json.loads((copies/"transcript/projected-ir.json").read_bytes())
        self.assertEqual(ir["events"][0]["blocks"][0]["text"], "OFFLINE_TEXT")
        self.assertEqual(archive.sha(db), cfg["sha256"])

        def link(name):
            return dict(file="transcript/"+name, sha256=staged["files"][name])

        selection = dict(link("cursor-selected.json"), sessionId=sid, assets=link("cursor-assets.json"))
        opts = dict(common, root=str(copies), project="Offline", sessions=[selection])
        restore = dict(schema=1, owner="reader", journal=str(receiver), cursorRestore=opts)
        opts["digest"] = migrate.run(restore, "review")["digest"]
        altered = dict(restore, cursorRestore=dict(opts, project="Swapped"))
        with self.assertRaises(ValueError):
            migrate.run(altered, "cursor-restore-stage", migrate.digest(altered))
        self.assertFalse(any(receiver.iterdir()))
        proof = migrate.run(restore, "cursor-restore-stage", migrate.digest(restore))
        self.assertEqual((proof["listed"], proof["reopened"]), (1, 1))
        self.assertFalse(proof["profileWrites"] or proof["resumed"])
        self.assertNotIn("OFFLINE_TEXT", json.dumps([staged, proof]))
        restored = receiver/proof["folder"]
        self.assertEqual((restored/"attachments/a0.bin").read_bytes(), asset.read_bytes())
        file = restored/"User/globalStorage/state.vscdb"
        with closing(sqlite3.connect(file.as_uri()+"?mode=ro&immutable=1", uri=True)) as copy:
            self.assertEqual(dict(copy.execute("SELECT key,value FROM cursorDiskKV")), dict(rows))


if __name__ == "__main__":
    unittest.main()
