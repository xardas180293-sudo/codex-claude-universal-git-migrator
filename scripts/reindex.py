"""Rebuild one offline Codex session index in a new, isolated profile."""
import datetime
import contextlib
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3

import continuity
import native
import sessions
import transfer
from native import require, identity, norm, sha

_HISTORY = "thread_history_1.sqlite"
_TURNS = "turn_metadata_1.sqlite"
_TABLES = {"thread_turns", "thread_items", "thread_history_projection_state",
           "thread_realtime_items"}

# Exact DDL from the two databases produced by the isolated 0.180.0-alpha.5.1
# client. A changed schema must be reviewed before any SQL can be reproduced.
_SCHEMAS = {
    _HISTORY: "4f0368054a13879dc8246ef4d17f0d67a0f29966d894d9fe4d8064bec99be894",
    _TURNS: "57d4a89a0d1ff172e93781b150d6513b5636f3cd164062f2481e331ecdcfe8e6",
}


def _projection(path, key, size, turns, items, target=None):
    """Read only the chosen ID. Never copy free pages, sibling rows or an unverified trigger."""
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as src:
        src.execute("PRAGMA trusted_schema=OFF")
        src.execute("PRAGMA query_only=ON")
        schema = src.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
                             "AND sql IS NOT NULL ORDER BY type,name").fetchall()
        require(hashlib.sha256(json.dumps(schema).encode()).hexdigest() == _SCHEMAS[path.name],
                "unreviewed paginated history schema")
        if path.name == _TURNS:
            filters = {"turns": "rollout=?", "facts": "turn IN (SELECT id FROM turns WHERE rollout=?)"}
            supplied = [x[0] for x in src.execute("SELECT turn_id FROM turns WHERE rollout=?", (key,))]
            require(set(supplied) <= set(turns), "foreign turn metadata")
        else:
            filters = {"_sqlx_migrations": "1", **{t: "thread_id=?" for t in sorted(_TABLES)}}
            require(src.execute("SELECT next_rollout_byte_offset FROM thread_history_projection_state "
                                "WHERE thread_id=?", (key,)).fetchall() == [(size,)], "stale history projection")
            actual = src.execute("SELECT turn_id FROM thread_turns WHERE thread_id=? ORDER BY rollout_ordinal",
                                 (key,))
            require([v[0] for v in actual] == turns, "turn projection differs from rollout")
            indexed = src.execute("SELECT rollout_ordinal,item_id,turn_id,item_json FROM thread_items "
                                  "WHERE thread_id=? ORDER BY rollout_ordinal", (key,))
            remaining = dict(items)
            known = set(turns)
            for ordinal, item, turn, raw in indexed:
                require(turn in known and remaining.pop(ordinal, None) == item and
                        continuity.unpack(raw).get("id") == item, "item projection mismatch")
            require(not remaining, "incomplete turn items")
        if target is None:
            return
        require(target.name == path.name and not os.path.lexists(target) and target.resolve() == target,
                "history destination exists")
        with target.open("xb"):
            pass
        with contextlib.closing(sqlite3.connect(target)) as dst, dst:
            dst.execute("PRAGMA trusted_schema=OFF")
            dst.execute("BEGIN")
            for kind, _, sql in schema:
                if kind == "table":
                    dst.execute(sql)
            for table, clause in filters.items():
                records = src.execute(f"SELECT * FROM {table} WHERE {clause}", (key,) if "?" in clause else ())
                fields = ",".join("?" * len(records.description))
                dst.executemany(f"INSERT INTO {table} VALUES ({fields})", records)
            for kind, _, sql in schema:
                if kind != "table":
                    dst.execute(sql)
            dst.execute("PRAGMA user_version=%d" % src.execute("PRAGMA user_version").fetchone()[0])
            require(not dst.execute("PRAGMA foreign_key_check").fetchone(), "broken turn references")
        _verify_pages(target, key, size, turns, items)


def history_members(home, src, key, pins, dest=None):
    """Validate a checkpointed input and optionally export exactly one session's pagination."""
    first = native.load_first_session_meta(src)["payload"]
    mode = first.get("history_mode", "legacy")
    require(first["id"] == key and mode in ("legacy", "paginated"), "session identity")
    require(isinstance(pins, dict) and set(pins) <= set(_SCHEMAS) and
            (mode != "paginated" or _HISTORY in pins), "paginated rollout requires its sealed thread_history_1.sqlite")
    require(mode != "paginated" or not os.path.lexists(home / _TURNS) or _TURNS in pins,
            "paginated rollout has unbound turn metadata")
    if not pins:
        return {}
    turns, items, _ = _records(src, key)
    result = {}
    for name, pin in pins.items():
        db = home / name
        transfer._ordinary(db)
        def verify():
            require(not any(os.path.lexists(str(db) + suffix) for suffix in ("-wal", "-shm", "-journal")),
                    "offline, checkpointed history database required")
            require(sha(db) == pin, "history fingerprint changed")
        verify()
        _projection(db, key, src.stat().st_size, turns, items, dest / name if dest else None)
        verify()
        if dest:
            result[name] = sha(dest / name)
    return result


def _records(src, key):
    turns, items, header = [], {}, None
    with src.open("rb") as stream:
        for i, line in enumerate(stream):
            record = continuity.unpack(line)
            payload = record.get("payload")
            if i == 0:
                require(record["type"] == "session_meta" and payload["id"] == key, "wrong rollout ID or workspace")
                header = payload
            elif record["type"] == "session_meta":
                raise ValueError("mixed session metadata")
            elif record["type"] == "event_msg":
                if payload["type"] == "task_started":
                    turns.append(payload["turn_id"])
                elif payload["type"] == "item_completed":
                    items[i] = payload["item"]["id"]
    require(header and turns and len(set(turns)) == len(turns), "no distinct recorded turns")
    return turns, items, header


def _verify_pages(path, key, size, turns, items):
    """Only self-contained, single-session tables can enter the new profile."""
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], "broken history database")
        names = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if path.name == _TURNS:
            require(names == {"turns", "facts"}, "unreviewed turn metadata schema")
            rows = db.execute("SELECT rollout,turn_id FROM turns").fetchall()
            require(all(host == key and tid in turns for host, tid in rows)
                    and not db.execute("SELECT 1 FROM facts f LEFT JOIN turns t ON t.id=f.turn "
                                       "WHERE t.id IS NULL LIMIT 1").fetchone(), "foreign turn metadata")
            return
        require(names == _TABLES | {"_sqlx_migrations"}, "unreviewed history schema")
        for table in _TABLES:
            require(not db.execute(f"SELECT 1 FROM {table} WHERE thread_id IS NOT ? LIMIT 1",
                                   (key,)).fetchone(), "multi-session history requires separate extraction")
        require(db.execute("SELECT next_rollout_byte_offset FROM thread_history_projection_state")
                .fetchall() == [(size,)], "stale history projection")
        require([v[0] for v in db.execute("SELECT turn_id FROM thread_turns ORDER BY rollout_ordinal")]
                == turns, "turn projection differs from rollout")
        indexed = db.execute("SELECT rollout_ordinal,item_id FROM thread_items ORDER BY rollout_ordinal").fetchall()
        require(indexed == sorted(items.items()) and len(set(items.values())) == len(items),
                "item projection mismatch")


def exchange_index(rows, reports):
    """Build the portable index without a client. Its order is the sealed source order."""
    entries = []
    for row, report in zip(rows, reports, strict=True):
        require(report['logical'] == row['logical'] and report['sourceId'] == row['id'],
                'wrong portable index binding')
        entry = dict(id=report.get('targetId', row['id']), sourceId=row['id'], logical=row['logical'],
                     goalPin=report['goalPin'], events=report['records'])
        if 'title' in row:
            entry['thread_name'] = row['title']
        entries.append(entry)
    require(len({e['id'] for e in entries}) == len(entries), 'duplicate output identities')
    return entries


def _state(home, src, cwd, key, spec):
    """Diagnose one ID in an explicitly pinned closed replica. Never create SHM."""
    require(isinstance(spec, dict) and set(spec) == {"name", "sha256"} and
            isinstance(spec["name"], str) and re.fullmatch(r"state_[0-9]{1,6}\.sqlite", spec["name"]),
            "expected one pinned offline state database")
    db_path = home / spec["name"]

    def closed():
        transfer._ordinary(db_path)
        require(not any(os.path.lexists(str(db_path) + s) for s in ("-wal", "-shm", "-journal"))
                and sha(db_path) == spec["sha256"], "expected a closed, unchanged state database")

    closed()
    try:
        with contextlib.closing(sqlite3.connect(db_path.as_uri() + "?immutable=1&mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA temp_store=MEMORY")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 << 20)
            budget = iter(range(5000))
            db.set_progress_handler(lambda: next(budget, None) is None, 10000)
            require(any(r[:3] == ("main", "threads", "table") for r in db.execute("PRAGMA table_list")),
                    "unknown thread storage")
            columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            require({"id", "cwd", "rollout_path", "archived"} <= columns, "unknown thread schema")
            rows = db.execute("SELECT cwd,rollout_path,archived FROM main.threads "
                              "WHERE id COLLATE BINARY=? LIMIT 2", (key,)).fetchall()
    except sqlite3.DatabaseError:
        closed()
        return dict(status="unreadable", sha256=spec["sha256"])
    closed()
    if not rows:
        return dict(status="missing", sha256=spec["sha256"])
    require(len(rows) == 1, "ambiguous thread identity")
    workspace, rollout, archived = rows[0]

    def matches(value, expected):
        # Do not resolve paths supplied by the state file.
        return isinstance(value, str) and Path(value) == expected

    issues = [name for name, valid in (("workspace", matches(workspace, cwd)),
                                       ("rollout", matches(rollout, src)),
                                       ("archived", archived == 0)) if not valid]
    return dict(status="divergent" if issues else "aligned", issues=issues, sha256=spec["sha256"])


def _rollback(plan, action):
    """Quarantine the exact sealed staging tree. No restart, deletion or overwrites."""
    journal = transfer._path(plan["journal"])
    transfer._directory(journal)
    for live in (Path.home() / ".codex", Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")):
        require(not journal.is_relative_to(live), "live profile excluded")
    spec = plan["reindex"]
    require(spec.get("offline") is True, "select one verified offline stage")
    key = identity(spec["sessionId"])
    base = journal / "reindex-stage"
    pin = transfer._hash(transfer._scan([base]))
    require(pin == plan.get("reindexPin"), "staged profile changed")
    receipt = sessions.read(base / "verified.json")
    require(receipt.get("verified") is True and receipt.get("sessionId") == key and
            receipt.get("migrated") is False and receipt.get("restarted") is True and
            receipt.get("stageIdentity") == transfer._identity(base) and
            receipt.get("sourceSha256") == spec["sha256"], "unverified or unrelated staged profile")
    retained = journal / ("reindex-retained-" + pin)
    target = retained / "profile"
    if os.path.lexists(retained):
        # A stopped attempt may have reserved this directory but failed to rename
        # a still-open stage. Never reuse a populated destination.
        transfer._directory(retained)
        require(not any(retained.iterdir()), "retained profile already exists")
    result = dict(stageSha256=pin, sessionId=key, migrated=False, retained=target.relative_to(journal).as_posix(),
                  writes=action == "reindex-rollback")
    if result["writes"]:
        retained.mkdir(mode=0o700, exist_ok=True)
        transfer._directory(retained)
        require(not os.path.lexists(target) and transfer._identity(base) == receipt["stageIdentity"],
                "stage or destination changed")
        base.rename(target)
        require(transfer._hash(transfer._scan([target])) == pin, "retained stage differs")
    return result


def _source(plan):
    opts = plan["reindex"]
    src, cwd, journal = map(transfer._path, (opts["source"], opts["cwd"], plan["journal"]))
    key = identity(opts["sessionId"])
    for directory in (src.parent, journal, cwd):
        transfer._directory(directory)
    transfer._ordinary(src)
    require(len(src.parents) >= 5 and src.parents[3].name == "sessions"
            and src.name.startswith("rollout-") and src.name.endswith("-" + key + ".jsonl"),
            "select one unarchived sessions/YYYY/MM/DD rollout")
    home = src.parents[4]
    for live in (Path.home() / ".codex", Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")):
        require(not home.is_relative_to(live) and not journal.is_relative_to(live), "live profile excluded")
    require(not journal.is_relative_to(home) and not home.is_relative_to(journal)
            and not cwd.is_relative_to(journal) and not journal.is_relative_to(cwd), "overlapping profile")
    require(opts.get("offline") is True and not os.path.lexists(journal / "reindex-stage"),
            "offline copy and new destination required")
    exe = native.launcher(opts["cli"], opts["cliSha256"])
    require(sha(src) == opts["sha256"], "rollout fingerprint changed")
    turns, items, header = _records(src, key)
    require(norm(header["cwd"]) == cwd, "wrong rollout ID or workspace")
    mode = header.get("history_mode", "legacy")
    require(mode in ("legacy", "paginated"), "unsupported history mode")
    require(header.get("source") in {"cli", "exec", "vscode", "appServer"}, "unsupported rollout source")
    sides = opts.get("sidecars", {})
    history_members(home, src, key, sides)
    state = {"originalState": _state(home, src, cwd, key, opts["state"])} if "state" in opts else {}
    return exe, src, home, cwd, key, turns, header["source"], dict(**state,
        writes=False, historyMode=mode, sidecars=len(sides), turns=len(turns),
        completedItems=len(items), sourceSha256=opts["sha256"], nativeResume=False)


def _observe(exe, base, env, home, file, key, cwd, turns, kind):
    with native.server(exe, home, base, isolated_env=env) as api:
        row = api.read(key)
        require(norm(row["path"]) == file and norm(row["cwd"]) == cwd, "thread/read binding")
        rows = [r for page in api.pages("thread/list", sourceKinds=[kind], modelProviders=[],
                                        archived=False) for r in page]
        require(len(rows) == 1 and rows[0]["id"] == key, "thread missing from native index")
        ids = [r["id"] for page in api.pages("thread/turns/list", threadId=key, sortDirection="asc",
                                            itemsView="notLoaded") for r in page]
        require(ids == turns, "native turn order differs from rollout")
        history = api.history(key)
    state = sessions.metadata(home, key)
    require(not state["archived"] and home / state["rollout"] == file
            and norm(state["cwd"]) == cwd, "native SQLite index differs")
    with sessions.readonly(sessions.profile(home)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        rows = db.execute("SELECT id,title,updated_at_ms FROM threads").fetchall()
        require(len(rows) == 1 and rows[0][0] == key, "unexpected profile contents")
        _, title, stamp = rows[0]
    updated = datetime.datetime.fromtimestamp(stamp / 1000, datetime.timezone.utc)
    return history, dict(id=key, thread_name=title or row.get("preview") or key,
                         updated_at=updated.isoformat(timespec="milliseconds").replace("+00:00", "Z"))


def run(plan, action):
    if action == "reindex-rollback" or "reindexPin" in plan:
        require(action in ("reindex-review", "reindex-rollback"), "review rollback separately")
        return _rollback(plan, action)
    require(action in ("reindex-review", "reindex-stage"), "unknown index action")
    exe, src, origin, cwd, key, turns, kind, report = _source(plan)
    if action == "reindex-review":
        return report
    opts = plan["reindex"]
    base = Path(plan["journal"]) / "reindex-stage"
    base.mkdir(mode=0o700)
    env = continuity.workspace_env(base)
    home = Path(env["CODEX_HOME"])
    file = home / src.relative_to(origin)
    sessions.copy_verified(src, file, opts["sha256"])
    st = src.stat()
    os.utime(file, ns=(st.st_atime_ns, st.st_mtime_ns))
    history_members(origin, src, key, opts.get("sidecars", {}), home)
    args = exe, base, env, home, file, key, cwd, turns, kind
    history, entry = _observe(*args)
    index = home / "session_index.jsonl"
    if not os.path.lexists(index):
        sessions.create(index, entry)
    require(sessions.read(index) == entry, "conflicting session name index")
    after, second = _observe(*args)
    require(history == after and entry == second and sessions.read(index) == entry,
            "native index or history changed after restart")
    require(sha(file) == opts["sha256"] == sha(src) and
            all(sha(origin / name) == pin for name, pin in opts.get("sidecars", {}).items()),
            "source or staged rollout changed")
    report.update(writes=True, verified=True, sessionId=key, history=history,
                  rollout=file.relative_to(home).as_posix(),
                  restarted=True, nameIndexSha256=sha(index), migrated=False,
                  profile=home.relative_to(base).as_posix())
    if "state" in opts:
        require(_state(origin, src, cwd, key, opts["state"]) == report["originalState"],
                "source state changed during rebuild")
        report["rebuiltState"] = "aligned"
    sessions.create(base / "verified.json", dict(report, stageIdentity=transfer._identity(base)))
    report["stageSha256"] = transfer._hash(transfer._scan([base]))
    return report
