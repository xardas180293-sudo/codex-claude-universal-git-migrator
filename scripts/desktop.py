"""Same-ID desktop reconciliation on a separate, pinned backup only."""
import contextlib, json, os, re, sqlite3, uuid
from pathlib import Path
from native import clean,identity,require,sha
from sessions import readonly,create,wait_closed
from thread_identity import _unique

MATRIX='worktree-starting-state-by-project'
PREFS='worktree-repository-preferences'
HINTS='thread-workspace-root-hints'
ASSIGNMENTS='thread-project-assignments'
ASSOCIATIONS='app-server-project-id-by-legacy-project-id-by-host'
CHANGED=('local-projects',MATRIX,PREFS,HINTS)
SINGLE_PROJECT=('local-projects',ASSIGNMENTS,ASSOCIATIONS)

def desktop_fields(keys):
    """Resolve six pinned (scope, key) pairs. The client stores the owner in two different places."""
    require(set(keys)=={*CHANGED,ASSIGNMENTS,ASSOCIATIONS},'unexpected desktop fields')
    require(all(isinstance(pair,list) and len(pair)==2 and all(isinstance(s,str) for s in pair)
                for pair in keys.values()),'invalid desktop binding')
    owner=any(s.startswith('electron-owner-') for pair in keys.values() for s in pair)
    if owner:
        match=re.fullmatch(r'electron-owner-atoms:([0-9a-f]{64})',keys[MATRIX][0])
        require(match and keys[MATRIX][1]==MATRIX,'invalid desktop owner')
        for label,pair in keys.items():
            if label==MATRIX:continue
            name=f'electron-owner-value:{label}:{match[1]}' if label in (PREFS,HINTS) else label
            require(pair==['global',name],'mismatched desktop owner or field')
    else:
        require(all(name==label or name.endswith(':'+label) for label,(_,name) in keys.items()),
                'wrong desktop key')
    return {tuple(pair):label for label,pair in keys.items()},owner

def _members(ctx,thread):
    members=set(ctx['members'])
    require(identity(thread) in members and len(members)==len(ctx['members']) and
            all(identity(k)==k for k in members),'invalid member')
    return members

def check_members(plan,assigned,associations,owner):
    ctx=plan['desktop']
    legacy,project=ctx['legacy'],ctx['projectId']
    host='local:'+str(clean(plan['home'])) if owner else 'local'
    require(associations.get(host,{}).get(legacy)==project and
            all(legacy not in ids or ids[legacy]==project for ids in associations.values()),'wrong project')
    members=_members(ctx,plan['thread'])
    bound=set()
    for k,value in assigned.items():
        target=value.get('projectId') if isinstance(value,dict) else value
        if target not in (legacy,project):continue
        if owner:
            require(isinstance(value,dict) and value.get('projectKind')=='local' and target==legacy,
                    'unexpected desktop assignment')
        else:
            require(isinstance(value,str),'invalid desktop assignment')
        bound.add(k)
    require(bound==members,'unknown project member')
    return members

def is_single(keys):
    return keys=={label:['global',label] for label in SINGLE_PROJECT}

def _rows(db,fields,*,single=False):
    rows={}
    for (scope,name),label in fields.items():
        result=db.execute('select value from settings where scope=? and key=?',(scope,name)).fetchmany(2)
        require(len(result)==1,'missing or ambiguous desktop field')
        raw=result[0][0]
        obj=json.loads(raw,object_pairs_hook=_unique if single else None)
        if single:
            # Match the diagnostic reader's finite-number and Unicode checks.
            json.dumps(obj,ensure_ascii=False,allow_nan=False).encode()
        rows[label]=(scope,name,raw,obj)
    return rows

def read_single(db,ctx,thread,cwd,host):
    """26.1218 single-project store. Only an exact global plan opts in."""
    expected={('global',label):label for label in SINGLE_PROJECT}
    require(is_single(ctx['keys']) and 'hintMembers' not in ctx and isinstance(ctx['members'],list) and
            all(isinstance(k,str) for k in ctx['members']) and
            all(isinstance(ctx[k],str) and ctx[k] for k in ('legacy','projectId')),'invalid single-project plan')
    # The diagnostic input is a closed export. Never open its historical paths.
    require(isinstance(host,str) and host.startswith('local:') and
            all(isinstance(p,str) and Path(p).is_absolute() and '..' not in Path(p).parts
                for p in (host[6:],cwd)),'invalid single-project host or root')
    bindings={*CHANGED,ASSIGNMENTS,ASSOCIATIONS}
    for scope,name in db.execute('select scope,key from settings'):
        require(isinstance(name,str) and isinstance(scope,str),'invalid desktop field name')
        # Owner-value names embed the label between colons. The matrix may
        # instead have a plain name under a different owner scope.
        if bindings.intersection(name.casefold().split(':')):
            require((scope,name) in expected,'additional desktop binding')
    rows=_rows(db,expected,single=True)
    members=_members(ctx,thread)
    legacy=ctx['legacy']
    roots=rows['local-projects'][3]
    require(rows[ASSOCIATIONS][3]=={host:{legacy:ctx['projectId']}} and
            rows[ASSIGNMENTS][3]=={k:dict(projectKind='local',projectId=legacy) for k in members} and
            isinstance(roots,dict) and set(roots)=={legacy} and isinstance(roots[legacy],dict) and
            roots[legacy].get('rootPaths')==[cwd],'unexpected single-project binding')
    return rows

def project_root(plan, binary, expected, target=None, *, live=False, recovering=False):
    """Keep the original app-server project for a single-thread local Desktop store."""
    import native, sessions
    ctx=plan['desktop']
    if not is_single(ctx['keys']):
        return
    home=clean(plan['home'])
    project=ctx['projectId']
    require(ctx['members']==[identity(plan['thread'])] and project and
            plan['from']==plan['repository'], 'single project requires one bound thread')
    if live:
        sessions.wait_closed()
    with readonly(sessions.profile(home)) as db:
        db.execute('pragma trusted_schema=off')
        roots=db.execute('select path from project_roots where project_id=?',(project,)).fetchall()
        others=db.execute('select id from threads where project_id=? and id!=? limit 1',
                          (project,plan['thread'])).fetchone()
        if recovering and target is not None and len(roots)==1 and native.norm(roots[0][0])==target:
            expected=target
        require(not others and len(roots)==1 and native.norm(roots[0][0])==expected,
                'app-server project changed')
        if target is not None:
            clean(target)
            require(not any(native.norm(path)==target and pid!=project for pid,path in
                            db.execute('select project_id,path from project_roots')),
                    'target belongs to another project')
    def checked(row,path):
        require(row['id']==project and len(row['roots'])==1 and
                native.norm(row['roots'][0]['path'])==path,'native project mismatch')
        return row
    with native.server(binary,home,target or expected) as rpc:
        before=checked(rpc.call('project/read',projectId=project)['project'],expected)
        if target is not None and expected!=target:
            after=checked(rpc.call('project/update',projectId=project,
                                   roots=[dict(path=str(target))])['project'],target)
            require(all(after[k]==before[k] for k in ('name','metadata','createdAt')),
                    'native project metadata changed')
    if live:
        sessions.wait_closed()
    if target is None or expected==target:
        return
    with native.server(binary,home,target) as rpc:
        checked(rpc.call('project/read',projectId=project)['project'],target)

def edit(db,plan):
    ctx=plan['desktop']
    legacy=ctx['legacy']
    project=ctx['projectId']
    old=Path(plan['repository'])
    new=clean(plan['target'])
    require(old.is_absolute() and old!=new and project and legacy,'invalid root map')
    if is_single(ctx['keys']):
        rows=read_single(db,ctx,plan['thread'],str(old),'local:'+str(clean(plan['home'])))
        rows['local-projects'][3][legacy]['rootPaths']=[str(new)]
        return _write(db,rows,('local-projects',))
    fields,owner=desktop_fields(ctx['keys'])
    rows=_rows(db,fields)
    def data(label):return rows[label][3]
    assigned=data(ASSIGNMENTS)
    roots=data('local-projects')
    members=check_members(plan,assigned,data(ASSOCIATIONS),owner)
    require(roots[legacy]['rootPaths']==[str(old)] and
            not any(str(new) in x.get('rootPaths',[]) for x in roots.values()),'desktop roots changed')
    roots[legacy]['rootPaths']=[str(new)]
    matrix=data(MATRIX)
    names=[k for k in matrix if json.loads(k)==['local',old.as_posix()]]
    target=json.dumps(['local',new.as_posix()],separators=(',',':'))
    require(len(names)==1 and not any(json.loads(k)==['local',new.as_posix()] for k in matrix),'worktree binding collision')
    matrix[target]=matrix.pop(names[0])
    prefs=data(PREFS)
    found=[x for x in prefs if x['hostId']=='local' and Path(x['root'])==old]
    require(len(found)==1 and Path(found[0]['commonDir'])==old/'.git' and
            not any(Path(x['root'])==new for x in prefs),'common directory mismatch')
    found[0].update(root=str(new),commonDir=str(new/'.git'))
    hints=data(HINTS)
    used={k for k,v in hints.items() if Path(v)==old}
    if 'hintMembers' in ctx:
        # A thread can have a pinned workspace hint without a desktop assignment.
        pinned=ctx['hintMembers']
        require(isinstance(pinned,list) and used and len(pinned)==len(used) and set(pinned)==used and
                all(identity(k)==k and (k in members or k not in assigned) for k in used),
                'changed or foreign thread root hint')
    else:
        require(used and used<=members,'foreign thread root hint')
    for k in used:hints[k]=str(new)
    _write(db,rows,CHANGED)

def _write(db,rows,labels):
    for label in labels:
        scope,name,before,obj=rows[label]
        after=json.dumps(obj,ensure_ascii=False,separators=(',',':'))
        cursor=db.execute('update settings set value=? where scope=? and key=? and value=?',(after,scope,name,before))
        require(cursor.rowcount==1,'stale setting')
        require(db.execute('select value from settings where scope=? and key=?',(scope,name)).fetchone()==(after,),'desktop readback')
    require(db.execute('pragma quick_check').fetchall()==[('ok',)],'integrity')

def backup(source,dest):
    require(not dest.exists() and dest.resolve()==dest,'destination exists')
    with readonly(source) as src,contextlib.closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)
        require(dst.execute('pragma quick_check').fetchall()==[('ok',)],'corrupt source')
        dst.execute('pragma journal_mode=delete')

def prepare(plan,journal):
    # No settings write on any running desktop. Unknown schemas or member sets stop here.
    src=clean(plan['home'])/'.codex-global-state.sqlite'
    expected=plan['desktop']['sha256']
    def closed():
        require(src.stat().st_nlink==1 and
                not any(os.path.lexists(str(src)+suffix) for suffix in ('-wal','-shm','-journal')),
                'desktop busy or drifted')
    closed()
    require(sha(src)==expected,'changed desktop store')
    before=journal/'desktop-before.sqlite'
    after=journal/'desktop-staged.sqlite'
    # SQLite backup may rewrite the change counter and schema cookie. Undo must
    # restore the exact reviewed bytes so that a later cutover still verifies.
    from sessions import copy_verified
    copy_verified(src,before,expected)
    backup(before,after)
    with contextlib.closing(sqlite3.connect(after)) as db:
        db.execute('pragma trusted_schema=OFF')
        require(not db.execute("select 1 from sqlite_master where type='trigger'").fetchone(),'unreviewed trigger')
        db.execute('begin immediate')
        try:
            edit(db,plan)
            db.commit()
        except BaseException:
            db.rollback()
            raise
    closed()
    require(sha(src)==sha(before)==expected,'concurrent desktop change')
    return dict(source=expected,before=sha(before),after=sha(after))

def swap(plan,journal,receipt,undo=False,isolated=False):
    # Compare-and-swap only the already verified copy. No SQL edits to production.
    from sessions import copy_verified
    root=clean(plan['home'])
    src=root/'.codex-global-state.sqlite'
    staged=journal/('desktop-before.sqlite' if undo else 'desktop-staged.sqlite')
    expected=receipt['after'] if undo else receipt['source']
    def barrier():
        if not isolated:wait_closed()
        require(sha(src)==expected and src.stat().st_nlink==1 and
                all(not os.path.lexists(str(src)+suffix) for suffix in ('-wal','-shm','-journal')),
                'desktop busy or drifted')
    barrier()
    tmp=src.with_suffix('.'+uuid.uuid4().hex+'.prepared')
    digest=copy_verified(staged,tmp,receipt['before' if undo else 'after'])
    barrier()
    os.replace(tmp,src)
    require(sha(src)==digest,'replacement readback')
    return digest

def reopen(key):
    require(os.name=='nt','Windows desktop required')
    import winreg
    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,'codex') as handler:
        winreg.QueryValueEx(handler,'URL Protocol')
    os.startfile('codex://threads/'+identity(key))
    return dict(openRequested=True,desktopVerified=False)
