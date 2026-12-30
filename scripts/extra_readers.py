"""Read one sealed Gemini CLI JSON/JSONL export. Stage an offline OMP v3 projection.

The installed and verified session-migrate reader/writer comes from formats.py.
No profile discovery, command replay, attachment traversal or client activation.
"""
from collections import Counter
from datetime import datetime
from enum import StrEnum
import hashlib
import json
import os
from pathlib import Path
import uuid

import formats
import transfer
from native import require, sha


class _Source(StrEnum):
    # Gemini CLI is distinct from Antigravity and is not an upstream AgentFormat.
    GEMINI = "gemini"


def _unique(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _constant(_):
    raise ValueError("nonfinite JSON value")


def _parse(raw):
    try:
        value = json.loads(raw, object_pairs_hook=_unique, parse_constant=_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("invalid or incomplete Gemini JSON") from None
    require(isinstance(value, dict), "expected a Gemini object")
    return value


def _id(obj):
    require(isinstance(obj, dict) and isinstance(obj.get("id"), str)
            and obj["id"].strip(), "missing Gemini identifier")
    return obj["id"]


def _stamp(value):
    try:
        date = datetime.fromisoformat(value)
        require(date.tzinfo is not None, "Gemini timestamp missing timezone")
    except (ValueError, TypeError):
        raise ValueError("invalid Gemini timestamp") from None
    return value


def _patch(items, patch, edits):
    require(isinstance(patch, dict), "invalid Gemini patch")
    updates = patch.get("updates", [])
    require(isinstance(updates, list), "invalid Gemini updates")
    for update in ([patch] if "id" in patch else []) + updates:
        item = items.get(_id(update))
        require(item is not None, "unknown patch message")
        if "content" in update:
            item["content"] = update["content"]
        if "toolCalls" in update:
            require(item.get("type") == "gemini" and isinstance(update["toolCalls"], list),
                    "invalid Gemini tool patch")
            calls = {_id(call): call for call in item.get("toolCalls", [])}
            for partial in update["toolCalls"]:
                call = calls.get(_id(partial))
                require(call is not None and "result" in partial, "unknown or incomplete tool patch")
                call["result"] = partial["result"]
        edits["updated"] += 1
    for field in ("removeIds", "orderIds"):
        ids = patch.get(field, [])
        require(isinstance(ids, list) and all(isinstance(key, str) and key in items for key in ids)
                and len(set(ids)) == len(ids), "unknown or duplicate patch reference")
        # Google retains the unlisted prefix. The ordered IDs become a suffix.
        for key in ids:
            item = items.pop(key)
            if field == "orderIds":
                items[key] = item
        if ids:
            edits[field] += len(ids)


def _records(data, extension):
    meta, items, edits = {}, {}, Counter()

    def update_metadata(fields):
        require(isinstance(fields, dict), "invalid Gemini metadata")
        for key in ("sessionId", "projectHash", "startTime"):
            require(key not in meta or key not in fields or fields[key] == meta[key],
                    "conflicting Gemini session or project identity")
        if "messages" in fields:
            require(isinstance(fields["messages"], list), "invalid Gemini message list")
            if items:
                edits["replacedBySet"] += len(items)
            items.clear()
            for item in fields["messages"]:
                ident = _id(item)
                require(ident not in items, "duplicate ID in Gemini snapshot")
                items[ident] = item
        meta.update({k: v for k, v in fields.items() if k != "messages"})

    if extension == ".json":
        update_metadata(_parse(data))
        count = len(items) + 1
    else:
        count = 0
        for line in data.split(b"\n"):
            if not line.strip():
                continue
            record = _parse(line)
            count += 1
            controls = {k for k in record if k.startswith("$")}
            require(len(controls) <= 1 and (not controls or len(record) == 1),
                    "ambiguous Gemini control record")
            if "$set" in controls:
                update_metadata(record["$set"])
            elif "$patch" in controls:
                _patch(items, record["$patch"], edits)
            elif "$rewindTo" in controls:
                target = record["$rewindTo"]
                require(isinstance(target, str) and target in items, "unknown Gemini rewind target")
                while items:
                    key, _ = items.popitem()
                    edits["rewound"] += 1
                    if key == target:
                        break
            elif controls:
                raise ValueError("unsupported Gemini control record")
            elif "id" in record and "type" in record:
                ident = _id(record)
                if ident in items:
                    edits["replaced"] += 1
                items[ident] = record
            else:
                update_metadata(record)
    return meta, list(items.values()), dict(edits), count


def _parts(content, omitted):
    if isinstance(content, str):
        return [content] if content else []
    require(isinstance(content, list), "invalid Gemini message content")
    result = []
    for part in content:
        require(isinstance(part, dict), "invalid Gemini content part")
        if part.get("thought") is True:
            omitted["privatePart"] += 1
        elif isinstance(part.get("text"), str):
            if part["text"]:
                result.append(part["text"])
        else:
            # Never resolve file references, inline data or off-record state.
            omitted["nonTextPart"] += 1
    return result


def _events(messages, start):
    from session_migrate.model import Event, EventKind, Provenance, Role
    events, omitted, seen = [], Counter(), set()
    for i, msg in enumerate(messages, 1):
        kind = msg.get("type")
        require(isinstance(kind, str), "Gemini message type required")
        if kind not in {"user", "gemini"}:
            omitted["otherMessage"] += 1
            continue
        if "timestamp" not in msg:
            omitted["missingTimestamp"] += 1
        stamp = _stamp(msg.get("timestamp", start))
        role = Role.USER if kind == "user" else Role.ASSISTANT
        provenance = Provenance(i, kind, _id(msg))
        for text in _parts(msg.get("content", []), omitted):
            events.append(Event(EventKind.MESSAGE, provenance, role, stamp, text))
        if msg.get("thoughts"):
            omitted["privateReasoning"] += 1
        if msg.get("tokens"):
            omitted["usage"] += 1
        calls = msg.get("toolCalls", [])
        require(isinstance(calls, list) and (not calls or kind == "gemini"), "invalid Gemini tool list")
        results = []
        for call in calls:
            ident = _id(call)
            name, args = call.get("name"), call.get("args", {})
            require(ident not in seen and isinstance(name, str) and name and isinstance(args, dict),
                    "ambiguous Gemini tool call")
            seen.add(ident)
            output = call.get("result")
            if not output:
                omitted["unfinishedTool"] += 1
                continue
            require(isinstance(output, list), "unsupported Gemini tool result")
            responses = []
            for part in output:
                reply = part.get("functionResponse") if isinstance(part, dict) else None
                if not isinstance(reply, dict):
                    omitted["nonTextResult"] += 1
                    continue
                require(reply.get("id", ident) == ident and reply.get("name", name) == name
                        and "response" in reply, "Gemini tool result identity mismatch")
                responses.append(reply["response"])
            if not responses:
                omitted["unfinishedTool"] += 1
                continue
            text = json.dumps(responses, ensure_ascii=False, sort_keys=True, allow_nan=False)
            events.append(Event(EventKind.TOOL_CALL, provenance, Role.ASSISTANT, stamp,
                                tool_call_id=ident, tool_name=name, payload={"input": args}))
            results.append(Event(EventKind.TOOL_RESULT, provenance, Role.TOOL, stamp, text,
                                 tool_call_id=ident, tool_name=name,
                                 payload={"is_error": call.get("status") in ("error", "cancelled")}))
        events.extend(results)
    return tuple(events), dict(omitted)


def _source(plan):
    conf = plan["readers"]
    require(conf.get("sourceFormat") == "gemini" and conf.get("targetFormat") == "omp",
            "required source gemini and target omp")
    source, cwd, journal = map(transfer._path, (conf["source"], conf["cwd"], plan["journal"]))
    transfer._directory(cwd)
    transfer._directory(journal)
    transfer._directory(source.parent)
    require(source.suffix.lower() in (".json", ".jsonl")
            and not source.is_relative_to(journal)
            and not journal.is_relative_to(cwd) and not cwd.is_relative_to(journal),
            "use an isolated journal and a Gemini JSON or JSONL file")
    require(transfer._ordinary(source).st_size <= 64 * 1024 * 1024,
            "Gemini export exceeds the 64 MiB staging limit")
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    require(conf.get("sha256", digest) == digest, "Gemini source fingerprint changed")
    meta, messages, edits, count = _records(data, source.suffix.lower())
    original = conf.get("sourceProject", conf["cwd"])
    require(isinstance(original, str) and original
            and meta.get("projectHash") == hashlib.sha256(original.encode()).hexdigest(),
            "Gemini project hash mismatch, use the exact original path spelling")
    try:
        ident = str(uuid.UUID(meta["sessionId"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("invalid Gemini session ID") from None
    require(ident == meta["sessionId"] == conf.get("sessionId", ident), "Gemini session ID mismatch")
    start = _stamp(meta.get("startTime"))
    c = formats._library(formats.INSTALL)
    from session_migrate.model import Session
    events, omitted = _events(messages, start)
    if meta.get("summary"):
        omitted["sessionSummary"] = 1
    model = next((msg["model"] for msg in reversed(messages) if msg.get("type") == "gemini"
                  and isinstance(msg.get("model"), str) and msg["model"]), None)
    session = Session(source_format=_Source.GEMINI, source_path=source, source_sha256=digest,
                      session_id=ident, cwd=cwd, started_at=start, cli_version=None,
                      model=model, title=None, events=events, raw_record_count=count,
                      model_provider="google")
    require(formats._messages(session), "no portable Gemini dialogue")
    report = dict(sourceFormat="gemini", sourceId=ident, sourceSha256=digest,
                  sourceBound="sha256" in conf and "sessionId" in conf,
                  sourceRecords=count, activeMessages=len(messages), edits=edits,
                  sourceEvents=session.event_counts(), omissions=omitted,
                  targetFormat="omp", targetVersion=c.omp.PINNED_OMP_VERSION,
                  package=formats.PACKAGE, writes=False, nativeResume=False)
    return c, session, report


def _portable(session):
    # Compare ordered text, timestamps, tool arguments, IDs and linked results.
    return [(e.kind.value, e.text, e.timestamp, e.tool_call_id, e.tool_name,
             e.payload.get("input"), bool(e.payload.get("is_error")))
            for e in session.events if e.kind.value in ("message", "tool_call", "tool_result")]


def run(plan, action):
    """The coordinator handles locking, hash approval and private journal ownership."""
    require(action in ("readers-review", "readers-stage"), "unknown reader action")
    c, session, report = _source(plan)
    base = Path(plan["journal"]) / "readers-stage"
    require(not os.path.lexists(base), "reader stage already exists")
    if action == "readers-review":
        return report
    require(report["sourceBound"], "bind the reviewed Gemini sha256 and sessionId")
    require(sha(session.source_path) == session.source_sha256, "Gemini source changed")
    artifact = c.convert_session(session, c.ConversionOptions(
        c.TargetFormat.OMP, cwd=session.cwd, session_id=str(uuid.uuid4()), model_provider="google"))
    c.omp.validate_native_bytes(artifact.native_bytes, artifact.session_id)
    base.mkdir(mode=0o700)
    archive = formats._archive(session.source_path, "gemini", session.source_sha256, base)
    out, parsed = formats._emit(c, artifact, base, base)
    require(formats._messages(session) == formats._messages(parsed)
            and _portable(session) == _portable(parsed), "Gemini to OMP event mismatch")
    require(sha(session.source_path) == session.source_sha256, "Gemini source changed during staging")
    report.update(writes=True, targetId=artifact.session_id, targetEvents=parsed.event_counts(),
                  archive=archive.relative_to(base).as_posix(), archiveSha256=sha(archive),
                  fidelity=formats._fidelity(session, parsed), newTurn=None, clientRecognition=None,
                  dialogueEqual=True, portableEventsEqual=True, dropped=artifact.dropped,
                  warnings=[item["code"] for item in artifact.warnings],
                  classification="semantic-projection", artifactSha256=sha(out),
                  output=out.relative_to(base).as_posix(), projectionSha256=formats._digest(formats._tree(base)))
    return report
