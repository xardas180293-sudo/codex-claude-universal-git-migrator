"""Non-live checkpoints. Exact bytes in encrypted storage, projections in new, private profiles."""
import portable_layout as layout
import hub_install
import secure_io
import tempfile
import base64, contextlib, datetime, gzip, hashlib, hmac, json, os, re, secrets, shutil, subprocess, uuid
from pathlib import Path
import doctor, native, providers, sessions, transfer
from native import clean, identity, require, sha

READ=('continuity-review','desktop-review','adapters')
WRITE=('checkpoint','convert','restore-checkpoint','quarantine','verify-checkpoint','isolate-incomplete')
ROOT=Path(__file__).resolve().parent
def encode(data):
    return json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def digest(data):
    return hashlib.sha256(data).hexdigest()
def obj(pairs):
    out={}
    for k,v in pairs:
        require(k not in out,'duplicate field')
        out[k]=v
    return out
def unpack(data):
    return json.loads(data,object_pairs_hook=obj)
def own(path,owner):
    loc=clean(path)
    require(loc.parent!=loc and loc.is_dir() and not loc.is_relative_to(Path.home()/'.codex') and
            not loc.is_relative_to(Path.home()/'.claude'),'dedicated non-live folder required')
    marker=clean(loc/'.megahub-owner')
    require(marker.read_text('utf8').strip()==owner and marker.stat().st_nlink==1,'wrong owner')
    return loc
def reg(opts):
    if layout.STANDALONE:
        # A reviewed plan cannot appoint its own interpreter or change the trusted pins.
        node=os.environ.get('MEGAHUB_NODE')
        pin=os.environ.get('MEGAHUB_NODE_SHA256')
        require(node and pin and re.fullmatch('[a-f0-9]{64}',pin),
                'configure MEGAHUB_NODE and MEGAHUB_NODE_SHA256 for offline codecs')
        require(opts.get('node',node)==node and opts.get('nodeSha256',pin)==pin and
                Path(opts.get('runtime',layout.RUNTIME))==layout.RUNTIME,'codec binding differs from host')
        opts=dict(opts,node=node,nodeSha256=pin)
    d=clean(opts.get('runtime',layout.RUNTIME))
    for group in providers.FILES.values():
        for rel,pin in group.items():
            require(sha(d/rel)==pin,'local converter version drift')
    exe=clean(opts['node'])
    require(exe.name.lower() in ('node','node.exe') and sha(exe)==opts['nodeSha256'],'node changed')
    return d,exe
def adapter(opts,action,**kw):
    d,exe=reg(opts)
    script=clean(ROOT/'adapter.mjs')
    allow=[script,d/'node_modules/txcript',d/'pass-the-thread']
    if layout.STANDALONE:
        require(action in ('registry','parse','project','threadpass','source-audit')
                and not {'home','workspace'} & kw.keys(), 'offline codecs only')
        if action=='threadpass':
            from transcript_tools import _installed
            require(kw.get('tools')==str(d/'transcript28') and kw.get('renderer')=='threadpass',
                    'unexpected threadpass runtime')
            _installed('threadpass', d/'transcript28')
        if action=='source-audit':
            require(kw.get('host') in ('codex','claude_code') and sha(kw['file'])==kw['pin'],
                    'unbound source audit')
        allow=[script,*(d/rel for group in providers.FILES.values() for rel in group)]
    if action=='threadpass':allow.append(clean(d/'transcript28/pass-the-thread'))
    env={k:os.environ[k] for k in ('SystemRoot','WINDIR') if k in os.environ}
    if action=='source-audit':
        from transcript_tools import AUDIT,_installed
        for key in AUDIT:
            if key=='prefix' and kw['host']!='codex':continue
            allow.append(_installed(key,d/'transcript28')[0])
        env.update(HOME=str(d),USERPROFILE=str(d),CODEX_HOME=str(d/'no-profile'))
    for k in ('file','home','workspace'):
        if k in kw:allow.append(clean(kw[k]))
    if layout.STANDALONE:
        require(all('*' not in str(path) and ',' not in str(path) for path in allow),
                'ambiguous codec permission path')
    proc=subprocess.run([exe,'--permission',*['--allow-fs-read='+str(p) for p in allow],script],
        env=env,cwd=d,
        input=encode(dict(kw,runtime=str(d),action=action)),capture_output=True,timeout=120)
    require(proc.returncode==0,'converter refused input or permission')
    return unpack(proc.stdout)
def inventory(root):
    for folder,dirs,files in os.walk(root,followlinks=False):
        for name in dirs+files:
            path=clean(Path(folder)/name)
            require(not path.is_symlink() and (path.is_dir() or path.is_file() and path.stat().st_nlink==1),'indirect input')
def safe_relative(rel):
    require(isinstance(rel,str) and Path(rel).as_posix()==rel and not Path(rel).is_absolute() and not any(
        p in ('.','..') or ':' in p or p.endswith((' ','.')) or re.fullmatch(r'(?i)(?:auth\.json|\.claude\.json|\.npmrc|\.netrc|\.ssh|\.aws|\.gnupg|Cookies|Login Data|Local State|.*(?:api[_-]?key|token|creds|credentials|secrets)(?:\..*)?|credentials?\.json|\.credentials.*|host-creds-.*|ccd-session-secrets|\.env(?:\..*)?|\.git|id_rsa|.*\.(?:pem|pfx|key))',p)
        for p in Path(rel).parts),'credential or noncanonical input')
def selected(root,row):
    rel=row['path']
    safe_relative(rel)
    f=clean(sessions.under(root,rel))
    require(f.is_file() and f.stat().st_nlink==1 and sha(f)==row['sha256'],'input changed or linked')
    return f
def newfile(p,raw):
    p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    require(p.resolve()==p,'unsafe output')
    with open(p, 'xb', opener=secure_io.private_opener) as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())

class Vault:
    """One external 256 bit key per private owner. Object names reveal no raw hashes."""
    def __init__(self,plan):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        cfg=plan['continuity']
        self.root=own(cfg['store'],plan['owner'])
        path=clean(cfg['keyFile'])
        for d in (self.root,Path(plan['journal']),Path(cfg.get('root',plan['journal']))):
            require(not path.is_relative_to(d),'keep key separate')
        key=secure_io.read_bytes(path, 32, private=True)
        require(len(key)==32,'use an independent random 32-byte key')
        self.box=AESGCM(key)
        self.mac=hmac.digest(key,b'continuity/storage/v1','sha256')
    def key(self,data):
        return hmac.digest(self.mac,data,'sha256').hex()
    def read(self,token):
        require(bool(re.fullmatch('[a-f0-9]{64}',token)),'invalid object reference')
        raw=clean(self.root/token).read_bytes()
        data=gzip.decompress(self.box.decrypt(raw[:12],raw[12:],token.encode()))
        require(self.key(data)==token,'wrong object')
        return data
    def put(self,data):
        token=self.key(data)
        path=self.root/token
        if not path.exists():
            nonce=secrets.token_bytes(12)
            body=nonce+self.box.encrypt(nonce,gzip.compress(data,mtime=0),token.encode())
            tmp=path.with_name(uuid.uuid4().hex+'.part')
            newfile(tmp,body)
            try:
                try:os.link(tmp,path)
                except FileExistsError:pass
            finally:tmp.unlink(missing_ok=True)
        require(self.read(token)==data,'restore comparison failed')
        return token
    def archive(self,file):
        blocks=[]
        with clean(file).open('rb') as stream:
            for chunk in iter(lambda:stream.read(2**20),b''):
                blocks.append(self.put(chunk))
        return blocks
    def restore(self,entry,path=None):
        checksum=hashlib.sha256()
        with contextlib.ExitStack() as stack:
            if path:
                path.parent.mkdir(mode=0o700,exist_ok=True,parents=True)
                require(path.resolve()==path,'indirect recovery path')
                out=stack.enter_context(path.open('xb'))
                if os.name!='nt':os.chmod(path,0o600)
            for block in entry['blocks']:
                raw=self.read(block)
                checksum.update(raw)
                if path:out.write(raw)
            if path:
                out.flush()
                os.fsync(out.fileno())
        require(checksum.hexdigest()==entry['sha256'] and (not path or sha(path)==entry['sha256']),'failed recovery')

def lines(data):
    return b''.join(encode(r)+b'\n' for r in data)
def messages(common):
    # Only ordinary historical dialogue enters the other client. Tools and permissions stay inert.
    result=[]
    for msg in common['messages']:
        if msg['role'] not in ('user','assistant'):continue
        content=[{'type':'text','text':p['text']} for p in msg['content'] if p.get('type')=='text' and isinstance(p.get('text'),str) and p['text'].strip()]
        if content:result.append(dict(role=msg['role'],content=content,**({'timestamp':msg['timestamp']} if msg.get('timestamp') else {})))
    return result
def fingerprints(msgs):
    return [digest(encode([v['role'],[p['text'] for p in v['content']]])) for v in msgs]
def inspect_source(opts,row,src,*,expected=None):
    host=row['from']
    native_id=row['id']
    canonical=[]
    if host in ('claude_code','codex'):
        identity(native_id)
        seen=set()
        with src.open('rb')as f:
            for raw in f:
                if not raw.strip():continue
                obj=unpack(raw)
                require(type(obj)==dict,'non-record')
                if host=='claude_code':
                    k=obj.get('sessionId')
                    if k:seen.add(k)
                elif obj.get('type')=='session_meta':
                    seen.add(obj['payload']['id'])
                elif obj.get('type')=='event_msg' and obj['payload'].get('type')=='item_completed':
                    event=obj['payload']['item']
                    if event.get('type') in ('UserMessage','AgentMessage'):
                        parts=[dict(type='text',text=p['text']) for p in event['content'] if p.get('type','').lower()=='text']
                        if parts:canonical.append(dict(timestamp=obj['timestamp'],role='user' if event['type']=='UserMessage' else 'assistant',content=parts))
        require(seen=={native_id},'wrong or mixed session')
    data=adapter(opts,'parse',file=str(src),id=native_id,cwd=opts['cwd'],**{'from':host})
    require(data['common']['meta'].get('id') in (None,native_id),'IR identity mismatch')
    require(data.get('identity',native_id)==native_id,'envelope mismatch')
    if canonical:
        # The client may persist the same messages both as responses and completed items.
        observed=fingerprints(messages(data['common']))
        truth=fingerprints(canonical)
        if not observed:
            data['common']['messages']=canonical
        elif observed!=truth:
            def contained(a,b):
                stream=iter(b)
                return all(k in stream for k in a)
            if contained(observed,truth):data['common']['messages']=canonical
            elif expected is not None and observed==expected and contained(truth,expected):
                # thread/inject_items appends context, without fabricating a model turn.
                pass
            else:raise ValueError('ambiguous canonical history, keep the full archive')
    return data
def workspace_env(base):
    user=base/'private'
    for f in [user/'.codex',user/'.claude',user/'data',user/'tmp']:
        f.mkdir(mode=0o700,parents=True,exist_ok=True)
        clean(f)
    env={k:os.environ[k]for k in ('SystemRoot','WINDIR','PATHEXT','COMSPEC')if k in os.environ}
    env.update(HOME=str(user),USERPROFILE=str(user),CODEX_HOME=str(user/'.codex'),CLAUDE_CONFIG_DIR=str(user/'.claude'),
        TEMP=str(user/'tmp'),TMP=str(user/'tmp'),APPDATA=str(user/'data'),LOCALAPPDATA=str(user/'data'),
        DISABLE_TELEMETRY='1',NO_PROXY='localhost,127.0.0.1',HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1')
    return env
def claude_file(base,cwd,key):
    return base/'private/.claude/projects'/re.sub(r'[^a-zA-Z0-9]','-',str(cwd))/(identity(key)+'.jsonl')
def rollout(base,key):
    return base/'private/.codex/sessions/2000/01/01'/('rollout-2000-01-01T00-00-00-'+identity(key)+'.jsonl')
def import_codex(cfg,base,cwd,source):
    exe=native.launcher(cfg['codex'],cfg['codexSha256'])
    env=workspace_env(base)
    home=Path(env['CODEX_HOME'])
    label=cfg.get('offlineProvider')
    if label:
        require(re.fullmatch('[a-z0-9_-]+',label) and label!='openai','invalid local profile label')
        newfile(home/'config.toml',f'model_provider="{label}"\n[model_providers.{label}]\nname="Offline"\nbase_url="http://127.0.0.1:1/v1"\nwire_api="responses"\n'.encode())
    with native.server(exe,home,cwd,isolated_env=env)as api:
        found=api.call('externalAgentConfig/detect',includeHome=True,cwds=[str(cwd)],
                       maxSessions=1,maxSessionAgeDays=36500,migrationSource='claude')
        group,=[x for x in found['items'] if x['itemType']=='SESSIONS']
        session,=group['details']['sessions']
        require(native.norm(session['path'])==source and native.norm(session['cwd'])==cwd,'import selection drift')
        job=api.call('externalAgentConfig/import',migrationItems=[group],migrationSource='claude')
        while True:
            msg=api.imports.get(timeout=60)
            if msg['params'].get('importId')==job['importId'] and msg['method']=='externalAgentConfig/import/completed':
                break
        result,=msg['params']['itemTypeResults']
        require(not result['failures'] and result['itemType']=='SESSIONS','partial native import')
        ok,=result['successes']
        require(native.norm(ok['source'])==source,'unexpected native source')
        key=identity(ok['target'])
    file,=(home/'sessions').glob('**/*'+key+'.jsonl')
    with native.server(exe,home,cwd,isolated_env=env)as api:
        readback=api.read(key)
        require(native.norm(readback['path'])==file and native.norm(readback['cwd'])==cwd,'import not persistent')
    return key,file

def copy_pages(cfg,row,source,base,key):
    from reindex import _verify_pages, _HISTORY, _TURNS
    sides=[s for s in row.get('assets',[]) if s.get('kind')=='codex-page']
    if not sides:return
    turns,items=[],{}
    with source.open('rb') as f:
        for i,line in enumerate(f):
            v=unpack(line)
            if v.get('type')=='event_msg':
                event=v['payload']
                if event['type']=='task_started':turns.append(event['turn_id'])
                if event['type']=='item_completed':items[i]=event['item']['id']
    seen=set()
    for entry in sides:
        src=selected(Path(cfg['root']),entry)
        require(src.name in (_HISTORY,_TURNS) and src.name not in seen and not any(
                os.path.lexists(str(src)+s) for s in ('-wal','-shm','-journal')),'unsealed history')
        _verify_pages(src,key,source.stat().st_size,turns,items)
        sessions.copy_verified(src,base/'private/.codex'/src.name,entry['sha256'])
        seen.add(src.name)
    require(_HISTORY in seen,'missing projection')

def extension(cfg,base,cwd,row,previous,original,extra):
    key=previous['sourceId']
    if row['to']=='claude_code':
        target=claude_file(base,cwd,key)
        raw=original.read_bytes()
        parent=next(r['uuid'] for r in reversed([unpack(l) for l in raw.splitlines() if l.strip()])
                    if r.get('type')in ('user','assistant') and r.get('uuid'))
        suffix=claude_render(cfg,cwd,key,extra,parent) if extra else b''
        newfile(target,raw+(b'\n' if not raw.endswith(b'\n') else b'')+suffix)
    else:
        target=rollout(base,key)
        sessions.copy_verified(original,target,previous['sourcePin'])
        copy_pages(cfg,row,original,base,key)
        if extra:
            env=workspace_env(base)
            exe=native.launcher(cfg['codex'],cfg['codexSha256'])
            label=cfg.get('offlineProvider')
            if label:
                require(re.fullmatch('[a-z0-9_-]+',label) and label!='openai','invalid local profile label')
                newfile(Path(env['CODEX_HOME'])/'config.toml',
                        f'[model_providers.{label}]\nname="Offline"\nbase_url="http://127.0.0.1:1/v1"\nwire_api="responses"\n'.encode())
            with native.server(exe,Path(env['CODEX_HOME']),cwd,isolated_env=env) as rpc:
                readback=rpc.read(key)
                require(native.norm(readback['path'])==target and native.norm(readback['cwd'])==cwd,'origin mismatch')
                rpc.call('thread/resume',threadId=key,cwd=str(cwd),runtimeWorkspaceRoots=[str(cwd)],excludeTurns=True)
                items=[dict(type='message',role=m['role'],content=[dict(type='input_text' if m['role']=='user' else 'output_text',
                         text=p['text']) for p in m['content']])for m in extra]
                rpc.call('thread/inject_items',threadId=key,items=items)
                rpc.call('thread/unsubscribe',threadId=key)
    return key,target
def claude_render(cfg,cwd,key,msgs,parent=None):
    raw=adapter(cfg,'project',common=dict(meta=dict(id=key,cwd=str(cwd),timestamp=msgs[0]['timestamp']),messages=msgs),to='claude_code')
    # U+2028 and U+0085 can occur inside JSON strings. Only LF separates records.
    records=[unpack(line) for line in raw.split('\n') if line.strip()]
    require(len(records)==len(msgs) and records,'loss of messages')
    for record in records:
        require(record['type'] in ('user','assistant') and record['sessionId']==key,'unexpected converter record')
        record.update(parentUuid=parent,cwd=str(cwd),isSidechain=False,userType='external')
        parent=identity(record['uuid'])
    return lines(records)
def native_assets(cfg,base,cwd,row,file):
    """Resolve only declared relatives. No discovery, flattening, or activation of child tasks."""
    assets=[]
    branches=[file]
    parent=identity(row['id'])
    for item in row.get('assets',[]):
        kind=item.get('kind')
        if kind not in ('codex-branch','codex-attachment','claude-subagent'):continue
        src=selected(Path(cfg['root']),item)
        if kind=='codex-branch':
            require(row['from']=='codex','branch belongs to another client')
            key=identity(item['id'])
            with src.open('rb') as stream:
                record=unpack(stream.readline())
                require(record['type']=='session_meta' and record['payload']['id']==key and key!=parent,
                        'branch identity mismatch')
                require(not any(unpack(line).get('type')=='session_meta' for line in stream if line.strip()),
                        'mixed branch histories')
            dst=rollout(base,key)
            branches.append(dst)
        elif kind=='codex-attachment':
            require(row['from']=='codex','attachment belongs to another client')
            rel=item['member']
            safe_relative(rel)
            require(isinstance(rel,str) and Path(rel).as_posix()==rel and Path(rel).name==src.name,
                    'attachment name mismatch')
            dst=sessions.under(base/'private/.codex/attachments'/parent,rel)
        else:
            require(row['from']=='claude_code' and re.fullmatch(r'agent-[A-Za-z0-9_-]+\.jsonl',src.name),
                    'unexpected subagent file')
            with src.open('rb') as stream:
                rows=[unpack(line) for line in stream if line.strip()]
                require(rows and all(r.get('sessionId')==parent and r.get('isSidechain') is True for r in rows),
                        'ambiguous Claude subagent owner')
            dst=file.parent/parent/'subagents'/src.name
        sessions.copy_verified(src,dst,item['sha256'])
        assets.append(dict(kind=kind,relative=dst.relative_to(base).as_posix(),sha256=item['sha256']))
    return assets,branches


def project(cfg,base,src,row,parsed,vault,origin):
    base.mkdir(mode=0o700)
    cwd=clean(cfg['cwd'])
    before=row['from']
    after=row['to']
    msgs=messages(parsed['common'])
    fp=fingerprints(msgs)
    require(fp,'no ordinary dialogue to continue')
    require(row.get('historyOnly') is True and not row.get('activateGoals'),'no implicit execution or goal transfer')
    require(row.get('archived') is False and row.get('deleted') is False,'archived, deleted or unknown state')
    previous=None
    evidence={}
    copied=[]
    if 'renderer' in row:
        from transcript_tools import render
        key,file,evidence=render(cfg,base,cwd,src,row,msgs)
        route=row['renderer']
        delta=msgs
    elif row.get('previous'):
        require({before,after}=={'codex','claude_code'},'return delta requires a verified native pair')
        prior=unpack(vault.read(row['previous']))
        require(prior['owner']==cfg['owner'] and prior['project']==cfg['project'] and prior['partition']==cfg['partition'],'identity scope changed')
        previous,=[x for x in prior['sessions'] if x['logical']==row['logical']]
        require(previous['targetId']==row['id'] and previous['to']==before and previous['from']==after,'wrong predecessor')
        require(previous['cwd']==str(cwd),'project moved since previous checkpoint')
        cursor=previous['messages']
        require(fp[:len(cursor)]==cursor and previous['nativeSize']<=src.stat().st_size,'divergent target history')
        with src.open('rb') as f:require(digest(f.read(previous['nativeSize']))==previous['nativePin'],'target rewritten')
        require(origin and sha(origin)==previous['sourcePin'],'original side changed')
        delta=msgs[len(cursor):]
        key,file=extension(cfg,base,cwd,row,previous,origin,delta)
        route='delta'
    elif before==after:
        require(before in ('codex','claude_code'),'unsupported same-system destination')
        key=row['id']
        file=claude_file(base,cwd,key) if after=='claude_code' else rollout(base,key)
        require(native.norm(parsed['common']['meta'].get('cwd',''))==cwd,'use same-ID worktree migration for a different root')
        sessions.copy_verified(src,file,row['sha256'])
        copied,branches=native_assets(cfg,base,cwd,row,file)
        if len(branches)>1:
            from transcript_tools import check_branches
            evidence['branchCheck']=check_branches(cfg,base,cwd,row,branches)
        if after=='codex':copy_pages(cfg,row,src,base,key)
        route='same-id-copy'
        delta=msgs
    elif after=='codex':
        bridge=row['id'] if before=='claude_code' else str(uuid.uuid5(uuid.UUID(row['logical']),'bridge'))
        inbound=claude_file(base,cwd,identity(bridge))
        newfile(inbound,claude_render(cfg,cwd,bridge,msgs))
        key,file=import_codex(cfg,base,cwd,inbound)
        route='native-session-import' if before=='claude_code' else 'semantic-via-claude'
        delta=msgs
    else:
        key=str(uuid.uuid5(uuid.UUID(row['logical']),after))
        require(key!=row['id'],'cross-provider id collision')
        if after=='claude_code':
            file=claude_file(base,cwd,key)
            newfile(file,claude_render(cfg,cwd,key,msgs))
        else:
            require(after in adapter(cfg,'registry') and after not in ('codex','grok_bot'),'unsupported writer')
            file=base/'converted.txt'
            body=adapter(cfg,'project',common=dict(meta=dict(id=key,cwd=str(cwd),timestamp=msgs[0]['timestamp']),messages=msgs),to=after)
            newfile(file,body.encode())
            key=adapter(cfg,'parse',file=str(file),id=key,cwd=str(cwd),**{'from':after})['common']['meta']['id']
            require(isinstance(key,str) and key and key!=row['id'],'missing or reused provider id')
        route='semantic'
        delta=msgs
    back=inspect_source(cfg,{'id':key,'from':after},file,expected=fp if route=='delta' else None)
    require(fingerprints(messages(back['common']))==fp,'post-conversion ordered content mismatch')
    return dict(logical=row['logical'],sourceId=row['id'],sourcePin=row['sha256'],targetId=key,
                nativePin=sha(file),nativeSize=file.stat().st_size,relative=file.relative_to(base).as_posix(),cwd=str(cwd),
                messages=fp,delta=len(delta),route=route,to=after,previous=row.get('previous'),
                sourceEvents=parsed.get('events'),targetEvents=back.get('events'),original=evidence,assets=copied,
                **{'from':before})


def checked(vault,cfg,receipt):
    manifest=unpack(vault.read(receipt))
    require(all(manifest[k]==cfg[k] for k in ('owner','project','partition')),'wrong scope')
    for item in manifest['files']:vault.restore(item)
    return manifest

def prepare(plan,action,cfg,root,j,vault,rows,files,scope,*,inline=None):
    token=digest(encode(plan))
    final=j/'delivery'
    stage=final  # Native indices use absolute paths. Publish only by the atomic receipt below.
    convert=action=='convert'
    output=[]
    refs=[]
    for item in files.values():
        if inline and item['path'] in inline:
            raw=inline[item['path']]
            blocks=[vault.put(raw[i:i+2**20]) for i in range(0,len(raw),2**20)]
        else:
            blocks=vault.archive(selected(root,item))
        entry=dict(path=item['path'],sha256=item['sha256'],blocks=blocks)
        vault.restore(entry)
        refs.append(entry)
    draft={**scope,'root':str(root),'plan':token,'files':refs,'inventory':rows,'sessions':[]}
    checkpoint=vault.put(encode(draft))
    link=j/'checkpoint.json'
    if not os.path.lexists(link):
        # A torn reference must not reserve the final name and prevent retry.
        # Keep the private, unverified part separate after an interruption.
        part=j/('checkpoint-'+uuid.uuid4().hex+'.part')
        newfile(part,encode(dict(checkpoint=checkpoint)))
        hub_install._move(part,link)
    require(unpack(clean(link).read_bytes())['checkpoint']==checkpoint,'checkpoint drift')
    if not convert:return dict(receipt=checkpoint,files=len(refs))
    claims=[]
    for row in rows:
        turn=[scope,row['from'],row['id'],row['to'],row.get('previous')]
        claims.append(vault.root/('claim-'+vault.key(encode(turn))))
    if (final/'receipt.json').exists():
        clean(final)
        manifest=checked(vault,cfg,unpack(clean(final/'receipt.json').read_bytes())['receipt'])
        require(manifest['plan']==token,'wrong delivery')
        for s in manifest['sessions']:
            require(sha(sessions.under(final/s['logical'],s['relative']))==s['nativePin'],'consumed delivery')
            for item in s.get('assets',[]):
                require(sha(sessions.under(final/s['logical'],item['relative']))==item['sha256'],'asset drift')
    else:
        require(not stage.exists(),'isolated partial transaction, inspect before retry')
        for f in claims:
            if f.exists():require(clean(f).read_bytes()==vault.key(token.encode()).encode(),'already imported on another plan')
        stage.mkdir(mode=0o700)
        manifest=dict(draft,files=list(refs),checkpoint=checkpoint)
        for row in rows:
            src=selected(root,row)
            origin=selected(root,row['origin']) if row.get('origin') else None
            data=inspect_source(cfg,row,src)
            result=project(cfg,stage/row['logical'],src,row,data,vault,origin)
            dst=stage/row['logical']/result['relative']
            path='projections/'+row['logical']+'/'+result['relative']
            require(not any(x['path'].casefold()==path.casefold() for x in refs),'reserved projection path')
            manifest['files'].append(dict(path=path,sha256=result['nativePin'],blocks=vault.archive(dst)))
            for item in result['assets']:
                asset=sessions.under(stage/row['logical'],item['relative'])
                rel='projections/'+row['logical']+'/'+item['relative']
                require(not any(x['path'].casefold()==rel.casefold() for x in manifest['files']),'asset name collision')
                manifest['files'].append(dict(path=rel,sha256=item['sha256'],blocks=vault.archive(asset)))
            manifest['sessions'].append(result)
        for item in files.values():selected(root,item)
        receipt=vault.put(encode(manifest))
        newfile(stage/'pending.json',encode(dict(receipt=receipt)))
        for f in claims:
            if not f.exists():newfile(f,vault.key(token.encode()).encode())
            require(clean(f).read_bytes()==vault.key(token.encode()).encode(),'duplicate import')
        hub_install._move(stage/'pending.json',stage/'receipt.json')
    return dict(receipt=vault.key(encode(manifest)),checkpoint=checkpoint,files=len(manifest['files']),
        sessions=[{k:s[k] for k in ('logical','targetId','relative','delta','route','nativePin')}for s in manifest['sessions']])

def _restore_checkpoint(vault, manifest, journal):
    # The receipt binds the entire file set. Reuse complete files only after
    # readback, and keep interrupted or unrelated material out of the result.
    expected = {}
    for entry in manifest['files']:
        name = entry['path']
        safe_relative(name)
        for parent in Path(name).parents:
            if parent.parts:
                expected[parent.as_posix()] = None
        expected[name] = entry['sha256']
    stage, target = journal/'restoring', journal/'restored'
    reused = 0
    if not os.path.lexists(target):
        found = {}
        if os.path.lexists(stage):
            found = _package_inventory(stage)
            if any(k not in expected or expected[k] != v for k, v in found.items()):
                hub_install._move(stage, journal/('interrupted-restore-'+uuid.uuid4().hex))
                found = {}
        stage.mkdir(mode=0o700, exist_ok=True)
        transfer._directory(stage)
        require(os.name == 'nt' or stage.stat().st_mode & 0o777 == 0o700, 'private restore stage required')
        with tempfile.TemporaryDirectory(dir=journal, prefix='restore-write-') as scratch:
            for entry in manifest['files']:
                path = sessions.under(stage, entry['path'])
                if entry['path'] in found:
                    selected(stage, entry)
                    reused += 1
                    continue
                for parent in reversed(path.parents):
                    if parent != stage and parent.is_relative_to(stage):
                        parent.mkdir(mode=0o700, exist_ok=True)
                        transfer._directory(parent)
                part = Path(scratch)/'verified'
                vault.restore(entry, part)
                hub_install._move(part, path)
        require(_package_inventory(stage) == expected and not os.path.lexists(target), 'restore stage drift')
        hub_install._move(stage, target)
    require(_package_inventory(target) == expected, 'restored inventory changed')
    require(os.name == 'nt' or target.stat().st_mode & 0o777 == 0o700, 'private restore target required')
    return reused


def run(plan,action=None,*,preview=False,renderers=False):
    if action is None:
        try:
            return _exchange(plan, preview=preview)
        except (OSError, KeyError, TypeError, AttributeError, IndexError, UnicodeError, RecursionError,
                subprocess.SubprocessError) as exc:
            raise ValueError('invalid exchange input or inaccessible private files') from exc
    cfg=dict(plan['continuity'],owner=plan['owner'])
    j=clean(plan['journal'])
    # Exchange uses checkpoint/restore internally. These are not standalone CLI actions.
    if layout.STANDALONE and action in ('adapters','continuity-review','convert'):
        require(cfg.get('offline') is True,
                'standalone codecs require closed exports')
        if action!='adapters':
            require(action!='convert' or cfg.get('approved') is True,'explicit conversion approval required')
            require(not cfg.keys()-{'owner','project','partition','offline','approved','sessions','root',
                    'cwd','keyFile','store','node','nodeSha256','runtime'},'unexpected conversion options')
            folders=[_detached_folder(str(p)) for p in (j,cfg['root'],cfg['store'])]
            for i,path in enumerate(folders):
                require(not any(path.is_relative_to(f) or f.is_relative_to(path) for f in folders[:i]),
                        'conversion overlap')
            require(clean(cfg['cwd']).is_dir(),'detached project directory required')
            Vault(plan)
            formats=adapter(cfg,'registry')
            for row in cfg['sessions']:
                # Only transcript_tools can request a pinned in-memory renderer. In
                # particular, bare Codex targets would start the live import branch.
                require(('renderer' in row)==renderers and
                        not row.keys()-{'id','logical','from','to','path','sha256','historyOnly',
                                        'archived','deleted','renderer'}
                        and row['from'] in formats and row['to'] in formats
                        and row['to'] not in (row['from'],'grok_bot') and (renderers or row['to']!='codex')
                        and row.get('historyOnly') is True and row.get('archived') is False
                        and row.get('deleted') is False,'unsupported offline conversion, use exchange for assets or Codex')
    if action=='adapters':return dict(formats=adapter(cfg,'registry'))
    scope={k:cfg[k] for k in ('owner','project','partition')}
    require(all(isinstance(v,str) and v.strip() for v in scope.values()),'missing partition')
    if action in ('restore-checkpoint','verify-checkpoint'):
        vault=Vault(plan)
        require(not j.is_relative_to(vault.root) and not vault.root.is_relative_to(j),'overlap')
        manifest=checked(vault,cfg,cfg['receipt'])
        result=dict(receipt=cfg['receipt'],restored=action=='restore-checkpoint',files=len(manifest['files']))
        if action=='restore-checkpoint':
            result.update(resumedFiles=_restore_checkpoint(vault,manifest,j),clientStarted=False)
        return result
    root=own(cfg['root'],cfg['owner'])
    require(not j.is_relative_to(root) and not root.is_relative_to(j),'source overlap')
    if action=='desktop-review':
        import desktop_scope
        return desktop_scope.run(plan,'desktop-scope')
    rows=cfg['sessions']
    require(rows and len({identity(s['logical']) for s in rows})==len(rows)
            and len({(s['from'],s['id']) for s in rows})==len(rows),'duplicate logical or provider identity')
    files={}
    for row in rows:
        if 'renderer' in row:
            from transcript_tools import check
            check(cfg,row)
        for item in (row,*row.get('assets',[]),*([row['origin']] if row.get('origin') else [])):
            path=selected(root,item)
            require(path not in files or files[path]['path']==item['path'],'duplicate file alias')
            files[path]=item
    if action=='continuity-review':
        return dict(files=len(files),bytes=sum(p.stat().st_size for p in files),dialogue=[
            len(messages(inspect_source(cfg,s,selected(root,s))['common'])) if s.get('to') else None for s in rows])
    vault=Vault(plan)
    for path in (root,j):
        require(not vault.root.is_relative_to(path) and not path.is_relative_to(vault.root),'store overlap')
    require(cfg.get('offline') is True,'closed snapshot required')
    with transfer._lock(vault.root,coordinator=True):
        if action=='isolate-incomplete':
            stage=clean(j/'delivery')
            token=unpack(clean(j/'checkpoint.json').read_bytes())['checkpoint']
            verified=checked(vault,cfg,token)
            require(not os.path.lexists(stage/'receipt.json') and verified['plan']==digest(encode(plan)),'not interrupted')
            inventory(stage)
            other=j/('interrupted-'+uuid.uuid4().hex)
            hub_install._move(stage, other)
            return dict(isolated=other.name,checkpoint=token)
        if action=='quarantine':
            verified=checked(vault,cfg,cfg['receipt'])
            require(verified['root']==str(root) and verified['inventory']==rows and cfg.get('disposableCopy') is True,'not verified disposable data')
            require(root.drive==j.drive,'same volume required')
            target=j/'quarantine'
            target.mkdir(mode=0o700)
            for item in files.values():
                dst=sessions.under(target,item['path'])
                dst.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                require(not os.path.lexists(dst),'name conflict')
                hub_install._move(selected(root,item), dst)
                require(sha(dst)==item['sha256'],'source changed')
            return dict(quarantined=len(files))
        require(action in ('checkpoint','convert'),'unknown operation')
        with contextlib.ExitStack() as locks:
            for path in files:locks.enter_context(doctor._hold(path))
            return prepare(plan,action,cfg,root,j,vault,rows,files,scope)


# Exchange packages are offline reading and import material, never live profiles.
# A sealed manifest binds every staged file to an existing encrypted checkpoint.
_EXCHANGE = 'exchange-v1'
_BINDINGS = ('group', 'task', 'goal', 'projectReference', 'parent', 'branch', 'commit',
             'worktree', 'title', 'metadata')
_TARGETS = ('codex', 'claude_code', 'antigravity')


def _detached_folder(value):
    from client_matrix import _profiles, _detached
    path = _detached(value, _profiles() | {Path.home()/'.agents'})
    transfer._directory(path)
    require(os.name == 'nt' or not path.stat().st_mode & 0o077, 'private exchange folder required')
    return path


def _exchange_rows(cfg, root):
    rows = cfg['sessions']
    require(type(rows) is list and rows, 'select one or more sessions')
    ids, by_logical, files = set(), {}, {}
    for row in rows:
        allowed = {'id', 'logical', 'from', 'to', 'path', 'sha256', 'assets', 'repairTail',
                   'historyOnly', 'archived', 'deleted', *_BINDINGS}
        require(type(row) is dict and not row.keys() - allowed, 'unsupported exchange fields')
        logical, sid = row['logical'], row['id']
        require(logical == identity(logical) and sid == identity(sid)
                and logical not in by_logical and sid not in ids, 'ambiguous exchange identity')
        by_logical[logical] = row
        ids.add(sid)
        require(row['from'] in _TARGETS[:2] and row.get('to', row['from']) in _TARGETS,
                'unsupported exchange route')
        require(type(row.get('repairTail', False)) is bool and type(row.get('assets', [])) is list,
                'invalid recovery options')
        if row.get('to'):
            require(row.get('historyOnly') is True and row.get('archived') is False
                    and row.get('deleted') is False, 'only confirmed historical projections')
        if 'goal' in row:
            goal = row['goal']
            require(type(goal) is dict and doctor._key(goal.get('objective')) and doctor._key(goal.get('status'))
                    and goal.get('threadId', sid) == sid, 'unbound goal')
        for field in ('task', 'group', 'projectReference'):
            if field in row:
                require(doctor._key(row[field]), 'missing handoff binding')
        for member in [row, *row.get('assets', [])]:
            if member is not row:
                require(set(member) == {'kind', 'path', 'sha256'} and doctor._key(member['kind']),
                        'unbound companion file')
            file = selected(root, member)
            alias = member['path'].casefold()
            require(alias not in files and alias != '.megahub-owner', 'duplicate or reserved member')
            files[alias] = file
    projected = set()
    for child in rows:
        target = _target_id(child)
        if target is not None:
            require(target not in projected and (child['from'] == child['to'] or target not in ids),
                    'target identity collision')
            projected.add(target)
        seen = set()
        while 'parent' in child:
            parent = child['parent']
            require(parent in by_logical and parent not in seen, 'unknown parent or cycle')
            seen.add(parent)
            child = by_logical[parent]
    return by_logical, files.values()


def _compare_child(parent, child):
    """Compare complete native records after the Codex header. Never coalesce branches."""
    from itertools import zip_longest

    def records(path):
        for line, _, _, obj, error in doctor._lines(path):
            if not error and not (line == 1 and obj.get('type') == 'session_meta'):
                yield digest(encode(obj))
    shared = left = right = 0
    for a, b in zip_longest(records(parent), records(child)):
        if not (left or right) and a == b:
            shared += 1
        else:
            left += int(a is not None)
            right += int(b is not None)
    return dict(shared=shared, parentOnly=left, childOnly=right, decision='preserve-both')


def _observations(row, root):
    """Only detached, pinned exports. Never evaluate provider settings or status commands."""
    state = {}
    for asset in row.get('assets', []):
        kind = asset['kind']
        if kind not in ('skein-modes', 'skein-modes-before', 'converter-status'):
            continue
        file = selected(root, asset)
        require(kind not in state and file.stat().st_size <= 65536, 'duplicate or oversized observation')
        value = unpack(file.read_bytes())
        if kind == 'converter-status':
            require(type(value) is dict and not value.keys() - {'schema', 'host', 'session_id', 'observed_at',
                    'cwd', 'event', 'model', 'reasoning_effort', 'state', 'board'}
                    and type(value['schema']) is int and value['schema'] == 1
                    and value['session_id'] == row['id']
                    and value['host'] == ('codex' if row['from'] == 'codex' else 'claude')
                    and value['state'] in ('ended', 'idle', 'working', 'approval')
                    and type(value['observed_at']) in (int, float) and 0 <= value['observed_at'] < 1e12
                    and all(doctor._key(value[k]) for k in value.keys() - {'schema', 'observed_at', 'board'}),
                    'foreign or unsupported status capture')
            if 'board' in value:
                board = value['board']
                require(type(board) is dict and set(board) == {'done','total','at'}
                        and type(board['done']) is int and type(board['total']) is int
                        and 0 <= board['done'] <= board['total'] <= 10**9
                        and type(board['at']) in (int,float) and 0 <= board['at'] <= value['observed_at'],
                        'invalid status progress')
        else:
            require(type(value) is list and value, 'explicit routing modes required')
            seen, current = set(), set()
            for mode in value:
                require(type(mode) is dict and set(mode) == {'id', 'app_type', 'name', 'is_current',
                        'is_official', 'tier_models'} and mode['app_type'] in ('claude', 'claude-desktop', 'codex')
                        and doctor._key(mode['name']) and doctor._key(mode['id'])
                        and all(type(mode[k]) is bool for k in ('is_current', 'is_official'))
                        and type(mode['tier_models']) is dict
                        and not mode['tier_models'].keys() - {'haiku', 'sonnet', 'opus'}
                        and all(doctor._key(v) for v in mode['tier_models'].values()),
                        'unsupported routing observation')
                key = mode['app_type'], mode['id']
                require(key not in seen and not (mode['is_current'] and key[0] in current),
                        'ambiguous routing modes')
                seen.add(key)
                if mode['is_current']:
                    current.add(key[0])
        state[kind] = value
    return state


def _progress(status):
    if not status or 'board' not in status:
        return None
    board = status['board']
    age = status['observed_at'] - board['at']
    return dict(done=board['done'], total=board['total'], ageAtCapture=age, staleAtCapture=age>300,
                percent=round(100*board['done']/board['total']) if board['total'] else None)


def _routing_summary(modes):
    """Only allowlisted app and tier labels leave detached observation storage."""
    summary = {}
    for mode in modes:
        app = summary.setdefault(mode['app_type'], dict(modes=0, official=0, current=False,
                                                        currentOfficial=None, currentTiers=[],
                                                        tiers=dict(haiku=0, sonnet=0, opus=0)))
        app['modes'] += 1
        app['official'] += int(mode['is_official'])
        for tier in mode['tier_models']:
            app['tiers'][tier] += 1
        if mode['is_current']:
            app.update(current=True, currentOfficial=mode['is_official'],
                       currentTiers=sorted(mode['tier_models']))
    return summary


def _target_id(row):
    if 'to' not in row:
        return None
    return row['id'] if row['to'] == row['from'] else str(uuid.uuid5(uuid.UUID(row['logical']), row['to']))


def _capture_status(report):
    """Assess one sealed capture. This cannot attest to the current process or its permissions."""
    state = report.get('observedStatus')
    issues = []
    if state not in ('idle', 'ended'):
        issues.append({'approval': 'approval-outstanding', 'working': 'work-in-progress'}.get(
                      state, 'no-status-capture'))
    progress = report.get('progress') or {}
    if progress.get('staleAtCapture'):
        issues.append('stale-board')
    history = report.get('history') or {}
    if history.get('pendingCalls') or report.get('calls') != report.get('results'):
        issues.append('unfinished-tools')
    if report.get('repairedTail'):
        issues.append('torn-tail')
    if report.get('diagnostics'):
        issues.append('history-diagnostics')
    if history.get('turnsStarted', 0) > history.get('turnsCompleted', 0) + history.get('turnsAborted', 0):
        issues.append('unfinished-turn')
    if not history.get('dialogueCovered'):
        issues.append('unverified-dialogue')
    return dict(observed=state, settledAtCapture=not issues, reasons=issues,
                capturedOnly=True, resumeApproved=False, launch=False)


def _matrix(rows, reports):
    matrix = []
    for row, report in zip(rows, reports, strict=True):
        target = row.get('to')
        route = 'archive' if not target else 'same-id' if target == row['from'] else 'txcript'
        matrix.append(dict(logical=row['logical'], source=row['from'], sourceId=row['id'], target=target,
                           targetId=_target_id(row), route=route, parent=row.get('parent'),
                           records=report['records'], assets=report['assets'],
                           routing=report.get('routing'), observedStatus=report.get('observedStatus'),
                           progress=report.get('progress'), capture=_capture_status(report),
                           projectionVerified='output' in report,
                           fidelity=report.get('fidelity'), loss=report.get('loss'),
                           historyOnly=True, launch=False))
    return matrix


class _HistoryScan(doctor.Scan):
    """Track only counts and ordered text fingerprints alongside the native validity checks."""
    def __init__(self, cfg):
        super().__init__(cfg)
        self.dialogue = []
        self.completed = []
        self.stats = dict(user=0, assistant=0, otherRoles=0, nonTextBlocks=0, attachments=0,
                          turnsStarted=0, turnsCompleted=0, turnsAborted=0, otherRecords=0,
                          extraMessageFields=0)

    def visit(self, record, line):
        super().visit(record, line)
        kind = record.get('type')
        payload = doctor._obj(record.get('payload'))
        event = payload.get('type') if kind == 'event_msg' else kind
        if event in ('task_started', 'turn_started'):
            self.stats['turnsStarted'] += 1
        elif event in ('task_complete', 'turn_complete'):
            self.stats['turnsCompleted'] += 1
        elif event in ('task_aborted', 'turn_aborted'):
            self.stats['turnsAborted'] += 1
        if kind == 'attachment':
            self.stats['attachments'] += 1
        if kind == 'response_item' and payload.get('type') == 'message':
            msg = payload
        elif kind in ('assistant', 'user'):
            msg = doctor._obj(record.get('message'))
        elif event == 'item_completed':
            item = doctor._obj(payload.get('item'))
            if item.get('type') in ('UserMessage', 'AgentMessage'):
                role = 'user' if item['type'] == 'UserMessage' else 'assistant'
                self._observe(role, item.get('content'), self.completed)
            return
        else:
            if kind not in ('session_meta', 'event_msg', 'compacted') and not (
                    kind == 'response_item' and payload.get('type') in doctor.CALLS + doctor.RESULTS):
                self.stats['otherRecords'] += 1
            return
        self.stats['extraMessageFields'] += len(msg.keys() - {'type', 'role', 'content'})
        self._observe(msg.get('role', kind), msg.get('content'), self.dialogue)

    def _observe(self, role, content, stream):
        if role not in ('user', 'assistant'):
            self.stats['otherRoles'] += 1
            return
        if isinstance(content, str):
            content = [dict(type='text', text=content)]
        texts = []
        for block in content if isinstance(content, list) else [content]:
            block = doctor._obj(block)
            kind, text = block.get('type'), block.get('text')
            if kind in ('text', 'Text', 'input_text', 'output_text') and isinstance(text, str):
                self.stats['extraMessageFields'] += len(block.keys() - {'type', 'text'})
                if text.strip():
                    texts.append(text)
            elif kind not in doctor.CALLS + doctor.RESULTS:
                self.stats['nonTextBlocks'] += 1
                if kind in ('image', 'input_image', 'document', 'attachment', 'file', 'input_file'):
                    self.stats['attachments'] += 1
        if texts:
            stream.append(digest(encode([role, texts])))
            if stream is self.dialogue:
                self.stats[role] += 1

    def summary(self):
        completed = iter(self.completed)
        return dict(self.stats, compactions=self.boundaries, historyMode=self.history_mode,
                    pendingCalls=len(self.pending), completedMessages=len(self.completed),
                    dialogueCovered=not self.completed or all(k in completed for k in self.dialogue),
                    dialogueSha256=digest(encode(self.dialogue)),
                    completedSha256=digest(encode(self.completed)))


def _scan_exchange(row, file, rows, root):
    fmt = 'codex' if row['from'] == 'codex' else 'claude'
    scan = _HistoryScan(dict(format=fmt, session=row['id']))
    scan.transcript(file)
    require(not scan.frozen and scan.match and scan.valid, 'foreign, active or unidentified session')
    require(not any(scan.codes[k] for k in ('missing-session-header', 'multiple-session-headers',
        'unsupported-history-mode', 'ambiguous-key', 'invalid-json', 'ambiguous-line', 'unreadable-line')),
        'ambiguous source history')
    tail = scan.codes['torn-tail']
    require(scan.lines == scan.valid + tail and tail == int(row.get('repairTail', False)),
            'only a confirmed truncated final record can be isolated')
    if row.get('to'):
        require(scan.history_mode != 'paginated' and not (set(scan.codes) - {'torn-tail',
                'precompact-history-unverified', 'request-aborted'}), 'resolve history gaps before projection')
    parent_id = None
    if fmt == 'codex':
        header = next(doctor._lines(file))[3]['payload']
        spawn = doctor._obj(doctor._obj(doctor._obj(header.get('source')).get('subagent')).get('thread_spawn'))
        parent_id = spawn.get('parent_thread_id', header.get('forked_from_id'))
        if parent_id and 'parent' in row:
            require(rows[row['parent']]['id'] == parent_id, 'child and recorded parent differ')
    relation = None
    if 'parent' in row:
        parent = rows[row['parent']]
        relation = dict(evidence='recorded' if parent_id else 'declared', parentId=parent['id'])
        if parent['from'] == row['from']:
            relation.update(_compare_child(selected(root, parent), file))
    observed = _observations(row, root)
    delta = {}
    if 'skein-modes-before' in observed:
        from mode_compare import compare_modes
        require('skein-modes' in observed, 'current routing snapshot required')
        delta['routingChange'] = compare_modes(observed['skein-modes-before'], observed['skein-modes'])
    return dict(logical=row['logical'], sourceId=row['id'], records=scan.valid, history=scan.summary(),
                routingModes=len(observed.get('skein-modes', [])), **delta,
                routing=_routing_summary(observed.get('skein-modes', [])),
                observedStatus=observed.get('converter-status', {}).get('state'),
                progress=_progress(observed.get('converter-status')),
                calls=len(scan.calls), results=len(scan.results), diagnostics=dict(scan.codes),
                assets=len(row.get('assets', [])), goalPin=digest(encode(row['goal'])) if 'goal' in row else None,
                goalAction='retain-inactive' if 'goal' in row else None, parentComparison=relation,
                parent=row.get('parent'), target=row.get('to'), repairedTail=bool(tail))


def _event_stream(file, compact):
    """Preserve native metadata. A compact result points into the byte-exact archive."""
    for line, offset, raw, record, error in doctor._lines(file):
        event = dict(seq=line, line=line, offset=offset, size=len(raw), sha256=digest(raw))
        if error:
            require(error == 'torn-tail', 'changed source damage')
            yield dict(event, damaged=error)
            continue
        payload = doctor._obj(record.get('payload'))
        msg = doctor._obj(record.get('message'))
        links = []
        for item in doctor._items(record):
            kind = item.get('type')
            if kind in doctor.CALLS + doctor.RESULTS:
                links.append(dict(kind=kind, id=item.get('call_id') or item.get('tool_use_id') or item.get('id')))
        event.update(kind=record.get('type'), timestamp=record.get('timestamp', payload.get('timestamp')),
                     role=msg.get('role', payload.get('role')), tools=links)
        if compact and len(raw) >= 8192 and doctor._only_results(record):
            event['archiveReference'] = True
        else:
            event['record'] = record
        yield event


def _ledger(file, directory, row, compact):
    ledger = directory/'events.jsonl'
    references = 0
    with ledger.open('xb') as out:
        for event in _event_stream(file, compact):
            references += int('archiveReference' in event)
            out.write(encode(event) + b'\n')
        out.flush()
        os.fsync(out.fileno())
    # Compare every event, including damaged spans, in source order without loading the ledger.
    with ledger.open('rb') as back:
        for event in _event_stream(file, compact):
            require(unpack(back.readline()) == event, 'event readback failed')
        require(not back.read(1), 'extra events')
    source = file
    if row.get('repairTail'):
        source = directory/'recovered.jsonl'
        with source.open('xb') as out, file.open('rb') as original:
            for raw in original:
                if raw.endswith(b'\n'):
                    out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        require(source.stat().st_size == event['offset'] and event.get('damaged') == 'torn-tail',
                'repair not limited to damaged tail')
    return source, references


def _exchange_projection(cfg, row, file, directory, report):
    host, target = row['from'], row['to']
    stats = report['history']
    fidelity = dict(sourceSha256=row['sha256'], checkpointAssets=report['assets'],
                    historySha256=sha(file), repairedTail=report['repairedTail'])
    if host == target:
        path = directory/'history.jsonl'
        if file != path:
            sessions.copy_verified(file, path)
        return dict(targetId=row['id'], output=path.name, loss=[], route='same-id',
                    fidelity=dict(fidelity, outputSha256=sha(path), byteExact=not report['repairedTail']))
    parsed = inspect_source(cfg, row, file)
    msgs = messages(parsed['common'])
    require(msgs and all(m.get('timestamp') for m in msgs), 'dated dialogue required for conversion')
    dialogue_pin = digest(encode(fingerprints(msgs)))
    primary = stats['completedSha256'] if stats['completedMessages'] else stats['dialogueSha256']
    require(stats['dialogueCovered'] and dialogue_pin == primary, 'native dialogue differs from converter input')
    key = _target_id(row)
    require(key != row['id'], 'target identity collision')
    cwd = cfg['cwd']
    if target == 'claude_code':
        body = claude_render(cfg, cwd, key, msgs)
    else:
        common = dict(meta=dict(id=key, cwd=cwd, timestamp=msgs[0]['timestamp']), messages=msgs)
        body = adapter(cfg, 'project', common=common, to=target).encode()
    path = directory/('history.json' if target == 'antigravity' else 'history.jsonl')
    newfile(path, body)
    back = inspect_source(cfg, {'id': key, 'from': target}, path)
    dialogue = messages(back['common'])
    require(fingerprints(dialogue) == fingerprints(msgs) and back['common']['meta'].get('id') == key,
            'converted identity or dialogue changed')
    loss = ['only-ordinary-dialogue', 'target-envelope-generated', 'native-metadata-in-ledger', 'no-runtime-state']
    if [m.get('timestamp') for m in dialogue] != [m['timestamp'] for m in msgs]:
        loss.append('timestamp-normalization')
    for field, reason in [('nonTextBlocks', 'non-text-blocks-outside-client'),
                          ('attachments', 'embedded-attachments-outside-client'),
                          ('otherRoles', 'other-roles-outside-client'),
                          ('otherRecords', 'other-records-outside-client'),
                          ('extraMessageFields', 'extra-message-fields-outside-client'),
                          ('compactions', 'compaction-state-outside-client')]:
        if stats[field]:
            loss.append(reason)
    return dict(targetId=key, output=path.name, dialogue=len(msgs), loss=loss, route='txcript',
                fidelity=dict(fidelity, outputSha256=sha(path), byteExact=False, dialogueSha256=dialogue_pin,
                              dialogueEqual=True, timestampsEqual='timestamp-normalization' not in loss))

def _package_inventory(root):
    # Include directories as well as file bytes. A new empty directory can be new work.
    transfer._directory(root)
    result = {}
    for folder, dirs, names in os.walk(root, onerror=_walk_error):
        for name in dirs + names:
            path = Path(folder)/name
            transfer._ordinary(path, directory=name in dirs)
            result[path.relative_to(root).as_posix()] = None if name in dirs else sha(path)
    return result


def _walk_error(exc):
    raise exc


def _state_details(row, report):
    return dict(source=row['from'], target=row.get('to'), sourceSha256=row['sha256'],
                history=report['history'], calls=report['calls'], results=report['results'],
                routing=report.get('routing', {}),
                children=report['children'], diagnostics=report['diagnostics'],
                bindingsSha256=digest(encode({k: row[k] for k in _BINDINGS if k in row})),
                assetsSha256=digest(encode(row.get('assets', []))),
                fidelity=report.get('fidelity'), loss=report.get('loss'))


def _read_package(base, vault, cfg, receipt=None):
    pointer = clean(base/'receipt.json')
    transfer._ordinary(pointer)
    pin = unpack(pointer.read_bytes())['receipt']
    require(receipt is None or pin == receipt, 'wrong package receipt')
    sealed = unpack(vault.read(pin))
    require(sealed.get('schema') == _EXCHANGE and sealed['journal'] == str(base.parent),
            'wrong package location')
    current = _package_inventory(base)
    require(current.pop('receipt.json') == digest(encode(dict(receipt=pin))) and current == sealed['inventory'],
            'package changed, preserve all copies')
    snapshot = checked(vault, cfg, sealed['checkpoint'])
    require(snapshot['plan'] == sealed['plan'], 'checkpoint binding changed')
    index = clean(base/'session_index.jsonl')
    indexed = [obj for _, _, _, obj, error in doctor._lines(index) if not error]
    require(len(indexed) == len(snapshot['inventory']), 'incomplete index')
    reports = []
    for row, item in zip(snapshot['inventory'], indexed):
        handoff = unpack(clean(base/row['logical']/'handoff.json').read_bytes())
        report = handoff['report']
        require(handoff['bindings'] == {k: row[k] for k in _BINDINGS if k in row}
                and handoff['assets'] == row.get('assets', []) and item['logical'] == row['logical']
                and item['id'] == report.get('targetId', row['id'])
                and item['sourceId'] == row['id'] and item.get('goalPin') == report['goalPin']
                and report['logical'] == row['logical'], 'handoff binding changed')
        if 'goal' in row:
            require(report['goalPin'] == digest(encode(handoff['bindings']['goal'])), 'goal mismatch')
        state_name = row['logical'] + '/state.json'
        if state_name in current:
            state = unpack(clean(base/state_name).read_bytes())
            require(state['schema'] in ('canonical-v1', 'canonical-v2') and state['launch'] is False
                    and state['logical'] == row['logical'] and state['sourceId'] == row['id']
                    and state['targetId'] == report.get('targetId') and state['parent'] == row.get('parent')
                    and state['project'] == cfg['project'] and state['checkpoint'] == sealed['checkpoint']
                    and state['lastSeq'] == report['records'] + int(report['repairedTail'])
                    and state['ledgerSha256'] == current[row['logical'] + '/events.jsonl'],
                    'canonical state binding changed')
            if state['schema'] == 'canonical-v2':
                require(state['details'] == _state_details(row, report)
                        and state['targetId'] == _target_id(row), 'canonical detail mismatch')
                if 'to' in row:
                    fidelity = report['fidelity']
                    require(fidelity['sourceSha256'] == row['sha256']
                            and fidelity['outputSha256'] == current[row['logical'] + '/' + report['output']]
                            and fidelity['historySha256'] == (current[row['logical'] + '/recovered.jsonl']
                                if report['repairedTail'] else row['sha256']), 'projection binding changed')
        reports.append(report)
    from reindex import exchange_index
    require(indexed == exchange_index(snapshot['inventory'], reports), 'portable index differs')
    return dict(receipt=pin, checkpoint=sealed['checkpoint'], sessions=reports,
                packageVerified=True, clientStarted=False, matrix=_matrix(snapshot['inventory'], reports))


def _build_package(plan, vault, root, journal, rows, reports, *, inline=None):
    cfg = plan['continuity']
    package = journal/'exchange'
    if os.path.lexists(package):
        prior = _read_package(package, vault, cfg)
        require(unpack(vault.read(prior['checkpoint']))['plan'] == digest(encode(plan)), 'different package')
        return prior
    if inline:
        members = {m['path']: m for row in rows.values() for m in [row, *row['assets']]}
        scope = {k: cfg[k] for k in ('owner', 'project', 'partition')}
        checkpoint = prepare(plan, 'checkpoint', cfg, root, journal, vault, list(rows.values()),
                             members, scope, inline=inline)['receipt']
    else:
        checkpoint = run(plan, 'checkpoint')['receipt']
    stage = journal/('exchange-pending-' + uuid.uuid4().hex)
    stage.mkdir(mode=0o700)
    from reindex import exchange_index
    for row, report in zip(rows.values(), reports):
        directory = stage/row['logical']
        directory.mkdir(mode=0o700)
        if inline:
            incoming = directory/'history.jsonl'
            newfile(incoming, inline[row['path']])
            require(sha(incoming) == row['sha256'], 'inline capsule drift')
        else:
            incoming = selected(root, row)
        source, refs = _ledger(incoming, directory, row, cfg.get('compact', False))
        report['archiveReferences'] = refs
        report['children'] = [r['logical'] for r in rows.values() if r.get('parent') == row['logical']]
        if row.get('to'):
            report.update(_exchange_projection(cfg, row, source, directory, report))
            if report['route'] == 'txcript' and (report['calls'] or report['results']):
                report['loss'].append('tool-bodies-outside-client')
            if report['assets']:
                report['loss'].append('companions-in-checkpoint')
            if report['repairedTail']:
                report['loss'].append('damaged-tail-in-checkpoint')
        bindings = {k: row[k] for k in _BINDINGS if k in row}
        handoff = dict(schema=_EXCHANGE, report=report, bindings=bindings, assets=row.get('assets', []),
                       source=dict(path=row['path'], sha256=row['sha256'], client=row['from']),
                       project=cfg['project'], checkpoint=checkpoint, executable=False)
        newfile(directory/'handoff.json', encode(handoff))
        state = dict(schema='canonical-v2', logical=row['logical'], sourceId=row['id'],
                     details=_state_details(row, report),
                     targetId=report.get('targetId'), project=cfg['project'], parent=row.get('parent'),
                     lastSeq=report['records'] + int(report['repairedTail']), ledgerSha256=sha(directory/'events.jsonl'),
                     observations=_observations(row, root), launch=False, checkpoint=checkpoint)
        newfile(directory/'state.json', encode(state))
    index = exchange_index(rows.values(), reports)
    newfile(stage/'session_index.jsonl', lines(index))
    for row in rows.values():
        for member in [row, *row.get('assets', [])]:
            if not inline or member['path'] not in inline:
                selected(root, member)
    sealed = dict(schema=_EXCHANGE, checkpoint=checkpoint, plan=digest(encode(plan)),
                  journal=str(journal), inventory=_package_inventory(stage))
    receipt = vault.put(encode(sealed))
    newfile(stage/'receipt.json', encode(dict(receipt=receipt)))
    _read_package(stage, vault, cfg, receipt)
    require(not os.path.lexists(package), 'occupied package destination')
    hub_install._move(stage, package)
    return _read_package(package, vault, cfg, receipt)


def _package_capsule(plan, vault, root, journal, preview):
    import capsule
    cfg = plan['continuity']
    spec = cfg['capsule']
    require(not cfg.keys() & {'sessions','cwd','node','nodeSha256','runtime'} and type(spec) is dict
            and set(spec) == {'path','sha256','id','logical','cwd','historyOnly','archived','deleted'}
            and spec['historyOnly'] is True and spec['archived'] is False and spec['deleted'] is False
            and spec['logical'] == identity(spec['logical']) and spec['id'] == identity(spec['id'])
            and doctor._key(spec['cwd']) and spec['path'].lower().endswith('.zip'),
            'one sealed capsule and explicit session binding required')
    source = selected(root, spec)
    with doctor._hold(source):
        archive = capsule._member(root, {k: spec[k] for k in ('path','sha256')})
        raw, media, _ = capsule.media(archive, spec['id'], spec['cwd'])
        row = dict(id=spec['id'], logical=spec['logical'], path=spec['logical'] + '.jsonl',
                   sha256=digest(raw), **{'from':'codex'}, to='codex', historyOnly=True,
                   archived=False, deleted=False, metadata=dict(capsuleCwd=spec['cwd']),
                   assets=[dict(kind='agent-capsule', path=spec['path'], sha256=spec['sha256'])])
        rows = {row['logical']: row}
        report = _scan_exchange(row, capsule.Transcript(raw), rows, root)
        report.update(capsuleImages=len(media), capsuleBytes=sum(map(len, media.values())))
        if preview:
            return dict(sessions=[report], files=1, clientStarted=False, matrix=_matrix([row],[report]))
        return _build_package(plan, vault, root, journal, rows, [report], inline={row['path']:raw})


def _import_capsule(vault, snapshot, rows, reports, destination, expected):
    import capsule
    require(len(rows) == 1 and reports[0].get('capsuleImages'), 'sealed media capsule required')
    row = rows[0]
    asset, = row['assets']
    entry, = [e for e in snapshot['files'] if e['path'] == asset['path']]
    payload = b''.join(vault.read(block) for block in entry['blocks'])
    require(asset['kind'] == 'agent-capsule' and digest(payload) == asset['sha256'], 'wrong capsule')
    prefix = row['logical'] + '/'
    folder = destination/'imported'/row['logical']/'images'
    raw, media, projected = capsule.media(payload, row['id'], row['metadata']['capsuleCwd'], folder)
    require(digest(raw) == row['sha256'] and len(media) == reports[0]['capsuleImages'],
            'capsule binding changed')
    expected[prefix + 'images'] = None
    outputs = {prefix + 'images/' + name: body for name, body in media.items()}
    outputs[prefix + 'media-history.jsonl'] = projected
    expected.update({name: digest(raw) for name, raw in outputs.items()})
    return outputs


def _selected_context(snapshot, rows, reports, pins, expected):
    """Bind the selected originals, never use source file names as executable paths."""
    entries = {item['path']: item for item in snapshot['files']}
    restore, summaries = {}, {}
    targets = {r['logical']: r['targetId'] for r in reports}
    for row, report in zip(rows, reports, strict=True):
        prefix = row['logical'] + '/'
        expected[prefix + 'context'] = None
        members = []
        for n, member in enumerate([row, *row.get('assets', [])]):
            entry = entries[member['path']]
            require(entry['sha256'] == member['sha256'], 'unbound context member')
            name = f'context/{n:06d}.bin'
            restore[prefix + name] = entry
            expected[prefix + name] = entry['sha256']
            members.append(dict(file=name, source=member['path'], sha256=entry['sha256'],
                                kind=member['kind'] if n else 'original'))
        parent = row.get('parent')
        context = dict(schema='exchange-context-v1', logical=row['logical'], executable=False,
                       sourceId=row['id'], targetId=report['targetId'], parentTargetId=targets.get(parent),
                       bindings={k: row[k] for k in _BINDINGS if k in row}, members=members,
                       history=report['output'], historySha256=pins[prefix + report['output']],
                       ledgerSha256=pins[prefix + 'events.jsonl'], checkpointSource=members[0]['file'],
                       archiveReferences=report['archiveReferences'], repairedTail=report['repairedTail'],
                       toolCalls=report['calls'], toolResults=report['results'],
                       pendingCalls=report['history']['pendingCalls'], loss=report['loss'])
        raw = encode(context)
        summaries[prefix + 'context.json'] = raw
        expected[prefix + 'context.json'] = digest(raw)
    return restore, summaries


def _check_imported_events(stage, summaries):
    """Resolve compact ledger references against restored bytes, including torn tails."""
    from itertools import zip_longest
    for name, raw in summaries.items():
        context = unpack(raw)
        folder = (stage/name).parent
        original = folder/context['checkpointSource']
        count = 0
        with (folder/'events.jsonl').open('rb') as ledger:
            for event, saved in zip_longest(_event_stream(original, bool(context['archiveReferences'])), ledger):
                require(event is not None and saved == encode(event) + b'\n', 'context event changed')
                count += int('archiveReference' in event)
        require(count == context['archiveReferences'], 'missing compact results')


def _import_selected(base, vault, cfg, result, destination, rollback, preview):
    """Reconstruct a selected, sealed projection and its index. Never enter client storage."""
    from reindex import exchange_index
    wanted = cfg['importLogical']
    require(type(wanted) is list and wanted and all(type(k) is str and k == identity(k) for k in wanted)
            and len(set(wanted)) == len(wanted), 'explicit distinct import IDs required')
    snapshot = unpack(vault.read(result['checkpoint']))
    pins = unpack(vault.read(result['receipt']))['inventory']
    rows, reports, copies, expected = [], [], {}, {}
    for row, report in zip(snapshot['inventory'], result['sessions'], strict=True):
        logical = row['logical']
        if logical not in wanted:
            continue
        require(report.get('output') in ('history.jsonl', 'history.json') and row.get('to')
                and ('parent' not in row or row['parent'] in wanted), 'missing projection or selected parent')
        rows.append(row)
        reports.append(report)
        expected[logical] = None
        for name in ('handoff.json', 'events.jsonl', 'state.json', report['output']):
            relative = logical + '/' + name
            require(relative in pins, 'new canonical package required')
            copies[relative] = expected[relative] = pins[relative]
    require(len(rows) == len(wanted), 'unmatched import selection')
    captures = {r['logical']: _capture_status(r) for r in reports}
    result.update(selectedCaptures=captures)
    if cfg.get('requireSettled'):
        require(all(item['settledAtCapture'] for item in captures.values()),
                'unsettled history, review sealed capture before import')
    restore, summaries = {}, {}
    if cfg.get('importContext'):
        restore, summaries = _selected_context(snapshot, rows, reports, pins, expected)
        result.update(contextFiles=len(restore), contextCompanions=len(restore) - len(rows),
                      resolvedReferences=sum(r['archiveReferences'] for r in reports) if not preview else None)
    index = lines(exchange_index(rows, reports))
    binding = encode(dict(receipt=result['receipt'], selected=[r['logical'] for r in rows],
                          launch=False, journal=str(destination)))
    expected.update({'session_index.jsonl': digest(index), 'import.json': digest(binding)})
    owner = cfg['owner'].encode('utf8')
    require(len(owner) <= 4096 and owner.strip() == owner, 'invalid import owner')
    expected['.megahub-owner'] = digest(owner)
    media = {}
    if cfg.get('restoreCapsuleImages'):
        media = _import_capsule(vault, snapshot, rows, reports, destination, expected)
        result.update(capsuleImages=len(media)-1, rebound=True)
    sources = []
    for row, report in zip(rows, reports, strict=True):
        relative = row['logical'] + '/' + ('media-history.jsonl' if media else report['output'])
        if row['to'] in ('codex', 'claude_code'):
            sources.append(dict(path=relative, sha256=expected[relative],
                                format='codex' if row['to']=='codex' else 'claude',
                                sessionId=report['targetId']))
    target = destination/'imported'
    isolated = destination/('isolated-import-' + result['receipt'])
    if rollback:
        require(_package_inventory(target) == expected and not os.path.lexists(isolated),
                'changed import or occupied isolation target')
    else:
        require(not os.path.lexists(target), 'occupied import target')
    result.update(importCount=len(rows), indexSha256=digest(index), clientStarted=False)
    if not rollback:
        result['indexSources'] = sources
    if preview:
        return result
    if rollback:
        hub_install._move(target, isolated)
        result.update(isolated=isolated.name)
    else:
        stage = destination/('import-pending-' + uuid.uuid4().hex)
        stage.mkdir(mode=0o700)
        for relative, pin in copies.items():
            sessions.copy_verified(base/relative, stage/relative, pin)
        for relative, entry in restore.items():
            vault.restore(entry, stage/relative)
        for relative, raw in summaries.items():
            newfile(stage/relative, raw)
        for relative, raw in media.items():
            newfile(stage/relative, raw)
        _check_imported_events(stage, summaries)
        newfile(stage/'session_index.jsonl', index)
        newfile(stage/'import.json', binding)
        newfile(stage/'.megahub-owner', owner)
        require(_package_inventory(stage) == expected and not os.path.lexists(target), 'import readback failed')
        hub_install._move(stage, target)
        require(_package_inventory(target) == expected, 'import changed')
        result.update(imported=True)
    return result


def _exchange(options, *, preview=False):
    from cryptography.exceptions import InvalidTag
    require(type(options) is dict and options.get('offline') is True, 'closed exchange required')
    op = options['operation']
    require(op in ('plan', 'package', 'verify', 'restore', 'rollback'), 'unknown exchange operation')
    if not preview and op in ('package', 'restore', 'rollback'):
        require(options.get('approved') is True, 'explicit exchange approval required')
    archive = op in ('plan', 'package')
    common = {'operation', 'owner', 'journal', 'project', 'partition', 'offline', 'store', 'keyFile', 'approved'}
    extra = ({'root', 'sessions', 'capsule', 'compact', 'cwd', 'node', 'nodeSha256', 'runtime'} if archive
             else {'receipt', 'checkpointOnly', 'packageJournal'})
    if op in ('restore', 'rollback') and not options.get('checkpointOnly'):
        extra.add('importLogical')
        if 'importLogical' in options:
            extra.update({'importContext','restoreCapsuleImages'})
            require(type(options.get('restoreCapsuleImages',False)) is bool, 'explicit media choice required')
            if op == 'restore':
                extra.add('requireSettled')
                require(type(options.get('requireSettled', False)) is bool, 'explicit capture policy required')
            require(type(options.get('importContext', False)) is bool, 'explicit context choice required')
        if op == 'rollback' and 'importLogical' in options:
            extra.add('importJournal')
    require(not options.keys() - common - extra, 'unsupported exchange option')
    cfg = {k: v for k, v in options.items() if k not in ('operation', 'approved', 'journal')}
    require(all(doctor._key(cfg[k]) for k in ('owner', 'project', 'partition')), 'missing scope')
    journal = _detached_folder(options['journal'])
    store = _detached_folder(cfg['store'])
    folders = [journal, store]
    if archive:
        root = _detached_folder(cfg['root'])
        folders.append(root)
    for i, folder in enumerate(folders):
        require(not any(folder.is_relative_to(other) or other.is_relative_to(folder)
                        for other in folders[:i]), 'exchange overlap')
    plan = dict(schema=1, owner=cfg['owner'], journal=str(journal), continuity=cfg)
    vault = Vault(plan)
    try:
        if archive:
            require(type(cfg.get('compact', False)) is bool, 'invalid compact mode')
            own(root, cfg['owner'])
            if 'capsule' in cfg:
                return _package_capsule(plan, vault, root, journal, preview or op == 'plan')
            rows, files = _exchange_rows(cfg, root)
            if any(row.get('to', row['from']) != row['from'] for row in rows.values()):
                require(doctor._key(cfg['cwd']), 'explicit detached project reference required')
                reg(cfg)
            with contextlib.ExitStack() as locks:
                for file in files:
                    locks.enter_context(doctor._hold(file))
                reports = [_scan_exchange(row, selected(root, row), rows, root) for row in rows.values()]
                if op == 'plan' or preview:
                    if os.path.lexists(journal/'exchange'):
                        prior = _read_package(journal/'exchange', vault, cfg)
                        require(unpack(vault.read(prior['checkpoint']))['plan'] == digest(encode(plan)),
                                'occupied package destination')
                    return dict(sessions=reports, files=len(files), clientStarted=False,
                                matrix=_matrix(rows.values(), reports))
                return _build_package(plan, vault, root, journal, rows, reports)
        pin = cfg['receipt']
        require(type(pin) is str and re.fullmatch('[a-f0-9]{64}', pin), 'explicit receipt pin required')
        require(type(cfg.get('checkpointOnly', False)) is bool, 'invalid checkpoint selector')
        if cfg.get('checkpointOnly'):
            require(op != 'rollback' and 'packageJournal' not in cfg, 'sealed package needed for rollback')
            original = checked(vault, cfg, pin)
            require(original.get('sessions') == [] and original.get('inventory'), 'original checkpoint required')
            result = dict(checkpoint=pin, files=len(original['files']), packageVerified=False)
        else:
            location = _detached_folder(cfg.get('packageJournal', str(journal)))
            require(not (location.is_relative_to(store) or store.is_relative_to(location)), 'store overlap')
            base = location/'exchange'
            result = _read_package(base, vault, cfg, pin)
            if 'importLogical' in cfg:
                destination = _detached_folder(cfg['importJournal']) if op == 'rollback' else journal
                others = [store, location] + ([journal] if op == 'rollback' else [])
                require(not any(destination.is_relative_to(d) or d.is_relative_to(destination) for d in others)
                        and not clean(cfg['keyFile']).is_relative_to(destination), 'import overlap')
                return _import_selected(base, vault, cfg, result, destination, op == 'rollback', preview)
            if op == 'rollback':
                target = location/('isolated-exchange-' + pin)
                require(not os.path.lexists(target), 'occupied isolation target')
                if preview:
                    return result
                hub_install._move(base, target)
                return dict(receipt=pin, isolated=target.name, checkpoint=result['checkpoint'])
        if op == 'restore':
            require(not os.path.lexists(journal/'restoring') and not os.path.lexists(journal/'restored'),
                    'fresh restore journal required')
            if preview:
                return result
            cfg['receipt'] = result['checkpoint']
            restored = run(plan, 'restore-checkpoint')
            require(restored['receipt'] == result['checkpoint'], 'wrong restored checkpoint')
            result.update(restored=restored['restored'], files=restored['files'])
        return result
    except InvalidTag as exc:
        raise ValueError('damaged checkpoint or wrong key') from exc
