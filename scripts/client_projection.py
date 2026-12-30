"""Isolated projection worker. No commands, profile discovery or installer from a session."""
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import uuid

import client_semantics
import extra_readers
import format_review
import formats
import sessions
from client_matrix import GEMINI, STAGE, _hash
from native import require, sha


def _gemini(session, target, cwd):
    """Write a detached recording. The native CLI owns its project slug and registration."""
    ident = str(uuid.uuid4())
    start = session.started_at or datetime.now(timezone.utc).isoformat()
    stamp = datetime.fromisoformat(extra_readers._stamp(start)).astimezone(timezone.utc)
    target = target / "chats" / f"session-{stamp:%Y-%m-%dT%H-%M}-{ident[:8]}.jsonl"
    project = hashlib.sha256(str(cwd).encode()).hexdigest()
    messages, pending, dropped = [], {}, Counter()
    seen = set()
    group = None
    for event in session.events:
        role = {"user": "user", "assistant": "gemini"}.get(event.role)
        kind, key = event.kind.value, event.tool_call_id
        if kind == "message" and role and event.text:
            messages.append(dict(id=str(uuid.uuid4()), timestamp=event.timestamp or start,
                                 type=role, content=[{"text": event.text}]))
        elif kind == "tool_call" and key and event.tool_name and isinstance(event.payload.get("input", {}), dict):
            require(key not in seen, "duplicate tool id")
            seen.add(key)
            if not pending:
                # A completed call followed by another call is serial. Combining
                # both into one Gemini turn would group all calls before results.
                group = None
            pending[key] = (event, len(messages))
        elif kind == "tool_result" and key in pending and isinstance(event.text, str):
            call, pos = pending.pop(key)
            require(not event.tool_name or call.tool_name == event.tool_name, "tool identity changed")
            response = dict(id=key, name=call.tool_name, response={"output": event.text})
            item = dict(id=key, name=call.tool_name, args=call.payload.get("input", {}),
                        result=[{"functionResponse": response}],
                        status="error" if event.payload.get("is_error") else "success")
            if group is None or group is not messages[-1]:
                if (pos == len(messages) and messages and messages[-1]["type"] == "gemini"
                        and "toolCalls" not in messages[-1] and messages[-1]["timestamp"] == (call.timestamp or start)):
                    group = messages[-1]
                else:
                    group = dict(id=str(uuid.uuid4()), timestamp=call.timestamp or start,
                                 type="gemini", content=[])
                    messages.append(group)
            group.setdefault("toolCalls", []).append(item)
        else:
            dropped[kind] += 1
    if pending:
        dropped["unfinishedTool"] += len(pending)
    require(messages, "empty Gemini projection")
    meta = dict(sessionId=ident, projectHash=project, startTime=start, lastUpdated=messages[-1]["timestamp"])
    target.parent.mkdir(mode=0o700)
    digest = hashlib.sha256()
    with target.open("xb") as writer:
        for record in [{"$set": meta}, *messages]:
            line = (json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n").encode()
            writer.write(line)
            digest.update(line)
        writer.flush()
        os.fsync(writer.fileno())
    # Read the sealed output through the regular inbound reader. Copying the
    # source Session here used to attest unwritten title, model and provider.
    options = dict(source=str(target), sourceFormat=GEMINI, targetFormat="omp", cwd=str(cwd),
                   sessionId=ident, sha256=digest.hexdigest())
    with tempfile.TemporaryDirectory(dir=target.parent.parent) as scratch:
        _, parsed, report = extra_readers._source(dict(journal=scratch, readers=options))
    require(parsed.started_at == start and report["activeMessages"] == len(messages) and
            not (report["edits"] or report["omissions"]), "Gemini readback drift")
    return target, parsed, ident, dict(dropped), ["tool_results_as_json"] if seen else []


def _event(value):
    from session_migrate.model import Event, EventKind, Provenance, Role
    return Event(**{**value, "kind": EventKind(value["kind"]), "provenance": Provenance(**value["provenance"]),
                    "role": Role(value["role"]) if value["role"] else None})


def _antigravity_prefix(original, current):
    """Compare native rows in two previously verified, detached snapshots only.

    The canonical transcript omits step metadata and some auxiliary records.
    Compare logical rows, not SQLite page layout. Never open a live client DB,
    create sidecars, evaluate archived SQL or interpret recorded tool inputs.
    """
    import sqlite3
    from contextlib import closing

    def snapshot(path):
        return closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True))

    # Fixed projections from the session-migrate 0.13.0 Antigravity schema.
    # The trajectory identity is fixed. Step-indexed records may only grow.
    with snapshot(original) as before, snapshot(current) as after:
        for db in (before, after):
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
        for table, order in (("trajectory_meta", "trajectory_id"), ("trajectory_metadata_blob", "id"),
                             ("steps", "idx"), ("gen_metadata", "idx"), ("executor_metadata", "idx"),
                             ("parent_references", "idx"), ("battle_mode_infos", "idx")):
            query = f"SELECT * FROM {table} ORDER BY {order}"
            previous, following = before.execute(query), after.execute(query)
            for row in previous:
                require(row == following.fetchone(), "non-append change in Antigravity history")
            if order != "idx":
                require(following.fetchone() is None, "Antigravity identity changed")


def _ledger(conf, session, archive):
    if "previous" not in conf:
        archive.mkdir(mode=0o700)
        return dict(logicalId=str(uuid.uuid4()), originId=session.session_id, originFormat=conf["route"][0],
                    history=[], inputs=[], updates=0, events=[asdict(e) for e in session.events])
    prior = Path(conf["previous"]["journal"]) / STAGE
    ledger = sessions.read(prior / "ledger.json")
    last = ledger["history"][-1]
    require(last["targetId"] == session.session_id and last["target"] == conf["route"][0]
            and ledger.get("readback"),
            "continuation identity changed")
    prefix = ledger.pop("readback")
    events = [asdict(e) for e in session.events]
    require(len(events) >= len(prefix) and [_hash(e) for e in events[:len(prefix)]] == prefix,
            "branched or edited history: preserve both exports independently")
    if last["target"] == "antigravity":
        _antigravity_prefix(sessions.under(prior, last["output"]), session.source_path)
    if last["target"] in {"codex", "claude", GEMINI}:
        # A client may edit its session in place. Treat edits as a branch, even
        # if a changed field would have been dropped by the portable parser.
        original = sessions.under(prior, last["output"])
        if original.suffix == ".jsonl":
            with original.open("rb") as old, session.source_path.open("rb") as new:
                for block in iter(lambda: old.read(1024 * 1024), b""):
                    require(new.read(len(block)) == block, "non-append change in native history")
    extra = events[len(prefix):]
    ledger["events"].extend(extra)
    ledger["updates"] += len(extra)
    shutil.copytree(prior / "archive", archive, symlinks=True, copy_function=shutil.copyfile)
    require(formats._tree(prior / "archive") == formats._tree(archive), "previous archive drift")
    return ledger


def _read(c, conf, saved, scratch):
    fmt = conf["route"][0]
    if fmt == GEMINI:
        opts = dict(conf, source=str(saved), sourceFormat=GEMINI, targetFormat="omp")
        # The isolated worker HOME is its stage root. Bind the independent scratch
        # directory to the reader, never a parent of the worker profile.
        _, session, info = extra_readers._source(dict(journal=str(scratch), readers=opts))
        omissions = dict(info["omissions"], edits=info["edits"])
    else:
        # Kimi verifies the embedded absolute agent directory against its
        # containing directory. Only the bound native path passes that check.
        selected = Path(conf["source"]) if fmt == "kimi" else saved
        session = formats._load(c, dict(conf, source=str(selected), sourceFormat=fmt), scratch)
        omissions = {}
    require(formats._messages(session) and session.session_id and
            conf.get("sourceId", session.session_id) == session.session_id, "missing or different dialogue")
    require(fmt == GEMINI or "sourceProject" not in conf or
            session.cwd and Path(conf["sourceProject"]) == session.cwd, "source workspace mismatch")
    return replace(session, source_path=saved), omissions


def _save_inputs(conf, ledger, step, saved, omissions):
    companions = []
    for index, item in enumerate(conf.get("companions", [])):
        src = Path(item["path"])
        dst = step / "companions" / str(index) / src.name
        sessions.copy_verified(src, dst, item["sha256"])
        companions.append(dict(item, file=dst.relative_to(Path.cwd()).as_posix()))
    ledger["inputs"].append(dict(source=conf["source"], archive=saved.relative_to(Path.cwd()).as_posix(),
                                  sourceSha256=conf["sha256"], sourceProject=conf.get("sourceProject"),
                                  cwd=conf["cwd"], client=conf["route"][0], eventEnd=len(ledger["events"]),
                                  companions=companions, omissions=omissions, previous=conf.get("previous", {}).get("matrixPin")))


def _convert(c, session, dest, cwd, folder, version):
    if dest == GEMINI:
        return _gemini(session, folder, cwd)
    artifact = c.convert_session(session, c.ConversionOptions(c.TargetFormat(dest), cwd=cwd,
                                 target_cli_version=version, session_id=str(uuid.uuid4())))
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        output, parsed = formats._emit(c, artifact, folder, Path(tmp))
    return output, parsed, artifact.session_id, artifact.dropped, [w["code"] for w in artifact.warnings]


def _image_index(ledger, evidence):
    """Match archived bytes without opening paths or URLs from conversation events."""
    attached = {}
    for generation, item in enumerate(ledger["inputs"], 1):
        for member in item["companions"]:
            if member["kind"] == "attachment":
                path = sessions.under(Path.cwd(), member["file"])
                require(sha(path) == member["sha256"], "attachment changed")
                attached.setdefault(member["sha256"], []).append(dict(generation=generation, file=member["file"]))
    rows = []
    for (mime, pin), position in zip(evidence["images"], evidence["associations"], strict=True):
        index, role, tool, block = position
        rows.append(dict(event=index, role=role, toolId=tool, block=block, mime=mime, sha256=pin.hex(),
                         matches=attached.get(pin.hex(), [])))
    ledger["imageIndex"] = rows
    return dict(inline=len(rows), matched=sum(bool(row["matches"]) for row in rows),
                companions=sum(map(len, attached.values())), counts=evidence["counts"])


def _image_check(source, parsed):
    if parsed is None:
        return None
    target = format_review._evidence(parsed)
    comparison = format_review._comparison(source, target)
    unresolved = any(row[key] for row in (source["counts"], target["counts"])
                     for key in ("unresolvedImages", "documents", "opaqueResultBlocks"))
    verified = None if unresolved else comparison["decodedImagesEqual"] and comparison["imagePositionsEqual"]
    return dict(sourceCounts=source["counts"], counts=comparison["counts"], bytesEqual=comparison["decodedImagesEqual"],
                positionsEqual=comparison["imagePositionsEqual"], verified=verified)


def _append_origin(c, origin, session, count, dest, cwd, folder, version):
    """Use the pinned writer only for new dialogue. Copy every original byte unchanged."""
    require(origin.cwd == cwd and origin.source_path.suffix == ".jsonl", "wrong original workspace")
    extra = session.events[-count:]
    require(len(origin.events) + count == len(session.events) and
            all(e.kind.value == "message" and e.text and e.role in ("user", "assistant")
                and not e.payload.get("ui_only_projection") for e in extra),
            "only new ordinary dialogue can be appended")
    key = origin.session_id
    parent, seen = None, set()
    with origin.source_path.open("rb") as stream:
        for index, line in enumerate(stream):
            item = json.loads(line, object_pairs_hook=extra_readers._unique)
            if dest == "claude":
                require(item.get("sessionId", key) == key and not item.get("isSidechain")
                        and not item.get("compactMetadata"), "mixed or branched Claude origin")
                if "uuid" in item or item.get("type") in ("user", "assistant"):
                    ident = item.get("uuid")
                    require(isinstance(ident, str) and ident and ident not in seen and
                            item.get("parentUuid") == parent, "ambiguous Claude branch")
                    seen.add(ident)
                    parent = ident
            elif index == 0:
                header = item["payload"]
                require(item["type"] == "session_meta" and header["id"] == key and
                        header.get("history_mode", "legacy") == "legacy", "standalone Codex history required")
            else:
                require(item["type"] != "session_meta", "mixed Codex origin")
    require(dest != "claude" or parent, "missing Claude parent")
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temp:
        path, parsed, _, dropped, warnings = _convert(c, replace(session, events=extra),
                                                      dest, cwd, Path(temp), version)
        require(not dropped and formats._messages(parsed) == [(e.role, e.text) for e in extra],
                "new dialogue was not preserved")
        out = folder / origin.source_path.name
        sessions.copy_verified(origin.source_path, out, sha(origin.source_path))
        with path.open("rb") as reader, out.open("r+b") as writer:
            writer.seek(-1, os.SEEK_END)
            if writer.read(1) != b"\n":
                writer.write(b"\n")
            for index, line in enumerate(reader):
                record = json.loads(line)
                if dest == "codex":
                    if not index:
                        require(record["type"] == "session_meta", "missing converter header")
                        continue
                    require(record["type"] in ("response_item", "event_msg"), "unexpected Codex suffix")
                    writer.write(line)
                else:
                    require(record["type"] in ("user", "assistant") and record["uuid"] not in seen,
                            "unexpected Claude suffix")
                    record.update(sessionId=key, parentUuid=parent)
                    parent = record["uuid"]
                    seen.add(parent)
                    writer.write(json.dumps(record, ensure_ascii=True, allow_nan=False).encode() + b"\n")
            writer.flush()
            os.fsync(writer.fileno())
    parsed = c.load_session(out, c.AgentFormat(dest))
    require(parsed.session_id == key and parsed.cwd == cwd and
            formats._messages(parsed) == formats._messages(session), "origin continuation drift")
    return out, parsed, key, dropped, warnings


def _stage(request):
    conf, base = request["conf"], Path(request["base"])
    route, cwd = conf["route"], Path(conf["cwd"])
    formats.INSTALL = Path(request["install"])
    c = formats._library(formats.INSTALL)
    if os.name == "nt":
        formats._windows_io(c)

    class Offline:
        SubprocessError = formats.subprocess.SubprocessError

        @staticmethod
        def run(*args, **kwargs):
            raise FileNotFoundError("no project command discovery")

    c.mastracode.subprocess = Offline
    step = base / "current"
    step.mkdir()
    saved = formats._archive(Path(conf["source"]), route[0], conf["sha256"], step)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        source, omissions = _read(c, conf, saved, Path(tmp))
    ledger = _ledger(conf, source, base / "archive")
    archived = base / "archive" / str(len(ledger["inputs"]))
    step.rename(archived)
    saved = archived / saved.relative_to(step)
    _save_inputs(conf, ledger, archived, saved, omissions)
    source = replace(source, source_path=saved)
    origin = source
    if ("previous" in conf and (not ledger["updates"] or conf.get("appendOrigin"))
            and ledger["originFormat"] in route[1:]):
        first = ledger["inputs"][0]
        original = sessions.under(base, first["archive"])
        bound = dict(route=[ledger["originFormat"]], sha256=first["sourceSha256"], source=str(original),
                     sourceId=ledger["originId"], cwd=str(cwd))
        if ledger["originFormat"] == GEMINI:
            bound["sourceProject"] = first["sourceProject"] or first["cwd"]
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            origin, _ = _read(c, bound, original, Path(tmp))
    session = replace(source, events=tuple(_event(e) for e in ledger["events"]))
    media = format_review._evidence(session)
    image_index = _image_index(ledger, media)
    current, current_path = source, saved
    hops = []
    for i, (src, dest) in enumerate(zip(route, route[1:]), 1):
        home = base / f"hop-{i:02d}"
        home.mkdir(mode=0o700)
        version = request["versions"][dest]
        returning = dest == ledger["originFormat"] and not ledger["updates"]
        expected, mapped = session, None
        if conf.get("mapTools") and src != dest and not returning:
            expected, mapped = client_semantics.translate(conf, ledger, session, dest)
        if conf.get("appendOrigin") and dest == ledger["originFormat"] and ledger["updates"]:
            out, parsed, target_id, dropped, warnings = _append_origin(
                c, origin, session, ledger["updates"], dest, cwd, home, version)
            mode = "origin-plus-dialogue"
        elif src == dest or returning:
            original, path = (current, current_path) if src == dest else (origin, origin.source_path)
            pin = formats._fingerprint(path, dest)
            out = formats._archive(path, dest, pin, home)
            parsed, target_id = original, original.session_id
            dropped, warnings = {}, ["original_workspace_binding_unchanged"]
            mode = "byte-identical-snapshot"
        else:
            out, parsed, target_id, dropped, warnings = _convert(c, expected, dest, cwd, home, version)
            mode = "format-projection" if parsed else "exchange-bundle"
            require(target_id != current.session_id, "cross-client identity collision")
        dialogue = formats._messages(parsed) if parsed else None
        require(parsed is None or dialogue, "missing readback dialogue")
        comparable = formats._messages(session)
        metadata = {k: getattr(parsed, k) == getattr(session, k) if getattr(session, k) is not None else None
                    for k in ("model", "model_provider", "title", "started_at")} if parsed else None
        hop = dict(source=src, sourceId=current.session_id, target=dest, targetId=target_id, mode=mode,
                   generation=len(ledger["inputs"]),
                   version=parsed.cli_version if mode == "byte-identical-snapshot" else version,
                   output=out.relative_to(base).as_posix(), artifactSha256=formats._fingerprint(out, dest),
                   canonicalEvents=session.event_counts(), targetEvents=parsed.event_counts() if parsed else None,
                   messageCount=len(comparable), targetMessageCount=len(dialogue) if parsed else None,
                   dialogueEqual=comparable == dialogue if parsed else None, fidelity=formats._fidelity(session, parsed),
                   rolesEqual=[r for r, _ in comparable] == [r for r, _ in dialogue] if parsed else None,
                   metadataEqual=metadata, incomingEvents=current.event_counts(),
                   projectMatches=parsed.cwd == cwd if parsed and parsed.cwd else None,
                   images=_image_check(media, parsed),
                   dropped=dropped, warnings=warnings, nativeResume=False, newTurn=None)
        hop["toolMapping"] = mapped
        hop["continuation"] = client_semantics.assess(expected, parsed, hop, ledger["inputs"])
        if mapped:
            require(not {"incomplete-tools", "tool-arguments"}.intersection(hop["continuation"]["reasons"]),
                    "tool mapping did not survive native readback")
        if conf.get("requireContinuity"):
            require(hop["continuation"]["state"] == "checked", "incomplete transcript continuity")
        ledger["history"].append(hop)
        hops.append(hop)
        current, current_path = parsed, out
    ledger["readback"] = [_hash(asdict(e)) for e in current.events] if current else []
    sessions.create(base / "ledger.json", ledger)
    final_images = hops[-1]["images"]
    return dict(continuation=hops[-1]["continuation"], imageIndex=image_index, inlineImagesVerified=final_images and final_images["verified"],
                logicalId=ledger["logicalId"], originId=ledger["originId"], sourceId=source.session_id,
                targetId=hops[-1]["targetId"], hops=hops, totalHops=len(ledger["history"]),
                appendedEvents=ledger["updates"], archivedInputs=len(ledger["inputs"]), omissions=omissions,
                originalWorkspaceKnown=bool(source.cwd), sourceRecords=source.raw_record_count,
                archiveSha256=conf["sha256"], ledgerSha256=sha(base / "ledger.json"),
                archiveOnly=["unknownFields", "unmappedAttachments", "branches", "subagents", "workspaceState",
                             "rules", "policies", "runtimeMetadata"], branchesVerified=None, mediaVerified=None)


def worker():
    require(sys.flags.isolated and sys.flags.no_site, "isolated process required")
    try:
        request = json.load(sys.stdin)
        require(Path(request["base"]) == Path.cwd() and Path.cwd().name == STAGE
                and not any(Path.cwd().iterdir()), "fresh worker directory required")
        result = _stage(request)
    except Exception as error:
        tb = error.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        result = {"error": f"{type(error).__name__} {Path(tb.tb_frame.f_code.co_filename).name} {tb.tb_lineno}"}
    print(json.dumps(result, ensure_ascii=True))
