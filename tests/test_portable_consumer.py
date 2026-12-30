"""Independent, synthetic end-to-end checks for the installed program. No live client."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
import unittest

ROOT=Path(__file__).resolve().parents[1]
def pin(data):
    return hashlib.sha256(data).hexdigest()

class Consumer(unittest.TestCase):
    def setUp(self):
        lab=tempfile.TemporaryDirectory()
        self.addCleanup(lab.cleanup)
        self.base=Path(lab.name).resolve()
        self.entry=ROOT/'scripts/migrate.py'
        self.calls=0

    def folder(self,label=''):
        p=self.base/(label or uuid.uuid4().hex)
        p.mkdir(mode=0o700)
        return p

    def plan(self,**scope):
        return dict(schema=1,owner='offline',journal=str(self.folder()),**scope)

    def cli(self,action,plan=None,confirm=None,deny=False):
        self.calls+=1
        args=[sys.executable,'-I','-B',str(self.entry),action]
        if plan is not None:
            f=self.base/f'plan-{self.calls}.json'
            f.write_bytes(json.dumps(plan,ensure_ascii=False).encode())
            args.append(str(f))
        if confirm is not None:args.extend(['--confirm',confirm])
        result=subprocess.run(args,cwd=self.base,capture_output=True,timeout=90)
        if deny:
            self.assertEqual(result.returncode,2,result.stderr[-220:])
            return
        self.assertEqual(result.returncode,0,result.stderr[-500:])
        return json.loads(result.stdout)

    def write(self,action,plan):
        before=self.cli('review',plan)
        self.assertFalse(before['writes'])
        return self.cli(action,plan,before['plan'])

    def test_install(self):
        report=self.cli('portable')
        dest=self.base/'separate installation'
        p=self.plan(installation=dict(target=str(dest)))
        p['installation']['digest']=self.cli('review',p)['digest']
        self.cli('install-stage',p,'0'*64,deny=True)
        self.assertFalse(dest.exists())
        self.write('install-stage',p)
        self.write('install-stage',p)
        source=self.entry
        self.entry=dest/'scripts/migrate.py'
        self.assertEqual(self.cli('portable')['digest'],report['digest'])
        self.check_dialogue()
        self.entry=source
        self.write('install-rollback',p)
        self.assertFalse(dest.exists())

    def check_dialogue(self):
        root=self.folder('selected')
        (root/'.megahub-owner').write_text('offline',encoding='utf8')
        sid=str(uuid.uuid4())
        rows=[dict(type=t,uuid=str(i),parentUuid='1' if i==2 else None,
                   cwd=str(self.base),sessionId=sid,timestamp='2026-01-02T03:04:05Z',
                   message=dict(role=t,content=text))
              for i,(t,text) in enumerate([('user','Öffne die Fähre'),('assistant','Bereit')],1)]
        def add(name,data):
            (root/name).write_bytes(data)
            return dict(file=name,sha256=pin(data))
        chat=add('dialogue.jsonl',b''.join(json.dumps(r,ensure_ascii=False).encode()+b'\n' for r in rows))
        index=add('index.json',b'{"entries":[]}')
        p=self.plan(exportReview=dict(root=str(root),kind='claude',project=str(self.base),rows=chat,index=index))
        answer=self.cli('review',p)['result']
        self.assertEqual((answer['visiblePairs'],answer['index_proposal']['action']),(1,'add_entry'))
        spec=dict(path=chat['file'],sha256=chat['sha256'])
        view=self.plan(sessionIndex=dict(root=str(root),closed=True,operation='list',
                       sources=[dict(spec,format='claude',sessionId=sid)]))
        result=self.cli('review',view)
        self.assertEqual(result['items'][0]['messages'],2)
        view['sessionIndex']['presentation']='html'
        html=self.cli('review',view)['html']
        self.assertNotIn(sid,html)
        self.assertNotIn('Fähre',html)
        work=self.plan(workspaceProbe=dict(closed=True,roots=[dict(root=str(root),files=[spec])]))
        scan=self.cli('review',work)
        self.assertEqual(scan['roots'][0]['files'][0]['client'],'claude')
        (root/'dialogue.jsonl').write_bytes(b'{}\n')
        self.cli('review',p,deny=True)
        self.cli('review',work,deny=True)

    def test_profiles(self):
        sys.path.insert(0,str(ROOT/'scripts'))
        import portable_layout
        if not portable_layout.STANDALONE:
            return
        from unittest.mock import patch
        a=self.folder('syntheticA');b=self.folder('syntheticB');c=self.folder('syntheticC')
        with patch.dict(os.environ,dict(CODEX_HOME=str(a),AGY_DATA_DIR=str(b),APPDATA=str(c))):
            for dest in [a/'skills'/'demo',b/'program',c/'Claude'/'program',c/'Antigravity'/'item']:
                p=self.plan(installation=dict(target=str(dest)))
                self.cli('review',p,deny=True)
                self.cli('install-stage',p,pin(json.dumps(p,sort_keys=True,ensure_ascii=False).encode()),deny=True)
                self.assertFalse(any(Path(p['journal']).iterdir()))
                self.assertFalse(dest.exists())
                for mapping in (dict(repository=str(dest)),dict(target=str(dest)),
                                dict(worktrees={str(dest):str(self.base/'outside')}),
                                dict(gitAlternate=str(dest)),dict(configuration=dict(target=str(dest)))):
                    with self.assertRaises(ValueError):portable_layout.check_plan(mapping)

    def test_git(self):
        git=__import__('shutil').which('git')
        self.assertTrue(git,'Git executable required for this exercise')
        src=self.folder('source');dest=self.base/'restored'
        env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM='1')
        def invoke(where,*args):
            return subprocess.check_output([git,'-c','core.hooksPath='+os.devnull,'-c','commit.gpgsign=false',
              '-c','user.name=Local','-c','user.email=local@example.invalid',*args],cwd=where,env=env,stderr=subprocess.PIPE)
        invoke(src,'init','--template=','-q')
        (src/'story.txt').write_bytes('Überfahrt\n'.encode())
        invoke(src,'add','story.txt');invoke(src,'commit','-qm','Initial')
        rev=invoke(src,'rev-parse','HEAD')
        (src/'story.txt').write_bytes(b'edited\n');(src/'new.txt').write_bytes(b'untracked')
        p=self.plan(repository=str(src),target=str(dest),worktrees={})
        if os.name == 'posix' and self.cli('portable')['product']=='Universal Migration MegaHub':
            # Exercise the actual write boundary, including the coordinator lock.
            journal=Path(p['journal'])
            journal.chmod(0o777)
            digest=self.cli('review',p)['plan']
            self.cli('files',p,digest,deny=True)
            self.assertEqual(list(journal.iterdir()),[])
            self.assertFalse(dest.exists())
            journal.chmod(0o700)
        digest=self.cli('review',p)['plan']
        self.cli('files',p,digest)
        self.assertEqual(invoke(dest,'rev-parse','HEAD'),rev)
        self.assertEqual((dest/'story.txt').read_bytes(),b'edited\n')
        self.assertEqual((dest/'new.txt').read_bytes(),b'untracked')
        self.cli('check-files',p,digest)
        self.cli('rollback-files',p,digest)
        self.assertFalse(dest.exists())
        self.assertEqual((src/'new.txt').read_bytes(),b'untracked')

    def test_exchange(self):
        # The CLI runs with site packages even when discovery uses -S.
        probe = subprocess.run([sys.executable, "-I", "-B", "-c",
                                "import importlib.util,sys; sys.exit(0 if "
                                "importlib.util.find_spec('cryptography') else 42)"], timeout=30)
        if probe.returncode == 42:
            self.skipTest("Encrypted exchange requires the optional cryptography package")
        probe.check_returncode()
        store=self.folder('vault');root=self.folder('input')
        for d in (root,store):(d/'.megahub-owner').write_bytes(b'offline')
        key=self.base/'key.bin'
        with key.open('xb') as f:f.write(os.urandom(32))
        if os.name!='nt':key.chmod(0o600)
        sid,logical=[str(uuid.uuid4()) for _ in range(2)]
        stamp='2026-02-02T01:02:03.000Z'
        def event(kind,**payload):return dict(type=kind,payload=payload,timestamp=stamp)
        data=[event('session_meta',id=sid,cwd='offline',timestamp=stamp),
              event('response_item',type='message',role='user',content=[dict(type='input_text',text='Fähre')]),
              event('response_item',type='message',role='assistant',content=[dict(type='output_text',text='Ready')])]
        raw=b''.join(json.dumps(r,ensure_ascii=False).encode()+b'\n' for r in data)
        (root/'original.jsonl').write_bytes(raw)
        (root/'note.txt').write_bytes(b'bound')
        scope=dict(offline=True,store=str(store),keyFile=str(key),project='example',partition='local',approved=True)
        row=dict(path='original.jsonl',sha256=pin(raw),id=sid,logical=logical,to='codex',historyOnly=True,
                 deleted=False,archived=False,assets=[dict(path='note.txt',sha256=pin(b'bound'),kind='attachment')])
        row['from']='codex'
        source=self.plan(exchange=dict(scope,operation='package',root=str(root),sessions=[row]))
        sealed=self.write('exchange',source)
        root.rename(self.base/'source-offline')
        bound=dict(scope,packageJournal=source['journal'],receipt=sealed['receipt'],importLogical=[logical],importContext=True)
        restore=self.plan(exchange=dict(bound,operation='restore'))
        self.write('exchange',restore)
        dest=Path(restore['journal'])/'imported'/logical
        context=json.loads((dest/'context.json').read_bytes())
        self.assertEqual([(dest/x['file']).read_bytes() for x in context['members']],[raw,b'bound'])
        undo=self.plan(exchange=dict(bound,operation='rollback',importJournal=restore['journal']))
        self.assertTrue(self.write('exchange',undo)['isolated'])
        self.assertFalse(dest.exists())

if __name__=='__main__':unittest.main(verbosity=2)
