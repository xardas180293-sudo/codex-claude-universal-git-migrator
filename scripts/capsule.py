"""Inspect pinned local agent-capsule ZIPs and bind historical media for detached exchange."""
import io
import bounded_zip
import json
import re
import stat
import sqlite3
import zipfile
import zlib
from configuration import _digest, _unique
from resources import _check, _direct, _owned, _path

MAX = 128 << 20


def _member(root, spec):
    _check(set(spec) == {"path","sha256"}, "file binding required")
    file = _direct(root / _path(spec["path"], True))
    _check(file.stat().st_size <= MAX, "capsule too large")
    with file.open("rb") as stream:
        raw = stream.read(MAX + 1)
    _check(len(raw) <= MAX and _digest(raw) == spec["sha256"], "changed capsule input")
    return raw


def _read(data):
    with bounded_zip.open_zip(data, MAX) as archive:
        infos = archive.infolist()
        _check(len(infos) <= 4096 and sum(f.file_size for f in infos) <= MAX, "capsule limits")
        payload = {}
        for f in infos:
            name = f.filename
            _check(name == f.orig_filename and not f.flag_bits & 1 and
                   stat.S_IFMT(f.external_attr >> 16) in (0,stat.S_IFREG)
                   and f.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)
                   and name not in payload and re.fullmatch(r"[a-zA-Z0-9._/-]+",name)
                   and not set(name.split("/")) & {"",".",".."}, "unsafe capsule member")
            payload[name] = bounded_zip.member(data, archive, f)
    return payload


def _database(raw, sid, cwd):
    _check(raw[:16] == b"SQLite format 3\0" and raw[18:20] == b"\x01\x01", "closed SQLite required")
    db = sqlite3.connect(":memory:")
    try:
        db.deserialize(raw)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        budget = iter(range(5000))
        db.set_progress_handler(lambda: next(budget, None) is None, 10000)
        _check(db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",), "bad database")
        _check(any(r[0:3] == ("main","threads","table") for r in db.execute("PRAGMA table_list")),
               "threads table required")
        _check(db.execute("SELECT cwd FROM threads WHERE id=? LIMIT 2",(sid,)).fetchall() == [(cwd,)],
               "thread binding mismatch")
    finally:
        db.close()


def _verify(root, spec, raw, agent, manifest):
    expected = {"id","cwd","index"} | ({"database"} if agent == "codex" else set())
    _check(type(spec) is dict and set(spec) == expected, "verification scope")
    sid, cwd = spec["id"], spec["cwd"]
    _check(isinstance(sid,str) and sid.strip() and isinstance(cwd,str) and cwd.strip()
           and manifest.get("source_cwd",cwd) == cwd
           and all(manifest.get(k, sid) == sid for k in ("thread_id","session_id")), "wrong identity")
    def objects(data):
        for line in data.splitlines():
            if line.strip():
                item = json.loads(line.decode("utf8"),object_pairs_hook=_unique)
                _check(type(item) is dict,"object required")
                yield item
    ids, paths, count = set(), set(), 0
    for event in objects(raw):
        count += 1
        meta = event.get("payload",{}) if agent == "codex" else event
        if agent == "codex" and event.get("type") == "session_meta":
            ids.add(meta["id"])
        if agent == "claude" and "sessionId" in event:
            ids.add(event["sessionId"])
        for row in (event,meta):
            if isinstance(row,dict) and row.get("cwd"):
                paths.add(row["cwd"])
    _check(ids == {sid} and paths == {cwd}, "wrong session or project")
    index = _member(root,spec["index"])
    if agent == "codex":
        entries = objects(index)
        _database(_member(root,spec["database"]),sid,cwd)
    else:
        entries = json.loads(index.decode("utf8"),object_pairs_hook=_unique)["entries"]
        _check(type(entries) is list, "Claude index required")
    matches = [e for e in entries if e.get("id" if agent=="codex" else "sessionId") == sid]
    _check(len(matches)==1 and matches[0].get("projectPath",cwd)==cwd
           and matches[0].get("cwd",cwd)==cwd,"missing, ambiguous or stale index")
    return dict(records=count, indexMatch=True, projectMatch=True,
                sqliteMatch=True if agent=="codex" else None, liveResume=False)


def _inspect(plan):
    opts = plan["capsule"]
    _check(set(opts) in ({"root","archive"},{"root","archive","restored"},
                         {"root","archive","restored","verify"}), "capsule scope")
    root = _direct(_path(opts["root"]),True)
    _owned(root,plan["owner"])
    files, manifest, agent, session, hashes, images = _contents(_member(root,opts["archive"]))
    match = None
    verification = None
    if "restored" in opts:
        raw = _member(root,opts["restored"])
        match = raw == files[session]
        if "verify" in opts:
            _check(match, "restored session differs")
            verification = _verify(root,opts["verify"],raw,agent,manifest)
    return dict(agent=agent, members=len(files), sessionSha256=hashes[session], images=images,
                restoredBytesMatch=match, verification=verification, checksumsVerified=True, clientVerified=False, activated=False)


def _contents(data):
    files = _read(data)
    def document(name):
        _check(len(files[name]) <= 4 << 20,"large capsule metadata")
        return json.loads(files[name].decode("utf8"),object_pairs_hook=_unique)
    manifest = document("manifest.json")
    agent = manifest.get("source_agent","codex")
    _check(agent in ("codex","claude") and manifest["artifact_type"] == "agent-capsule"
           and manifest["schema_version"] == 1, "capsule format")
    names = manifest["files"]
    _check(type(names) is list and sorted(names) == sorted(files),"capsule inventory")
    session = agent+"/session.jsonl"
    required = {session,"manifest.json","AGENT_README.md","safety/scan.json","checksums.json","agent/restore.md"}
    required |= ({"codex/thread-row.json","codex/index-entry.json"} if agent == "codex" else
                 {"claude/session-index-entry.json","agent/neutral.json"})
    _check(required <= files.keys() and files[session], "incomplete capsule")
    checks = document("checksums.json")
    hashes = {k:_digest(v) for k,v in files.items() if k != "checksums.json"}
    _check(checks == {"algorithm":"sha256","files":hashes}, "capsule checksum mismatch")
    index = "codex/assets/images.json"
    assets, images = set(), []
    if index in files:
        atlas = document(index)
        _check(agent == "codex" and atlas["schema"] == "agent-capsule.images.v1", "image schema")
        for item in atlas["images"]:
            state = item["status"]
            _check(state in ("copied","missing","unsupported"), "image disposition")
            rec = dict(index=len(images),status=state)
            if state == "copied":
                name = item["zip_path"]
                digest = hashes[name]
                _check(re.fullmatch(r"codex/assets/images/"+digest+r"\.[a-zA-Z0-9]+",name)
                       and digest == item["sha256"] and len(files[name]) == item["bytes"], "image mismatch")
                assets.add(name)
                rec.update(sha256=digest,bytes=len(files[name]))
            images.append(rec)
        assets.add(index)
    _check(files.keys() <= required | assets | {"agent/neutral.json"}, "unexpected capsule content")
    return files, manifest, agent, session, hashes, images


def run(plan,action):
    try:
        return _inspect(plan)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError,
            RecursionError, zipfile.BadZipFile, EOFError, zlib.error, sqlite3.Error, IndexError):
        raise ValueError("invalid or unbound capsule") from None


class Transcript:
    """Same read-only line reader in preview as for exported JSONL on disk."""
    def __init__(self, data):
        self.data = data

    def open(self, mode):
        _check(mode == "rb", "read only")
        return io.BytesIO(self.data)


_TAG = re.compile(r"""(<image\b[^>]*\bpath=)(["'])(.*?)\2([^>]*>)""")
_FORMATS = {"image/png": ("png", "PNG"), "image/jpeg": ("jpg", "JPEG"),
            "image/gif": ("gif", "GIF"), "image/webp": ("webp", "WEBP")}


def _rebind(raw, paths):
    """Only explicit image references. Never dereference a source pathname or URL."""
    used = set()
    expanded = len(raw)
    def resolve(path):
        nonlocal expanded
        _check(type(path) is str and path in paths, "unbound local image")
        expanded += max(0, len(paths[path].encode()) - len(path.encode()))
        _check(expanded <= MAX, "expanded references exceed limit")
        used.add(path)
        return paths[path]

    def visit(value):
        if type(value) is list:
            return [visit(v) for v in value]
        if type(value) is dict:
            out = {}
            for key, child in value.items():
                if key == "local_images" and child is not None:
                    _check(type(child) is list, "invalid image list")
                    out[key] = [resolve(path) for path in child]
                else:
                    out[key] = visit(child)
            return out
        if isinstance(value, str) and "<image" in value:
            def tag(m):
                return m[1] + m[2] + resolve(m[3]) + m[2] + m[4]
            return _TAG.sub(tag, value)
        return value

    stream = io.BytesIO()
    for line in io.BytesIO(raw):
        record = json.loads(line.decode("utf8"), object_pairs_hook=_unique)
        _check(type(record) is dict, "record required")
        payload = record.get("payload")
        if type(payload) is dict and ((record.get("type") == "event_msg" and
                                       payload.get("type") == "user_message") or
                                      (record.get("type") == "response_item" and
                                       payload.get("type") == "message" and payload.get("role") == "user")):
            updated = dict(record, payload=visit(payload))
        else:
            updated = record
        stream.write(line if updated == record else
                     json.dumps(updated, allow_nan=False, ensure_ascii=False).encode() + b"\n")
        _check(stream.tell() <= MAX, "expanded session exceeds limit")
    _check(used == paths.keys(), "orphan media")
    return stream.getvalue()


def _decode(data, fmt, budget):
    try:
        from PIL import Image
    except ImportError:
        raise ValueError("Pillow required for verified capsule image import") from None
    try:
        return _verify_image(Image, data, fmt, budget)
    except Image.DecompressionBombError:
        raise ValueError("unsafe media dimensions") from None


def _verify_image(Image, data, fmt, budget):
    with Image.open(io.BytesIO(data), formats=[fmt]) as im:
        pixels = im.width * im.height
        _check(0 < pixels <= min(24000000, budget) and getattr(im, "n_frames", 1) == 1,
               "static media and bounded dimensions required")
        im.verify()
    with Image.open(io.BytesIO(data), formats=[fmt]) as im:
        im.load()
    return pixels


def media(data, sid, cwd, target=None):
    """Interpret Codex v1 image manifests from z2z23n0/agent-capsule f5067895."""
    try:
        return _media(data, sid, cwd, target)
    except ValueError:
        raise
    except (OSError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, EOFError,
            zipfile.BadZipFile, zlib.error, RecursionError, SyntaxError, OverflowError):
        raise ValueError("invalid capsule media or session") from None


def _media(data, sid, cwd, target):
    _check(len(data) <= MAX, "large archive")
    files, manifest, agent, session, hashes, images = _contents(data)
    def document(name):
        _check(len(files[name]) <= 4 << 20, "large capsule metadata")
        return json.loads(files[name].decode("utf8"), object_pairs_hook=_unique)
    scan = document("safety/scan.json")
    thread = document("codex/thread-row.json")
    index = document("codex/index-entry.json")
    _check(agent == "codex" and type(manifest["schema_version"]) is int and
           manifest["thread_id"] == thread["id"] == index["id"] == sid and
           manifest["source_cwd"] == thread["cwd"] == cwd and
           scan["status"] == "ok" and not scan.get("findings"), "foreign or unreviewed archive")
    raw = files[session]
    header = json.loads(raw.partition(b"\n")[0], object_pairs_hook=_unique)
    _check(header["type"] == "session_meta" and header["payload"]["id"] == sid and
           header["payload"]["cwd"] == cwd, "unbound session")
    atlas = document("codex/assets/images.json")
    _check(type(atlas["images"]) is list and 0 < len(images) <= 1024, "select complete image bundle")
    paths, media_files, budget = {}, {}, 96000000
    for item in atlas["images"]:
        source = item["source_path"]
        _check(type(source) is str and 0 < len(source) <= 4096 and source == source.strip()
               and all(ord(c) >= 32 for c in source) and ".." not in re.split(r"[/\\]", source)
               and "://" not in source
               and source not in paths and item["status"] == "copied" and type(item["bytes"]) is int,
               "duplicate, missing or unsupported image")
        ext, fmt = _FORMATS[item["mime"]]
        pin = item["sha256"]
        name = pin + "." + ext
        _check(item["zip_path"] == "codex/assets/images/" + name and item["id"] == "img_" + pin[:16],
               "image identity mismatch")
        if name not in media_files:
            content = files[item["zip_path"]]
            budget -= _decode(content, fmt, budget)
            media_files[name] = content
        paths[source] = (target / name).as_posix() if target is not None else name
    summary = atlas["summary"]
    _check(all(type(summary[k]) is int and summary[k] == v for k,v in
               dict(copied=len(paths), bytes=sum(map(len, media_files.values())), missing=0, unsupported=0).items()),
           "image summary mismatch")
    if target is not None:
        _check(not set(str(target)) & set("""'"<>\r\n"""), "ambiguous tag target")
    projection = _rebind(raw, paths)
    return raw, media_files, projection
