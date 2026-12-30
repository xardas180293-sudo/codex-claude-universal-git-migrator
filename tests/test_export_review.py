import hashlib, json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import migrate

class ExportReview(unittest.TestCase):
    def setUp(self):
        work=tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        base=Path(work.name).resolve()
        self.root=base/'exports'
        self.root.mkdir()
        (base/'journal').mkdir()
        self.p=dict(schema=1,owner='tester',journal=str(base/'journal'))

    def file(self,name,body):
        b=(body if type(body)==str else json.dumps(body)).encode()
        (self.root/name).write_bytes(b)
        return dict(file=name,sha256=hashlib.sha256(b).hexdigest())

    def review(self,kind,**kw):
        r=migrate.request('review',dict(self.p,exportReview=dict(root=str(self.root),kind=kind,**kw)))
        self.assertEqual(r['selectedReview'],'export-review')
        self.assertFalse(r['applied'] or r['writes'])
        return r['result']

    def test_dialogue(self):
        project=str(self.root)
        def row(n,role):
            return json.dumps(dict(type=role,sessionId='same',cwd=project,uuid=str(n),parentUuid='1' if n>1 else None,
                                   message=dict(role=role,content='content-hidden')))
        opts=dict(project=project,rows=self.file('closed.jsonl',row(1,'user')+'\n'+row(2,'assistant')),
                  index=self.file('index.json',dict(entries=[dict(sessionId='same',projectPath=project,messageCount=9)])))
        r=self.review('claude',**opts)
        self.assertEqual((r['visiblePairs'],r['index_proposal']['messageCount']),(1,2))
        self.assertNotIn('content-hidden',str(r))
        self.assertEqual(self.review('claude',**dict(opts,project=project+'/else'))['status'],'blocked')
        (self.root/'closed.jsonl').write_bytes(b'{}')
        with self.assertRaises(ValueError): self.review('claude',**opts)

    def test_projection(self):
        source=self.file('source.json',dict(mcpServers={'local':dict(command='indexer',args=['--stdio']),
                                                       'other':dict(command='bash',args=['-c','ignored'])}))
        target=self.file('target.toml','[mcp_servers]\n')
        r=self.review('mcp',source=source,target=target,available=['indexer','bash'])
        self.assertEqual(list(r['proposal']['mcp_servers']),['local'])
        self.assertNotIn('ignored',repr(r))
        with self.assertRaises(ValueError):
            self.review('mcp',source=self.file('bad.json','{"mcpServers":{},"mcpServers":{}}'),target=target,available=[])

    def test_resume(self):
        before=self.file('old.json',{'s/a':'a'*64,'s/b':'b'*64})
        desired=self.file('new.json',{'s/a':'c'*64,'s/b':'d'*64})
        actual=self.file('found.json',{'s/a':'c'*64,'s/b':'b'*64})
        r=self.review('skills',before=before,desired=desired,actual=actual)
        self.assertEqual((r['state'],[x['path'] for x in r['copy_plan']]),('resume',['s/b']))
        actual['file']='../found.json'
        with self.assertRaises(ValueError): self.review('skills',before=before,desired=desired,actual=actual)

    def test_denials(self):
        from mcp_compare import compare
        from skill_reconcile import reconcile_skills
        allowed={"mcpServers":{"doc":{"command":"reader"}}}
        veto=dict(allowed,disabledMcpServers=["doc"])
        for src,dst in [(veto,{"mcp_servers":{}}),(allowed,dict(mcp_servers={},blocked=["doc"]))]:
            self.assertFalse(compare(src,dst,["reader"])["ok"])
        for name in [".git/config",".claude/settings.json","s/.env","k/.ssh/id_rsa","a/.codex/auth.json"]:
            with self.assertRaises(ValueError):reconcile_skills({},{name:"1"*64},{})
        self.assertEqual(reconcile_skills({},{".claude/skills/demo/SKILL.md":"a"*64},{})["state"],"pending")

    def test_hash_without_size(self):
        import uuid,session_index
        a,b=str(uuid.uuid4()),str(uuid.uuid4())
        rows=[dict(format="codex",sessionId=a,sha256="0"*64,bytes=20),dict(format="claude",sessionId=b)]
        for digest,expected in [("1"*64,"ledgerHashMismatch"),("0"*64,"pairPresent")]:
            raw=json.dumps({a:dict(claudeSessionId=b,sourceSha256=digest)}).encode()
            self.assertEqual(session_index._status("claudeimportfromcodex",raw,rows)["counts"],{expected:1})
