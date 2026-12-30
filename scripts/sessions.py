"""Same-ID snapshot, isolated restore and native cutover. No direct writes to the live thread store."""
from pathlib import Path
import contextlib, ctypes, hashlib, json, os, shutil, sqlite3, subprocess, sys
from native import windows_root, clean, identity, launcher, load_first_session_meta, norm, require, server, sha, contract

def read(p):
    return json.loads(clean(p).read_bytes())

def create(p,obj):
    with p.open('x',encoding='utf8',newline='\n') as f:
        json.dump(obj,f,ensure_ascii=False,sort_keys=True)
        f.flush()
        os.fsync(f.fileno())

def under(root,name):
    rel=Path(name)
    require(not rel.anchor and rel.parts and '..' not in rel.parts and ':' not in str(rel),'unsafe member')
    p=root/rel
    require(p.resolve()==p and p.is_relative_to(root),'indirect member')
    return p

def copy_verified(src,dst,digest=None):
    before=digest or sha(src)
    dst.parent.mkdir(parents=True,exist_ok=True)
    require(dst.resolve()==dst,'indirect destination')
    with clean(src).open('rb') as inp,dst.open('xb') as out:
        shutil.copyfileobj(inp,out,1024*1024)
        out.flush()
        os.fsync(out.fileno())
    require(sha(dst)==before==sha(src),'snapshot changed')
    return before

def profile(home):
    files=[f for f in home.glob('state_*.sqlite') if f.stem[6:].isdigit()]
    require(len(files)==1,'ambiguous or missing state schema')
    return clean(files[0])

def readonly(file):
    return contextlib.closing(sqlite3.connect(clean(file).as_uri()+'?mode=ro',uri=True))

def metadata(home,key):
    key=identity(key)
    home=clean(home)
    with readonly(profile(home)) as db:
        db.execute('pragma query_only=ON')
        db.execute('pragma trusted_schema=OFF')
        db.execute('begin')
        require({'id','rollout_path','cwd','archived'}<={r[1] for r in db.execute('pragma table_info(threads)')},'incompatible thread schema')
        row=db.execute('select rollout_path,cwd,archived from threads where id=?',(key,)).fetchall()
        require(len(row)==1,'missing or duplicate ID')
        path,cwd,archived=row[0]
        file=norm(path)
        require(archived in (0,1) and file.is_relative_to(home/('archived_sessions' if archived else 'sessions'))
                and '..' not in file.parts and file.name.endswith(key+'.jsonl'),'rollout owner')
        clean(file)
        first=load_first_session_meta(file)['payload']
        require(first['id']==key,'session identity')
        columns=[v[1] for v in db.execute('pragma table_info(thread_attachments)')]
        require({'id','thread_id','payload','identity_key'}<=set(columns),'unreviewed attachment schema')
        data=db.execute('select * from thread_attachments where thread_id=? order by id',(key,)).fetchall()
        return dict(id=key,rollout=file.relative_to(home).as_posix(),cwd=str(norm(cwd)),archived=bool(archived),
                    fork=first.get('forked_from_id'),fields=columns,attachments=data)

def _name_index(home,key,dest,members):
    """Keep only matching index records. A damaged lookup is not a damaged transcript."""
    import transfer
    from thread_identity import _unique
    index=home/'session_index.jsonl'
    if not os.path.lexists(index):
        return True
    transfer._ordinary(index)
    pin=sha(index)
    count=0
    rebuild=False
    with clean(index).open('rb') as stream,contextlib.ExitStack() as stack:
        for line in stream:
            try:
                obj=json.loads(line,object_pairs_hook=_unique)
            except (ValueError,UnicodeError,RecursionError):
                rebuild=True
                continue
            if not isinstance(obj,dict) or obj.get('id')!=key:
                continue
            if not count:
                out=stack.enter_context((dest/index.name).open('xb'))
            count+=1
            out.write(line)
        if count:
            out.flush()
            os.fsync(out.fileno())
    require(pin==sha(index),'metadata drift')
    if count:
        members[index.name]=sha(dest/index.name)
    return rebuild or count!=1


def snapshot(home,key,dest,attachments,sidecars=None,attachment_hashes=None):
    import reindex, transfer
    key=identity(key)
    home=clean(home)
    require(dest.is_absolute() and not dest.exists() and dest.resolve()==dest and not dest.is_relative_to(home),'snapshot must be new and external')
    meta=metadata(home,key)
    require(not meta['archived'],'archived or missing source')
    require(isinstance(attachments,list) and len({Path(p) for p in attachments})==len(attachments),
            'attachment mismatch')
    if attachment_hashes is not None:
        require(isinstance(attachment_hashes,dict) and set(attachment_hashes)==set(attachments),'attachment mismatch')
    for rel in attachments:
        require(Path(rel).parts[:1]==('attachments',),'non-attachment file')
        source=under(home,rel)
        transfer._ordinary(source)
        if attachment_hashes is not None:
            require(sha(source)==attachment_hashes[rel],'attachment mismatch')
    src=under(home,meta['rollout'])
    transfer._ordinary(src)
    reindex.history_members(home,src,key,sidecars or {})
    dest.mkdir(mode=0o700)
    members=reindex.history_members(home,src,key,sidecars or {},dest)
    for rel in [meta['rollout'],*attachments]:
        if rel!=meta['rollout']:
            require(Path(rel).parts[0]=='attachments','non-attachment file')
        members[rel]=copy_verified(under(home,rel),under(dest,rel),(attachment_hashes or {}).get(rel))
    rebuild=_name_index(home,key,dest,members)
    require(metadata(home,key)==meta and sha(home/meta['rollout'])==members[meta['rollout']],'metadata drift')
    require(all(sha(home/rel)==members[rel] for rel in attachments) and
            all(sha(home/name)==pin for name,pin in (sidecars or {}).items()),'metadata drift')
    create(dest/'manifest.json',dict(meta=meta,members=members,rebuildNameIndex=rebuild))
    return sha(dest/'manifest.json')

def restore(snapshot_dir,expected,dest,binary,cwd,*,offline_provider=None):
    import reindex
    # The server builds a new index. Only the matching attachment rows are imported offline.
    snap=clean(snapshot_dir)
    require(sha(snap/'manifest.json')==expected and dest.resolve()==dest and not dest.exists(),'invalid snapshot or existing recovery home')
    d=read(snap/'manifest.json')
    m=d['meta']
    key=identity(m['id'])
    require(not m['archived'] and m['rollout'] in d['members'],'archived or missing source')
    require(Path(m['rollout']).parts[:1]==('sessions',) and m['rollout'].endswith(key+'.jsonl'),'rollout owner')
    sides={n:h for n,h in d['members'].items() if n in reindex._SCHEMAS}
    require(sha(under(snap,m['rollout']))==d['members'][m['rollout']],'snapshot changed')
    reindex.history_members(snap,under(snap,m['rollout']),key,sides)
    if offline_provider is not None:
        import re
        require(re.fullmatch('[a-z0-9_-]+',offline_provider) and offline_provider!='openai' and
                load_first_session_meta(snap/m['rollout'])['payload'].get('model_provider')==offline_provider,
                'unbound offline provider')
    dest.mkdir(mode=0o700)
    if offline_provider:
        # Rehearse a named provider without copying credentials, connection settings
        # or a live endpoint. No request is made to the intentionally inert address.
        with (dest/'config.toml').open('x',encoding='utf8') as config:
            config.write(f'model_provider="{offline_provider}"\n[model_providers.{offline_provider}]\n'
                         'name="Offline"\nbase_url="http://127.0.0.1:1/v1"\nwire_api="responses"\n')
    for rel,pin in d['members'].items():
        require(rel in (m['rollout'],'session_index.jsonl',*sides) or Path(rel).parts[:1]==('attachments',),'unexpected snapshot content')
        if rel=='session_index.jsonl' and d.get('rebuildNameIndex'):
            require(sha(under(snap,rel))==pin,'snapshot changed')
            continue
        copy_verified(under(snap,rel),under(dest,rel),pin)
    with server(binary,dest,cwd) as api:
        row=api.read(key)
        require(norm(row['path'])==dest/m['rollout'],'restore path')
        if sides:
            expected_turns=reindex._records(dest/m['rollout'],key)[0]
            got=[t['id'] for page in api.pages('thread/turns/list',threadId=key,sortDirection='asc',
                                                itemsView='notLoaded') for t in page]
            require(got==expected_turns,'native turn order differs from rollout')
    if d.get('rebuildNameIndex'):
        import datetime
        with readonly(profile(dest)) as db:
            rows=db.execute('SELECT title,updated_at_ms FROM threads WHERE id=?',(key,)).fetchall()
            require(len(rows)==1,'missing or duplicate ID')
            title,stamp=rows[0]
        date=datetime.datetime.fromtimestamp(stamp/1000,datetime.timezone.utc)
        entry=dict(id=key,thread_name=title or row.get('preview') or key,
                   updated_at=date.isoformat(timespec='milliseconds').replace('+00:00','Z'))
        if not os.path.lexists(dest/'session_index.jsonl'):
            create(dest/'session_index.jsonl',entry)
        require(read(dest/'session_index.jsonl')==entry,'conflicting session name index')
    if m['attachments']:
        with contextlib.closing(sqlite3.connect(profile(dest))) as db,db:
            fields=[x[1] for x in db.execute('pragma table_info(thread_attachments)')]
            require(fields==m['fields'],'attachment schema mismatch')
            for record in m['attachments']:
                require(record[fields.index('thread_id')]==key,'foreign attachment')
                db.execute('insert into thread_attachments values('+','.join('?'*len(fields))+')',record)
            require(db.execute('pragma quick_check').fetchone()==('ok',),'attachment integrity')
    restored=metadata(dest,key)
    require(json.loads(json.dumps(restored['attachments']))==m['attachments'] and
            restored['fork']==m['fork'] and restored['rollout']==m['rollout'],'attachment or identity mismatch')
    return key

def compare_branches(a,b):
    # Compare complete sanitized turn/item records, not display titles or paths.
    require(a['id']!=b['id'] and b.get('fork')==a['id'],'unrelated sessions')
    result={}
    for field in ('turns','items'):
        left,right=a[field],b[field]
        n=0
        for x,y in zip(left,right):
            if x!=y:break
            n+=1
        require(n>0,'unverified common history')
        result[field]=dict(shared=n,originalOnly=len(left)-n,forkOnly=len(right)-n)
    return dict(result,decision='preserve-both',archiveApproved=False)

def process_ids():
    require(os.name=='nt','desktop process gate requires Windows')
    import csv,io
    task=clean(Path(windows_root('Desktop process gate'))/'System32/tasklist.exe')
    rows=list(csv.reader(io.StringIO(subprocess.check_output([task,'/FO','CSV','/NH'],timeout=30).decode('mbcs',errors='replace'))))
    require(rows and all(len(r)>=2 and r[1].isdigit() for r in rows),'process inventory unavailable')
    return [int(r[1]) for r in rows if r[0].lower() in ('codex.exe','chatgpt.exe')]

def wait_closed(wait=False):
    pids=process_ids()
    if pids and wait:
        from ctypes import wintypes as w
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD]
        kernel.OpenProcess.restype=w.HANDLE
        kernel.WaitForMultipleObjects.argtypes=[w.DWORD,ctypes.POINTER(w.HANDLE),w.BOOL,w.DWORD]
        kernel.CloseHandle.argtypes=[w.HANDLE]
        handles=[]
        try:
            require(len(pids)<=64,'close desktop normally before retry')
            for pid in pids:
                h=kernel.OpenProcess(0x00100000,False,pid)
                require(h,'cannot observe normal process exit')
                handles.append(h)
            require(kernel.WaitForMultipleObjects(len(handles),(w.HANDLE*len(handles))(*handles),True,0xffffffff)==0,'writer wait failed')
        finally:
            for h in handles:kernel.CloseHandle(h)
    require(not process_ids(),'active writer or desktop process')
    return len(pids)

def confirm_event(file,offset,key,target):
    with file.open('rb') as f:
        f.seek(offset)
        events=[json.loads(line)['payload'] for line in f]
    require(events and all(x.get('type')=='thread_settings_applied' and x.get('thread_id')==key for x in events),'unexpected concurrent append')
    state=events[-1]['thread_settings']
    require(norm(state['cwd'])==target and list(map(norm,state['runtime_workspace_roots']))==[target],'settings did not persist')
    return len(events)

def verify_roots(file,key,target,before):
    roots=before.get('runtimeWorkspaceRoots')
    if roots is None:
        # Legacy read may omit workspace roots. Check the last persisted
        # assignment for this ID instead of trusting the displayed cwd.
        with file.open('rb') as stream:
            for raw in stream:
                ev=json.loads(raw).get('payload',{})
                if ev.get('type')=='thread_settings_applied' and ev.get('thread_id')==key:
                    roots=ev['thread_settings'].get('runtime_workspace_roots')
    require(roots and list(map(norm,roots))==[target],'stale workspace roots')

def bind(binary,home,key,old,target,history,limit=50,live=False):
    def idle():
        if live:wait_closed()
    idle()
    meta=metadata(home,key)
    require(not meta['archived'] and norm(meta['cwd']) in (old,target),'stale binding')
    file=home/meta['rollout']
    size=file.stat().st_size
    with server(binary,home,target) as api:
        before=api.read(key)
        require(norm(before['path'])==file and norm(before['cwd']) in (old,target),'unexpected previous root')
        require(api.history(key,limit)==history,'history mismatch before resume')
        already=norm(before['cwd'])==target
        if already:
            verify_roots(file,key,target,before)
        else:
            api.rebind(key,target,file)
    idle()
    delta=0 if already else confirm_event(file,size,key,target)
    with server(binary,home,target) as api:
        row=api.read(key)
        require(norm(row['cwd'])==target and norm(row['path'])==file and row['status']['type']=='notLoaded','restart reverted path')
        verify_roots(file,key,target,row)
        require(api.history(key,limit)==history,'restart changed history')
    idle()
    require(norm(metadata(home,key)['cwd'])==target,'index mismatch')
    return dict(id=key,verified=True,history=history,events=delta,reused=already)
