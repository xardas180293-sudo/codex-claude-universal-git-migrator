"""Selected Cursor global-state conversations, never live profiles or entire state DBs.

The pinned reader gets an in-memory SQLite projection containing only the
explicit composer and its ordered bubbles. Optional references are bound
individually. The adapter sees only a virtual plan registry and selected text.
Target cursor-selected archives the selected rows, optional linked data and
the adapter's own projection. It performs no external format conversion.
Optional cursorLeaf projects just the selected parentBubbleId chain. The
private archive still contains the entire selected session and its assets.
cursorWorkspaceSha256 binds the canonical JSON of workspaceIdentifier in
composer.composerHeaders. A missing pin means unverified source association.
"""
import ast
import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from types import SimpleNamespace

import cursor_assets
import doctor
import transcript_archive as arc
import transfer
from native import identity, require, sha


_PIN = "fcc447aa0852312cc7e75191bbb95d1fbb447d646184c8d0b2834ab907d4f726"
_FIELDS = {"_TYPE_USER", "_TYPE_ASSISTANT", "_CAPABILITY_TOOL", "_CAPABILITY_SKIP",
           "_CURSOR_INTERNAL_TOOLS", "_CURSOR_TO_STANDARD_TOOL_MAP"}


def _reader(parent, memory):
    """Use only the original read method and its reviewed pure helpers."""
    spec = arc.original_matrix._catalogue()["sources"][arc.AGENT]
    require(spec["revision"] == arc.REV and spec["license"] == "CC BY-SA 4.0", "adapter revision")
    arc.original_matrix._verify(parent, arc.AGENT, spec, False)
    code = transfer._git(parent/arc.AGENT.replace("/", "--"), "cat-file", "blob",
                         arc.REV + ":agent_migrator/agents/cursor.py")
    require(hashlib.sha256(code).hexdigest() == _PIN, "Cursor adapter drift")
    scope = dict(__builtins__=dict(str=str, len=len, isinstance=isinstance, sum=sum, int=int,
                                  dict=dict, list=list, tuple=tuple, Exception=Exception,
                                  ValueError=ValueError),
                 datetime=datetime, timezone=timezone, json=json,
                 ConversationInfo=SimpleNamespace, Conversation=SimpleNamespace,
                 TextMessage=SimpleNamespace, ToolCallMessage=SimpleNamespace,
                 _global_db_path=lambda: "selected", _now_ms=lambda: 0,
                 sqlite3=SimpleNamespace(connect=lambda *args, **kwargs: memory))
    functions = []
    for node in ast.parse(code).body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            name = node.target if isinstance(node, ast.AnnAssign) else node.targets[0]
            if isinstance(name, ast.Name) and name.id == "_CURSOR_PLAN_FRONTMATTER_RE":
                scope[name.id] = re.compile(ast.literal_eval(node.value.args[0]), re.DOTALL)
            if isinstance(name, ast.Name) and name.id in _FIELDS:
                scope[name.id] = ast.literal_eval(node.value)
        if isinstance(node, ast.FunctionDef) and node.name in (
                "_strip_cursor_plan_frontmatter", "_ms_to_dt", "_bubble_ids_from_composer", "_adapt_cursor_tool"):
            functions.append(node)
        if isinstance(node, ast.ClassDef) and node.name == "CursorAdapter":
            functions.extend(f for f in node.body if isinstance(f, ast.FunctionDef)
                             and f.name == "read_conversation")
    require(len(functions) == 5 and _FIELDS <= scope.keys(), "Cursor reader structure")
    import __future__
    exec(compile(ast.Module(functions, type_ignores=[]), "<pinned Cursor reader>", "exec",
                 flags=__future__.annotations.compiler_flag), scope)
    return scope


def _sealed(path, pin):
    require(not any(os.path.lexists(str(path)+suffix) for suffix in ("-wal", "-shm", "-journal")),
            "close and checkpoint the SQLite copy before selection")
    require(transfer._owned(path) and 0 < transfer._ordinary(path).st_size <= 1024**3 and
            sha(path) == pin, "unbound or changed SQLite copy")


def _branch(items, bubbles, leaf=None, *, archive=False):
    """Only explicit parentBubbleId links establish a branch. No text/time heuristics."""
    parents = {}
    for header in items:
        bid = header["bubbleId"]
        row = bubbles[bid]
        if "parentBubbleId" in header and "parentBubbleId" in row:
            require(header["parentBubbleId"] == row["parentBubbleId"], "conflicting Cursor parent")
        parent = row.get("parentBubbleId", header.get("parentBubbleId"))
        require(parent is None or type(parent) is str and parent in parents, "unknown or future Cursor parent")
        require(bid not in parents, "repeated Cursor bubble")
        parents[bid] = parent
    if not any(p is not None for p in parents.values()):
        require(leaf is None, "no explicit Cursor ancestry")
        return set(parents), dict(ancestry="unverified", branchLeaves=None)
    require(list(parents.values()).count(None) == 1, "incomplete Cursor ancestry")
    leaves = set(parents) - set(parents.values())
    if archive:
        return set(parents), dict(ancestry="parentBubbleId", branchLeaves=len(leaves))
    require(leaf in leaves or leaf is None and len(leaves) == 1, "select an explicit terminal Cursor bubble")
    tip = leaf or next(iter(leaves))
    path = []
    while tip is not None:
        path.append(tip)
        tip = parents[tip]
    return set(path), dict(ancestry="parentBubbleId", branchLeaves=len(leaves),
                           projectedBubbles=len(path), archivedSiblingBubbles=len(parents)-len(path),
                           branchSha256=hashlib.sha256(arc._canonical(path[::-1])).hexdigest())


def _workspace(db, sid, expected):
    """Bind the selected global header without opening the historical workspace."""
    if expected is None:
        return False
    require(re.fullmatch("[a-f0-9]{64}", expected), "invalid Cursor workspace pin")
    require(any(row[:3] == ("main", "ItemTable", "table") for row in db.execute("PRAGMA main.table_list")),
            "ordinary Cursor registry required")
    key = "composer.composerHeaders"
    rows = db.execute("SELECT key,value FROM main.ItemTable WHERE key=? LIMIT 2", (key,)).fetchall()
    require(len(rows) == 1 and rows[0][0] == key, "missing or ambiguous Cursor registry")
    raw = rows[0][1]
    headers = arc._json(raw.encode() if type(raw) is str else raw)["allComposers"]
    require(type(headers) is list and len(headers) <= 32768, "invalid Cursor registry")
    selected = [h for h in headers if h.get("composerId") == sid]
    require(len(selected) == 1, "missing or ambiguous Cursor workspace")
    binding = selected[0]["workspaceIdentifier"]
    require(type(binding) is dict and type(binding.get("id")) is str and binding["id"].strip()
            and hashlib.sha256(arc._canonical(binding)).hexdigest() == expected, "Cursor workspace drift")
    return True


def _project(db, memory, reader, sid, assets=None, *, leaf=None, workspace=None):
    assets = assets or cursor_assets.Assets(sid)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 << 20)
    budget = iter(range(5000))
    db.set_progress_handler(lambda: next(budget, None) is None, 10000)
    require(any(row[:3] == ("main", "cursorDiskKV", "table")
                for row in db.execute("PRAGMA main.table_list")), "ordinary Cursor table required")
    memory.execute("CREATE TABLE cursorDiskKV(key TEXT PRIMARY KEY, value BLOB)")
    memory.execute("CREATE TABLE ItemTable(key TEXT PRIMARY KEY, value BLOB)")
    selected, size = [], 0

    def load(key):
        nonlocal size
        # SQLite keys are data, never interpolated into SQL. Bind the exact case too.
        rows = db.execute("SELECT key,value FROM main.cursorDiskKV WHERE key=? LIMIT 2", (key,)).fetchall()
        require(len(rows) == 1 and rows[0][0] == key, "missing or ambiguous Cursor record")
        value = rows[0][1]
        raw = value.encode("utf8") if isinstance(value, str) else value
        require(type(raw) is bytes and 0 < len(raw) <= 8 << 20, "invalid Cursor value")
        size += len(raw)
        require(size <= 24 << 20, "selected conversation too large")
        record = arc._json(raw)
        require(record.get("composerId", sid) == sid, "foreign composer")
        memory.execute("INSERT INTO cursorDiskKV VALUES(?,?)", (key, value))
        selected.append(dict(key=key, type="text" if isinstance(value, str) else "blob",
                             value=base64.b64encode(raw).decode("ascii")))
        return record

    workspace_bound = _workspace(db, sid, workspace)
    composer = load("composerData:" + sid)
    assets.bind_plans(db, memory, reader, composer)
    items = reader["_bubble_ids_from_composer"](composer)
    require(type(items) is list and 0 < len(items) <= 4096, "empty or oversized composer")
    seen, order, omitted, bubbles = set(), [], 0, {}
    injected = False
    failures = {}
    for item in items:
        require(item.get("composerId", sid) == sid, "foreign Cursor bubble header")
        bid = item["bubbleId"]
        require(type(bid) is str and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", bid) and bid not in seen,
                "invalid or repeated Cursor bubble")
        seen.add(bid)
        row = load("bubbleId:" + sid + ":" + bid)
        kind, cap = row["type"], row.get("capabilityType")
        require(row.get("bubbleId", bid) == bid and type(kind) is int and kind in (1, 2)
                and type(item.get("type", kind)) is int and item.get("type", kind) == kind
                and (cap is None or type(cap) is int),
                "Cursor bubble mismatch")
        bubbles[bid] = row
        images = assets.attachments(bid, row)
        if kind == 2 and cap == reader["_CAPABILITY_TOOL"]:
            tool = row["toolFormerData"]
            name = tool["name"]
            require(type(name) is str and name, "missing tool name")
            if name in reader["_CURSOR_INTERNAL_TOOLS"] or name.startswith("mcp-"):
                if name == "create_plan":
                    assets.plan_calls += 1
                    if assets.plan_body and not injected:
                        order.append(("assistant",bid,[]))
                        injected = True
                        continue
                omitted += 1
                continue
            require(type(tool.get("result")) is str and tool["result"],
                    "unsupported or unfinished tool")
            flags = [tool[k] for k in ("isError", "is_error") if k in tool]
            detail = tool.get("error")
            require(all(type(flag) is bool for flag in flags) and
                    (detail is None or type(detail) in (str, bool)), "ambiguous tool failure")
            if detail is not None:
                flags.append(bool(detail))
            require(not flags or len(set(flags)) == 1, "contradictory tool failure")
            if flags and flags[0]:
                # Standard adapters may extract only successful payload fields.
                # Preserve the exact recorded failure result instead.
                failures[bid] = tool["result"]
            for field in ("rawArgs", "params"):
                if tool.get(field):
                    require(type(tool[field]) is str, "invalid tool arguments")
                    arc._json(tool[field].encode())
            assets.edit(db, memory, bid, tool)
            order.append(("tool",bid,[]))
        elif kind == 2 and cap in reader["_CAPABILITY_SKIP"]:
            omitted += 1
        elif row.get("text", "").strip():
            order.append(("user" if kind == 1 else "assistant",bid,images))
        elif images:
            order.append(("user-image" if kind == 1 else "assistant-image",bid,images))
        else:
            omitted += 1
    path, ancestry = _branch(items, bubbles, leaf)
    require(not (ancestry.get("archivedSiblingBubbles") and injected),
            "session-wide plan cannot be attributed to one Cursor branch")
    memory.execute("PRAGMA query_only=ON")
    conversation = reader["read_conversation"](SimpleNamespace(agent_id="cursor"), sid, None)
    require(conversation.plan_content == assets.plan_body, "plan reader lost content")
    events, missing_writes = [], 0
    turns = iter(conversation.turns)
    for role, cid, images in order:
        if cid not in path:
            if not role.endswith("-image"):
                require(next(turns, None) is not None, "lost sibling turn")
            continue
        if role.endswith("-image"):
            events.append(dict(kind="message", role=role.split("-")[0], blocks=images))
            continue
        turn = next(turns,None)
        require(turn is not None, "lost Cursor turn")
        if role != "tool":
            require(turn.role == role, "Cursor role mismatch")
            events.append(dict(kind="message", role=role, blocks=[dict(kind="text", text=turn.text), *images]))
        else:
            require(type(turn.input) is dict and type(turn.result) is str, "incomplete tool projection")
            if cid in assets.pinned_after:
                content = assets.pinned_after[cid]
                require(turn.name == "Write" and (not content or turn.input.get("content") == content),
                        "content binding lost")
                # The adapter's truthiness fallback cannot express an empty file.
                turn.input["content"] = content
            if turn.name == "Write" and (cid in assets.binary_writes or
                    (not turn.input.get("content") and cid not in assets.pinned_after)):
                require(cid in assets.saw_edits, "incomplete tool projection")
                missing_writes += 1
                # Preserve the recorded operation. Never manufacture a successful
                # Write with empty data when the referenced content was omitted.
                turn.name = "edit_file_v2"
                turn.input.pop("content", None)
                turn.result = assets.saw_edits[cid]
            events.extend([dict(kind="tool_call", call_id=cid, name=turn.name, arguments=turn.input),
                           dict(kind="tool_result", call_id=cid, output=failures.get(cid,turn.result), is_error=cid in failures)])
    require(next(turns, None) is None and len(order)+omitted == len(items)
            and any(e.get("role") == "user" for e in events), "incomplete Cursor conversation")
    state = {k:composer[k] for k in ("createdAt","lastUpdatedAt","isArchived","isDraft",
             "hasUnreadMessages","unifiedMode","forceMode","isWorktree","status")
             if k in composer and type(composer[k]) in (str,int,bool)}
    ir = dict(ir_version="transession/v1", metadata=dict(session_id=sid,extra=dict(cursorState=state)),
              events=events)
    stats = dict(workspaceVerified=workspace_bound, **ancestry,
                 layout="headers" if composer.get("fullConversationHeadersOnly") else "conversation",
                 bubbles=len(items), excludedBubbles=omitted, selectedRecords=len(selected),
                 sourceDatabaseArchived=False, externalContentRead=bool(assets.contents),
                 sessionStateFields=len(state), planInjected=injected, unresolvedWrites=missing_writes,
                 toolsExecuted=0, **assets.summary())
    stats["openReferences"] = bool(missing_writes or stats["missingContentRefs"] or
                                   stats["missingPlans"] or stats["unboundPlanCall"] or
                                   stats["unboundAttachments"])
    return ir, selected, stats


def _save_selection(out, sid, selected, assets, reader):
    """Use the restore consumer to verify the exact bytes that will be handed off."""
    import cursor_restore as restore

    def put(name, raw):
        restore._write(out/name, raw)
        return dict(file=name, sha256=hashlib.sha256(raw).hexdigest())

    ref = dict(sessionId=sid, **put("cursor-selected.json", arc._dump(dict(rows=selected))))
    if any(assets.package[k] for k in ("plans", "contents", "attachments")):
        ref["assets"] = put("cursor-assets.json", arc._dump(assets.package))
    store, headers, _, _ = restore._collect(out, [ref], reader)
    require(list(headers) == [sid] and all(store[r["key"]] == restore._value(r, False)
                                           for r in selected), "Cursor selection drift")


def run(plan, action):
    require(action in ("transcript-archive-review", "transcript-archive-stage") and
            set(plan) == {"owner", "schema", "journal", "transcriptArchive"} and plan["schema"] == 1
            and type(plan["owner"]) is str and plan["owner"].strip(), "separate archive plan required")
    cfg = plan["transcriptArchive"]
    require(type(cfg) is dict and cfg.keys()-{"target", "runtime", "cursorAssets", "cursorLeaf", "cursorWorkspaceSha256"} ==
            {"originalRoot", "root", "closed", "source", "file", "sha256", "sessionId"}
            and cfg["closed"] is True and all(type(v) is str for k,v in cfg.items() if k not in ("closed","cursorAssets"))
            and cfg["source"] == "cursor" and re.fullmatch("[a-f0-9]{64}", cfg["sha256"]),
            "select one pinned closed Cursor copy")
    sid = identity(cfg["sessionId"])
    target = cfg.get("target", "claude")
    direct = target == "cursor-selected"
    require(target in ("claude", "codex", "ir") or (direct and "runtime" not in cfg),
            "invalid target or conflicting runtime")
    root, journal = map(arc._detached_folder, (cfg["root"], plan["journal"]))
    parent = arc.clean(arc._path(cfg["originalRoot"]))
    for a,b in ((root,journal), (parent,journal), (root,parent)):
        require(not a.is_relative_to(b) and not b.is_relative_to(a), "separate roots required")
    home = Path.home()
    profiles = {home / ".cursor", home / ".config/Cursor", home / "Library/Application Support/Cursor",
                home / "AppData/Roaming/Cursor", home / "AppData/Local/Cursor"}
    profiles.update(Path(os.environ[k]) / "Cursor" for k in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")
                    if os.environ.get(k))
    require(not any(a.is_relative_to(b) or b.is_relative_to(a) for a in (root, journal)
                    for b in profiles | {p.resolve() for p in profiles}), "detached Cursor copy required")
    arc._owned(root, plan["owner"])
    path = root / arc._path(cfg["file"], True)
    transfer._directory(path.parent)
    require(path.suffix.lower() in (".vscdb", ".db", ".sqlite", ".sqlite3") and
            not {".cursor", ".git", ".claude", ".codex", ".agents"} &
            {p.lower() for p in path.relative_to(root).parts}, "detached SQLite file required")
    dest = journal / "transcript"
    require(not os.path.lexists(dest), "fresh journal required")
    reader_pin = _PIN
    if not direct:
        runtime = arc._path(cfg["runtime"]) if "runtime" in cfg else arc.RUNTIME
        transfer._directory(runtime.parent)
        transfer._ordinary(runtime)
        require(re.fullmatch("[a-zA-Z]:", runtime.drive) and runtime.name in arc.READERS and
                ("runtime" not in cfg or list(runtime.parent.iterdir()) == [runtime]), "unverified transcript reader")
        reader_pin = arc.reader_pin(runtime)
    try:
        transfer._ordinary(path)
        with doctor._hold(path), closing(sqlite3.connect(":memory:")) as memory:
            reader = _reader(parent, memory)
            _sealed(path, cfg["sha256"])
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
                require(type(cfg.get("cursorAssets",{})) is dict, "invalid asset selection")
                assets = cursor_assets.Assets(sid, cfg.get("cursorAssets"), root, path)
                ir, selected, stats = _project(db, memory, reader, sid, assets,
                                               leaf=cfg.get("cursorLeaf"), workspace=cfg.get("cursorWorkspaceSha256"))
            _sealed(path, cfg["sha256"])
        data = arc._dump(ir)
        require(len(data) <= 32 << 20, "oversized projection")
        report = dict(source="cursor", target=target, sourceSha256=cfg["sha256"], readerSha256=reader_pin,
                      cursor=stats, repository=arc.AGENT, revision=arc.REV, license="CC BY-SA 4.0",
                      adapterSha256=_PIN, originalEvents=arc._summary(ir)[0],
                      privateOnly=True, lossyProjectionPossible=True, clientRecognition=None, resumed=False,
                      toolsExecuted=0, profileWrites=False, projection="pending", unsupported=None)
        if stats.get("archivedSiblingBubbles"):
            report.update(archiveScope="full-selected-session", projectionScope="selected-branch")
        if direct:
            report.update(projection="selected-records", externalConversion=False)
        if action.endswith("-review"):
            return dict(report, writes=False, readerPending=not direct)
        with tempfile.TemporaryDirectory(dir=journal) as temp:
            base = Path(temp)
            if direct:
                import cursor_restore as restore
                out = restore._folder(base/"archive")
                restore._write(out/"projected-ir.json", data)
                require(arc._json((out/"projected-ir.json").read_bytes()) == ir, "projection drift")
            else:
                source = base/"projection.json"
                source.write_bytes(data)
                report["source"] = "ir"
                out = arc._stage(base, source, parent, dict(sha256=sha(source)), report, runtime)
                report["source"] = "cursor"
                parsed = arc._json((out/"events.json").read_bytes())
                proof = arc._projection(ir, parsed)
                require(proof["projection"] == "compared-fields-match", "reader lost Cursor fields")
                require(arc._canonical(ir["metadata"]["extra"]) == arc._canonical(parsed["metadata"]["extra"]),
                        "Cursor state readback changed")
                report["cursor"]["irReadback"] = True
                if target == "ir":
                    report.update(proof)
                (out/"source.json").rename(out/"projected-ir.json")
            _save_selection(out, sid, selected, assets, reader)
            report["cursor"]["selectionValidated"] = True
            hashes = {p.name:sha(p) for p in out.iterdir()}
            _sealed(path, cfg["sha256"])
            require(not os.path.lexists(dest), "occupied archive")
            out.rename(dest)
            require(hashes == {p.name:sha(p) for p in dest.iterdir()}, "archive changed")
            return dict(report, writes=True, folder="transcript", files=hashes)
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError, IndexError, OverflowError,
            sqlite3.Error, OSError, NameError, arc.subprocess.TimeoutExpired):
        raise ValueError("invalid or unsupported closed Cursor conversation or projection") from None
