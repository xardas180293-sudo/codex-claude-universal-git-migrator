"""Independent local copies only. Never open a live client or invoke a configured program."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import workspace_probe


def uid():
    return str(uuid.uuid4())


class WorkspaceProbe(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.roots = [self.base/"private-one",self.base/"private-two"]
        journal = self.base/"journal"
        for folder in (*self.roots,journal):
            folder.mkdir(mode=0o700)
        self.plan = dict(schema=1,owner="test",journal=str(journal),workspaceProbe=dict(closed=True,
                      roots=[dict(root=str(folder),files=[]) for folder in self.roots]))
        self.s = uid()
        self.cwd = "/private/sample"
        self.header = dict(type="session_meta",payload=dict(id=self.s,cwd=self.cwd,cli_version="0.151.1"))
        self.ask = dict(type="response_item",payload=dict(type="message",role="user",
                        content=[dict(type="input_text",text="private-content")]))
        self.file(0,"closed.jsonl","\n".join(map(json.dumps,[self.header,self.ask])))
        self.file(1,"SKILL.md","---\nname: normal\ndescription: private\n---\nInstructions")
    def file(self,i,name,value):
        raw = value if type(value) is bytes else (value if type(value) is str else json.dumps(value)).encode()
        path = self.roots[i]/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(raw)
        spec = dict(path=name,sha256=hashlib.sha256(raw).hexdigest())
        self.plan["workspaceProbe"]["roots"][i]["files"].append(spec)
        return path
    def review(self):
        return workspace_probe.run(self.plan,"workspace-review")
    def test_select_closed_clients_database_and_skills(self):
        self.file(0,"session_index.jsonl",dict(id=self.s,thread_name="private-title"))
        db = sqlite3.connect(":memory:")
        try:
            db.execute("pragma user_version=9")
            db.execute("create table threads(id text,cwd text,rollout_path text,archived integer)")
            db.execute("insert into threads values(?,?,?,?)",(self.s,self.cwd,"private-location",0))
            db.commit()
            self.file(0,"snapshot.sqlite",db.serialize())
        finally:
            db.close()
        self.file(0,".agents/skills/normal/SKILL.md","---\nname: normal\ndescription: private\n---\nInstructions")
        self.file(0,"config.toml",'[mcp_servers.reader]\ncommand = "private-program"\n')
        claude=uid()
        self.file(1,"claude.jsonl",dict(type="user",sessionId=claude,uuid=uid(),parentUuid=None,
                 cwd=self.cwd,version="2.1.209",message=dict(role="user",content="private-content")))
        self.file(1,"sessions-index.json",dict(entries=[dict(sessionId=claude,projectPath="/changed",messageCount=7)]))
        self.file(1,"settings.json",dict(permissions={},hooks={}))
        self.file(1,"record.json",dict(sessionId=uid(),projectHash="a"*64,startTime="2026-04-04T11:02:09Z",
                  messages=[dict(id=uid(),type="user",content="private-content")]))
        self.file(1,".mcp.json",dict(mcpServers={},disabledMcpServers=["private"]))
        before = {p:p.read_bytes() for p in self.base.rglob("*") if p.is_file()}
        result = self.review()
        self.assertEqual(before,{p:p.read_bytes() for p in self.base.rglob("*") if p.is_file()})
        self.assertFalse(result["writes"] or result["approved"])
        rendered=json.dumps(result)
        for value in ("private", self.s, claude, str(self.base), "reader", "closed.jsonl", "a"*64):
            self.assertNotIn(value,rendered)
        a,b = [r["files"] for r in result["roots"]]
        self.assertEqual((a[0]["dbMatches"],a[0]["indexMatches"],a[0]["versions"]), (1,1,["0.151.1"]))
        self.assertEqual((a[2]["userVersion"],a[2]["schema"]),(9,"threads"))
        self.assertEqual((a[3]["kind"],a[3]["client"],a[4]["servers"]),("skill","codex",1))
        self.assertEqual(b[1]["versions"],["2.1.209"])
        self.assertIn("index-project-differs",b[1]["issues"])
        self.assertIn("index-message-count-differs",b[1]["issues"])
        self.assertIn("manual-trust-review",b[3]["issues"])
        self.assertEqual(b[4]["client"],"gemini")
        self.assertIn("mixed-mcp-configuration",b[5]["issues"])
        self.assertNotIn("export-review",result["roots"][1]["next"])
    def test_wal_sidecar_and_damage(self):
        source=self.base/"staging.db"
        db=sqlite3.connect(source)
        try:
            self.assertEqual(db.execute("pragma journal_mode=wal").fetchone()[0],"wal")
            db.execute("create table demo(k)")
            db.commit()
            main=source.read_bytes()
            wal=Path(str(source)+"-wal").read_bytes()
        finally:
            db.close()
        self.file(0,"detached.db",main)
        self.file(0,"detached.db-wal",wal)
        self.file(1,"copy.db",main)
        (self.roots[1]/"copy.db-wal").write_bytes(wal[:-3])
        first=self.review()
        self.assertGreater(first["roots"][0]["files"][-1]["frames"],0)
        self.assertIn("unbound-sidecar",first["roots"][1]["issues"])
        self.file(1,"copy.db-wal",wal[:-3])
        result=self.review()
        self.assertIn("incomplete-or-invalid-wal",result["roots"][1]["issues"])
        self.assertIn("obtain-consistent-snapshot",result["next"])
    def test_no_traversal_drift_alias_or_profile(self):
        options=self.plan["workspaceProbe"]
        spec=options["roots"][0]["files"][0]
        for name in ("../private.jsonl","auth.json","x/.git/config.json","sub//closed.jsonl"):
            spec["path"]=name
            with self.assertRaises(ValueError) as err:
                self.review()
            self.assertNotIn(name,str(err.exception))
        spec["path"]="closed.jsonl"
        spec["sha256"]="0"*64
        with self.assertRaises(ValueError):
            self.review()
        target=self.roots[0]/"closed.jsonl"
        target.write_bytes(b"{}")
        spec["sha256"]=hashlib.sha256(b"{}").hexdigest()
        os.link(target,self.roots[1]/"alias.jsonl")
        with self.assertRaises(ValueError):
            self.review()
        (self.roots[1]/"alias.jsonl").unlink()
        options["roots"][1]["root"]=options["roots"][0]["root"]
        with self.assertRaises(ValueError):
            self.review()
        options["roots"][1]["root"]=str(Path.home()/".claude")
        with self.assertRaises(ValueError):
            self.review()
        options["roots"][1]["root"]=str(self.roots[1])
        options["closed"]=False
        with self.assertRaises(ValueError):
            self.review()
