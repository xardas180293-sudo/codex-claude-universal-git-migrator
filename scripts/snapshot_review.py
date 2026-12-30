"""Reconcile a declared complete closed Codex export. Never follow stored historical paths."""
from collections import Counter
import contextlib
from datetime import datetime, timezone, timedelta
import os
from pathlib import PurePosixPath, PureWindowsPath
import re
import sqlite3

import continuity
import desktop_scope
import doctor
import resources
import session_index
from native import require, sha
from thread_identity import effective_workspace

_MAX_ROWS = 4096
_MAX_DB = 128 << 20


class _SnapshotScan(doctor.Scan):
    """A closed export does not prove that inherited history was materialized."""
    history_base = False

    def visit(self, record, line):
        payload = record.get('payload')
        if (record.get('type') == 'history_base' or record.get('history_base') is not None
                or isinstance(payload, dict) and payload.get('history_base') is not None):
            self.history_base = True
        super().visit(record, line)


def _historical(raw):
    """Pure paths only. The original host and its drive can be entirely absent."""
    require(isinstance(raw, str) and raw and not re.search(r'[\x00-\x1f]', raw), 'invalid historical path')
    raw = raw.removeprefix('\\\\?\\')
    path = PurePosixPath(raw) if raw.startswith('/') else PureWindowsPath(raw)
    require(path.is_absolute() and not raw.startswith('//') and not path.drive.startswith('\\\\')
            and '..' not in path.parts, 'unsafe historical path')
    return path


def _closed(path):
    require(not any(os.path.lexists(str(path) + suffix) for suffix in ('-wal', '-shm', '-journal')),
            'standalone closed database required')


def _database(path, evidence=None):
    raw = path.read_bytes()
    require(raw[:16] == b'SQLite format 3\0' and raw[18:20] == b'\x01\x01', 'closed SQLite required')
    rows, counts = {}, Counter()
    with contextlib.closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(raw)
        db.execute('pragma trusted_schema=off')
        db.execute('pragma query_only=on')
        db.execute('pragma temp_store=memory')
        budget = iter(range(5000))
        db.set_progress_handler(lambda: next(budget, None) is None, 10000)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 << 20)
        tables = {name.lower() if name.isascii() else name: kind for schema, name, kind, *_ in db.execute('pragma table_list') if schema == 'main'}
        require(tables.get('threads') == 'table' and tables.get('thread_attachments', 'table') == 'table',
                'ordinary snapshot tables required')
        resources._integrity(db)
        columns = {row[1] for row in db.execute('pragma table_info(threads)')}
        selected = ['id', 'rollout_path', 'cwd', 'archived']
        require(set(selected) <= columns, 'missing thread columns')
        selected.extend(col for col in ('title', 'updated_at_ms') if col in columns)
        for n, data in enumerate(db.execute('SELECT ' + ','.join(selected) + ' FROM threads'), 1):
            require(n <= _MAX_ROWS and doctor._uuid(data[0]), 'invalid thread inventory')
            counts[data[0]] += 1
            rows[data[0]] = dict(zip(selected, data))
        attachments = orphans = 0
        if evidence is not None:
            evidence.update(columns=None, records=Counter())
        if 'thread_attachments' in tables:
            query = 'SELECT thread_id FROM thread_attachments'
            if evidence is not None:
                from sqlite_rows import fingerprint
                query = 'SELECT * FROM thread_attachments'
            cursor = db.execute(query)
            columns = tuple(d[0] for d in cursor.description)
            if evidence is not None:
                evidence['columns'] = tuple(sorted(columns))
            which = next((i for i,k in enumerate(columns) if k.isascii() and k.lower()=='thread_id'), None)
            require(which is not None, 'missing thread attachment key')
            for record in cursor:
                key = record[which]
                if evidence is not None:
                    evidence['records'][fingerprint(columns, record)] += 1
                attachments += 1
                require(attachments <= 65536, 'too many attachments')
                orphans += int(counts[key] != 1)
    return rows, counts, attachments, orphans


def _index(path):
    rows, counts, logical = {}, Counter(), Counter()
    for line, _, _, row, error in doctor._lines(path):
        require(line <= _MAX_ROWS and not error and doctor._uuid(row.get('id')), 'invalid logical index')
        key = row['id']
        counts[key] += 1
        rows[key] = row
        if 'logical' in row:
            require(doctor._uuid(row['logical']), 'invalid logical UUID')
            logical[row['logical']] += 1
    return rows, counts, logical


def _inventory(cfg, owner):
    sources = cfg['rollouts']
    require(type(sources) is list and 1 <= len(sources) <= 1024, 'explicit rollout list required')
    for item in sources:
        require(type(item) is dict and set(item) == {'path', 'sha256', 'sessionId'}
                and doctor._uuid(item['sessionId']), 'explicit rollout UUID required')
        rel = doctor._relative(item['path'])
        require(rel.parts[0] in ('sessions', 'archived_sessions') and
                rel.name.endswith(item['sessionId'] + '.jsonl'), 'unbound rollout path')
    index, database = cfg['index'], cfg['database']
    require(set(index) == set(database) == {'path', 'sha256'} and index['path'] == 'session_index.jsonl'
            and re.fullmatch(r'state_[0-9]+\.sqlite', database['path'])
            and re.fullmatch('[a-f0-9]{64}', database['sha256']), 'explicit native index and state database')
    root = continuity._detached_folder(cfg['root'])
    files = session_index._members(dict(root=str(root), owner=owner, sources=sources, index=index))
    db = root/database['path']
    require(doctor._ordinary(db).stat().st_size <= _MAX_DB, 'database size limit')
    _closed(db)
    files[db] = database
    return root, db, files


def _record_budget(files, db):
    """Count all physical JSONL records before decoding any index or rollout."""
    remaining = session_index.MAX_RECORDS
    for path in files:
        if path == db:
            continue
        tail = b''
        with path.open('rb') as stream:
            while chunk := stream.read(1 << 20):
                remaining -= chunk.count(b'\n')
                tail = chunk[-1:]
                require(remaining >= 0, 'too many records')
        if tail and tail != b'\n':
            remaining -= 1
            require(remaining >= 0, 'too many records')


def _review(plan, evidence=None):
    require(set(plan) == {'schema', 'owner', 'journal', 'snapshotReview'} and plan['schema'] == 1,
            'unexpected snapshot plan')
    cfg = plan['snapshotReview']
    require(type(cfg) is dict and set(cfg) == {'root', 'sourceHome', 'closed', 'complete', 'database',
            'index', 'rollouts'} and cfg['closed'] is True and cfg['complete'] is True,
            'complete closed export required')
    source = _historical(cfg['sourceHome'])
    require(len(source.parts) > 1, 'historical home required')
    journal = continuity._detached_folder(plan['journal'])
    root, db, files = _inventory(cfg, plan['owner'])
    require(not root.is_relative_to(journal) and not journal.is_relative_to(root), 'overlapping export')
    issues, transcript_issues, reports = Counter(), Counter(), []
    with contextlib.ExitStack() as held:
        for path, spec in files.items():
            held.enter_context(doctor._hold(path))
            require(sha(path) == spec['sha256'], 'snapshot member changed')
        _record_budget(files, db)
        database, threads, attachments, orphans = _database(db, evidence)
        index, names, logical = _index(root/cfg['index']['path'])
        if evidence is not None:
            require(len({r['sessionId'] for r in cfg['rollouts']}) == len(cfg['rollouts']),
                    'duplicate rollout comparison key')
            evidence.update(root=root, rollouts={r['sessionId']:r['sha256'] for r in cfg['rollouts']},
                            index=cfg['index']['sha256'], database=cfg['database']['sha256'])
        declared = Counter(s['sessionId'] for s in cfg['rollouts'])
        for label, counts in [('database', threads), ('index', names), ('rollout', declared)]:
            issues['duplicate-' + label] = sum(v > 1 for v in counts.values())
            issues['missing-' + label] = len((threads.keys() | names.keys() | declared.keys()) - counts.keys())
        issues['duplicate-logical'] = sum(v > 1 for v in logical.values())
        issues['orphan-attachment'] = orphans
        for position, spec in enumerate(cfg['rollouts'], 1):
            key, rel = spec['sessionId'], spec['path']
            file = root/rel
            row = database.get(key) if threads[key] == 1 else None
            name = index.get(key) if names[key] == 1 else None
            errors = []
            evidence = desktop_scope._dialogue_evidence(file, key)
            if evidence['status'] != 'available':
                errors.append(evidence['status'])
            scan = _SnapshotScan(dict(format='codex', session=key))
            scan.transcript(file)
            transcript_issues.update(scan.codes)
            if scan.codes.get('in-flight'):
                errors.append('in-flight')
            if scan.history_base:
                errors.append('unverified-history-base')
            if scan.history_mode != 'legacy':
                errors.append('unverified-history-mode')
            try:
                cwd, roots, _ = effective_workspace(file, key)
                cwd = _historical(cwd)
                if roots is None:
                    errors.append('missing-runtime-root')
                elif not isinstance(roots, list) or len(roots) != 1 or _historical(roots[0]) != cwd:
                    errors.append('runtime-root-mismatch')
                if row and cwd != _historical(row['cwd']):
                    errors.append('workspace-mismatch')
            except (ValueError, KeyError, TypeError, AttributeError, RuntimeError):
                errors.append('unverified-workspace')
            if row:
                if type(row['archived']) is not int or row['archived'] != int(rel.startswith('archived_sessions/')):
                    errors.append('archive-mismatch')
                if _historical(row['rollout_path']) != source/rel:
                    errors.append('rollout-path-mismatch')
            if name and row:
                if 'archived' in name and (type(name['archived']) not in (int, bool)
                                           or name['archived'] != row['archived']):
                    errors.append('index-archive-mismatch')
                if row.get('title') and row['title'] != name.get('thread_name'):
                    errors.append('stale-title')
                if 'updated_at_ms' in row:
                    stamp = row['updated_at_ms']
                    require(type(stamp) is int, 'invalid database timestamp')
                    expected = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=stamp)
                    if session_index._stamp(name.get('updated_at')) != expected.isoformat(timespec='microseconds'):
                        errors.append('stale-time')
            issues.update(errors)
            reports.append(dict(position=position, databaseRows=threads[key], indexRows=names[key],
                                rolloutCount=declared[key], issues=errors, transcriptIssues=dict(scan.codes),
                                titleChecked=bool(row and name and row.get('title')),
                                timestampChecked=bool(row and name and 'updated_at_ms' in row)))
        _closed(db)
        require(all(sha(path) == spec['sha256'] for path, spec in files.items()), 'snapshot changed during review')
    return dict(consistent=not any(issues.values()) and not transcript_issues,
                issues=dict(+issues), transcriptIssues=dict(transcript_issues), members=reports,
                databaseRows=threads.total(), indexRows=names.total(), rollouts=declared.total(),
                archived=sum(row['archived'] == 1 for row in database.values()), attachments=attachments,
                clientStarted=False, desktopVisible=None, writes=False)


def run(plan, action):
    require(action == 'snapshot-review', 'read-only snapshot review')
    try:
        cfg = plan['snapshotReview']
        if 'compareWith' not in cfg:
            return _review(plan)
        first = dict(cfg)
        peer = first.pop('compareWith')
        a, b = {}, {}
        result = _review(dict(plan, snapshotReview=first), a)
        other = _review(dict(plan, snapshotReview=peer), b)
        require(not a['root'].is_relative_to(b['root']) and not b['root'].is_relative_to(a['root']),
                'distinct closed exports required')
        old, new = a['rollouts'], b['rollouts']
        result['comparison'] = dict(peerConsistent=other['consistent'],
            missingSessions=len(old.keys()-new.keys()), extraSessions=len(new.keys()-old.keys()),
            modifiedRollouts=sum(old[k]!=new[k] for k in old.keys() & new.keys()),
            indexBytesEqual=a['index']==b['index'], databaseBytesEqual=a['database']==b['database'],
            attachmentColumnsEqual=a['columns']==b['columns'],
            attachmentRowsRemoved=(a['records']-b['records']).total(),
            attachmentRowsAdded=(b['records']-a['records']).total(),
            sameSelectedBytes=result['consistent'] and other['consistent'] and old==new
                              and a['index']==b['index'] and a['database']==b['database'],
            externalFilesChecked=False)
        return result
    except (OSError, sqlite3.Error, KeyError, TypeError, AttributeError, ValueError, RuntimeError,
            OverflowError, IndexError):
        raise ValueError('invalid, unbound or unsupported closed snapshot') from None
