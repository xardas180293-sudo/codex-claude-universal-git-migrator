"""F15-F18. Explicit, private, per-project resources only. No shell or global changes.

Minimal plan (absolute paths, existing root and destination parent each have a
.megahub-owner text file containing demo, journal is a private existing directory):
{"owner":"demo","journal":"<absolute journal>","resources":{
 "root":"<absolute source>","target":"<absolute target>","quiescent":true,
 "databases":["wallet.db"],"saves":["slot1.sav"],
 "locations":{"temp":"tmp","logs":"logs","visualizations":"vis",
              "gradle":"gradle","android":"android"}}}
Use a separate journal and target per independent source root. Explicit files
only. A missing/broken save may have a pinned original in originals[path]=sha256
for path.p0-original. List closed logs and *all* builds as {path,receipt,sha256}
where sha256 pins the JSON receipt, for example
{"owner":"demo","group":"builds","path":"out/1.zip","sha256":"<file hash>",
 "line":"stable","sequence":1,"valid":true,"closed":true,"active":false,"shared":false}.
The highest valid sequence in the supplied line is current. For logs omit line,
sequence and valid. For consumers provide kind, absolute home, relative executable,
its sha256 and registrations [{role,path,sha256}] pinning project JSON evidence
with owner, role, kind, absolute home and absolute executable. All need consumer,
unity additionally hub and uninstaller. These are owner-provided receipts, not an
inspection of live registry keys. Pass the returned environment to the actual
producer. PROJECT_LOG_DIR and PROJECT_VISUALIZATION_DIR require an aware caller.
The caller must enforce writer exclusion for the entire operation.
review is read only. apply stages verified backups before rotation. restore
needs only the plan, journal and destination parent. rollback restores rotated
files and keeps the isolated recovery tree. No tool installation is removed.
"""
import contextlib
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import uuid

_LOCATION = {"temp": ("TEMP", "TMP", "TMPDIR"), "logs": ("PROJECT_LOG_DIR",),
             "visualizations": ("PROJECT_VISUALIZATION_DIR",),
             "gradle": ("GRADLE_USER_HOME",), "android": ("ANDROID_USER_HOME",)}
_TOOL = {"unity": ("UNITY_EDITOR_PATH",), "jdk": ("JAVA_HOME",),
         "sdk": ("ANDROID_HOME", "ANDROID_SDK_ROOT"), "ndk": ("ANDROID_NDK_HOME",),
         "gradle": ("GRADLE_HOME",), "android": ("ANDROID_STUDIO_HOME",),
         "python": ("PROJECT_PYTHON",), "node": ("PROJECT_NODE",),
         "git": ("PROJECT_GIT",), "blender": ("PROJECT_BLENDER",),
         "postgresql": ("PROJECT_POSTGRES",)}
_MARK = ".megahub-owner"
_ENV = ".megahub-env.json"


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _path(name, relative=False):
    p = Path(name)
    _check((not p.anchor if relative else p.is_absolute()) and p.name and
           not str(name).startswith(("\\\\", "//")) and ".." not in p.parts,
           "expected a direct local path: " + str(name))
    if not relative:
        import portable_layout
        portable_layout.separate(p)
    for part in p.parts[int(bool(p.anchor)):]:
        _check(not part.endswith((" ", ".")) and ":" not in part and
               not Path(part).is_reserved(), "unsafe path component")
    return p


def _direct(p, directory=False):
    for ancestor in (*reversed(p.parents), p):
        s = ancestor.lstat()
        _check(not stat.S_ISLNK(s.st_mode) and not getattr(s, "st_file_attributes", 0)
               & stat.FILE_ATTRIBUTE_REPARSE_POINT, "indirect: " + str(ancestor))
    _check(stat.S_ISDIR(s.st_mode) if directory else
           stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "not private: " + str(p))
    return p


def _file(root, name):
    return _direct(root / _path(name, True))


def _digest(f):
    return hashlib.file_digest(f, "sha256").hexdigest()


def _sha(p):
    with _direct(p).open("rb") as f:
        return _digest(f)


def _pinned(path, pin):
    data = _direct(path).read_bytes()
    _check(hashlib.sha256(data).hexdigest() == pin, "evidence changed: " + str(path))
    return json.loads(data)


def _owned(root, owner):
    _check(_file(root, _MARK).read_text(encoding="utf-8").strip() == owner,
           "owner mismatch: " + str(root))


def _paths(plan, source=True):
    r, owner = plan["resources"], plan["owner"]
    _check(isinstance(owner, str) and owner.strip() and owner.strip() == owner, "owner")
    for group in ("databases", "saves", "logs", "builds", "consumers"):
        _check(isinstance(r.get(group, []), list), "expected list: " + group)
    _check(set(r.get("originals", {})) <= set(r.get("saves", [])), "unbound original")
    _check(all(isinstance(x, str) for group in ("databases", "saves") for x in r.get(group, [])),
           "file names must be strings")
    _check(not set(r).difference({"root", "target", "quiescent", "databases", "saves",
                                 "originals", "locations", "consumers", "builds", "logs"}),
           "unknown resource category")
    root, target = _path(r["root"]), _path(r["target"])
    journal = _direct(_path(plan["journal"]), True)
    for a, b in ((root, target), (root, journal), (target, journal)):
        _check(not (a.is_relative_to(b) or b.is_relative_to(a)), "overlapping paths")
    if source:
        _owned(root, owner)
    _owned(target.parent, owner)
    return r, root, target, journal / "resources-v1"


def _tools(r, root, target, owner):
    env, reports = {}, []
    for key, name in r.get("locations", {}).items():
        _check(key in _LOCATION, "unknown output location")
        for var in _LOCATION[key]:
            env[var] = str(target / _path(name, True))
    for tool in r.get("consumers", []):
        kind = tool["kind"]
        _check(kind in _TOOL and kind not in [x["kind"] for x in reports], "tool kind")
        home = _direct(_path(tool["home"]), True)
        exe = _file(home, tool["executable"])
        _check(_sha(exe) == tool["sha256"], "tool changed: " + kind)
        roles = set()
        for registration in tool["registrations"]:
            role = registration["role"]
            data = _pinned(_file(root, registration["path"]), registration["sha256"])
            _check(role not in roles and data["role"] == role and data["owner"] == owner
                   and data["kind"] == kind and _path(data["home"]) == home
                   and _path(data["executable"]) == exe, "stale registration: " + role)
            roles.add(role)
        required = {"consumer", "hub", "uninstaller"} if kind == "unity" else {"consumer"}
        _check(required <= roles <= {"consumer", "hub", "uninstaller"}, "registration missing")
        for var in _TOOL[kind]:
            env[var] = str(exe if kind == "unity" or var.startswith("PROJECT_") else home)
        reports.append(dict(kind=kind, registrations=sorted(roles), sha256=tool["sha256"],
                            action="preserve", runtime="not-executed"))
    return env, reports


def _retention(r, root, owner):
    lines, rotate, keep = {}, [], []
    for group in ("logs", "builds"):
        for spec in r.get(group, []):
            path = _file(root, spec["path"])
            _check(not any(path.is_relative_to(_path(t["home"])) for t in r.get("consumers", [])),
                   "protected tool installation: " + str(path))
            rec = _pinned(_file(root, spec["receipt"]), spec["sha256"])
            _check(rec["owner"] == owner and rec["path"] == spec["path"] and
                   rec["group"] == group and rec["sha256"] == _sha(path),
                   "unverified resource: " + str(path))
            entry = dict(path=spec["path"], sha256=rec["sha256"], bytes=path.stat().st_size)
            closed = rec.get("closed") is True and rec.get("active") is False and rec.get("shared") is False
            if group == "logs":
                _check(path.suffix.lower() == ".log" and closed, "not a closed private log")
                rotate.append(entry)
            else:
                _check(rec.get("valid") is True and type(rec["sequence"]) is int and
                       isinstance(rec["line"], str) and rec["line"].strip(), "unverified build")
                lines.setdefault(rec["line"], []).append((rec["sequence"], closed, entry))
    for line, items in lines.items():
        _check(len({i[0] for i in items}) == len(items), "ambiguous build order: " + line)
        for i, (_, closed, entry) in enumerate(sorted(items, reverse=True)):
            _check(i < 3 or closed, "protected predecessor: " + entry["path"])
            (keep if i < 3 else rotate).append(entry)
    return rotate, keep


def _review(plan):
    r, root, target, job = _paths(plan)
    _check(r.get("quiescent") is True, "writer not released")
    _check(not os.path.lexists(target), "target occupied: " + str(target))
    env, reports = _tools(r, root, target, plan["owner"])
    rotate, keep = _retention(r, root, plan["owner"])
    used, files, destinations = {_MARK, _ENV}, [], []
    def reserve(name):
        key = str(_path(name, True)).casefold()
        _check(key not in used, "duplicate resource: " + name)
        used.add(key)
    for group in ("logs", "builds"):
        for row in r.get(group, []):
            reserve(row["path"])
            reserve(row["receipt"])
    for tool in r.get("consumers", []):
        for rec in tool["registrations"]:
            reserve(rec["path"])
        exe = Path(tool["home"]) / tool["executable"]
        if exe.is_relative_to(root):
            reserve(str(exe.relative_to(root)))
    for group in ("databases", "saves"):
        for name in r.get(group, []):
            reserve(name)
            destinations.append(_path(name, True))
            actual = name
            if name in r.get("originals", {}):
                _check(group == "saves" and (not os.path.lexists(root / name) or
                       (root / name).is_symlink()), "original conflicts with live data")
                actual += ".p0-original"
                reserve(actual)
                _check(_sha(_file(root, actual)) == r["originals"][name], "original changed")
            p = _file(root, actual)
            row = dict(name=name, source=actual, group=group, bytes=p.stat().st_size, sha256=_sha(p))
            if group == "databases":
                with p.open("rb") as f:
                    _check(f.read(16) == b"SQLite format 3\0", "invalid database header")
                for suffix in ("-wal", "-shm", "-journal"):
                    reserve(name + suffix)
                _check(not os.path.lexists(str(p) + "-journal"), "pending rollback journal")
                wal = Path(str(p) + "-wal")
                if os.path.lexists(wal):
                    row.update(wal=_sha(wal), walBytes=wal.stat().st_size)
            files.append(row)
    _check(all((a == b or not a.is_relative_to(b)) for a in destinations
               for b in destinations) and all(not _path(n, True).is_relative_to(d)
               for n in r.get("locations", {}).values() for d in destinations),
           "file/directory conflict")
    _check(files or env or rotate or keep, "no resources")
    return dict(files=files, rotate=rotate, keep=keep, environment=env, consumers=reports,
                sourceBytes=sum(f["bytes"] + f.get("walBytes", 0) for f in files+rotate+keep),
                sourceFree=shutil.disk_usage(root).free, targetFree=shutil.disk_usage(target.parent).free,
                archiveFree=shutil.disk_usage(job.parent).free)


def review(plan):
    _, root, target, job = _paths(plan)
    if os.path.lexists(job):
        rec = _receipt(plan, job)
        remaining = _state(root, rec)
        return dict(status="interrupted" if not (job/"done").is_file() else
                    "reappeared" if remaining else "completed", remaining=remaining,
                    targetExists=os.path.lexists(target), receipt=str(job/"receipt.json"))
    return _review(plan)


def _copy(src, dst):
    with _direct(src).open("rb") as f, dst.open("xb") as out:
        shutil.copyfileobj(f, out)
        out.flush()
        os.fsync(out.fileno())


def _integrity(db):
    db.execute("PRAGMA trusted_schema=OFF")
    # quick_check skips UNIQUE constraints and index-to-table consistency.
    _check(db.execute("PRAGMA integrity_check(1)").fetchone() == ("ok",), "integrity_check failed")
    return dict(applicationId=db.execute("PRAGMA application_id").fetchone()[0],
                userVersion=db.execute("PRAGMA user_version").fetchone()[0],
                pageSize=db.execute("PRAGMA page_size").fetchone()[0],
                schemaObjects=db.execute("SELECT COUNT(*) FROM sqlite_schema").fetchone()[0])


def _database(root, row, work):
    # Never open the original, even read-only SQLite can create/modify SHM.
    src = _file(root, row["source"])
    replica, clean = work/"source.db", work/"clean.db"
    _copy(src, replica)
    _check(_sha(replica) == row["sha256"], "database changed")
    if row.get("walBytes"):
        wal = work/"source.db-wal"
        _copy(Path(str(src) + "-wal"), wal)
        _check(_sha(wal) == row["wal"], "WAL changed")
    with contextlib.closing(sqlite3.connect(replica)) as db, \
            contextlib.closing(sqlite3.connect(clean)) as dest:
        metadata = _integrity(db)
        if row.get("walBytes"):
            page = db.execute("PRAGMA page_size").fetchone()[0]
            busy, frames, done = db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            _check(not busy and frames == done and 32 + frames*(24+page) == row["walBytes"],
                   "ambiguous or truncated WAL")
        db.backup(dest)
        dest.execute("PRAGMA journal_mode=DELETE")
        _check(_integrity(dest) == metadata, "SQLite metadata changed during backup")
    return clean


def _probe(snapshot, parent):
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        probe = Path(tmp)/"restart.db"
        _copy(snapshot, probe)
        table = "probe_" + uuid.uuid4().hex
        with contextlib.closing(sqlite3.connect(probe)) as db:
            metadata = _integrity(db)
            db.execute("CREATE TABLE " + table + " (n INTEGER)")
            db.execute("INSERT INTO " + table + " VALUES (1)")
            db.commit()
            db.execute("BEGIN")
            db.execute("UPDATE " + table + " SET n = 2")
            db.rollback()
        with contextlib.closing(sqlite3.connect(probe)) as db:
            _check(_integrity(db) == dict(metadata, schemaObjects=metadata["schemaObjects"] + 1),
                   "SQLite metadata changed after restart")
            _check(db.execute("SELECT n FROM " + table).fetchall() == [(1,)], "restart failed")
        return dict(metadata, integrity=True, rollback=True, reopened=True)


def _archive(job, digest):
    _check(len(digest) == 64 and all(c in "0123456789abcdef" for c in digest), "bad digest")
    return job / (digest + ".gz")


def _pack(job, source, digest):
    dst = _archive(job, digest)
    if not os.path.lexists(dst):
        with _direct(source).open("rb") as f, dst.open("xb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as out:
                shutil.copyfileobj(f, out)
            raw.flush()
            os.fsync(raw.fileno())
    with gzip.open(_direct(dst), "rb") as f:
        _check(_digest(f) == digest, "backup readback failed")


def _restore_file(job, dst, digest):
    _direct(dst.parent, True)
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
        staged = Path(tmp)/"verified"
        with gzip.open(_direct(_archive(job, digest)), "rb") as src, staged.open("xb") as out:
            shutil.copyfileobj(src, out)
            out.flush()
            os.fsync(out.fileno())
        _check(_sha(staged) == digest, "recovery mismatch: " + str(dst))
        if os.name == "nt":
            staged.rename(dst)  # refuses to overwrite a raced destination on Windows
        else:
            os.link(staged, dst)


def _key(plan):
    data = [plan["owner"], plan["journal"], plan["resources"]]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _receipt(plan, job):
    rec = json.loads(_file(job, "receipt.json").read_bytes())
    allowed = {x["path"] for group in ("logs", "builds") for x in plan["resources"].get(group, [])}
    _check({x["path"] for x in rec["rotate"] + rec["keep"]} == allowed, "rotation list changed")
    _check(rec["key"] == _key(plan), "journal belongs to a different plan")
    _check(set(rec["snapshots"]) == set(plan["resources"].get("databases", [])) |
           set(plan["resources"].get("saves", [])), "recovery list changed")
    return rec


def _publish(plan, rec, target, job):
    if not os.path.lexists(target):
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage = Path(tmp)/"project"
            stage.mkdir(mode=0o700)
            for name, digest in rec["snapshots"].items():
                dst = stage / _path(name, True)
                dst.parent.mkdir(mode=0o700,parents=True, exist_ok=True)
                _restore_file(job, dst, digest)
            for loc in plan["resources"].get("locations", {}).values():
                (stage/_path(loc, True)).mkdir(mode=0o700,parents=True, exist_ok=True)
            with (stage/_ENV).open("x", encoding="utf-8") as f:
                json.dump(rec["environment"], f, sort_keys=True)
            from hub_install import _move
            _move(stage,target)
    _check(json.loads(_file(target, _ENV).read_bytes()) == rec["environment"],
           "target bindings changed")
    for name, digest in rec["snapshots"].items():
        _check(_sha(_file(target, name)) == digest, "existing state changed: " + name)
        if name in plan["resources"].get("databases", []):
            _check(not any(os.path.lexists(target/(name+s)) for s in ("-wal", "-shm", "-journal")),
                   "target database already active")
            _probe(target/name, job)
    for loc in plan["resources"].get("locations", {}).values():
        _direct(target/_path(loc, True), True)
    return dict(target=str(target), environment=rec["environment"],
                recovered=rec["snapshots"], restartProbes=len(plan["resources"].get("databases", [])))


def restore(plan):
    """Simulated recovery on local storage. Does not read the previous source root."""
    _, _, target, job = _paths(plan, source=False)
    return _publish(plan, _receipt(plan, job), target, job)


@contextlib.contextmanager
def _exclusive(path, pin):
    """Require exclusive Windows access before rotation, delete by the verified handle."""
    _direct(path)
    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes as w
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
        create.restype = w.HANDLE
        handle = create(str(path), 0x80010000, 0, None, 3, 0x00200000, None)
        if handle == w.HANDLE(-1).value:
            raise OSError(ctypes.get_last_error(), "resource locked: " + str(path))
        stream = os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb")
        def remove():
            disposition = w.BOOL(True)
            if not kernel.SetFileInformationByHandle(w.HANDLE(handle), 4, ctypes.byref(disposition),
                                                     ctypes.sizeof(disposition)):
                raise OSError(ctypes.get_last_error(), "cannot rotate: " + str(path))
    else:
        import fcntl
        stream = path.open("rb")
        def remove():
            _check(os.path.samestat(path.lstat(), os.fstat(stream.fileno())), "replaced file")
            path.unlink()
    with stream:
        if os.name != "nt":
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _check(os.fstat(stream.fileno()).st_nlink == 1 and _digest(stream) == pin,
               "changed before rotation: " + str(path))
        yield remove


def _state(root, rec):
    remaining = [row["path"] for row in rec["rotate"] if os.path.lexists(root/row["path"])]
    for row in rec["keep"]:
        _check(_sha(_file(root, row["path"])) == row["sha256"], "retained build changed")
    return remaining


def _prepare(plan, root, job):
    rec = _review(plan)
    job.mkdir(mode=0o700)
    rec.update(key=_key(plan), snapshots={})
    for row in rec["files"]:
        with tempfile.TemporaryDirectory(dir=job) as tmp:
            if row["group"] == "databases":
                src = _database(root, row, Path(tmp))
                digest = _sha(src)
            else:
                src = root/row["source"]
                digest = row["sha256"]
            _pack(job, src, digest)
            rec["snapshots"][row["name"]] = digest
    for row in rec["rotate"]:
        _pack(job, root/row["path"], row["sha256"])
    latest = _review(plan)
    _check(all(latest[k] == rec[k] for k in ("files", "rotate", "keep", "environment", "consumers")),
           "inputs changed during backup")
    rec["archiveBytes"] = sum(f.stat().st_size for f in job.glob("*.gz"))
    with (job/"receipt.json").open("x", encoding="utf-8") as f:
        json.dump(rec, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    return rec


def apply(plan):
    r, root, target, job = _paths(plan)
    _check(r.get("quiescent") is True, "writer not released")
    if os.path.lexists(job):
        rec = _receipt(plan, job)
        _check((job/"done").is_file(), "interrupted rotation, inspect journal and rollback")
        remaining = _state(root, rec)
        return dict(status="reappeared" if remaining else "unchanged", remaining=remaining,
                    **_publish(plan, rec, target, job))
    # No final journal until all copies are readable. A failed WAL check can be
    # retried after the writer provides a consistent source, without stale state.
    with tempfile.TemporaryDirectory(dir=job.parent) as tmp:
        pending = Path(tmp)/"pending"
        rec = _prepare(plan, root, pending)
        from hub_install import _move
        _move(pending,job)
    with contextlib.ExitStack() as stack:
        removers = [stack.enter_context(_exclusive(root/x["path"], x["sha256"])) for x in rec["rotate"]]
        result = _publish(plan, rec, target, job)
        before = shutil.disk_usage(root).free
        for remove in removers:
            remove()
    after = shutil.disk_usage(root).free
    remaining = _state(root, rec)
    _check(not remaining, "remaining paths: " + repr(remaining))
    (job/"done").touch(exist_ok=False)
    return dict(status="applied", sourceBytes=rec["sourceBytes"], archiveBytes=rec["archiveBytes"],
                rotatedBytes=sum(x["bytes"] for x in rec["rotate"]), freeBytesDelta=after-before,
                freeBefore=before, freeAfter=after, sourceFreeDelta=after-rec["sourceFree"],
                kept=[x["path"] for x in rec["keep"]],
                consumers=rec["consumers"], remaining=remaining, **result)


def rollback(plan):
    r, root, _, job = _paths(plan)
    rec = _receipt(plan, job)
    permitted = {row["path"] for group in ("logs", "builds") for row in r.get(group, [])}
    restored = []
    for row in rec["rotate"]:
        _check(row["path"] in permitted, "unapproved recovery destination")
        dst = root/_path(row["path"], True)
        if os.path.lexists(dst):
            _check(_sha(dst) == row["sha256"], "occupied recovery path: " + str(dst))
        else:
            _restore_file(job, dst, row["sha256"])
            restored.append(row["path"])
    return dict(restored=restored, targetPreserved=True)


def _bootstrap(target, journal, pins):
    """Create a clean environment at its final path. Never activate or install packages."""
    import subprocess
    import venv
    folder = target / ".venv"
    _check(not os.path.lexists(folder), "never reuse a project-supplied interpreter")
    venv.EnvBuilder(with_pip=False, symlinks=False, system_site_packages=False).create(folder)
    exe = _file(folder, "Scripts/python.exe" if os.name == "nt" else "bin/python")
    code = """
import hashlib, json, pathlib, sqlite3, sys
root = pathlib.Path(sys.prefix).parent
files = json.load(sys.stdin)
proof = {}
for name in files:
    with (root / name).open('rb') as f:
        proof[name] = hashlib.file_digest(f, 'sha256').hexdigest()
print(json.dumps([sys.prefix, sys.base_prefix, sys.flags.isolated, proof, sqlite3.sqlite_version]))
"""
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}}
    env.update({k: str(journal) for k in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE")})
    p = subprocess.run([str(exe), "-I", "-B", "-c", code], cwd=journal, env=env,
                       input=json.dumps(sorted(pins)).encode(), capture_output=True, timeout=90)
    _check(p.returncode == 0, "fresh interpreter failed")
    prefix, base, isolated, hashes, sqlite = json.loads(p.stdout)
    _check(Path(prefix) == folder and prefix != base and isolated and hashes == pins,
           "fresh environment or project readback mismatch")
    return dict(venv=True, isolated=True, files=len(hashes), sqlite=sqlite, installs=0)


def environment(plan, action):
    """Additional project-only restart adapter. See README.md."""
    import platform
    import sys
    import drill
    import transfer as t
    spec, owner = plan["environment"], plan["owner"]
    _check(action in ("environment-review", "environment-backup", "environment-stage"),
           "unknown environment action")
    _check(plan.get("schema") == 1 and isinstance(owner, str) and owner.strip()
           and spec.get("quiescent") is True and spec.get("reviewed") is True,
           "offline owner-reviewed project required")
    root, target, journal = map(t._path, (spec["root"], spec["target"], plan["journal"]))
    for a, b in ((root, target), (root, journal), (target, journal)):
        _check(not (a.is_relative_to(b) or b.is_relative_to(a)), "overlapping environment paths")
    t._directory(journal)
    t._directory(target.parent)
    _owned(target.parent, owner)
    _check(not os.path.lexists(target), "environment target already exists")
    job = journal / "restart-v1"
    token = t._digest(t._json([owner, spec]))
    runtime = dict(version=platform.python_version(), sha256=_sha(Path(sys.executable)))
    pins = spec.get("files")
    if action != "environment-stage":
        t._directory(root)
        _owned(root, owner)
        profile = drill._profile(root, spec["profile"])
        for rows in profile["groups"].values():
            for row in rows:
                tools = row.get("tools", row.get("versions", {}))
                _check(all(v == runtime["version"] for k, v in tools.items()
                           if k.lower() == "python"), "Python version differs from the profile")
        fingerprints = {f["path"]: f["sha256"] for rows in profile["groups"].values() for f in rows}
        for name in fingerprints:
            path = _path(name, True)
            _check(path.parts[0].lower() not in {".venv", _ENV, _MARK} and
                   path.name.lower() not in {".env", ".netrc", ".git-credentials", "credentials.json"},
                   "private or reserved restart file")
        _check(pins is None or fingerprints == pins, "project content changed")
        _check("python" not in spec or runtime == spec["python"], "interpreter changed")
        if action == "environment-review":
            return dict(writes=False, files=fingerprints, python=runtime,
                        undeclared=profile["undeclared"])
        _check(pins and spec.get("python") == runtime, "bind the reviewed files and interpreter")
        job.mkdir(mode=0o700)
        for name, digest in sorted(pins.items()):
            _pack(job, _file(root, name), digest)
        _check(drill._profile(root, spec["profile"]) == profile, "source changed during backup")
        t._save(job / "manifest.json", dict(plan=token, profile=profile))
        return dict(files=len(pins), manifestSha256=_sha(job / "manifest.json"))
    _check(pins and spec.get("python") == runtime, "interpreter or file pins missing or changed")
    t._directory(job)
    rec = t._load(job / "manifest.json", token)
    _check(rec and pins == {row["path"]: row["sha256"] for rows in rec["profile"]["groups"].values()
                            for row in rows}, "unbound restart manifest")
    target.mkdir(mode=0o700)
    identity = t._identity(target)
    try:
        # Use only names from the approved plan. No archive member controls a destination.
        for name, digest in sorted(pins.items()):
            dst = target / _path(name, True)
            dst.parent.mkdir(mode=0o700,parents=True, exist_ok=True)
            _restore_file(job, dst, digest)
        for name in spec["profile"].get("drives", []):
            for loc in _pinned(_file(target, name), pins[name]).values():
                (target / drill._rel(loc)).mkdir(mode=0o700,parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=journal) as tmp:
            profile = drill._profile(target, spec["profile"], Path(tmp))
        drill.verify_groups(profile["groups"], rec["profile"]["groups"])
        result = _bootstrap(target, journal, pins)
        (target / _MARK).write_text(owner, encoding="utf8")
        return dict(result, databasesReopened=len(profile["groups"].get("databases", [])),
                    runtimeMatch=rec["profile"]["runtime"] == profile["runtime"],
                    undeclared=profile["undeclared"], hostImports=0)
    except BaseException:
        if t._identity(target) == identity:
            from hub_install import _move
            _move(target,target.with_name(target.name + ".aborted-" + uuid.uuid4().hex))
        raise
