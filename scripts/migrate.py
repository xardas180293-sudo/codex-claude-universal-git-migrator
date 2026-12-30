"""Migration coordinator. Explicit, pinned operations only. Never executes project commands."""
import argparse, contextlib, hashlib, json, os, re, sys, time
from pathlib import Path
sys.dont_write_bytecode=True
sys.path.insert(0,str(Path(__file__).resolve().parent))
import secure_io
import desktop, native, sessions, transfer, resources
from native import clean, identity, require, sha, norm
from sessions import read, create

import importlib
import portable_layout as layout
VERSION='3.4.0-rc.6'
PLUGINS={
    'workspace_probe':('workspace-review',''),
    'export_review':('export-review',''),
    'porter_review':('porter-review',''),
    'loss_review':('loss-review',''),
    'bridge_review':('bridge-review',''),
    'format_review':('format-review',''),
    'snapshot_review':('snapshot-review',''),
    'image_index':('image-review',''),
    'rewrite_review':('rewrite-review','rewrite-stage'),
    'normalize_review':('normalize-review',''),
    'converter_review':('converter-review',''),
    'tool_map':('tool-map',''),
    'patch_review':('patch-review','patch-stage patch-rollback'),
    'handoff':('handoff-review handoff-resume','handoff-save'),
    'cozempic_preview':('cozempic-review','cozempic-preview'),
    'bundle_check':('bundle-check-review','bundle-check'),
    'capsule':('capsule-inspect',''),
    'skill_compare':('skill-compare',''),
    'session_index':('session-index session-roots','session-register session-unregister'),
    'backup_inspect':('backup-inspect',''),
    'google_packages':('google-review google-check','google-stage'),
    'client_matrix':('matrix-review matrix-check','matrix-transfer matrix-rollback'),
    'postgres_drill':('postgres-review','postgres-drill'),
    'transcript_archive':('transcript-archive-review','transcript-archive-stage'),
    'cursor_restore':('cursor-restore-review','cursor-restore-stage'),
    'claude_reindex':('claude-index-review','claude-index-stage'),
    'delivery_review':('delivery-review delivery-receive','delivery-stage'),
    'txcript_pack':('txcript-pack-review','txcript-pack-stage'),
    'mode_stage':('modes-review','modes-stage'),
    'original_read':('original-read',''),
    'original_matrix':('original-matrix original-check',''),
    'vault':('vault-review','vault-backup vault-restore vault-rollback'),
    'hub_install':('install-review','install-stage install-rollback'),
    'rulesync_preview':('rulesync-review reference-review','rulesync-preview reference-preview'),
    'rebuild':('recovery-tools','recovery-snapshot recovery-verify recovery-extract'),
    'repair':('repair-review','repair-stage'),
    'capsule_export':('capsule-export-review','capsule-export-stage'),
    'transcript_tools':('transcript-review','transcript-convert'),
    'skill_bundle':('bundle-review','bundle-export bundle-import bundle-update bundle-rollback'),
    'runtime_backup':('runtime-review','runtime-pack runtime-restore'),
    'reindex':('reindex-review','reindex-stage reindex-rollback'),
    'desktop_scope':('desktop-scope',''),
    'continuity':('exchange-review continuity-review desktop-review adapters','exchange checkpoint convert isolate-incomplete verify-checkpoint restore-checkpoint quarantine'),
    'configuration':('config-review','config-stage config-check config-rollback'),
    'drill':('drill-inspect','drill-backup drill-restore drill-check drill-rollback'),
    'doctor':('doctor guard','recover treat reload'),
    'formats':('formats-review','formats-stage'),
    'extra_readers':('readers-review','readers-stage'),
    'resources':('environment-review','environment-backup environment-stage')
}
if layout.STANDALONE:
    PLUGINS={k:v for k,v in PLUGINS.items() if k in layout.STANDALONE_MODULES}
    PLUGINS['continuity']=('exchange-review continuity-review adapters','exchange convert')
READ={a:m for m,(ops,_) in PLUGINS.items() for a in ops.split()}
WRITE={a:m for m,(_,ops) in PLUGINS.items() for a in ops.split()}
def dispatch(module,p,action):
    if module in ('transcript_stream','transcript_archive'):
        cfg=p.get('transcriptArchive')
        if (type(cfg) is dict and (cfg.get('source'),cfg.get('target')) in
                (('codex','claude'),('claude','codex')) and
                set(cfg)=={'source','target','file','root','closed','sha256'}):
            # Direct portable requests never depend on an external reader.
            import transcript_stream
            return transcript_stream.run(p,action,effective=dict(cfg,target='stream',convertTo=cfg['target']))
    if action in ('session-roots','session-register','session-unregister'):
        import session_index
        return session_index.registration(p,action)
    if action in ('session-index','backup-inspect','exchange','exchange-review'):
        key = {'session-index':'sessionIndex','backup-inspect':'backupInspect'}.get(action,'exchange')
        opts = dict(p[key])
        require(not {'owner','journal'} & opts.keys(), 'owner and journal belong to outer plan')
        if key == 'exchange':
            opts.update(journal=p['journal'])
            op = opts.get('operation')
            if action == 'exchange-review':
                require(op in ('plan','verify','package','restore','rollback'), 'unknown exchange')
                require('approved' not in opts or opts['approved'] is True, 'invalid approval')
            else:
                require(op in ('package','restore','rollback') and opts.get('approved') is True,
                        'explicit exchange approval required')
        try:
            handler = importlib.import_module(module)
            if key == 'exchange':
                return handler.run(dict(opts,owner=p['owner']),preview=action=='exchange-review')
            return handler.run(dict(opts,owner=p['owner']))
        except ModuleNotFoundError as e:
            raise ValueError('missing local dependency: '+str(e.name)) from None
    if module=='resources':return resources.environment(p,action)
    return importlib.import_module(module).run(p,action)

def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

PLAN_FIELDS = frozenset("""
attachmentHashes attachments backupInspect bridgeReview bundle bundleCheck capsule capsuleExport
claudeReindex cli cliSha256 clientMatrix configuration continuity converterReview coordinator
cozempicPreview cursorRestore cutoverAllowed delivery deliveryReceipt desktop desktopScope doctor
drill environment exchange excludeRegenerable exportReview formatReview formats from gitAlternate
googlePackages handoff home imageReview installation journal matrixPin modeTransfer
normalizeReview offlineProject offlineProvider originalRead originalRepositories originalRoot
originalRuntimeRoot originalSurface owner patchReview porterReview postgres readers
rebuild recoveryTip reindex reindexPin repair repository resources resumeLoss
rewriteReview rulesyncReference runtimeBackup schema sessionIndex
sessionRoots sessionSha256 sidecars skillCompare snapshotReview target teleportDryRun thread
toolMap transcriptArchive txcriptPack vault venvPolicy workspaceProbe worktrees
""".split())

def validate_structure(p, action):
    """Check core input before routing, acquiring a lock or writing a receipt."""
    required = ['schema', 'owner', 'journal']
    session = action in ('snapshot', 'rehearse', 'cutover', 'rollback', 'reopen')
    transfer.require_fields(p, action, ())
    if (session or action in ('files', 'check-files', 'rollback-files') or action.startswith('drill-')
            or {'repository', 'target', 'worktrees', 'gitAlternate', 'thread', 'venvPolicy'} & p.keys()
            or (action == 'inspect' and 'resources' not in p)):
        required.extend(['repository', 'target'])
    if session or 'thread' in p:
        required.extend(['thread', 'from', 'home', 'cliSha256', 'sessionSha256'])
        if session or action in ('review', 'inspect'):
            required.append('cli')
    if action == 'snapshot':
        required.append('attachments')
    if action in ('resources', 'restore-resources', 'rollback-resources'):
        required.append('resources')
    if action.startswith('drill-'):
        required.append('drill')
    transfer.require_fields(p, action, required)
    unknown = set(p) - PLAN_FIELDS
    if unknown:
        import difflib
        field = sorted(unknown)[0]
        near = difflib.get_close_matches(field, sorted(PLAN_FIELDS), n=1)
        transfer.plan_error(action, field if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,40}', field) else 'plan',
                            'unknown field' + (', did you mean ' + near[0] + '?' if near else ', check the plan schema'))
    error = transfer.plan_error
    if type(p['schema']) is not int or p['schema'] != 1:
        error(action, 'schema', 'expected integer 1')
    for key in ('owner', 'journal'):
        transfer.plan_text(p[key], action, key)
    if 'repository' in required:
        transfer._plan(p, action)
    if 'thread' in p:
        for key in ('thread', 'home', 'from', 'cliSha256', 'sessionSha256', 'cli'):
            if key in p:
                transfer.plan_text(p[key], action, key)
        for key in ('cliSha256', 'sessionSha256'):
            if not re.fullmatch('[a-f0-9]{64}', p[key]):
                error(action, key, 'expected a 64-digit lowercase SHA-256 digest')
        if p['from'] not in (p['repository'], *p.get('worktrees', {})):
            error(action, 'from', 'must match repository or a worktrees source')
        if 'cutoverAllowed' in p and type(p['cutoverAllowed']) is not bool:
            error(action, 'cutoverAllowed', 'expected a boolean')
        if 'attachments' in p and (type(p['attachments']) is not list or
                                    not all(type(v) is str for v in p['attachments'])):
            error(action, 'attachments', 'expected a list of path strings')
    for key in ('resources', 'drill', 'installation', 'continuity'):
        if key in p and type(p[key]) is not dict:
            error(action, key, 'expected an options object')
    if action.startswith('drill-'):
        options = p['drill']
        for field in ('reviewed', 'quiescent'):
            if options.get(field) is not True:
                error(action, 'drill.' + field, 'review and writer exclusion required, expected true')
        if type(options.get('profile')) is not dict or not options['profile']:
            error(action, 'drill.profile', 'expected a non-empty project restart profile object')
    if 'resources' in p:
        for key in ('root', 'target'):
            if key not in p['resources']:
                error(action, 'resources.' + key, 'missing required field')
            transfer.plan_text(p['resources'][key], action, 'resources.' + key)


def validate(p, *, cold=False, action='validate'):
    validate_structure(p, action)
    if layout.STANDALONE:
        layout.check_plan(p)
    try:
        j=clean(str(layout.local_path(p['journal'])))
    except (ValueError, OSError, RuntimeError):
        transfer.plan_error(action, 'journal', 'use an existing direct local directory')
    require(j.is_dir() and j!=Path(j.anchor),'journal path')
    for profile in (Path.home()/'.codex',Path.home()/'.claude',Path.home()/'.agents',
                    *(Path(os.environ[k]).resolve() for k in ('CODEX_HOME','CLAUDE_CONFIG_DIR') if os.environ.get(k))):
        require(not (j.is_relative_to(profile) or profile.is_relative_to(j)),'profile journal')
    for s in [p.get('repository'),p.get('target'),*p.get('worktrees',{}),*p.get('worktrees',{}).values(),str(j)]:
        if not s:continue
        f=layout.local_path(s)
        require(f.is_absolute() and '..' not in f.parts and f.resolve()==f and f!=Path(f.anchor),'non-canonical root')
        if s!=str(j) or s in (p.get('repository'),p.get('target'),*p.get('worktrees',{}),*p.get('worktrees',{}).values()):
            require(not (j.is_relative_to(f) or f.is_relative_to(j)),'overlapping journal')
        from release_scope import PROTECTED_WORKTREES
        for k in PROTECTED_WORKTREES:
            guard=Path.home()/'.codex/worktrees'/k
            require(not (f.is_relative_to(guard) or guard.is_relative_to(f)),'protected workspace')
    if 'thread' in p:
        identity(p['thread'])
        require(p['cliSha256'] and p['sessionSha256'],'unbound version')
        require(p['from'] in {p['repository']:p['target'],**p.get('worktrees',{})},'unknown worktree')
        home=Path(p['home']) if cold else clean(p['home'])
        require(home.is_absolute() and home.resolve()==home and home!=Path(home.anchor),'indirect profile')
        require(not (j.is_relative_to(home) or home.is_relative_to(j)),'profile overlap')
        for f in (p['repository'],p['target'],*p.get('worktrees',{}),*p.get('worktrees',{}).values()):
            allowed=(f in p.get('worktrees',{}) and Path(f).is_relative_to(home/'worktrees')
                     and len(Path(f).relative_to(home/'worktrees').parts)>=2
                     and f not in (p['repository'],p['target'],*p.get('worktrees',{}).values()))
            require(allowed or (not home.is_relative_to(f) and not Path(f).is_relative_to(home)),'global profile migration')
    return j

def mapping(p):
    source=Path(p['from'])
    return source,clean({p['repository']:p['target'],**p.get('worktrees',{})}[p['from']])

def inspect(p):
    result={'owner':p['owner'],'plan':digest(p),'writes':False}
    if 'repository' in p:
        result['git']=transfer.inventory(p)
    if 'resources' in p:
        result['resources']=resources.review(p)
    if 'thread' in p:
        key=identity(p['thread'])
        home=clean(p['home'])
        state=sessions.metadata(home,key)
        require(not state['archived'] and norm(state['cwd'])==Path(p['from']),'archived, missing or different checkout')
        require(sha(home/state['rollout'])==p['sessionSha256'],'rollout moved')
        native.launcher(p['cli'],p['cliSha256'])
        result.update(thread=key,attachmentRecords=len(state['attachments']),writerCheck='required-at-cutover')
    return result

def select_review(plan):
    """Infer a non-mutating entry from actual bound inputs, never from chat text."""
    fields = {
        "capsuleExport":"capsule-export-review",
        "workspaceProbe":"workspace-review",
        "exportReview":"export-review",
        "rulesyncReference":"reference-review",
        "porterReview":"porter-review",
        "resumeLoss":"loss-review",
        "bridgeReview":"bridge-review",
        "formatReview":"format-review",
        "snapshotReview":"snapshot-review",
        "imageReview":"image-review",
        "rewriteReview":"rewrite-review",
        "normalizeReview":"normalize-review", "converterReview":"converter-review", "toolMap":"tool-map",
        "patchReview":"patch-review", "handoff":"handoff-review",
        "cozempicPreview":"cozempic-review",
        "bundleCheck":"bundle-check-review", "capsule":"capsule-inspect",
        "sessionRoots":"session-roots", "skillCompare":"skill-compare", "sessionIndex":"session-index",
        "backupInspect":"backup-inspect", "exchange":"exchange-review",
        "postgres": "postgres-review", "transcriptArchive": "transcript-archive-review",
        "claudeReindex": "claude-index-review", "delivery": "delivery-review", "deliveryReceipt":"delivery-receive",
        "cursorRestore": "cursor-restore-review",
        "txcriptPack": "txcript-pack-review", "modeTransfer": "modes-review",
        "originalRead": "original-read",
        "googlePackages": "google-review",
        "clientMatrix": "matrix-review", "originalRoot": "original-check",
        "vault": "vault-review", "installation": "install-review",
        "repair": "repair-review", "configuration": "config-review", "continuity": "continuity-review",
        "bundle": "bundle-review", "rebuild": "recovery-tools", "runtimeBackup": "runtime-review",
        "formats": "formats-review", "readers": "readers-review", "desktopScope": "desktop-scope",
        "reindex": "reindex-review", "doctor": "doctor", "drill": "drill-inspect",
        "environment": "environment-review",
    }
    selected = {k for k in fields if k in plan}
    if "repair" in selected:
        selected -= {"doctor", "reindex"}
    if "desktopScope" in selected:
        selected.discard("continuity")
    if "rebuild" in selected:
        selected.discard("drill")
    if not selected and ("repository" in plan or "resources" in plan):
        return "inspect"
    require(len(selected)==1, "ambiguous or missing scope: use a project set or separate reviews")
    key = selected.pop()
    if key == "continuity":
        sessions = plan[key].get("sessions", [])
        if type(sessions) is not list or any(type(s) is not dict for s in sessions):
            transfer.plan_error('review', 'continuity.sessions', 'expected a list of session objects')
        if any("renderer" in s for s in sessions):
            return "transcript-review"
    return fields[key]


def run(p,action,confirm=None,wait=False,*,trust_executables=None):
    if action == 'review':
        validate_structure(p, action)
        selected=select_review(p)
        return dict(run(p,selected), selectedReview=selected, writes=False)
    j=validate(p, action=action)
    if layout.STANDALONE:
        require(action in READ or action in WRITE or action in layout.READ_CORE+layout.WRITE_CORE,
                "operation not included in this distribution")
        require('thread' not in p and not p.get('cutoverAllowed'),"live bindings are not supported")
        require(p.get('installation',{}).get('component','program')=='program',"private runtime import is unavailable")
    if action in ('install-stage','install-rollback'):
        import hub_install
        hub_install._paths(p, action=action)
    # Check before the coordinator opens a lock, receipt or event log.
    scope = {'delivery-review':'delivery', 'delivery-stage':'delivery',
             'capsule-export-review':'capsuleExport','capsule-export-stage':'capsuleExport',
             'porter-review':'porterReview',
             'loss-review':'resumeLoss',
             'bridge-review':'bridgeReview',
             'format-review':'formatReview',
             'snapshot-review':'snapshotReview',
             'image-review':'imageReview',
             'rewrite-review':'rewriteReview','rewrite-stage':'rewriteReview',
             'normalize-review':'normalizeReview','converter-review':'converterReview',
             'handoff-save':'handoff','handoff-review':'handoff','handoff-resume':'handoff',
             'patch-review':'patchReview','patch-stage':'patchReview','patch-rollback':'patchReview','session-roots':'sessionRoots','session-register':'sessionRoots',
             'session-unregister':'sessionRoots','exchange': 'exchange', 'exchange-review':'exchange',
             'cozempic-preview':'cozempicPreview','cozempic-review':'cozempicPreview',
             'bundle-check':'bundleCheck','bundle-check-review':'bundleCheck'}.get(action)
    if scope:
        import continuity
        transfer.require_fields(p, action, (scope,))
        opts=p[scope]
        require(type(opts) is dict, 'expected options object')
        continuity._detached_folder(str(j))
        if scope=='capsuleExport':
            sources=Path(opts['originalRoot'])
            require(sources.is_absolute(), 'absolute original root required')
            sources=sources.resolve(strict=True)
            require(not j.is_relative_to(sources) and not sources.is_relative_to(j),
                    'journal overlaps original sources')
        if scope=='patchReview' and ('recover' in opts or action!='patch-review'):
            import patch_review
            patch_review.recovery_scope(p)
        if scope=='rewriteReview' and ('target' in opts or action=='rewrite-stage'):
            import rewrite_review
            rewrite_review.scope(p,action)
        if scope=='delivery':
            import delivery_review
            delivery_review.scope(p,action)
        if scope=='handoff':
            import handoff
            handoff.scope(p,action)
        if scope=='sessionRoots':
            import session_index
            session_index.registration_scope(p)
        if scope=='exchange':
            if os.path.lexists(j/'approved-plan.json'):
                secure_io.private_file(j/'approved-plan.json', journal=True)
                require(secure_io.read_json(j/'approved-plan.json', journal=True)=={'plan':digest(p),'owner':p['owner']},'foreign journal')
            else:
                require(not any(j.iterdir()), 'fresh exchange journal required')
        for key in ('root','store','packageJournal'):
            if key in opts:
                try:
                    bound=continuity._detached_folder(opts[key])
                except OSError:
                    raise ValueError('inaccessible detached input') from None
                require(not j.is_relative_to(bound) and not bound.is_relative_to(j), 'journal overlaps input')
        if scope=='exchange':
            require(not Path(opts['keyFile']).resolve().is_relative_to(j),'keep key separate')
            if opts.get('operation') in ('rollback','restore') and not opts.get('checkpointOnly'):
                require('packageJournal' in opts,'separate package journal required')
    if action in ('claude-index-review','claude-index-stage','postgres-review','postgres-drill'):
        field = 'postgres' if action.startswith('postgres-') else 'claudeReindex'
        require(set(p)=={'schema','owner','journal',field},'one detached operation per plan')
    if action in READ:return dict(dispatch(READ[action],p,action),plan=digest(p),writes=False)
    if action=='inspect':return inspect(p)
    token=digest(p)
    require(confirm==token,'confirm the exact reviewed plan')
    if action in ('cutover', 'rollback', 'reopen') and (
            p.get('coordinator') != p['owner'] or p.get('cutoverAllowed') is not True):
        transfer.plan_error(action, 'coordinator and cutoverAllowed',
                            'the owner must be coordinator and explicitly permit cutover')
    # A rejected source or changed recipient must not acquire even the journal lock.
    # Run again inside the protected operation to detect drift during acquisition.
    preflight = {'cursor-restore-stage':'cursor-restore-review',
                 'txcript-pack-stage':'txcript-pack-review','modes-stage':'modes-review',
                 'claude-index-stage':'claude-index-review','postgres-drill':'postgres-review',
                 'transcript-archive-stage':'transcript-archive-review',
                 'delivery-stage':'delivery-review','rewrite-stage':'rewrite-review'}
    if layout.STANDALONE:
        preflight.update({'convert':'continuity-review','transcript-convert':'transcript-review'})
    if action in WRITE and action in preflight:
        review = preflight[action]
        if action in ('modes-stage','txcript-pack-stage'):
            field = 'modeTransfer' if action == 'modes-stage' else 'txcriptPack'
            require(type(p[field]) is dict and 'sha256' in p[field], 'review and bind the artifact')
        if action=='cursor-restore-stage':
            options = p.get('cursorRestore')
            require(type(options) is dict and type(options.get('digest')) is str and
                    re.fullmatch('[0-9a-f]{64}',options['digest']), 'review and bind the selected Cursor sessions')
        if action=='claude-index-stage':
            require(type(p['claudeReindex']) is dict and 'digest' in p['claudeReindex'],'review and bind the index digest')
        inspected = dispatch(READ[review],p,review)
        if action=='cursor-restore-stage':
            require(inspected['digest']==options['digest'],'changed Cursor restore proposal')
    with transfer._lock(j,coordinator=True):
        if os.path.lexists(j/'steps.jsonl'):
            secure_io.private_file(j/'steps.jsonl', journal=True)
            require((j/'steps.jsonl').stat().st_nlink==1,'linked journal')
        with secure_io.coordinated(j):
            return recorded(p,j,action,token,wait,trust_executables)

def recorded(p,j,action,token,wait,trust_executables=None):
    path=j/'approved-plan.json'
    if not os.path.lexists(path):secure_io.create_json(path,{'plan':token,'owner':p['owner']})
    approved=secure_io.read_json(path, journal=True)
    permitted={token}
    if action=='reindex-rollback' and re.fullmatch('[a-f0-9]{64}',str(p.get('reindexPin',''))):
        permitted.add(digest({k:v for k,v in p.items() if k!='reindexPin'}))
    if action=='matrix-rollback' and re.fullmatch('[a-f0-9]{64}',str(p.get('matrixPin',''))):
        permitted.add(digest({k:v for k,v in p.items() if k!='matrixPin'}))
    if action in ('drill-restore','drill-check','drill-rollback') and re.fullmatch('[a-f0-9]{64}',str(p.get('recoveryTip',''))):
        permitted.add(digest({k:v for k,v in p.items() if k!='recoveryTip'}))
    require(any(approved=={'plan':t,'owner':p['owner']} for t in permitted),'foreign journal')
    with secure_io.append_text(j/'steps.jsonl') as event:
        def mark(status,**kw):
            event.write(json.dumps(dict(time=time.time(),action=action,status=status,plan=token,**kw))+'\n')
            event.flush()
            os.fsync(event.fileno())
        mark('started')
        try:
            if action=='repair-stage':
                import repair
                value=repair.run(p, action, trust_executables=trust_executables)
            else:
                value=execute(p,j,action,wait)
            mark('checked',result=digest(value))
            return value
        except BaseException as e:
            mark('stopped',failure=type(e).__name__)
            raise

def check_binding(home,key,target):
    meta=sessions.metadata(home,key)
    require(not meta['archived'] and norm(meta['cwd'])==target,'changed binding')
    sessions.verify_roots(clean(home/meta['rollout']),key,target,{})

def execute(p,j,action,wait,*,checked_recovery=None):
    if action in WRITE:return dispatch(WRITE[action],p,action)
    if action in ('files','check-files','rollback-files'):
        if action=='rollback-files':
            require(not (j/'cutover-started.json').exists() or (j/'reverted.json').exists(),'restore the original binding first')
        return {'files':transfer.transfer,'check-files':transfer.verify,'rollback-files':transfer.rollback}[action](p)
    if action in ('resources','restore-resources','rollback-resources'):
        return {'resources':resources.apply,'restore-resources':resources.restore,'rollback-resources':resources.rollback}[action](p)
    key=identity(p['thread'])
    exe=native.launcher(p['cli'],p['cliSha256'])
    old=Path(p["from"])
    home=clean(p['home'])
    live=home in (Path.home()/'.codex',Path(os.environ.get('CODEX_HOME',Path.home()/'.codex')).resolve())
    if not live:
        require((home/'.megahub-owner').resolve()==home/'.megahub-owner' and
                (home/'.megahub-owner').read_text('utf8').strip()==p['owner'],'isolated profile owner missing')
    if action in ('cutover','rollback','reopen'):
        require(p.get('coordinator')==p['owner'] and p.get('cutoverAllowed') is True,'coordinator release required')
        if live:
            from release_scope import RESERVED
            require(key not in RESERVED and key!=os.environ.get('CODEX_THREAD_ID'),'external or current writer')
    if action!='snapshot':old,new=mapping(p)
    if action=='reopen':
        require(live and read(j/'cutover.json')['id']==key and not (j/'reverted.json').exists(),'no confirmed live cutover')
        check_binding(home,key,new)
        return desktop.reopen(key)
    if action=='snapshot':
        meta=sessions.metadata(home,key)
        require(not meta['archived'] and sha(home/meta['rollout'])==p['sessionSha256'] and norm(meta['cwd'])==old,'session drift')
        h=sessions.snapshot(home,key,j/'snapshot',p['attachments'],p.get('sidecars'),p.get('attachmentHashes'))
        create(j/'snapshot.json',dict(pin=h))
        return dict(sha256=h)
    if action=='rehearse':
        transfer.verify(p)
        test=j/'rehearsal'
        sessions.restore(j/'snapshot',read(j/'snapshot.json')['pin'],test,exe,new,offline_provider=p.get('offlineProvider'))
        version=native.contract(exe,test,j/'schema')
        with native.server(exe,test,new) as rpc:
            history=rpc.history(key)
        require(history['attachment']['count']==len(read(j/'snapshot/manifest.json')['meta']['attachments']),'attachment count')
        value=sessions.bind(exe,test,key,old,new,history)
        if 'desktop' in p:
            value['desktop']=desktop.prepare(p,j)
            desktop.project_root(p,exe,old,live=live)
        value.update(version=version,desktopVerified=False)
        create(j/'rehearsed.json',value)
        return value
    require(action in ('cutover','rollback'),'unsupported action')
    if live:
        sessions.wait_closed(wait)
    ready=read(j/'rehearsed.json')
    require(ready['id']==key and sha(j/'snapshot/manifest.json')==read(j/'snapshot.json')['pin'],'rehearsal mismatch')
    history=ready['history']
    if action=='rollback':
        require((j/'cutover-started.json').exists() and old.is_dir(),'no recoverable previous checkout')
        checked_recovery() if checked_recovery else transfer.verify_origins(p)
        switch=False
        if 'desktop' in ready:
            current=sha(home/'.codex-global-state.sqlite')
            switch=current==ready['desktop']['after']
            require(switch or current in (ready['desktop']['before'],ready['desktop']['source']),'desktop drift')
        # Never move Desktop back if the new thread history has changed.
        value=sessions.bind(exe,home,key,new,old,history,live=live)
        if 'desktop' in ready:
            desktop.project_root(p,exe,new,old,live=live,recovering=True)
        if switch:
            try:desktop.swap(p,j,ready['desktop'],True,not live)
            except Exception:
                if sha(home/'.codex-global-state.sqlite')==ready['desktop']['after'] and not value['reused']:
                    desktop.project_root(p,exe,old,new,live=live)
                    sessions.bind(exe,home,key,old,new,history,live=live)
                raise
        if not (j/'reverted.json').exists():create(j/'reverted.json',value)
        return value
    checked_recovery() if checked_recovery else transfer.verify(p)
    require(not (j/'reverted.json').exists(),'reverted plan')
    if (j/'cutover.json').exists():
        check_binding(home,key,new)
        previous=read(j/'cutover.json')
        if 'desktop' in ready:
            require(sha(home/'.codex-global-state.sqlite')==ready['desktop']['after'],'desktop drift')
            desktop.project_root(p,exe,new,live=live)
        require(previous.get('id')==key and previous.get('verified') is True,'missing cutover evidence')
        return dict(previous,reused=True)
    require(not (j/'cutover-started.json').exists(),'interrupted switch: inspect and roll back')
    require(sha(home/sessions.metadata(home,key)['rollout'])==p['sessionSha256'],'source changed')
    checked_recovery() if checked_recovery else transfer.verify_origins(p)
    if 'desktop' in ready:
        require(sha(home/'.codex-global-state.sqlite')==ready['desktop']['source'],'desktop drift')
        desktop.project_root(p,exe,old,live=live)
    create(j/'cutover-started.json',dict(id=key))
    value=sessions.bind(exe,home,key,old,new,history,live=live)
    if 'desktop' in ready:
        desktop.project_root(p,exe,old,new,live=live)
        value['desktopHash']=desktop.swap(p,j,ready['desktop'],isolated=not live)
    value['desktopVerified']=False
    create(j/'cutover.json',value)
    return value

def request(action, plan=None, *, confirm=None, wait=False, trust_executables=None):
    """Stable public API. Only explicit writes carry the exact caller approval."""
    if action == 'portable':
        import hub_install
        return hub_install.portable()
    if action == 'version':
        return dict(product='Universal Migration MegaHub' if layout.STANDALONE else 'Universal Migration Hub', version=VERSION, writes=False)
    if action == 'status':
        import hub_install
        return dict(request('version'), **hub_install.status())
    if action == 'availability' and layout.STANDALONE:
        import original_matrix
        return original_matrix.availability(set(READ)|set(WRITE)|set(layout.READ_CORE+layout.WRITE_CORE))
    if action == 'catalog':
        return dict(request('version'), modules={k:dict(read=r.split(), write=w.split())
                    for k,(r,w) in PLUGINS.items()},
                    core=dict(read=layout.READ_CORE,write=layout.WRITE_CORE))
    if action in ('diagnose','diagnose-all'):
        from diagnostics import assess,diagnose
        return (assess if action=='diagnose-all' else diagnose)(plan)
    require(action in READ or action in WRITE or action in request('catalog')['core']['read']+
            request('catalog')['core']['write'], 'unknown operation')
    return run(plan,action,confirm,wait,trust_executables=trust_executables)


def project_cli(args):
    """Use the ordinary review, journal and transfer coordinator without a plan file."""
    parser=argparse.ArgumentParser(prog='migrate.py project',
        description='Preview a Git copy, verify a completed copy or roll it back.')
    parser.add_argument('operation',choices=['copy','verify','rollback'])
    parser.add_argument('source')
    parser.add_argument('target')
    parser.add_argument('--journal',required=True,help='Existing private directory outside the checkouts')
    parser.add_argument('--worktree',action='append',nargs=2,default=[],metavar=('FROM','TO'))
    parser.add_argument('--confirm',help='Action-specific digest from the preview')
    parser.add_argument('--venv-policy',choices=['reject','regenerate'],default='reject')
    parser.add_argument('--exclude-regenerable',action='append',default=[],metavar='RELATIVE_PATH')
    a=parser.parse_args(args)
    if len(dict(a.worktree)) != len(a.worktree):
        transfer.plan_error('project ' + a.operation, '--worktree', 'duplicate worktree source')
    plan=dict(schema=1,owner='local-project',repository=a.source,target=a.target,
              journal=a.journal,worktrees=dict(a.worktree))
    if a.venv_policy=='regenerate': plan['venvPolicy']=a.venv_policy
    if a.exclude_regenerable: plan['excludeRegenerable']=a.exclude_regenerable
    validate(plan, action='project ' + a.operation)
    _,_,journal,binding=transfer._plan(plan)
    transfer._private_journal(journal)
    action={'copy':'files','verify':'check-files','rollback':'rollback-files'}[a.operation]
    review=request('review',plan) if action=='files' else None
    state=review['git'] if review else None
    receipt=transfer._load(journal/'git-transfer.json',binding)
    if action!='files':
        require(receipt is not None,'no recorded copy in this journal')
        if action=='check-files':
            require(receipt.get('phase')=='verified','only a completed copy can be verified')
    # Bind the reviewed snapshot or receipt, never transient free-space totals.
    pin=digest([VERSION,action,plan,[state['digest'],state['directoryDigest'],state.get('warnings',[])] if state else None,receipt])
    if a.confirm is None:
        return dict(operation=a.operation,source=a.source,target=a.target,worktrees=plan['worktrees'],
                    journal=a.journal,inventory=state,phase=receipt.get('phase') if receipt else None,confirm=pin,writes=False,
                    nextStep='Repeat these arguments with --confirm and the displayed digest.')
    require(a.confirm==pin,'preview this action again before confirming')
    return dict(operation=a.operation,result=request(action,plan,confirm=digest(plan)))


def read_plan(path, action):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            transfer.plan_error(action, 'plan', 'duplicate JSON field, specify each field once')
        return obj

    try:
        return json.loads(clean(path.resolve(strict=True)).read_bytes(), object_pairs_hook=unique)
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        transfer.plan_error(action, 'plan', 'expected valid JSON in a supported text encoding')
    except (OSError, RuntimeError):
        transfer.plan_error(action, 'plan', 'use a readable local plan file')


def failure_reason(exc):
    if isinstance(exc, ValueError):
        return str(exc)[:320]
    if isinstance(exc, PermissionError):
        return "Access denied. Close writers and check owner, ACL and private journal permissions."
    if isinstance(exc, FileNotFoundError):
        return "Missing file or tool. Check the source, journal, Git installation and plan paths."
    if isinstance(exc, FileExistsError):
        return "Destination or lock exists. Check running writers and inspect the journal before rollback."
    if isinstance(exc, OSError):
        return f"Filesystem operation failed (errno {exc.errno}). Check disk space, locks and access."
    if isinstance(exc, ImportError):
        return "Missing component. Check availability and repair the installation from a verified package."
    if isinstance(exc, RuntimeError) and re.fullmatch(r"Git [a-z-]+ failed \([0-9-]+\)", str(exc)):
        return str(exc) + ". Check repository integrity and Git compatibility with the same account."
    return "Operation stopped. Verify the plan fields, installed tools and journal state before retrying."


def cli():
    if len(sys.argv)>1 and sys.argv[1]=='project' and layout.STANDALONE:
        print(json.dumps(project_cli(sys.argv[2:]),ensure_ascii=False))
        return
    if len(sys.argv)>2 and sys.argv[1]=='availability' and layout.STANDALONE:
        parser=argparse.ArgumentParser(prog='migrate.py availability')
        parser.add_argument('source')
        parser.add_argument('group')
        parser.add_argument('originalRoot',nargs='?')
        a=parser.parse_args(sys.argv[2:])
        import original_matrix
        catalog=set(READ)|set(WRITE)|set(layout.READ_CORE+layout.WRITE_CORE)
        print(json.dumps(original_matrix.dependencies(catalog,a.source,a.group,a.originalRoot),ensure_ascii=False))
        return

    for stream in (sys.stdin,sys.stdout,sys.stderr):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')

    if len(sys.argv)==2 and sys.argv[1] in ('portable','status','catalog','version','--version') + (('availability',) if layout.STANDALONE else ()):
        print(json.dumps(request(sys.argv[1].lstrip('-')),ensure_ascii=False))
        return
    if sys.argv[1:] in (['diagnose'],['diagnose-all']):
        from diagnostics import diagnose,assess
        print(json.dumps((assess if sys.argv[1]=='diagnose-all' else diagnose)(sys.stdin.read(65536))))
        return
    parser=argparse.ArgumentParser(description="Review a bound plan before any changes.",
        epilog="Start with portable, catalog or status." + (" Try project --help or availability --help." if layout.STANDALONE else ""))
    parser.add_argument('action',choices=[*READ,*WRITE,*[x for x in layout.READ_CORE if not x.startswith('diagnose')],*layout.WRITE_CORE])
    parser.add_argument('plan',type=Path)
    parser.add_argument('--confirm')
    parser.add_argument('--wait-for-exit',action='store_true')
    parser.add_argument('--trust-executables',metavar='DIGEST',help='Confirm reviewed custom tools for repair-stage only')
    a=parser.parse_args()
    if a.trust_executables and a.action!='repair-stage':
        raise ValueError('Executable trust applies only to repair-stage')
    try:
        print(json.dumps(request(a.action, read_plan(a.plan, a.action), confirm=a.confirm,
                                 wait=a.wait_for_exit, trust_executables=a.trust_executables),ensure_ascii=False))
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, ImportError) as exc:
        # Keep raw inputs, account and command output out of CLI errors.
        reason = failure_reason(exc)
        print(json.dumps(dict(action=a.action,status='stopped',reason=reason,
                              error=type(exc).__name__)),file=sys.stderr)
        raise SystemExit(2)

def main():
    for stream in (sys.stdin,sys.stdout,sys.stderr):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')
    try:
        cli()
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, ImportError) as exc:
        reason=failure_reason(exc)
        print(json.dumps(dict(status='stopped',reason=reason,error=type(exc).__name__)),file=sys.stderr)
        raise SystemExit(2)

if __name__=='__main__':main()
