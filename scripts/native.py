"""Version-checked local client."""
from contextlib import contextmanager
import hashlib, json, os, queue, subprocess, threading, uuid
from pathlib import Path, PureWindowsPath
from thread_identity import parse_thread_id, load_first_session_meta

def require(ok, message):
    if not ok:
        raise ValueError(message)

def windows_root(feature):
    """Check the host before staging work for a pinned Windows executable."""
    require(os.name == "nt", f"{feature} requires Windows")
    root = os.environ.get("SystemRoot", "")
    path = PureWindowsPath(root)
    require(path.is_absolute() and len(path.drive) == 2 and path.drive[0].isalpha()
            and ".." not in path.parts and not any(c in root for c in ";\x00\r\n"),
            f"{feature} requires a valid local SystemRoot. Restart in a standard Windows environment.")
    return root


def identity(value):
    key=parse_thread_id(value)
    require(str(uuid.UUID(key))==key,"noncanonical thread ID")
    return key

def clean(path):
    path=Path(path)
    require(path.is_absolute() and path.resolve(strict=True)==path and '..' not in path.parts,"indirect or missing path")
    return path

def sha(path):
    with clean(path).open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def norm(path):
    return Path(path.removeprefix('\\\\?\\'))

def launcher(path,pin):
    binary=clean(path)
    require(binary.name.lower() in ('codex.exe','codex') and sha(binary)==pin,"CLI changed")
    return binary

def environment(home):
    # No inherited session identity, auth variables, workspace or shell profile.
    allow={'SYSTEMROOT','WINDIR','USERPROFILE','LOCALAPPDATA','APPDATA','HOME','HOMEDRIVE','HOMEPATH','PATH','PATHEXT','COMSPEC','LANG'}
    env={k:v for k,v in os.environ.items() if k.upper() in allow}
    tmp=home/'tmp'
    tmp.mkdir(exist_ok=True)
    env.update(CODEX_HOME=str(home),TEMP=str(clean(tmp)),TMP=str(tmp),TMPDIR=str(tmp))
    live={Path(os.environ[k])/'.codex' for k in ('USERPROFILE','HOME') if os.environ.get(k)}
    if os.environ.get('CODEX_HOME'):
        live.add(Path(os.environ['CODEX_HOME']).resolve())
    if home not in live:
        # A detached recovery profile must not inherit the signed-in desktop's
        # executable search path, plugin/config roots, or application data.
        for key in ('HOMEDRIVE','HOMEPATH','PATH'):
            env.pop(key,None)
        env.update(HOME=str(home),USERPROFILE=str(home),APPDATA=str(home),LOCALAPPDATA=str(home),
                   DISABLE_TELEMETRY='1',NO_PROXY='localhost,127.0.0.1',
                   HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1')
    return env

def contract(binary,home,folder):
    env=environment(home)
    def run(*args):
        return subprocess.check_output([binary,*args],env=env,cwd=home,timeout=60,stderr=subprocess.PIPE).decode().strip()
    version=run('--version')
    require(not folder.exists(),'schema output already exists')
    run('app-server','generate-json-schema','--experimental','--out',str(folder))
    schema=clean(folder/'v2')
    for name,fields in {'ThreadResume':'threadId cwd runtimeWorkspaceRoots excludeTurns',
          'ThreadSettingsUpdate':'threadId cwd environments','ThreadRead':'threadId includeTurns',
          'ThreadTurnsList':'threadId cursor itemsView sortDirection','ThreadItemsList':'threadId cursor sortDirection',
          'ThreadAttachmentList':'threadId cursor','ThreadUnsubscribe':'threadId'}.items():
        file=schema/(name+'Params.json')
        # Only this optional method has an exact, separately checked RPC fallback.
        if name=='ThreadItemsList' and not file.exists():
            continue
        spec=json.loads(file.read_bytes())
        require(set(fields.split()) <= spec['properties'].keys(),'unsupported schema '+name)
        if name=='ThreadSettingsUpdate':
            require({'environmentId','cwd','runtimeWorkspaceRoots'}<=spec['definitions']['TurnEnvironmentParams']['properties'].keys(),'workspace schema')
    return version

class RPC:
    def __init__(self, process):
        self.p=process
        self.n=0
        self.responses=queue.Queue()
        self.imports=queue.Queue()
        def receive():
            try:
                for line in process.stdout:
                    obj=json.loads(line)
                    if 'id' in obj:
                        self.responses.put(obj)
                    elif obj.get('method','').startswith('externalAgentConfig/'):
                        self.imports.put(obj)
            except (ValueError,TypeError,AttributeError,RecursionError):
                # Never print a malformed server message or the underlying payload.
                self.responses.put({'invalidStdio':True})
            finally:
                self.responses.put(None)
        threading.Thread(target=receive,daemon=True).start()
        self.call('initialize',clientInfo=dict(name='project_recovery',version='1.0.0'),capabilities=dict(experimentalApi=True))
        self.send(dict(method='initialized',params={}))

    def send(self,value):
        self.p.stdin.write(json.dumps(value).encode()+b'\n')
        self.p.stdin.flush()

    def call(self,method,**params):
        self.n+=1
        self.send(dict(id=self.n,method=method,params=params))
        msg=self.responses.get(timeout=90)
        require(msg is not None and not msg.get('invalidStdio'),'empty or invalid stdio')
        require(msg and msg.get('id')==self.n and 'method' not in msg,'unexpected or interrupted RPC')
        if 'error' in msg:
            reason=msg['error'].get('message','').lower()
            kind=next((x for x in ('active writer','not found','not loaded','invalid params','unsupported') if x in reason),'refused')
            raise RuntimeError(f"{method} {msg['error'].get('code')} {kind}")
        return msg['result']

    def read(self,key):
        row=self.call('thread/read',threadId=key,includeTurns=False)['thread']
        require(row['id']==key,"identity mismatch")
        return row

    def pages(self,method,**args):
        seen=set()
        while True:
            page=self.call(method,**args)
            require(isinstance(page['data'],list),'page format')
            cursor=page.get('nextCursor')
            require(cursor is None or (isinstance(cursor,str) and cursor and cursor not in seen and page['data']),
                    'invalid cursor')
            yield page['data']
            if not cursor:
                return
            seen.add(cursor)
            args['cursor']=cursor

    def history(self,key,limit=50):
        results={}
        turn_ids=[]
        for name,opts in [('turns',dict(itemsView='notLoaded',sortDirection='asc')),('items',dict(sortDirection='asc')),('attachment',{})]:
            def gather(pages,flatten=False):
                digest=hashlib.sha256()
                count=n=seen=0
                for rows in pages:
                    n+=1
                    if name=='turns':
                        turn_ids.extend(t['id'] for t in rows)
                    if flatten:
                        require([t['id'] for t in rows]==turn_ids[seen:seen+len(rows)],'inconsistent fallback turns')
                        seen+=len(rows)
                        require(all(t['itemsView']=='full' for t in rows),'incomplete turn items')
                        rows=[i for turn in rows for i in turn['items']]
                    for record in rows:
                        digest.update(json.dumps(record,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()+b'\n')
                    count+=len(rows)
                require(not flatten or seen==len(turn_ids),'truncated fallback turns')
                return dict(count=count,pages=n,sha256=digest.hexdigest(),via='turns/full' if flatten else name)
            try:
                results[name]=gather(self.pages('thread/'+name+'/list',threadId=key,limit=limit,**opts))
            except RuntimeError as err:
                if not str(err).startswith('thread/items/list -32601 '):
                    raise
                results[name]=gather(self.pages('thread/turns/list',threadId=key,limit=limit,sortDirection='asc',itemsView='full'),True)
        require(results['turns']['count'] and results['items']['count'],'empty history')
        require(all(isinstance(t,str) and t for t in turn_ids) and len(set(turn_ids))==len(turn_ids),
                'duplicate or invalid turn IDs')
        return results

    def rebind(self,key,target,rollout):
        require(not any(self.pages('thread/loaded/list')),'active writer')
        row=self.read(key)
        require(row['status']['type']=='notLoaded' and norm(row['path'])==rollout,'thread state')
        request=dict(threadId=key,cwd=str(target),runtimeWorkspaceRoots=[str(target)])
        result=self.call('thread/resume',**request,excludeTurns=True)
        t=result['thread']
        require(t['id']==key and norm(t['path'])==rollout and norm(result['cwd'])==target
                and list(map(norm,result['runtimeWorkspaceRoots']))==[target],'resume identity or roots')
        require(any(key in page for page in self.pages('thread/loaded/list')),'not loaded')
        env,=t['environments']
        require(env['environmentId']=='local','nonlocal environment')
        assignment=dict(environmentId=env['environmentId'],cwd=str(target),runtimeWorkspaceRoots=[str(target)])
        require(self.call('thread/settings/update',threadId=key,cwd=str(target),environments=[assignment])=={},'settings')
        require(self.call('thread/unsubscribe',threadId=key)['status']=='unsubscribed','unsubscribe')

@contextmanager
def server(binary,home,cwd,*,isolated_env=None):
    p=subprocess.Popen([binary,'app-server','--stdio','--log-dir',str(home/'log')],env=environment(clean(home)) if isolated_env is None else isolated_env,
                         cwd=clean(cwd),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    try:
        yield RPC(p)
    finally:
        p.stdin.close()
        p.wait(timeout=45)
        p.stdout.close()
