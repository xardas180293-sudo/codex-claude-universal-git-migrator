"""Read-only comparison with achammah/claude-codex-converter's exact conversation codecs.

Only pinned Git blobs are loaded. The isolated worker has no project or input path.
No staging, settings conversion, status command, installation or profile access.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import types

REPO = "achammah/claude-codex-converter"
REV = "bb57654df6d741ab8db00b8cbc97a7adb8c307ed"
PINS = {
    "LICENSE": "dffe5165a42431dd5dfa5908ba308bc9ac302e001ffb4869a8bb86fef66839bf",
    "converter/version.py": "10be09df67a5dede8bbd75c59ba8fca2367b50bde7371abb12b9a8e109a0772b",
    "converter/conversations.py": "74c3fdd2ec2c0077ef1298d86e531f25a0414225f7d049c687030c78091f3309",
}
MAX_BYTES = 8 * 1024 * 1024


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _load_sources(parent):
    import original_matrix as originals
    from native import clean, require
    spec = originals._catalogue()['sources'][REPO]
    require(spec['revision'] == REV and spec['license'] == 'MIT', 'unverified converter revision')
    originals._verify(clean(parent), REPO, spec, False)
    root = clean(Path(parent)/REPO.replace('/', '--'))
    sources = {}
    for path, digest in PINS.items():
        raw = originals._git(root, 'cat-file', 'blob', REV + ':' + path)
        require(_digest(raw) == digest, 'converter source or license changed')
        sources[path] = raw.decode('utf8')
    return sources


class _Memory:
    def __init__(self, data):
        self.data = data

    def read_bytes(self):
        return self.data


def _blocks(api, records, kind, branch):
    """Compare ordered role/block pairs, intentionally excluding native message envelopes."""
    if kind == 'claude':
        active = api._claude_selection(records, branch)['active']
        messages = [row['value']['message'] for row in active]
        rows = [(msg['role'], api._content_list(msg)) for msg in messages]
    else:
        active = api._codex_selection(records, branch)['active']
        rows = [api._codex_item_to_claude(entry['item']) for entry in active]
    return [(role, block['type'], api.canonical_json(block)) for role, blocks in rows for block in blocks]


def _compare(before, after):
    result = dict(orderedBlocksEqual=before == after)
    for name, kind in [('text', 'text'), ('images', 'image'), ('calls', 'tool_use'), ('results', 'tool_result')]:
        left = [b for b in before if b[1] == kind]
        right = [b for b in after if b[1] == kind]
        result[name] = dict(source=len(left), readback=len(right), equal=left == right)
    return result


def _convert(api, request):
    source, branch = request['format'], request['branch']
    target = 'claude' if source == 'codex' else 'codex'
    convert = {'codex': api._codex_to_claude, 'claude': api._claude_to_codex}
    raw = base64.b64decode(request['raw'], validate=True)
    _, records = api._read_jsonl(_Memory(raw))
    for record in records:
        obj = record['value']
        if obj is None:
            raise ValueError('malformed export')
        data = obj.get('payload')
        if isinstance(data, dict) and any(k in data and data[k] != request['session']
                                          for k in ('session_id', 'sessionId', 'thread_id')):
            raise ValueError('conflicting session binding')
    result, info = convert[source](records, _digest(raw), branch)
    _, converted = api._read_jsonl(_Memory(result))
    before = _blocks(api, records, source, branch)
    after = _blocks(api, converted, target, None)
    if not before or not after:
        raise ValueError('empty active context')
    report = dict(source=source, target=target, version=api.VERSION, records=len(records),
                  selectedBranch=branch is not None, provenanceEntries=len(info['provenance']),
                  activeItems=info['active_item_count'], archiveOnly=sum(
                      r['disposition'] == 'archive-only' for r in records),
                  compacted=info['compacted'], mappedRecords=len(converted),
                  comparison=_compare(before, after), reverse=None, reverseSupported=False,
                  metadataCompared=False, clientStarted=False, staged=False)
    try:
        # Deliberately use the inverse codec, never the source-restoring bundle shortcut.
        reverse, _ = convert[target](converted, _digest(result), None)
        _, back = api._read_jsonl(_Memory(reverse))
        report.update(reverse=_compare(before, _blocks(api, back, source, None)), reverseSupported=True)
    except api.ConversationConversionError:
        pass
    return report


def _worker():
    # Preload the original's standard-library dependencies before denying filesystem access.
    import __future__, argparse, re, shutil, tempfile, typing, uuid  # noqa: F401
    request = json.load(sys.stdin.buffer)
    sources = request.pop('sources')
    if set(sources) != set(PINS) or any(_digest(sources[k].encode('utf8')) != v for k, v in PINS.items()):
        raise ValueError('source drift')

    def guard(event, args):
        if event == 'open' or event.startswith(('os.', 'subprocess.', 'socket.', 'ctypes.', 'shutil.')):
            raise PermissionError('memory only')

    sys.addaudithook(guard)
    version = sys.modules['version'] = types.ModuleType('version')
    api = types.ModuleType('conversations')
    for module, name in ((version, 'converter/version.py'), (api, 'converter/conversations.py')):
        exec(compile(sources[name], name, 'exec'), module.__dict__)
    try:
        result = _convert(api, request)
    except api.ConversationConversionError:
        result = dict(unsupported=True)
    sys.stdout.write(json.dumps(result, allow_nan=False))


def run(plan, action):
    import continuity as ct
    import doctor
    import transfer
    from native import identity, require
    require(action == 'converter-review' and set(plan) == {'schema', 'owner', 'journal', 'converterReview'},
            'closed converter review only')
    cfg = plan['converterReview']
    required = {'root', 'originalRoot', 'path', 'sha256', 'sessionId', 'closed', 'format'}
    require(type(cfg) is dict and set(cfg) in (required, required | {'branch'})
            and cfg['closed'] is True and cfg['format'] in ('codex', 'claude'), 'closed export required')
    root, journal = map(ct._detached_folder, (cfg['root'], plan['journal']))
    require(not journal.is_relative_to(root) and not root.is_relative_to(journal), 'journal overlaps export')
    ct.own(root, plan['owner'])
    ct.safe_relative(cfg['path'])
    file = root/cfg['path']
    require(file.suffix.casefold() == '.jsonl' and not {'.claude', '.codex', '.agents'} &
            {p.casefold() for p in Path(cfg['path']).parts}, 'select one detached JSONL transcript')
    transfer._directory(file.parent)
    require(0 < transfer._ordinary(file).st_size <= MAX_BYTES and transfer._owned(file), 'export size or owner')
    sid = identity(cfg['sessionId'])
    branch = identity(cfg['branch']) if 'branch' in cfg else None
    scan = doctor.Scan(dict(format=cfg['format'], session=sid))
    with doctor._hold(file):
        raw = file.read_bytes()
        require(_digest(raw) == cfg['sha256'] and 0 < raw.count(b'\n') + int(not raw.endswith(b'\n')) <= 4096,
                'changed or oversized export')
        scan.transcript(file)
        require(not scan.frozen and scan.lines == scan.valid and scan.match
                and scan.history_mode != 'paginated' and not any(scan.codes[k] for k in (
                    'missing-session-header', 'multiple-session-headers', 'unsupported-history-mode',
                    'duplicate-uuid', 'parent-order-or-cycle', 'unidentified-message'))
                and _digest(file.read_bytes()) == cfg['sha256'], 'unbound, incomplete or active export')
    request = dict(sources=_load_sources(cfg['originalRoot']), format=cfg['format'], branch=branch, session=sid,
                   raw=base64.b64encode(raw).decode('ascii'))
    env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
    proc = subprocess.run([sys.executable, '-I', '-S', '-B', Path(__file__).resolve(), '--worker'],
                          cwd=Path(__file__).resolve().parent, env=env, input=ct.encode(request),
                          capture_output=True, timeout=30)
    require(proc.returncode == 0, 'isolated conversation comparison failed')
    output = ct.unpack(proc.stdout)
    require(not output.get('unsupported'), 'unsupported active semantics or ambiguous branch')
    return dict(output, repository=REPO, revision=REV, sourceSha256=cfg['sha256'])


if __name__ == '__main__' and sys.argv[1:] == ['--worker']:
    _worker()
