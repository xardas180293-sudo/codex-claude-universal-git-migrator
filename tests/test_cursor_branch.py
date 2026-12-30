"""Synthetic closed Cursor records. No client, profile, account or tool invocation."""
from contextlib import closing
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import cursor_restore as restore
import transcript_cursor as cursor

SID = str(uuid.UUID(int=42))
BINDING = dict(id="museum", uri=dict(scheme="file", path="/inert/project"))
PIN = hashlib.sha256(cursor.arc._canonical(BINDING)).hexdigest()


def populate(db):
    db.execute("CREATE TABLE cursorDiskKV(key TEXT PRIMARY KEY, value BLOB)")
    db.execute("CREATE TABLE ItemTable(key TEXT PRIMARY KEY, value BLOB)")
    headers = [dict(composerId=SID, workspaceIdentifier=BINDING),
               dict(composerId="other", workspaceIdentifier=dict(id="foreign"))]
    db.execute("INSERT INTO ItemTable VALUES(?,?)",
               ("composer.composerHeaders", json.dumps(dict(allComposers=headers))))
    items = [dict(bubbleId=k, type=t) for k,t in (("q",1),("a",2),("b",2),("c",1))]
    composer = dict(composerId=SID, createdAt=1700000000000, fullConversationHeadersOnly=items)
    rows = [("composerData:"+SID, json.dumps(composer))]
    for item, parent in zip(items, [None,"q","q","b"], strict=True):
        bid = item["bubbleId"]
        rows.append((f"bubbleId:{SID}:{bid}", json.dumps(dict(item, text="PRIVATE_"+bid,
                                                             parentBubbleId=parent)).encode()))
    db.executemany("INSERT INTO cursorDiskKV VALUES(?,?)", rows)
    db.commit()
    return rows


class Branch(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.rows = populate(self.db)

    def project(self, leaf, pin=PIN):
        with closing(sqlite3.connect(":memory:")) as memory:
            def fixture_read(client, sid, project):
                turns = []
                for key, raw in memory.execute("SELECT key,value FROM cursorDiskKV ORDER BY rowid"):
                    if key.startswith("bubbleId:"):
                        row = json.loads(raw)
                        turns.append(SimpleNamespace(role="user" if row["type"] == 1 else "assistant",
                                                     text=row["text"]))
                return SimpleNamespace(plan_content=None, turns=turns)
            api = dict(_bubble_ids_from_composer=lambda c:c["fullConversationHeadersOnly"],
                       _CAPABILITY_TOOL=99, _CAPABILITY_SKIP=set(), read_conversation=fixture_read)
            return cursor._project(self.db, memory, api, SID, leaf=leaf, workspace=pin)

    def test_branch_projection_preserves_whole_session(self):
        ir, rows, stats = self.project("c")
        self.assertEqual([e["blocks"][0]["text"] for e in ir["events"]],
                         ["PRIVATE_q","PRIVATE_b","PRIVATE_c"])
        self.assertEqual([(r["key"],restore._value(r, False)) for r in rows], self.rows)
        self.assertEqual(stats["branchLeaves"], 2)
        self.assertEqual(stats["archivedSiblingBubbles"], 1)
        self.assertTrue(stats["workspaceVerified"])
        self.assertNotIn("PRIVATE", json.dumps(stats))
        self.assertNotEqual(stats["branchSha256"], self.project("a")[2]["branchSha256"])

    def test_bubble_header_identity_on_selected_and_archived_paths(self):
        # The projection chooses q -> b -> c, but the archive also retains sibling a.
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        file = folder/"cursor-selected.json"
        api = dict(_bubble_ids_from_composer=lambda c:c["fullConversationHeadersOnly"])
        key = "composerData:" + SID
        composer = json.loads(self.rows[0][1])
        for item in composer["fullConversationHeadersOnly"]:
            item["composerId"] = SID
        self.db.execute("UPDATE cursorDiskKV SET value=? WHERE key=?", (json.dumps(composer), key))
        _, selected, _ = self.project("c")
        for idx in (1, 2):
            for value in (SID, str(uuid.UUID(int=43)), None):
                item = composer["fullConversationHeadersOnly"][idx]
                item["composerId"] = value
                raw = json.dumps(composer)
                self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
                populate(self.db)
                self.db.execute("UPDATE cursorDiskKV SET value=? WHERE key=?", (raw, key))
                selected[0]["value"] = base64.b64encode(raw.encode()).decode()
                file.write_bytes(cursor.arc._dump(dict(rows=selected)))
                ref = dict(sessionId=SID,file=file.name,sha256=cursor.sha(file))
                if value == SID:
                    self.assertTrue(self.project("c")[2]["workspaceVerified"])
                    self.assertIn(SID, restore._collect(folder,[ref],api)[1])
                else:
                    with self.assertRaisesRegex(ValueError, "foreign Cursor bubble header"):
                        self.project("c")
                    with self.assertRaisesRegex(ValueError, "foreign Cursor bubble header"):
                        restore._collect(folder,[ref],api)
                item["composerId"] = SID

    def test_require_leaf_and_exact_workspace(self):
        for leaf,pin in [(None,PIN), ("q",PIN), ("missing",PIN), ("a","0"*64)]:
            with self.subTest(leaf=leaf), self.assertRaises(ValueError):
                self.project(leaf, pin)
        with closing(sqlite3.connect(":memory:")) as db:
            populate(db)
            db.execute("UPDATE ItemTable SET value=?", (json.dumps(dict(allComposers=[
                dict(composerId=SID,workspaceIdentifier=BINDING)]*2)),))
            with self.assertRaises(ValueError):
                cursor._workspace(db,SID,PIN)

    def test_incomplete_or_contradictory_graph(self):
        items = [dict(bubbleId=k) for k in "abc"]
        for parents in [(None,"b","b"), (None,"x","b"), (None,None,"b"), ("c","a","b")]:
            bubbles = {k:dict(parentBubbleId=p) for k,p in zip("abc",parents)}
            with self.assertRaises(ValueError):
                cursor._branch(items,bubbles,archive=True)
        bubbles = {"a":{}, "b":dict(parentBubbleId="a"), "c":dict(parentBubbleId="a")}
        self.assertEqual(cursor._branch(items,bubbles,archive=True)[1]["branchLeaves"],2)
        items[2]["parentBubbleId"]="b"
        with self.assertRaises(ValueError):
            cursor._branch(items,bubbles,"c")

    def test_receiver_project_index_and_attachment_drift(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        project, workspace, media = (base/name for name in ("Museum","workspace","media"))
        for folder in (project, workspace, media):
            folder.mkdir()
        raw = b"synthetic attachment"
        attachments = {(SID,"q","attachedFiles",0):raw}
        mapping = [dict(sessionId=SID,bubbleId="q",field="attachedFiles",index=0,
                        file="a0.bin",sha256=restore._digest(raw))]
        files = {workspace/"workspace.json":cursor.arc._dump(dict(folder=project.as_uri())),
                 media/"references.json":cursor.arc._dump(mapping), media/"a0.bin":raw}
        for path, data in files.items():
            path.write_bytes(data)
        restore._verify_receiver(workspace,project,media,attachments,mapping)
        for path, data in files.items():
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                path.write_bytes(b"X"+data[1:])
                restore._verify_receiver(workspace,project,media,attachments,mapping)
            path.write_bytes(data)

    @unittest.skipUnless(os.getenv("HUB_TRANSCRIPT_ORIGINALS"), "pinned original tree required")
    def test_original_closed_selection_and_receiver(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        source, copies, receiver = [base/name for name in ("source","copies","receiver")]
        for path in (source,copies,receiver):
            path.mkdir(mode=0o700)
        for path in (source,copies):
            (path/".megahub-owner").write_text("reader")
        db = source/"copy.vscdb"
        with closing(sqlite3.connect(db)) as conn:
            rows = populate(conn)
        common = dict(originalRoot=os.environ["HUB_TRANSCRIPT_ORIGINALS"], closed=True)
        cfg = dict(common,root=str(source),file=db.name,sha256=cursor.sha(db),source="cursor",
                   sessionId=SID,target="cursor-selected",cursorLeaf="c",cursorWorkspaceSha256=PIN)
        plan = dict(schema=1,owner="reader",journal=str(copies),transcriptArchive=cfg)
        check = cursor.run(plan,"transcript-archive-review")
        self.assertFalse(check["writes"])
        staged = cursor.run(plan,"transcript-archive-stage")
        self.assertEqual(staged["projectionScope"],"selected-branch")
        self.assertNotIn("PRIVATE_a",(copies/"transcript/projected-ir.json").read_text())
        ref = dict(file="transcript/cursor-selected.json",sessionId=SID,
                   sha256=staged["files"]["cursor-selected.json"])
        opts = dict(common,root=str(copies),project="Museum",sessions=[ref])
        restore_plan = dict(schema=1,owner="reader",journal=str(receiver),cursorRestore=opts)
        opts["digest"] = restore.run(restore_plan,"cursor-restore-review")["digest"]
        result = restore.run(restore_plan,"cursor-restore-stage")
        self.assertEqual(result["branchedSessions"],1)
        self.assertTrue(result["projectBindingVerified"])
        self.assertFalse(result["clientRestartVerified"] or result["liveContinuationVerified"])
        path = receiver/result["folder"]/"User/globalStorage/state.vscdb"
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)) as conn:
            self.assertEqual(dict(conn.execute("SELECT key,value FROM cursorDiskKV")),dict(rows))


if __name__ == "__main__":
    unittest.main()
