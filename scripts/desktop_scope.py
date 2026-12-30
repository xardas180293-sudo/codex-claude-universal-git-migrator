"""Read one explicitly inventoried private Desktop export. No live discovery."""
from collections import Counter, defaultdict
import contextlib
import os
from pathlib import Path
import re
import sqlite3

import continuity
import doctor
import sessions
import transfer
from session_index import _dialogue
from thread_identity import effective_workspace
from native import identity, norm, require

READ = ("desktop-scope",)


def _component(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", value)
            and not value.endswith(".") and not Path(value).is_reserved(), "unsafe partition component")
    return value


def _wrapper(value):
    require(_component(value).startswith("local_") and len(value) > 6, "invalid wrapper identity")
    return value


def _id(value):
    require(isinstance(value, str) and identity(value) == value, "canonical ID required")
    return value


def _root(plan, opts):
    root = transfer._path(opts["root"])
    transfer._directory(root)
    journal = transfer._path(plan["journal"])
    require(not journal.is_relative_to(root) and not root.is_relative_to(journal), "journal overlap")
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        if os.environ.get(name):
            require(not root.is_relative_to(Path(os.environ[name]).resolve()), "live profile")
    transfer._ordinary(root / ".megahub-owner")
    return continuity.own(root, plan["owner"])


def _selected(root, files, workspace):
    """No third-party reader gets a directory with unlisted files."""
    require(isinstance(files, list) and files, "explicit scope file list")
    result = {}
    for spec in files:
        rel = spec["path"]
        parts = rel.split("/")
        allowed = (rel in ("scope.json", "deleted.json") or
                   (len(parts) == 4 and parts[:2] == ["claude", "projects"] and rel.endswith(".jsonl"))
                   or (len(parts) == 4 and parts[:3] == workspace and
                       parts[-1].startswith("local_") and rel.endswith(".json"))
                   or re.fullmatch(r"codex/state_[0-9]+\.sqlite", rel)
                   or (len(parts) >= 3 and parts[0] == "codex" and
                       parts[1] in ("sessions", "archived_sessions") and rel.endswith(".jsonl")))
        require(allowed and all(_component(p) for p in parts), "unapproved export member")
        if parts[0] == "claude":
            _id(Path(rel).stem)
        path = root / rel
        require(path not in result, "duplicate member path")
        transfer._directory(path.parent)
        transfer._ordinary(path)
        require(transfer._owned(path) and continuity.selected(root, spec) == path, "unbound member")
        result[path] = spec
    require(root / "scope.json" in result, "missing profile binding")
    return result


def _check_directory(folder, files, *, empty_projects=False):
    transfer._directory(folder)
    for entry in folder.iterdir():
        if entry.is_dir():
            transfer._directory(entry)
            require(any(f.is_relative_to(entry) for f in files)
                    or (empty_projects and entry.name == "projects"), "unapproved directory")
            _check_directory(entry, files)
        else:
            require(entry in files, "unapproved reader input")
            transfer._ordinary(entry)


def _bindings(root, files, scope):
    data = continuity.unpack((root / "scope.json").read_bytes())
    require(all(data.get(k) == v for k, v in scope.items()), "profile or partition mismatch")
    rows = data["records"]
    require(isinstance(rows, list) and rows, "missing expected sessions")
    wrappers, cli_ids, codex_ids = set(), set(), set()
    for row in rows:
        key = _wrapper(row["wrapperSessionId"])
        require(key not in wrappers, "ambiguous wrapper ID")
        wrappers.add(key)
        if row["cliSessionId"] is not None:
            cli = _id(row["cliSessionId"])
            require(cli not in cli_ids, "ambiguous CLI binding")
            cli_ids.add(cli)
        if "codexId" in row:
            thread = _id(row["codexId"])
            require(thread not in codex_ids, "ambiguous Codex binding")
            codex_ids.add(thread)
    deleted = set()
    tombstones = root / "deleted.json"
    if tombstones in files:
        evidence = continuity.unpack(tombstones.read_bytes())
        require(all(evidence.get(k) == v for k, v in scope.items()), "foreign deletion evidence")
        require(isinstance(evidence.get("wrapperSessionIds"), list), "unknown deletion evidence")
        for value in evidence["wrapperSessionIds"]:
            key = _wrapper(value)
            require(key in wrappers and key not in deleted, "ambiguous deletion evidence")
            deleted.add(key)
    return rows, deleted


def _dialogue_evidence(path, key, *, cli_cwd=None):
    """Find a nonblank historical utterance without exposing or retaining the text."""
    claude = cli_cwd is not None
    seen = workspace = visible = missing = False
    for _, _, _, row, error in doctor._lines(path):
        if error:
            return dict(status="unreadable", identityBound=False, dialoguePresent=None)
        kind = row.get("type")
        payload = doctor._obj(row.get("payload"))
        message = doctor._obj(row.get("message"))
        item = doctor._obj(payload.get("item"))
        for obj in (row, message, payload, item):
            if any(obj[k] != key for k in ("sessionId", "session_id", "thread_id") if k in obj):
                return dict(status="identity-mismatch", identityBound=False, dialoguePresent=None)
        if claude:
            seen |= row.get("sessionId") == key
            if "cwd" in row:
                if row["cwd"] != cli_cwd:
                    return dict(status="workspace-mismatch", identityBound=False, dialoguePresent=None)
                workspace = True
            if kind not in ("user", "assistant"):
                if message.get("role") in ("user", "assistant"):
                    return dict(status="role-mismatch", identityBound=False, dialoguePresent=None)
                continue
            missing |= "sessionId" not in row
            if message.get("role", kind) != kind:
                return dict(status="role-mismatch", identityBound=False, dialoguePresent=None)
            if any(row.get(flag) for flag in ("isMeta", "isSidechain", "isApiErrorMessage", "isCompactSummary")):
                continue
            text = _dialogue(message.get("content")).strip()
            visible |= bool(text) and not text.startswith(("<local-command-stdout>", "<local-command-stderr>",
                                                          "<local-command-caveat>", "<command-name>"))
        else:
            if kind == "session_meta":
                seen = payload.get("id") == key
            elif kind == "response_item" and payload.get("type") == "message":
                if payload.get("role") in ("user", "assistant"):
                    visible |= bool(_dialogue(payload.get("content")).strip())
            elif kind == "event_msg":
                if payload.get("type") in ("user_message", "agent_message"):
                    visible |= bool(doctor._key(payload.get("message")))
                elif payload.get("type") == "item_completed":
                    if item.get("type") in ("UserMessage", "AgentMessage"):
                        content = item.get("content")
                        if isinstance(content,list):
                            content = [dict(p,type="text") if isinstance(p,dict) and p.get("type") == "Text"
                                       else p for p in content]
                        visible |= bool(_dialogue(content).strip())
    status = ("unverified-identity" if not seen or missing else "no-dialogue" if not visible else
              "missing-workspace" if claude and not workspace else "available")
    return dict(status=status, identityBound=seen and not missing, dialoguePresent=visible)


def _codex(home, key, cwd, files):
    """Reject indirect rollout access before invoking the existing same-ID reader."""
    try:
        db = sessions.profile(home)
        require(db in files, "unlisted state database")
        # sessions.metadata uses an ordinary read-only connection. A WAL-mode
        # database can still create an SHM file, so require a closed snapshot.
        with db.open("rb") as stream:
            header = stream.read(20)
        if header[18:20] != b"\x01\x01" or any(os.path.lexists(str(db) + ending)
                                              for ending in ("-wal", "-shm", "-journal")):
            return {"status": "snapshot-required"}
        with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            conn.execute("pragma trusted_schema=off")
            conn.execute("pragma query_only=on")
            for table in ("threads", "thread_attachments"):
                if conn.execute("select type from sqlite_schema where name=?", (table,)).fetchall() != [("table",)]:
                    return {"status": "unverified-schema"}
            paths = conn.execute("select rollout_path, archived from threads where id=?", (key,)).fetchmany(2)
        if not paths:
            return {"status": "missing-index-entry"}
        if len(paths) != 1:
            return {"status": "ambiguous-index-entry"}
        candidate = norm(paths[0][0])
        if candidate not in files or not any(candidate.is_relative_to(home / d)
                                             for d in ("sessions", "archived_sessions")):
            return {"status": "unbound-rollout"}
        archived = paths[0][1]
        if type(archived) is not int or archived not in (0, 1):
            return {"status": "unknown-archive-state"}
        if bool(archived) != candidate.is_relative_to(home / "archived_sessions"):
            return {"status": "archive-mismatch"}
        meta = sessions.metadata(home, key)
        require(meta["rollout"] == candidate.relative_to(home).as_posix()
                and meta["archived"] == bool(archived), "changed index entry")
        effective, roots, applied = effective_workspace(candidate, key)
        result = _dialogue_evidence(candidate, key)
        runtime = isinstance(roots, list) and len(roots) == 1 and norm(roots[0]) == norm(cwd)
        result.update(attachments=len(meta["attachments"]), forked=bool(meta["fork"]),
                      settingsApplied=applied, runtimeRootChecked=runtime)
        if norm(effective) != norm(cwd) or norm(meta["cwd"]) != norm(cwd) or (roots is not None and not runtime):
            result["status"] = "workspace-mismatch"
        elif meta["archived"]:
            result["status"] = "archived"
        elif result["status"] == "available" and not runtime:
            result["status"] = "missing-runtime-root"
        return result
    except (ValueError, KeyError, TypeError, AttributeError, RuntimeError, sqlite3.Error, OSError):
        return {"status": "unverified"}


def _prepare_wrappers(workspace, files, expected, cwd):
    """Only permit safe, inventoried IDs to reach the original path resolver."""
    records = {}
    for path in files:
        if path.parent != workspace:
            continue
        key = _wrapper(path.stem)
        require(key in expected, "wrapper outside approved scope")
        try:
            row = continuity.unpack(path.read_bytes())
        except (ValueError, RecursionError):
            records[key] = None
            continue
        require(isinstance(row, dict) and row.get("sessionId") == key, "wrapper filename mismatch")
        for field in ("cliSessionId", "unarchivedCliSessionId"):
            if row.get(field) is not None:
                _id(row[field])
        require(row.get("cwd") == cwd, "wrapper workspace changed")
        records[key] = row
    return records


def run(plan, action):
    require(action in READ and plan.get("schema") == 1, "unsupported desktop request")
    cfg, opts = plan["desktopScope"], plan["continuity"]
    require(opts.get("offline") is True, "closed export required")
    scope = dict(owner=plan["owner"], project=opts["project"], partition=opts["partition"],
                 profile=cfg["profile"], account=cfg["account"], device=cfg["device"], cwd=opts["cwd"])
    require(all(isinstance(x, str) and x.strip() for x in scope.values()), "missing profile binding")
    root = _root(plan, opts)
    parts = ["sessions", _component(scope["account"]), _component(scope["device"])]
    workspace, home = root.joinpath(*parts), root / "claude"
    files = _selected(root, cfg["files"], parts)
    expected, deleted = _bindings(root, files, scope)
    _check_directory(workspace, files)
    _check_directory(home, files, empty_projects=True)
    if any("codexId" in row for row in expected):
        _check_directory(root / "codex", files)
    records = _prepare_wrappers(workspace, files, {r["wrapperSessionId"] for r in expected}, scope["cwd"])
    observed = continuity.adapter(opts, "desktop", home=str(home), workspace=str(workspace))
    indexed = defaultdict(list)
    for row in observed["sessions"]:
        require(row["wrapperSessionId"] == row["sessionId"] and row["sessionId"] in records,
                "unexpected native wrapper")
        indexed[row["wrapperSessionId"]].append(row)
    cli_files = defaultdict(list)
    for path in files:
        if path.is_relative_to(home / "projects"):
            cli_files[path.stem].append(path)
    output = []
    for src in expected:
        wrapper, cli = src["wrapperSessionId"], src["cliSessionId"]
        native = indexed[wrapper]
        value = dict(wrapperSessionId=wrapper, expectedCliSessionId=cli, observedCliSessionId=None,
                     archiveState="unknown", transcriptStatus="unchecked", wrapperBound=False,
                     identityBound=False, dialoguePresent=None)
        if wrapper in deleted:
            reason = "deletion-conflict" if wrapper in records else "deleted"
        elif wrapper not in records:
            reason = "missing-wrapper"
        elif not native or records[wrapper] is None:
            reason = "unreadable-wrapper"
        elif len(native) > 1:
            reason = "ambiguous-wrapper"
        else:
            item = native[0]
            current, status = item["cliSessionId"], item["transcriptStatus"]
            value.update(observedCliSessionId=current, archiveState=item["archiveState"], transcriptStatus=status,
                         wrapperBound=current is not None and current == cli)
            if current != cli:
                reason = "repointed"
            elif status != "available":
                reason = status
            elif len(cli_files[cli]) != 1:
                reason = "ambiguous"
            else:
                value.update(_dialogue_evidence(cli_files[cli][0], cli, cli_cwd=scope["cwd"]))
                reason = value["status"]
                if reason == "available" and item["archiveState"] != "active":
                    reason = "archived" if item["archiveState"] == "archived" else "unknown-archive-state"
        value["status"] = reason
        codex_verified = True
        if "codexId" in src:
            value["codexId"] = src["codexId"]
            codex = _codex(root / "codex", src["codexId"], scope["cwd"], files)
            value["codex"] = {"identityBound": False, "dialoguePresent": None, "runtimeRootChecked": False,
                              **codex}
            codex_verified = codex["status"] == "available" and all(codex.get(k) is True for k in
                ("identityBound", "dialoguePresent", "runtimeRootChecked"))
        value["verified"] = (reason == "available" and value["wrapperBound"] and value["identityBound"]
                             and value["dialoguePresent"] is True
                             and codex_verified)
        output.append(value)
    require(_selected(root, cfg["files"], parts) == files, "scope changed")
    return dict(writes=False, sessions=output, unreadable=observed["unreadable"],
                counts=dict(Counter(row["status"] for row in output)),
                verified=sum(row["verified"] for row in output), desktopVisible=None)
