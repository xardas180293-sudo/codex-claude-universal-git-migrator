"""Exercise the private catalogue on detached synthetic exports only."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import session_index
import migrate


def uid():
    return str(uuid.uuid4())


class TestSessionIndex(unittest.TestCase):
    def save(self, name, *rows):
        path = self.root / name
        raw = b"".join((json.dumps(x, ensure_ascii=False).encode() if type(x) is dict else x)
                       + b"\n" for x in rows)
        path.write_bytes(raw)
        return dict(path=name, sha256=hashlib.sha256(raw).hexdigest())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "export"
        self.root.mkdir(mode=0o700)
        (self.root / ".megahub-owner").write_text("lab", "utf8")
        self.codex, self.claude, self.gemini = uid(), uid(), uid()
        self.head = dict(type="session_meta", payload=dict(id=self.codex, cwd="/alpha",
                         timestamp="2025-01-01T10:00:00+02:00"))
        self.ask = dict(type="response_item", timestamp="2025-01-01T08:02:00Z",
                        payload=dict(type="message", role="user", content=[
                            dict(type="input_text", text="Straße\u2028Übertrag"), dict(type="input_image", url="omit")]))
        self.a = self.save("a.jsonl", self.head, self.ask,
                           dict(type="event_msg", payload=dict(type="user_message", message="Straße\u2028Übertrag")),
                           dict(type="response_item", payload=dict(type="reasoning", content="omit")),
                           dict(type="turn_context", payload=dict(cwd="/beta", model="model-1")),
                           dict(type="event_msg", payload=dict(type="token_count",
                                info=dict(total_token_usage=dict(total_tokens=30)))),
                           dict(type="event_msg", payload=dict(type="token_count",
                                info=dict(total_token_usage=dict(total_tokens=44)))),
                           dict(type="event_msg", payload=dict(type="agent_message", message="Fertig")),
                           dict(type="response_item", payload=dict(type="function_call", name="demo",
                                call_id="a", arguments="omit")), b'{"type":')
        parent = uid()
        self.b = self.save("b.jsonl",
                           dict(type="user", sessionId=self.claude, uuid=parent, parentUuid=None, cwd="/alpha",
                                timestamp="2025-01-01T08:03:00Z", message=dict(content="Andere Straße")),
                           dict(type="assistant", sessionId=self.claude, uuid=uid(), parentUuid=parent,
                                timestamp="2025-01-01T09:00:00Z", message=dict(role="assistant", model="model-2",
                                usage=dict(input_tokens=42, output_tokens=10), content=[
                                    dict(type="text", text="Antwort"), dict(type="thinking", text="omit")])))
        self.options = dict(root=str(self.root), owner="lab", closed=True, sources=[self.a, self.b])

    def run_index(self, op="list", **kwargs):
        return session_index.run(dict(self.options, operation=op, **kwargs))

    @unittest.skipUnless(os.environ.get("MEGAHUB_TEST_TXCRIPT") == "1", "requires pinned offline txcript")
    def test_optional_ranked_search(self):
        import original_read
        import portable_layout
        with patch.object(portable_layout, "STANDALONE", True):
            opts = dict(self.options, operation="search", query="Straße", limit=10)
            normal = session_index.run(opts)
            self.assertNotIn("searchBinding", normal)
            ranked = session_index.run(dict(opts, mcpTxcript=True))
            self.assertEqual(ranked["total"], 2)
            self.assertEqual(ranked["searchBinding"]["engine"], "txcript")
            self.assertEqual(session_index.run(dict(opts, mcpTxcript=True, query="omit"))["total"], 0)
            with patch.dict(original_read.repair.BINARIES, node="0"*64):
                with self.assertRaises(ValueError):
                    session_index.run(dict(opts, mcpTxcript=True))

    def test_catalogue_and_diagnostics(self):
        absent = uid()
        idx = self.save("index.jsonl", dict(id=absent), dict(id=absent), b"[]")
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        result = self.run_index("doctor", index=idx, expectedSessionIds=[self.codex, absent])
        self.assertEqual(result["checked"], 2)
        self.assertFalse(result["writes"])
        self.assertEqual(result["diagnostics"], dict(unindexed=[self.codex], duplicateSessions=[],
                         duplicateIndexIds=[absent], indexOnly=[absent], expectedMissing=[absent], invalidIndexLines=[3]))
        a, b = result["items"]
        self.assertEqual((a["sessionId"], a["format"], a["projects"]), (self.codex, "codex", ["/alpha", "/beta"]))
        self.assertEqual(a["issues"], {"invalid-json": 1, "orphan-call": 1})
        self.assertEqual(a["usage"], {"total_tokens": 44})
        self.assertEqual(b["usage"], {"input_tokens": 42, "output_tokens": 10})
        self.assertEqual(a["first"], "2025-01-01T08:00:00.000000+00:00")
        self.assertEqual(self.run_index("current")["items"][0]["sessionId"], self.claude)
        self.assertEqual(self.run_index("roots")["items"], [{"project": "/alpha", "sessions": 2},
                                                          {"project": "/beta", "sessions": 1}])
        self.assertEqual(self.run_index("stats")["statistics"]["messages"], 4)
        self.assertEqual(self.run_index(project="/beta")["total"], 1)
        self.assertNotIn("Straße", json.dumps(result, ensure_ascii=False))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.iterdir()})

    def test_query_and_browse(self):
        result = self.run_index("search", query="STRASSE", limit=1)
        self.assertEqual((result["matched"], result["total"], result["next"]), (2, 2, 1))
        self.assertNotIn("text", result["items"][0])
        page = self.run_index("search", query="straße", offset=result["next"], includeText=True)
        self.assertIsNone(page["next"])
        self.assertEqual(page["items"][0]["text"], "Andere Straße")
        self.assertEqual(self.run_index("search", query="omit")["total"], 0)
        history = self.run_index("history", sessionId=self.codex, includeText=True)
        self.assertEqual([m["text"] for m in history["items"]], ["Straße\u2028Übertrag", "Fertig"])
        self.assertEqual([m["position"] for m in history["items"]], [2, 8])
        for op in ("preview", "summary"):
            row = self.run_index(op, format="claude", chars=3, includeText=True)["items"][0]
            self.assertEqual([e["text"] for e in row["excerpts"]], ["And", "Ant"])
            self.assertTrue(row["excerpts"][0]["truncated"])

    def test_gemini_active_snapshot(self):
        data = dict(sessionId=self.gemini, projectHash="a"*64, startTime="2025-01-01T11:15:00Z",
                    messages=[dict(id="m1", type="user", content="Hallo"),
                              dict(id="m2", type="gemini", tokens=dict(input=3, output=8),
                                   content=[dict(thought=True, text="omit"), dict(text="Welt")])])
        snap = self.save("g.json", data)
        result = self.run_index("history", sources=[snap], includeText=True)
        self.assertEqual([m["text"] for m in result["items"]], ["Hallo", "Welt"])
        self.assertEqual(result["sources"][0]["usage"]["output_tokens"], 8)
        log = self.save("g.jsonl", {"$set": data}, {"$rewindTo": "m2"})
        row = self.run_index(sources=[dict(log, format="gemini")])["items"][0]
        self.assertEqual(row["messages"], 1)
        self.assertEqual(row["edits"]["rewound"], 1)

    def test_refuse_unbound_and_unsafe(self):
        foreign = self.save("foreign.jsonl", self.head, self.ask, dict(type="user", sessionId=uid()))
        for opts in (dict(owner="other"), dict(closed=False), dict(limit=True), dict(offset=-1),
                     dict(includeText=1), dict(extra=True), dict(sources=[]), dict(sources=[foreign]),
                     dict(sources=[dict(self.a, path="../a.jsonl")]), dict(sources=[dict(self.a, sha256="0"*64)]),
                     dict(sources=[dict(self.a, sessionId=uid())]), dict(sources=[dict(self.a, format="claude")]),
                     dict(sources=[self.a, self.a]), dict(sources=[dict(self.a, path="missing.jsonl")])):
            with self.subTest(opts=tuple(opts)), self.assertRaises(ValueError):
                self.run_index(**opts)
        with patch.dict(os.environ, {"GEMINI_CLI_HOME": str(self.root)}), self.assertRaises(ValueError):
            self.run_index()
        with self.assertRaises(ValueError):
            self.run_index("search", query="  ")
        with self.assertRaises(ValueError):
            self.run_index("export")

    def test_trajectory_catalogue(self):
        first, second = uid(), uid()
        empty = self.save(first + ".trajectory.json", dict(cascadeId=first))
        data = dict(cascadeId=second, trajectoryId=uid(), agyReader=dict(parentCascadeId=first),
                    steps=[dict(type="CORTEX_STEP_TYPE_USER_INPUT", status="CORTEX_STEP_STATUS_DONE",
                                metadata=dict(createdAt="2026-01-02T09:14:00Z", source="USER"),
                                userInput=dict(userResponse="private prompt"))])
        latest = self.save(second + ".trajectory.json", data)
        result = self.run_index(sources=[empty, latest], format="antigravity")
        row = result["items"][0]
        self.assertEqual((row["sessionId"], row["parentCascadeId"], row["records"]), (second, first, 1))
        self.assertEqual(row["last"], "2026-01-02T09:14:00.000000+00:00")
        self.assertEqual(self.run_index("search", sources=[latest], query="private")["metadataOnlySources"], [0])
        self.assertNotIn("private prompt", json.dumps(result))
        with self.assertRaises(ValueError):
            self.run_index(sources=[self.save(uid() + ".trajectory.json", data)])
        with self.assertRaises(ValueError):
            self.run_index(sources=[self.save(second + ".trajectory.json", dict(data, steps=[{}]))])

    def test_registered_roots(self):
        journal = self.root.parent/"journal"
        journal.mkdir(mode=0o700)
        opts = self.options.copy()
        plan = dict(schema=1,owner=opts.pop("owner"),journal=str(journal),sessionRoots={"desk":opts})
        preview = migrate.request("review",plan)
        self.assertFalse(preview["registered"])
        receipt = migrate.request("session-register",plan,confirm=preview["plan"])
        self.assertTrue(receipt["registered"])
        file = journal/"roots/desk.json"
        value = json.loads(file.read_bytes())
        self.assertEqual(migrate.request("review",value)["total"],2)
        original = file.read_bytes()
        file.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            migrate.request("session-unregister",plan,confirm=preview["plan"])
        file.write_bytes(original)
        self.root.rename(self.root.parent/"away")
        self.assertTrue(migrate.request("session-unregister",plan,confirm=preview["plan"])["retired"])
        self.assertFalse(file.exists())

    def test_stdio(self):
        import subprocess
        journal = self.root.parent/"journal"
        journal.mkdir(mode=0o700)
        cfg = dict(self.options,limit=5,sessionId=self.codex)
        plan = dict(schema=1,owner=cfg.pop("owner"),journal=str(journal),sessionIndex=cfg)
        file = self.root.parent/"plan.json"
        file.write_bytes(json.dumps(plan).encode())
        def rpc(num,method,**params):
            row = dict(jsonrpc="2.0",method=method,params=params)
            if num is not None:
                row["id"] = num
            return json.dumps(row).encode()+b"\n"
        stream = rpc(1,"initialize")+rpc(None,"notifications/initialized")+rpc(2,"tools/list")
        for i,(name,opts) in enumerate([("list_sessions",{}),("search_sessions",dict(pattern="Straße")),
                ("read_session",dict(id=self.codex)),("read_session",dict(id=self.claude)),
                ("list_sessions",dict(includeText=True)),("list_sessions",dict(root="other"))]):
            stream += rpc(3+i,"tools/call",name=name,arguments=opts)
        result = subprocess.run([sys.executable,"-I","-B",session_index.__file__,file,
            "--stdio-plan-sha256",hashlib.sha256(file.read_bytes()).hexdigest()],input=stream,
            capture_output=True,check=True,timeout=20)
        rows = list(map(json.loads,result.stdout.splitlines()))
        self.assertEqual(len(rows[1]["result"]["tools"]),6)
        self.assertEqual([json.loads(r["result"]["content"][0]["text"])["total"] for r in rows[2:5]],[1,1,2])
        self.assertEqual([r["error"]["code"] for r in rows[5:]],[-32602]*3)
        self.assertFalse(any(journal.iterdir()))

    def test_dispatcher_and_terminal(self):
        journal = self.root.parent / "journal"
        journal.mkdir(mode=0o700)
        cfg = dict(self.options, limit=1, includeText=True)
        plan = dict(schema=1, owner=cfg.pop("owner"), journal=str(journal), sessionIndex=cfg)
        result = migrate.request("review", plan)
        self.assertEqual((result["selectedReview"], result["total"]), ("session-index", 2))
        commands = iter(["n", "h 1", "n", "p", "/Straße", "d", "l", "q"])
        output = []
        session_index.browse(plan, read=lambda _: next(commands), write=output.append)
        text = "\n".join(output)
        self.assertIn("Antwort", text)
        self.assertIn("search", text)
        self.assertIn("orphan-call", text)
        self.assertFalse(any(journal.iterdir()))

    def test_repeated_codex_turns_are_not_mirrors(self):
        # The second turn survives only in event records.
        def event(kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, **fields))

        answer = dict(type="response_item", payload=dict(type="message", role="assistant", content="OK"))
        same = self.ask["payload"]["content"][0]["text"]
        turn1, turn2 = uid(), uid()
        ref = self.save("switch.jsonl", self.head, event("task_started", turn_id=turn1), self.ask, answer,
                        event("task_complete", turn_id=turn1), event("task_started", turn_id=turn2),
                        event("user_message", message=same), event("agent_message", message="OK"),
                        event("task_complete", turn_id=turn2))
        page = self.run_index("history", sources=[ref], includeText=True)
        self.assertEqual([x["text"] for x in page["items"]], [same, "OK"] * 2)
        self.assertNotIn("_segment", str(page))
        self.assertFalse(page["sources"][0]["issues"])
        ref = self.save("broken.jsonl", self.head, event("task_started", turn_id=turn1), self.ask,
                        event("task_complete", turn_id=turn1), event("task_started", turn_id=turn2),
                        answer, event("task_complete", turn_id=turn2))
        self.assertIn("dialogue-across-turns", self.run_index("doctor",sources=[ref])["items"][0]["issues"])

    def test_claude_index_visibility_after_move(self):
        project = "F:/new/project"
        parent = uid()
        ref = self.save("moved.jsonl",
            dict(type="user", uuid=parent, parentUuid=None, sessionId=self.claude, cwd=project,
                 message=dict(role="user",content="private prompt")),
            dict(type="assistant", uuid=uid(), parentUuid=parent, sessionId=self.claude, cwd=project,
                 message=dict(role="assistant",content="private response")))
        good = dict(sessionId=self.claude, fullPath=str(self.root/ref["path"]), projectPath=project,
                    isSidechain=False, messageCount=2, firstPrompt="hidden title")
        def compare(entries, **opts):
            idx = self.save("sessions-index.json", dict(version=1,entries=entries))
            return self.run_index(sources=[ref],claudeIndex=idx,**opts)
        clean = compare([good])
        self.assertEqual(clean["items"][0]["claudeIndexIssues"], [])
        self.assertNotIn("hidden title", str(clean))
        self.assertEqual(compare([])["diagnostics"]["claude"]["unindexed"], [self.claude])
        stale = dict(good,fullPath="C:/old/file.jsonl",projectPath="C:/old/project",messageCount=True)
        review = compare([stale])
        self.assertEqual(set(review["items"][0]["claudeIndexIssues"]),
                         {"copy-path-mismatch","project-mismatch","count-mismatch"})
        other = uid()
        diagnostics = compare([good,good,dict(good,sessionId=other)])["diagnostics"]["claude"]
        self.assertEqual(diagnostics["duplicateIndexIds"], [self.claude])
        self.assertEqual(diagnostics["indexOnly"], [other])
        rendered = compare([stale],presentation="html")["html"]
        self.assertIn("Zuordnung nach dem Umzug", rendered)
        for hidden in [self.claude,"C:/old","F:/new","private prompt","hidden title"]:
            self.assertNotIn(hidden, rendered)
        side = self.save("side.jsonl",dict(type="user", uuid=uid(), parentUuid=None, sessionId=self.claude,
                         isSidechain=True,cwd=project,message=dict(role="user",content="side")))
        idx = self.save("sessions-index.json", dict(version=1,entries=[]))
        side_only = self.run_index(sources=[side],claudeIndex=idx)
        self.assertEqual(side_only["diagnostics"]["claude"]["unindexed"], [])
        self.assertEqual(side_only["items"][0]["claudeIndexIssues"], ["sidechain"])
        for entries in [[dict(good,sessionId="invalid")], [None]]:
            with self.assertRaises(ValueError):
                compare(entries)
        with self.assertRaises(ValueError):
            self.run_index(sources=[ref],claudeIndex=dict(path="sessions-index.json",sha256="0"*64))

    def test_empty_index_and_partial_mirrors(self):
        other = self.save("other.jsonl", self.head, self.ask,
                          dict(type="event_msg", payload=dict(type="user_message", message="different")))
        index = self.save("index.jsonl")
        out = self.run_index("history", index=index, sources=[other, self.a], source=0, includeText=True)
        self.assertEqual(out["diagnostics"]["unindexed"], [self.codex])
        self.assertEqual(out["diagnostics"]["duplicateSessions"], [self.codex])
        self.assertEqual([m["text"] for m in out["items"]], ["Straße\u2028Übertrag", "different"])


if __name__ == "__main__":
    unittest.main()
