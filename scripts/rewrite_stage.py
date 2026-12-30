"""Independent, structured Codex export projection. No upstream import or client.

Keep message bodies and timestamps untouched. Accept only complete single-root
text histories with a closed set of identity and workspace fields. A staged
copy is a detached document, not a registered or resumable thread.
"""
import os

import bridge_review
import continuity as ct
from delivery_review import _copy, _pin, _receipt
import handoff
from native import identity, require
import session_index
from thread_identity import effective_workspace, load_first_session_meta
import transfer

_IDS = {"thread_id", "session_id"}
_ROOTS = {"runtime_workspace_roots", "runtimeWorkspaceRoots"}


def scope(plan, action):
    import migrate
    require(action in ("rewrite-review", "rewrite-stage") and
            set(plan) == {"owner", "schema", "journal", "rewriteReview"}, "rewrite plan")
    cfg = plan["rewriteReview"]
    require(type(cfg) is dict and set(cfg) == {"root", "file", "sha256", "closed", "target"}
            and cfg["closed"] is True, "closed single export required")
    target = cfg["target"]
    require(type(target) is dict and set(target) - {"pin"} == {"id", "cwd"}
            and target["id"] == identity(target["id"]), "canonical new target required")
    areas = [ct._detached_folder(v) for v in (cfg["root"], target["cwd"], plan["journal"])]
    for i, area in enumerate(areas):
        require(not {p.casefold() for p in area.parts} &
                {".git", ".codex", ".claude", ".agents", ".config", ".gemini", ".antigravity"}
                and all(not area.is_relative_to(p) and not p.is_relative_to(area) for p in areas[:i]),
                "separate private rewrite areas required")
    src, dest, journal = areas
    ct.own(src, plan["owner"])
    ct.own(dest, plan["owner"])
    require({p.name for p in dest.iterdir()} == {".megahub-owner"}, "use a fresh detached destination")
    pin = ct.digest(ct.encode([_pin(dest), target["id"], cfg["sha256"]]))
    if "pin" in target or action == "rewrite-stage":
        require(target.get("pin") == pin, "rewrite target changed")
    approval = journal / "approved-plan.json"
    if os.path.lexists(approval):
        require(_receipt(approval) == dict(plan=migrate.digest(plan), owner=plan["owner"]),
                "foreign rewrite journal")
    else:
        require(not any(journal.iterdir()), "fresh rewrite journal required")
    return src, dest, journal, pin


def _workspace(data, old, new, *, required):
    if required or "cwd" in data:
        require(data.get("cwd") == old, "ambiguous workspace")
        data["cwd"] = new
    aliases = _ROOTS.intersection(data)
    require(len(aliases) <= 1, "conflicting workspace fields")
    if aliases:
        key, = aliases
        require(data[key] == [old], "multiple or foreign workspace roots")
        data[key] = [new]


def _dialogue(record, body):
    if record == "response_item" and body["type"] == "message":
        require(body["role"] in ("user", "assistant") and type(body["content"]) is list
                and body["content"], "text messages only")
        for item in body["content"]:
            require(type(item) is dict and set(item) == {"type", "text"}
                    and item["type"] in ("input_text", "output_text", "text")
                    and type(item["text"]) is str, "unsupported content block")
        return {"role", "content", "type", "phase"}
    if record == "event_msg" and body["type"] in ("user_message", "agent_message"):
        require(type(body["message"]) is str and all(body.get(k, []) in (None, [])
                for k in ("images", "local_images", "text_elements")), "external event data")
        return {"type", "message", "images", "local_images", "text_elements", "phase"}
    raise ValueError("unclassified event")


def _project(raw, target, cwd):
    rows = [ct.unpack(line) for line in raw.split(b"\n") if line.strip()]
    head = rows[0]["payload"]
    before, old = identity(head["id"]), head["cwd"]
    require(before != target and before == head["id"] and type(old) is str and old.strip(),
            "new identity required")
    ids = settings = 0
    for number, row in enumerate(rows):
        require(set(row) <= {"timestamp", "type", "payload"}, "unsupported envelope")
        kind, body = row["type"], row["payload"]
        require(type(body) is dict, "unsupported payload")
        for key in _IDS.intersection(body):
            require(body[key] == before, "foreign thread reference")
            body[key] = target
            ids += 1
        if number == 0:
            require(kind == "session_meta" and body.get("history_mode", "legacy") == "legacy",
                    "standalone history only")
            allowed = {"id", "timestamp", "cwd", "originator", "cli_version", "source",
                       "model_provider", "history_mode"} | _ROOTS
            _workspace(body, old, cwd, required=True)
            body["id"] = body["session_id"] = target
        elif kind == "turn_context":
            allowed = {"cwd", "turn_id", "model", "effort", "summary"} | _ROOTS
            _workspace(body, old, cwd, required=True)
        elif kind == "event_msg" and body.get("type") == "thread_settings_applied":
            allowed = {"type", "thread_settings"}
            assignment = body["thread_settings"]
            require(body.get("thread_id") == target and type(assignment) is dict
                    and set(assignment) <= {"cwd"} | _ROOTS and _ROOTS.intersection(assignment),
                    "unbound thread settings")
            _workspace(assignment, old, cwd, required=True)
            settings += 1
        else:
            allowed = _dialogue(kind, body)
        require(set(body) <= allowed | _IDS, "unknown relationship or metadata")
        for key in set(body) - _ROOTS - {"thread_settings", "content", "local_images", "images", "text_elements"}:
            require(type(body[key]) is str, "unclassified nested data")
    output = ct.lines(rows)
    require(len(output) <= bridge_review._LIMIT, "rewrite size")
    return output, dict(records=len(rows), references=ids, settings=settings)


def _readback(path, raw, target, cwd, messages, settings):
    handoff._private(path)
    saved = transfer.read_bound(path, ct.digest(raw), bridge_review._LIMIT)
    require(saved == raw, "rewrite bytes changed")
    header = load_first_session_meta(path)["payload"]
    require(header["id"] == header["session_id"] == target and header["cwd"] == cwd, "header mismatch")
    effective, roots, applied = effective_workspace(path, target)
    require(effective == cwd and roots in (None, [cwd]) and applied == settings, "workspace mismatch")
    for line in saved.splitlines():
        obj = ct.unpack(line)
        body = obj["payload"]
        require(all(body[k] == target for k in _IDS.intersection(body)), "foreign thread")
        if obj["type"] in ("session_meta", "turn_context"):
            require(body.get("cwd") == cwd and all(body[k] == [cwd] for k in _ROOTS.intersection(body)),
                    "wrong turn workspace")
    scan = session_index._transcript(saved, path, dict(format="codex", sessionId=target))
    require(not scan.codes and scan.messages == messages, "changed dialogue")


def run(plan, action):
    import migrate
    cfg = plan["rewriteReview"]
    try:
        src, dest, journal, pin = scope(plan, action)
        stage = action == "rewrite-stage"
        require(not stage or os.path.lexists(journal / "approved-plan.json"), "approval required")
        spec = {k: cfg[k] for k in ("root", "file", "sha256", "closed")}
        path, raw = bridge_review._export(dict(spec, source="codex"), plan["owner"])
        require(transfer._owned(path), "foreign file")
        scan = session_index._transcript(raw, path, dict(format="codex"))
        require(not scan.codes and scan.messages, "intact text history required")
        target = cfg["target"]["id"]
        output, counts = _project(raw, target, str(dest))
        directory = journal / "rewrite"
        file = directory / "history.jsonl"
        receipt = journal / "rewrite-receipt.json"
        exists = os.path.lexists(directory)
        require(exists == os.path.lexists(receipt), "unconfirmed rewrite output")
        if exists or stage:
            if not exists:
                directory.mkdir(mode=0o700)
                handoff._private(directory, create=True)
                _copy(file, output)
            transfer._directory(directory)
            handoff._private(directory)
            require({item.name for item in directory.iterdir()} == {file.name}, "foreign output")
            _readback(file, output, target, str(dest), scan.messages, counts["settings"])
            require(transfer.read_bound(path, cfg["sha256"], bridge_review._LIMIT) == raw and
                    scope(plan, action)[3] == pin, "rewrite input drift")
            expected = dict(plan=migrate.digest(plan), targetPin=pin, source=cfg["sha256"],
                            output=ct.digest(output), directory=_pin(directory))
            if not exists:
                ct.newfile(receipt, ct.encode(expected))
            require(_receipt(receipt) == expected, "rewrite receipt changed")
        return dict(counts, targetPin=pin, ready=cfg["target"].get("pin") == pin,
                    verified=exists or stage, outputSha256=ct.digest(output),
                    messages=len(scan.messages), transferred=False, clientStarted=False,
                    historyResolved=False, adapter="detached-codex")
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, RecursionError):
        raise ValueError("unverified detached rewrite, target or history") from None
