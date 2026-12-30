"""Inert, detached pass-the-thread handoffs. No profile discovery or project commands."""
import portable_layout as layout
from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

from configuration import _SECRET
import continuity as ct
from native import clean, require, sha
import providers
import transfer
import secure_io

_REVISION = "d690ef466c173790094e1d30a9fe49cdaca21257"
_MODULE = "pass-the-thread/src/session-handoff.ts"
_MAX = 8 * 1024 * 1024
_SECTIONS = ("What We Are Building", "What WORKED (with evidence)", "What Did NOT Work (and why)",
             "What Has NOT Been Tried Yet", "Current State of Files", "Decisions Made",
             "Blockers & Open Questions", "Exact Next Step", "Environment & Setup Notes")
_PRIVATE = re.compile(r"(?i)(?:[\w.+-]{1,64}@[\w.-]{1,255}\.[a-z]{2,}|(?:\+\d[\d ().-]{7,}\d)|"
                      r"\b\d{3}-\d{2}-\d{4}\b|\b(?:\d[ -]?){13,19}\b|"
                      r"(?:cookie|passphrase|recovery.code|seed.phrase)\s*[:=])")

# Only Git's fixed rev-parse result is supplied. The original module receives no
# permission to launch child processes or write files. Markdown never becomes JS.
_BRIDGE = r"""
import child from 'node:child_process';
import {syncBuiltinESMExports} from 'node:module';
import {pathToFileURL} from 'node:url';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
const x=JSON.parse(fs.readFileSync(0,'utf8'));
child.execFileSync=(cmd,args)=>{
  const allowed=['-C',x.cwd,'rev-parse','--is-inside-work-tree','--show-toplevel','--absolute-git-dir'];
  if (cmd!=='git'||JSON.stringify(args)!==JSON.stringify(allowed)) throw Error('unexpected command');
  if (x.git.status) throw Object.assign(Error('git'),x.git);
  return x.git.stdout;
};
syncBuiltinESMExports();
const api=await import(pathToFileURL(x.module).href);
const header=api.createSessionHandoffHeader({cwd:x.cwd,savedAt:x.savedAt});
const result={header};
if(x.file){
  const read=api.readSessionHandoff({cwd:x.cwd,explicitFile:x.file});
  if(read.verdict!=='accepted'||!read.header||typeof read.body!=='string') throw Error('unbound');
  result.bodySha256=createHash('sha256').update(read.body).digest('hex');
}
process.stdout.write(JSON.stringify(result));
"""


def scope(plan, action):
    require(action in ('handoff-review', 'handoff-save', 'handoff-resume')
            and set(plan) == {'owner', 'schema', 'journal', 'handoff'}, 'invalid handoff scope')
    cfg = plan['handoff']
    require(type(cfg) is dict and set(cfg) == {'project', 'source', 'savedAt', 'node', 'nodeSha256',
                                             'offline', 'reviewed'}
            and cfg['offline'] is True and cfg['reviewed'] is True, 'reviewed offline handoff required')
    source = cfg['source']
    require(type(source) is dict and set(source) == {'path', 'sha256'}
            and re.fullmatch('[a-f0-9]{64}', source['sha256']), 'pin a single Markdown summary')
    ct.safe_relative(source['path'])
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\.md', source['path'], re.I)
            and source['path'].lower() not in ('agents.md', 'skill.md', 'claude.md'), 'manual summary required')
    root, journal = map(ct._detached_folder, (cfg['project'], plan['journal']))
    require(not journal.is_relative_to(root) and not root.is_relative_to(journal), 'journal overlaps project')
    ct.own(root, plan['owner'])
    receipt = journal/'approved-plan.json'
    if os.path.lexists(receipt):
        import migrate
        require(secure_io.read_json(receipt, journal=True) == dict(plan=migrate.digest(plan), owner=plan['owner']),
                'foreign handoff journal')
    else:
        require(action != 'handoff-resume' and not any(journal.iterdir()), 'fresh handoff journal required')
    date = datetime.strptime(cfg['savedAt'], '%Y-%m-%dT%H:%M:%S.%fZ')
    require(date.isoformat(timespec='milliseconds') + 'Z' == cfg['savedAt'], 'canonical UTC time required')
    return root, journal


def _private(path, *, create=False, inherit=False):
    """Protect only a freshly created empty object, then inspect the effective ACL."""
    require(transfer._owned(path), 'foreign handoff owner')
    require(not inherit or path.is_dir() and (not create or not any(path.iterdir())),
            'private empty workspace required')
    flags = 'OICI' if inherit else ''
    if os.name != 'nt':
        mode = 0o700 if path.is_dir() else 0o600
        require(stat.S_IMODE(path.stat().st_mode) == mode, 'private handoff permissions required')
        return
    import ctypes as c
    from ctypes import wintypes as w
    sec = c.WinDLL('advapi32', use_last_error=True)
    kernel = c.WinDLL('kernel32', use_last_error=True)
    descriptor, text = c.c_void_p(), w.LPWSTR()
    try:
        # Protected DACL, full access only for the object's verified owner.
        if create:
            require(sec.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                f'D:P(A;{flags};FA;;;OW)', 1, c.byref(descriptor), None), 'private ACL unavailable')
            require(sec.SetFileSecurityW(str(path), 0x80000004, descriptor), 'private ACL failed')
            kernel.LocalFree(descriptor)
            descriptor = c.c_void_p()
        require(sec.GetNamedSecurityInfoW(str(path), 1, 4, None, None, None, None,
                                          c.byref(descriptor)) == 0, 'ACL read failed')
        require(sec.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, 4, c.byref(text), None), 'ACL check failed')
        require(re.fullmatch(rf'D:P(?:AI)?\(A;{flags};FA;;;OW\)', text.value), 'owner-only ACL required')
    finally:
        if descriptor:
            kernel.LocalFree(descriptor)
        if text:
            kernel.LocalFree(text)


def _native(cfg, root, file=None):
    runtime = clean(layout.RUNTIME)
    for rel in (_MODULE, 'pass-the-thread/package.json', 'pass-the-thread/src/project-identity.ts'):
        require(sha(runtime/rel) == providers.FILES['threadpass'][rel], 'handoff module changed')
    node = clean(cfg['node'])
    require(node == Path(shutil.which('node') or '').resolve() and not node.is_relative_to(root)
            and sha(node) == cfg['nodeSha256'], 'unverified Node')
    cmd, env = transfer._git_command(root, 'rev-parse', '--is-inside-work-tree', '--show-toplevel',
                                    '--absolute-git-dir')
    git = subprocess.run(cmd, cwd=root, env=env, input=b'', capture_output=True, timeout=10)
    require(git.returncode == 0 or (git.returncode == 128 and b'not a git repository' in git.stderr.lower()),
            'unknown project identity')
    allowed = [runtime/'pass-the-thread', root]
    if file:
        allowed.append(file)
    request = dict(module=str(runtime/_MODULE), cwd=str(root), savedAt=cfg['savedAt'],
                   git=dict(status=git.returncode, stdout=git.stdout.decode(), stderr=git.stderr.decode()),
                   file=str(file) if file else None)
    env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
    env['TZ'] = 'UTC'
    result = subprocess.run([node, '--permission', *['--allow-fs-read='+str(p) for p in allowed],
                             '--input-type=module', '--eval', _BRIDGE], cwd=runtime, env=env,
                            input=ct.encode(request), capture_output=True, timeout=30)
    require(result.returncode == 0, 'native handoff refused project, header or body')
    parsed = ct.unpack(result.stdout)
    header = parsed['header'].encode()
    info = ct.unpack(header.split(b'\n')[1])
    require(info['schema'] == 'threadpass.session-handoff/v1' and Path(info['project']['root']) == root
            and info['savedAt'] == cfg['savedAt'], 'select the exact project root')
    if file:
        require(parsed['bodySha256'] == cfg['source']['sha256'], 'native handoff body changed')
    return header, info['project']['kind']


def _inspect(header, body):
    require(0 < len(body) <= _MAX, 'handoff body size')
    text = body.decode('utf8')
    for value in (header.decode('utf8'), text):
        require(not (_SECRET.search(value) or _PRIVATE.search(value) or '\0' in value),
                'sensitive or non-text handoff refused')
    parts = re.split(r'^## ([^\r\n]+)\r?$', text, flags=re.M)
    require(tuple(parts[1::2]) == _SECTIONS and all(s.strip(' \t\r\n-') for s in parts[2::2]),
            'complete all nine handoff sections in order')


def run(plan, action):
    root, journal = scope(plan, action)
    cfg = plan['handoff']
    folder = journal/'handoff'
    name = cfg['savedAt'][:10] + '-' + ct.digest(ct.encode(plan))[:16] + '-session.tmp'
    file = folder/name
    resume = action == 'handoff-resume'
    if not resume:
        source = root/cfg['source']['path']
        require(transfer._ordinary(source).st_size <= _MAX and transfer._owned(source),
                'oversized or foreign summary')
        with ct.doctor._hold(source):
            body = source.read_bytes()
        require(ct.digest(body) == cfg['source']['sha256'], 'summary changed')
    header, kind = _native(cfg, root)
    if not resume:
        _inspect(header, body)
    if action == 'handoff-save' and not os.path.lexists(folder):
        folder.mkdir(mode=0o700)
        _private(folder, create=True)
        with file.open('xb') as out:
            if os.name != 'nt':
                os.chmod(file, 0o600)
            _private(file, create=True)
            out.write(header + body)
            out.flush()
            os.fsync(out.fileno())
    exists = os.path.lexists(folder)
    if exists:
        transfer._directory(folder)
        _private(folder)
        require(list(folder.iterdir()) == [file], 'unexpected handoff members')
        require(transfer._ordinary(file).st_size <= _MAX + 16384, 'handoff too large')
        _private(file)
        with ct.doctor._hold(file):
            raw = file.read_bytes()
            require(raw.startswith(header) and ct.digest(raw[len(header):]) == cfg['source']['sha256'],
                    'handoff binding changed')
            _inspect(header, raw[len(header):])
            require(_native(cfg, root, file)[0] == header, 'project changed')
    else:
        require(action == 'handoff-review', 'missing handoff')
    return dict(revision=_REVISION, projectKind=kind, savedAt=cfg['savedAt'], sections=len(_SECTIONS),
                artifact='handoff/'+name, verified=exists, inert=True, clientStarted=False,
                bodySha256=cfg['source']['sha256'], handoffSha256=ct.digest(raw) if exists else None)
