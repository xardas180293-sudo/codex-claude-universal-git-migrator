"""Recreate only explicitly selected Cursor records in a fresh offline receiver.

The receiver has no client settings, secrets, hooks or active project. Original
workspace lookup and conversation reads run on the new files, never a profile.
"""
import __future__
import ast
import base64
from contextlib import closing, ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import handoff
import cursor_assets
import transcript_media
import transcript_cursor as cursor
from transcript_cursor import arc, transfer
from native import identity, require, sha


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _folder(path):
    path.mkdir(mode=0o700)
    transfer._directory(path)
    handoff._private(path, create=True, inherit=True)
    return path


def _write(path, raw):
    with path.open("xb") as f:
        if os.name != "nt":
            os.chmod(path, 0o600)
        handoff._private(path, create=True)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    require(transfer.read_bound(path, _digest(raw), len(raw)) == raw, "receiver drift")


def _layout(plan):
    require(set(plan) == {"owner", "schema", "journal", "cursorRestore"}
            and type(plan["schema"]) is int and plan["schema"] == 1
            and type(plan["owner"]) is str and plan["owner"].strip(), "separate restore plan")
    cfg = plan["cursorRestore"]
    require(type(cfg) is dict and cfg.keys()-{"digest"} ==
            {"originalRoot", "root", "closed", "project", "sessions"}
            and cfg["closed"] is True and type(cfg["sessions"]) is list
            and 1 <= len(cfg["sessions"]) <= 8, "one to eight closed archives")
    name = cfg["project"]
    require(type(name) is str and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name)
            and not re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", name, re.I), "project name")
    root, journal = map(arc._detached_folder, (cfg["root"], plan["journal"]))
    parent = arc.clean(arc._path(cfg["originalRoot"]))
    home = Path.home()
    outside = {home/".cursor", home/".cursor-exp", home/".config/Cursor",
               home/"Library/Application Support/Cursor", home/"AppData/Roaming/Cursor",
               home/"AppData/Local/Cursor"}
    outside.update(Path(os.environ[k])/"Cursor" for k in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")
                   if os.environ.get(k))
    for a, b in [(root,journal), (root,parent), (journal,parent),
                 *((a,b) for a in (root, journal) for b in outside | {x.resolve() for x in outside})]:
        require(not a.is_relative_to(b) and not b.is_relative_to(a), "separate offline roots")
    arc._owned(root, plan["owner"])
    dest = journal/"cursor-restore"
    require(not os.path.lexists(dest), "fresh receiver required")
    return cfg, root, parent, dest


def _file(root, ref, filename, total):
    require(Path(ref["file"]).name == filename, "wrong archive name")
    link = dict(file=ref["file"], sha256=ref["sha256"])
    raw = transcript_media.read_attachment(root, link, (64 << 20)-total[0])
    total[0] += len(raw)
    return arc._json(raw)


def _decode(record, pinned=True):
    raw = base64.b64decode(record["value"], validate=True)
    require(not pinned or record["sha256"] == _digest(raw), "invalid selected bytes")
    return raw


def _value(record, pinned=True):
    raw = _decode(record, pinned)
    require(record["type"] in ("text","blob") and len(raw) <= 8 << 20, "invalid SQLite value")
    return raw.decode("utf8") if record["type"] == "text" else raw


def _record_bytes(value):
    return value.encode("utf8") if isinstance(value, str) else value


def _reference(bubble, field, index):
    require(field in cursor_assets.FIELDS and type(index) is int and 0 <= index < 4096,
            "attachment field")
    rows = bubble
    for part in field.split("."):
        rows = rows[part]
    require(type(rows) is list and index < len(rows), "attachment index")
    return cursor_assets._reference(rows[index])


def _edit_refs(bubbles):
    refs = set()
    for b in bubbles.values():
        tool = b.get("toolFormerData") or {}
        if b["type"] == 2 and b.get("capabilityType") == 15 and tool.get("name") == "edit_file_v2":
            result = tool.get("result") or ""
            if result.lstrip().startswith("{"):
                detail = arc._json(result.encode())
                for field in ("beforeContentId", "afterContentId"):
                    key = detail.get(field)
                    if key:
                        require(type(key) is str, "invalid content key")
                        refs.add(key)
    return refs


def _assets(assets, sid, bubbles, store, plans, attachments, refs):
    require(set(assets) == {"schema","sessionId","contents","plans","attachments"}
            and type(assets["schema"]) is int and assets["schema"] == 1 and assets["sessionId"] == sid
            and all(type(assets[k]) is list and len(assets[k]) <= 64
                    for k in ("contents","plans","attachments")), "foreign assets")
    seen = set()
    for rec in assets["contents"]:
        key = rec["key"]
        require(key in refs and key not in seen and cursor_assets.CONTENT.fullmatch(key),
                "unbound edit content")
        seen.add(key)
        value = _value(rec)
        require(store.setdefault(key,value) == value, "conflicting edit content")
    for rec in assets["plans"]:
        key, entry = rec["id"], rec["entry"]
        linked = entry.get("referencedBy", [])
        require(type(key) is str and key and len(key) <= 256 and entry.get("id",key) == key and
                (entry.get("createdBy") == sid or (type(linked) is list and sid in linked)),
                "foreign plan")
        raw = _decode(rec)
        raw.decode("utf-8-sig")
        stamp = entry.get("lastUpdatedAt", 0)
        require(type(stamp) is int and type(linked) is list and len(raw) <= 2 << 20,
                "invalid plan metadata")
        item = plans.setdefault(key, (raw, [], stamp))
        require(item[0] == raw and item[2] == stamp and sid not in item[1], "conflicting plan")
        item[1].append(sid)
    for rec in assets["attachments"]:
        bid, field, pos = rec["bubbleId"], rec["field"], rec["index"]
        key = (sid,bid,field,pos)
        require(key not in attachments and rec["kind"] in ("image","file") and rec["reference"]
                and type(rec["reference"]) is str and rec["reference"] == _reference(bubbles[bid],field,pos), "foreign attachment")
        attachments[key] = _decode(rec)
        require(attachments[key], "empty attachment")
    return seen


def _collect(root, sessions, api, ancestry=None):
    store, headers, plans, attachments = {}, {}, {}, {}
    total, unbound = [0], set()
    for ref in sessions:
        require(type(ref) is dict and ref.keys()-{"assets"} == {"file","sha256","sessionId"},
                "session selection")
        sid = identity(ref["sessionId"])
        require(sid == ref["sessionId"] and sid not in headers, "duplicate session")
        data = _file(root, ref, "cursor-selected.json", total)
        rows = data["rows"]
        require(set(data) == {"rows"} and type(rows) is list and 2 <= len(rows) <= 4097, "selection shape")
        for rec in rows:
            require(set(rec) == {"key","type","value"} and rec["key"] not in store, "duplicate key")
            store[rec["key"]] = _value(rec, False)
        key = "composerData:" + sid
        composer = arc._json(_record_bytes(store[key]))
        require(rows[0]["key"] == key and composer.get("composerId", sid) == sid, "foreign composer")
        items = api["_bubble_ids_from_composer"](composer)
        bubbles = {}
        for header, record in zip(items, rows[1:], strict=True):
            require(header.get("composerId", sid) == sid, "foreign Cursor bubble header")
            bid = header["bubbleId"]
            require(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", bid) and record["key"] == "bubbleId:"+sid+":"+bid,
                    "foreign or reordered bubble")
            b = arc._json(_record_bytes(store[record["key"]]))
            require(b.get("bubbleId",bid) == bid and b.get("composerId",sid) == sid and
                    type(b["type"]) is int and b["type"] in (1,2) and
                    type(header.get("type", b["type"])) is int and header.get("type",b["type"]) == b["type"],
                    "bubble identity mismatch")
            bubbles[bid] = b
        # Recovery preserves all archived rows. Inspect each explicit graph
        # independently of the optional branch-only transcript projection.
        _, graph = cursor._branch(items, bubbles, archive=True)
        if ancestry is not None:
            ancestry.append(graph)
        refs = _edit_refs(bubbles)
        bound = set()
        if "assets" in ref:
            link = ref["assets"]
            require(set(link) == {"file","sha256"} and Path(link["file"]).parent == Path(ref["file"]).parent,
                    "select sibling assets")
            bound = _assets(_file(root, link, "cursor-assets.json", total), sid, bubbles,
                            store, plans, attachments, refs)
        unbound.update(refs - bound)
        headers[sid] = dict(composerId=sid, type="head", name=composer.get("name") or sid[:8],
                            createdAt=composer.get("createdAt") or 0,
                            lastUpdatedAt=composer.get("lastUpdatedAt") or composer.get("createdAt") or 0,
                            referencedPlans=[k for k,(_,ids,_) in plans.items() if sid in ids])
    require(not unbound.intersection(store), "content key resolves outside selected assets")
    return store, headers, plans, attachments


def _adapter(parent):
    api = cursor._reader(parent, None)
    # Add only the pinned project-listing and registry readers. No profile discovery.
    code = transfer._git(parent/arc.AGENT.replace("/", "--"), "cat-file", "blob",
                         arc.REV + ":agent_migrator/agents/cursor.py")
    require(_digest(code) == cursor._PIN, "Cursor reader drift")
    functions = []
    for node in ast.parse(code).body:
        if isinstance(node, ast.FunctionDef) and node.name in (
                "_get_composer_ids", "_first_user_text", "_find_workspace_dir"):
            functions.append(node)
        if isinstance(node, ast.ClassDef) and node.name == "CursorAdapter":
            functions.extend(f for f in node.body if isinstance(f, ast.FunctionDef)
                             and f.name == "list_conversations")
    require(len(functions) == 4, "unexpected listing adapter")
    exec(compile(ast.Module(functions, type_ignores=[]), "<pinned Cursor listing>", "exec",
                 flags=__future__.annotations.compiler_flag), api)
    return api


def _populate(db, store, registry):
    with db:
        db.execute("CREATE TABLE ItemTable(key TEXT PRIMARY KEY, value BLOB)")
        db.executemany("INSERT INTO ItemTable VALUES (?,?)", registry.items())
        if store is not None:
            db.execute("CREATE TABLE cursorDiskKV(key TEXT PRIMARY KEY, value BLOB)")
            db.executemany("INSERT INTO cursorDiskKV VALUES (?,?)", store.items())


def _database(path, store, registry):
    with path.open("xb"):
        if os.name != "nt":
            os.chmod(path, 0o600)
        handoff._private(path, create=True)
    with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True)) as db:
        _populate(db, store, registry)
    pin = sha(path)
    cursor._sealed(path, pin)
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                and dict(db.execute("SELECT key,value FROM ItemTable")) == registry, "registry drift")
        if store is not None:
            require(dict(db.execute("SELECT key,value FROM cursorDiskKV")) == store, "session drift")
    return pin


def _uri(path):
    return {"$mid": 1, "scheme":"file", "fsPath":str(path), "external":path.as_uri(),
            "path": unquote(urlparse(path.as_uri()).path)}


def _verify_receiver(workspace, project, media, attachments, mapping):
    # Reopen the inert receiver files by expected name. Untrusted metadata
    # never supplies a filesystem path, even if changed after initial write.
    expected = arc._dump(dict(folder=project.as_uri()))
    require(transfer.read_bound(workspace/"workspace.json", _digest(expected), len(expected)) == expected,
            "Cursor project association drift")
    if attachments:
        index = arc._dump(mapping)
        require(transfer.read_bound(media/"references.json", _digest(index), len(index)) == index
                and len(mapping) == len(attachments), "Cursor attachment index drift")
        for n, record in enumerate(mapping):
            key = tuple(record[k] for k in ("sessionId", "bubbleId", "field", "index"))
            raw = attachments[key]
            require(record["file"] == f"a{n}.bin" and
                    transfer.read_bound(media/f"a{n}.bin", record["sha256"], len(raw)) == raw,
                    "Cursor attachment changed")


def _run(plan, action):
    with ExitStack() as opened:
        return _restore(plan, action, opened)


def _restore(plan, action, opened):
    cfg, root, parent, dest = _layout(plan)
    api = _adapter(parent)
    graphs = []
    store, headers, plans, attachments = _collect(root, cfg["sessions"], api, graphs)
    project = dest/"projects"/cfg["project"]
    work_id = _digest(project.as_uri().encode())[:32]
    workspace = dest/"User"/"workspaceStorage"/work_id
    global_db = dest/"User"/"globalStorage"/"state.vscdb"
    ws_db = workspace/"state.vscdb"
    binding = dict(id=work_id, uri=_uri(project))
    registry, payloads = {}, {}
    for i, (key,(raw,ids,stamp)) in enumerate(plans.items()):
        path = dest/"plans"/f"p{i}.bin"
        payloads[str(path)] = (path,raw)
        registry[key] = dict(id=key, uri=_uri(path), referencedBy=ids, lastUpdatedAt=stamp)
    local = {"composer.composerData":json.dumps(dict(allComposers=list(headers.values())))}
    shared = {"composer.composerHeaders":json.dumps(dict(allComposers=[
        dict(row,workspaceIdentifier=binding) for row in headers.values()]))}
    if plans:
        shared["composer.planRegistry"] = json.dumps(registry)

    class Plan:
        def __init__(self, path):
            self.path, self.raw = payloads[path]

        def exists(self):
            return True

        def read_text(self, encoding):
            require(encoding == "utf-8", "unexpected plan encoding")
            if disk:
                return transfer.read_bound(self.path, _digest(self.raw), len(self.raw)).decode("utf-8-sig")
            return self.raw.decode("utf-8-sig")

    def connect(uri, /, **kwargs):
        if not disk:
            require(uri == f"file:{global_db}?mode=ro", "unexpected reader")
            conn = sqlite3.connect(":memory:")
            _populate(conn, store, shared)
        else:
            db = {f"file:{p}?mode=ro":p for p in (global_db, ws_db)}[uri]
            conn = sqlite3.connect(db.as_uri()+"?mode=ro&immutable=1", uri=True)
        opened.callback(conn.close)
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA query_only=ON")
        return conn

    api.update(Path=Plan, sqlite3=SimpleNamespace(connect=connect), _global_db_path=lambda: global_db,
               _workspace_storage_dir=lambda: workspace.parent,
               _project_path_key=lambda p: p.as_uri(), _folder_uri_key=lambda uri: uri)
    client = SimpleNamespace(agent_id="cursor")
    disk = False

    def read(sid):
        conv = api["read_conversation"](client, sid, project)
        require(conv.info.id == sid and any(getattr(t,"role",None) == "user" for t in conv.turns),
                "no readable conversation")
        opened.pop_all().close()
        if headers[sid]["referencedPlans"]:
            latest = max((plans[k] for k in headers[sid]["referencedPlans"]), key=lambda p:p[2])
            body = api["_strip_cursor_plan_frontmatter"](latest[0].decode("utf-8-sig"))
            require(body and conv.plan_content == body, "wrong plan")
        else:
            require(conv.plan_content is None, "foreign plan")
        return _digest(json.dumps(dict(turns=[vars(t) for t in conv.turns], plan=conv.plan_content),
                                  allow_nan=False, default=lambda b: {"blobSha256":_digest(b)}).encode())

    expected = {sid:read(sid) for sid in headers}
    digest = _digest(arc._canonical(dict(config={k:v for k,v in cfg.items() if k != "digest"},
                                        project=project.as_uri(), adapter=cursor._PIN,
                                        expected=expected, owner=plan["owner"])))
    require("digest" not in cfg or cfg["digest"] == digest, "changed restore proposal")
    report = dict(digest=digest, writes=False, sessions=len(headers), records=len(store),
                  attachments=len(attachments), plans=len(plans), revision=arc.REV,
                  adapterSha256=cursor._PIN, toolsExecuted=0, clientRecognition=None,
                  resumed=False, profileWrites=False, scope="offline-cursor-databases",
                  branchedSessions=sum((g["branchLeaves"] or 0) > 1 for g in graphs),
                  unknownAncestry=sum(g["branchLeaves"] is None for g in graphs),
                  clientRestartVerified=False, liveContinuationVerified=False)
    if action == "cursor-restore-review":
        return report
    require(cfg.get("digest") == digest, "bind the reviewed restore proposal")
    _folder(dest)
    _folder(project.parent)
    _folder(project)
    _folder(dest/"User")
    _folder(global_db.parent)
    _folder(workspace.parent)
    _folder(workspace)
    _write(workspace/"workspace.json", arc._dump(dict(folder=project.as_uri())))
    if payloads:
        _folder(dest/"plans")
        for path,raw in payloads.values():
            _write(path, raw)
    if attachments:
        media = _folder(dest/"attachments")
        mapping = []
        for n, ((sid,bid,field,index), raw) in enumerate(attachments.items()):
            file = media/f"a{n}.bin"
            _write(file, raw)
            mapping.append(dict(sessionId=sid,bubbleId=bid,field=field,index=index,
                                file=file.name,sha256=_digest(raw)))
        _write(media/"references.json", arc._dump(mapping))
    pins = {global_db:_database(global_db, store, shared), ws_db:_database(ws_db, None, local)}
    disk = True
    listed = api["list_conversations"](client, project)
    require(sorted(c.id for c in listed) == sorted(headers) and
            {c.id:read(c.id) for c in listed} == expected, "Cursor reader drift")
    for path, pin in pins.items():
        cursor._sealed(path, pin)
    files = [global_db, ws_db, workspace/"workspace.json", *(p for p,_ in payloads.values())]
    if attachments:
        files += [media/"references.json", *(media/m["file"] for m in mapping)]
    _verify_receiver(workspace, project, dest/"attachments", attachments, mapping if attachments else [])
    return dict(report, writes=True, folder=dest.name, workspace=work_id,
                projectBindingVerified=True, attachmentsReopened=len(attachments),
                verified=True, listed=len(listed), reopened=len(listed),
                files={p.relative_to(dest).as_posix():sha(p) for p in files})


def run(plan, action):
    require(action in ("cursor-restore-review","cursor-restore-stage"), "unknown Cursor action")
    try:
        return _run(plan, action)
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError, IndexError,
            OverflowError, sqlite3.Error, OSError, NameError):
        raise ValueError("invalid or unsupported Cursor selection, project or receiver") from None
