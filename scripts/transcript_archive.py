"""Closed transcript archive. No launch, tool execution or profile writes.

The selected source is retained verbatim. Derived artifacts are private,
potentially lossy projections and must never be treated as launch instructions.
For a later recovery, select the projected file and target "ir", then set
restoreTools={file,sha256} to the separately pinned private tool-values.json.
Only recovered.json restores typed tool fields. The target text stays unchanged.
The native-archive target preserves closed source bytes without an external
converter. It can extract inert Codex patch records and rewind Gemini history
with the separately installed, pinned adapter. It emits no client session.
"""
import ast
import base64
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import normalize_review as norm
import original_matrix
import portable_layout
import transfer
from continuity import _detached_folder
from native import windows_root, clean, require, sha
from original_read import _unique
from resources import _owned, _path

PIN = "6818fe00bbdf949791ba723add45d19b8b1f04a3751e9d164573778e0d7313e5"
LEGACY_PIN = "1e63aab6130154ac4b3a83131c6d8d6758bcdbb0cdf1b85ae3daebfd778d1beb"
RUNTIME = portable_layout.DEPENDENCIES / "hub-transcript-320.exe"
READERS = {RUNTIME.name:PIN,"hub-transcript-310.exe":LEGACY_PIN}


def reader_pin(runtime):
    expected = READERS.get(runtime.name)
    require(expected and sha(runtime)==expected, "unverified reader")
    return expected

MAX = 64 << 20
AGENT = "builderpepc/agent-migrator"
REV = "b7ff78e607fcc66a4c4da2c404c1f617f673e649"
PARTS = {
    "codex": ("ec24a630191db4e85a2e9ad32121d55b846c7470c32fd57a9bb67d17de977c4d",
              {"_parse_apply_patch_changes", "_read_apply_patch"}),
    "gemini": ("98ae0a77d6ba681ea1bec43a1c760519fc454bb3b430a03f021eec7eb5991287",
               {"_apply_rewinding"}),
}


def _helpers(parent, kind):
    """Only vetted pure functions. Do not initialize the adapter or load imports."""
    row = original_matrix._catalogue()["sources"][AGENT]
    require(row["revision"] == REV and row["license"] == "CC BY-SA 4.0", "adapter revision")
    original_matrix._verify(parent, AGENT, row, False)
    code = transfer._git(parent/AGENT.replace("/", "--"), "cat-file", "blob",
                         REV + ":agent_migrator/agents/" + kind + ".py")
    pin, names = PARTS[kind]
    require(hashlib.sha256(code).hexdigest() == pin, "adapter drift")
    funcs = [f for f in ast.parse(code).body if isinstance(f, ast.FunctionDef) and f.name in names]
    require(len(funcs) == len(names), "adapter structure")
    scope = {"__builtins__": dict(list=list, str=str, dict=dict, tuple=tuple,
                                   len=len, enumerate=enumerate)}
    exec(compile(ast.Module(funcs, type_ignores=[]), "<pinned-adapter>", "exec"), scope)
    return scope


def _json(raw):
    obj = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
    norm._validate_tree(obj)
    require(type(obj) is dict, "record required")
    return obj


def _dump(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _image_key(block):
    """Fingerprint embedded bytes. Never open a path, URL or media decoder."""
    if not isinstance(block, dict):
        return None
    kind = block.get("type") or block.get("kind")
    if kind not in ("image", "input_image", "output_image"):
        return None
    value = block.get("data") if "kind" in block else block
    value = value if isinstance(value, dict) else {}
    src = value.get("source") or {}
    url = value.get("image_url") or value.get("url") or src.get("url")
    if isinstance(url, dict):
        url = url.get("url")
    if src.get("type") == "base64":
        mime, encoded = src.get("media_type"), src.get("data")
    elif isinstance(url, str) and url.startswith("data:") and ";base64," in url:
        mime, encoded = url[5:].split(";base64,", 1)
    else:
        return ("external" if isinstance(url, str) and url.startswith(("http://","https://"))
                else "unavailable", hashlib.sha256(_canonical(url)).digest())
    require(type(mime) is str and mime.startswith("image/") and type(encoded) is str and encoded,
            "invalid inline image")
    return "embedded", mime, hashlib.sha256(base64.b64decode(encoded, validate=True)).digest()


def _media(inventory, channel, blocks):
    if not isinstance(blocks, list):
        return
    for block in blocks:
        key = _image_key(block)
        if key:
            inventory[(channel, *key)] += 1


def _compare_media(expected, readback):
    found = Counter()
    for event in readback["events"]:
        if event["kind"] == "message":
            _media(found, "message", event["blocks"])
        elif event["kind"] == "tool_result":
            _media(found, ("result", event["call_id"]), event["output"])

    def count(items, kind):
        return sum(n for k,n in items.items() if k[1] == kind)

    return dict(inputImages=expected.total(), projectedImages=found.total(),
                embedded=count(expected, "embedded"),
                byteMatched=count(expected & found, "embedded"),
                missingEmbedded=count(expected - found, "embedded"),
                unavailable=count(expected, "unavailable"),
                externalReferences=count(expected, "external"),
                missing=(expected - found).total(), added=(found - expected).total(),
                fetched=0)


def _local_refs(rows):
    # transession labels local paths as Claude URL sources. Restore the original
    # Codex tag so codex2claude's own omission policy can handle such blocks.
    def prepare(blocks):
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                prepare(block.get("content"))
            elif block.get("type") == "image" and _image_key(block)[0] == "unavailable":
                block.clear()
                block.update(type="input_image", image_url=None)

    for row in rows:
        prepare((row.get("message") or {}).get("content"))
        prepare(row.get("toolUseResult"))


def _scan(path, pin, source, copy=None, media=None):
    """Bounded line reader. Hash exactly the bytes passed on, including line endings."""
    transfer._directory(path.parent)
    initial = transfer._ordinary(path)
    require(0 < initial.st_size <= MAX, "session size")
    digest = hashlib.sha256()
    seen, sessions, count, size, patches = set(), set(), 0, 0, []
    envelope = None
    with path.open("rb", buffering=8 << 20) as fh:
        require(os.path.samestat(initial, os.fstat(fh.fileno())), "changed input")
        while True:
            raw = fh.readline((32 << 20)+1) if source in ("codex","claude") else fh.read(MAX+1)
            if not raw:
                break
            size += len(raw)
            count += 1
            require(size <= MAX and len(raw) <= 32 << 20 and count <= 100000, "stream limit")
            digest.update(raw)
            if copy:
                copy.write(raw)
            row = _json(raw)
            if source in ("ir", "gemini"):
                envelope = row
                if source == "ir":
                    require(row["ir_version"] == "transession/v1" and type(row["events"]) is list
                            and row["events"], "transession IR required")
                    sessions.add(row["metadata"]["session_id"])
                else:
                    require(type(row["messages"]) is list and 0 < len(row["messages"]) <= 4096,
                            "Gemini session required")
                    sessions.add(row["sessionId"])
                break
            tag = row["type"]
            require(type(tag) is str and tag, "record type")
            if source == "codex":
                require((count == 1) == (tag == "session_meta"), "mixed Codex export")
                if count == 1:
                    sessions.add(row["payload"]["id"])
                elif tag == "response_item":
                    item = row["payload"]
                    if media is not None:
                        if item.get("type") == "message":
                            _media(media, "message", item.get("content"))
                        elif item.get("type") in ("function_call_output","custom_tool_call_output"):
                            _media(media, ("result", item.get("call_id")), item.get("output"))
                    if item.get("type") == "custom_tool_call" and item.get("name") == "apply_patch":
                        text = item["input"]
                        require(type(text) is str and len(text) <= 1 << 20 and len(patches) < 256,
                                "patch limit")
                        patches.append((count, text))
            else:
                require(tag not in ("session_meta", "response_item", "event_msg", "turn_context"), "mixed export")
                if "sessionId" in row:
                    sessions.add(row["sessionId"])
                if tag in ("user","assistant"):
                    require(row["sessionId"] and type(row["message"]["content"]) in (str,list),
                            "Claude record")
                    if row.get("uuid"):
                        require(row["uuid"] not in seen, "duplicate message")
                        seen.add(row["uuid"])
    require(len(sessions) == 1 and all(type(s) is str and s.strip() for s in sessions), "session binding")
    require(digest.hexdigest() == pin and os.path.samestat(transfer._ordinary(path), initial), "source drift")
    return count, patches, envelope


def _gemini(data, helpers):
    events = []
    messages = helpers["_apply_rewinding"](data["messages"])
    canonical = dict(data, messages=messages)
    for m in messages:
        role = {"user": "user", "gemini": "assistant", "assistant":"assistant"}[m["type"]]
        if m.get("content"):
            events.append(dict(kind="message", role=role, timestamp=m.get("timestamp"),
                               blocks=[dict(kind="text", text=m["content"])]))
        for tool in m.get("toolCalls", []):
            cid = tool["id"]
            events.append(dict(kind="tool_call", call_id=cid, name=tool["name"],
                               arguments=tool.get("args", {})))
            require(tool.get("status") in ("success","error"), "unfinished tool")
            events.append(dict(kind="tool_result", call_id=cid, output=tool.get("result", []),
                               is_error=tool["status"] == "error"))
    return canonical, dict(ir_version="transession/v1", metadata=dict(session_id=data["sessionId"]),
                           events=events)



def _invoke(exe, base, source, target, data=None):
    system_root = windows_root("The pinned transcript reader")
    work = base/"work"
    if data is not None:
        base.mkdir()
        work.mkdir()
        (work/"input").write_bytes(data)
    env = {"SystemRoot": system_root, **dict.fromkeys(
        ("HOME", "USERPROFILE", "TEMP", "TMP"), str(base))}
    reader_pin(exe)
    p = subprocess.run([exe, source, target], env=env, cwd=base, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    require(p.returncode == 0 and len(p.stdout) < 2048, "reader rejected input")
    return _json(p.stdout)


def _summary(ir):
    calls, done, messages, errors = {}, set(), [], 0
    tools = []
    for e in ir["events"]:
        kind = e["kind"]
        if kind == "message":
            messages.append((e["role"], [b.get("text") for b in e["blocks"] if "text" in b]))
        elif kind == "tool_call":
            cid = e["call_id"]
            require(cid and cid not in calls, "duplicate call")
            calls[cid] = e["name"]
            tools.append((kind, cid, e["name"], e["arguments"]))
        elif kind == "tool_result":
            cid = e["call_id"]
            require(cid in calls and cid not in done, "unbound result")
            done.add(cid)
            errors += int(e["is_error"])
            tools.append((kind, cid, e["is_error"], e["output"]))
    require(done == calls.keys(), "unfinished tools")
    return dict(messages=len(messages), calls=len(calls), errors=errors), messages, tools


def _canonical(value):
    # JSON object order is immaterial, but booleans, integers and floats differ.
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf8")


def _projection(original, readback):
    """Compare projected content only. Native IDs and metadata can be regenerated."""
    _, messages, tools = _summary(original)
    other, texts, mapped = _summary(readback)
    require([(a[0], a[1]) for a in tools] == [(a[0], a[1]) for a in mapped],
            "lost or reassigned tool pair")
    fields = dict(names=0, arguments=0, outputs=0, errors=0)
    for a, b in zip(tools, mapped, strict=True):
        first, second = ("names", "arguments") if a[0] == "tool_call" else ("errors", "outputs")
        fields[first] += _canonical(a[2]) != _canonical(b[2])
        fields[second] += _canonical(a[3]) != _canonical(b[3])
    same_text = _canonical(messages) == _canonical(texts)

    def structure(ir):
        # The two readers label the same role-bound text differently.
        # Compare every other block field, including media type, order and detail.
        def block(role, item):
            alias = {"user": "input_text", "assistant": "output_text"}.get(role)
            if alias and item.get("kind") == alias and type(item.get("text")) is str:
                return dict(item, kind="text")
            return item

        return [(e["kind"], e.get("summary"),
                 [block(e.get("role"), b) for b in e.get("blocks", [])])
                for e in ir["events"]]

    same_structure = _canonical(structure(original)) == _canonical(structure(readback))
    same_tools = not any(fields.values())
    status = "compared-fields-match" if same_text and same_tools and same_structure else "changed"
    return dict(projection=status, changedToolFields=fields, readbackEvents=other,
                sameRoleAndText=same_text, sameToolEvents=same_tools,
                sameEventStructure=same_structure)


def _tool_hash(rows):
    return hashlib.sha256(_canonical(rows)).hexdigest()


def _validate_values(package, source, pin):
    require(set(package) == {"schema", "target", "targetSha256", "readerSha256",
                             "projectedSha256", "valuesSha256", "values"}
            and package["schema"] == "transcript-tools/v1"
            and package["readerSha256"] in (PIN,LEGACY_PIN) and package["target"] == source
            and package["targetSha256"] == pin, "foreign tool values")
    rows = package["values"]
    require(type(rows) is list and rows and len(rows) <= 100000 and
            package["valuesSha256"] == _tool_hash(rows) and
            re.fullmatch("[0-9a-f]{64}", package["projectedSha256"]), "tool value drift")
    pending, seen = set(), set()
    for row in rows:
        require(type(row) is list and len(row) == 4, "tool row")
        kind, cid, field, _ = row
        require(type(cid) is str and cid, "call ID")
        if kind == "tool_call":
            require(cid not in seen and type(field) is str and field, "duplicate or unnamed tool")
            seen.add(cid)
            pending.add(cid)
        else:
            require(kind == "tool_result" and cid in pending and type(field) is bool,
                    "unbound tool result")
            pending.remove(cid)
    require(not pending, "missing tool result")
    return rows


def _restore_values(base, exe, out, readback, package, source, pin):
    """Overlay only typed fields, preserving event positions and target metadata."""
    rows = _validate_values(package, source, pin)
    mapped = _summary(readback)[2]
    require(package["projectedSha256"] == _tool_hash(mapped), "different projected values")
    events = [e for e in readback["events"] if e["kind"] in ("tool_call", "tool_result")]
    for event, (kind, cid, field, value) in zip(events, rows, strict=True):
        require((kind, cid) == (event["kind"], event["call_id"]), "tool identity changed")
        if kind == "tool_call":
            event.update(name=field, arguments=value)
        else:
            event.update(is_error=field, output=value)
    # Re-open the recovered IR with the actual pinned parser, not just Python.
    data = _dump(readback)
    require(len(data) <= MAX, "recovery too large")
    check = _invoke(exe, base/"recheck", "ir", "ir", data)
    verified = base/"recheck/work/events.json"
    reopened = _json(verified.read_bytes())
    require(_canonical(readback) == _canonical(reopened) and
            _canonical(rows) == _canonical(_summary(reopened)[2]), "typed readback drift")
    recovered = out/"recovered.json"
    recovered.write_bytes(data)
    require(sha(recovered) == sha(base/"recheck/work/input"), "recovery drift")
    return dict(status="verified", scope="transession/v1-tool-values", pairs=len(rows)//2,
                events=check["events"], file=recovered.name, valuesSha256=package["valuesSha256"],
                targetSha256=pin, sidecar="tool-values.json")


def _tool_roundtrip(base, exe, out, ir, readback, target):
    rows = _summary(ir)[2]
    if not rows:
        return dict(status="no-tools")
    pin = sha(out/"target.jsonl")
    package = dict(schema="transcript-tools/v1", target=target, targetSha256=pin,
                   readerSha256=reader_pin(exe), projectedSha256=_tool_hash(_summary(readback)[2]),
                   valuesSha256=_tool_hash(rows), values=rows)
    sidecar = out/"tool-values.json"
    data = _dump(package)
    require(len(data) <= MAX, "too many tool values")
    sidecar.write_bytes(data)
    persisted = transfer.read_bound(sidecar, hashlib.sha256(data).hexdigest(), MAX)
    return _restore_values(base, exe, out, readback, _json(persisted), target, pin)


def _patches(parent, patches):
    helpers = _helpers(parent, "codex")
    return [dict(record=i, changes=helpers["_parse_apply_patch_changes"](text),
                 hunks=helpers["_read_apply_patch"](text)) for i, text in patches]


def _native_archive(path, parent, cfg, dest, stage):
    """Preservation and original adapter projections, without cross-client conversion."""
    import handoff

    source, pin = cfg["source"], cfg["sha256"]
    name = "source.json" if source in ("ir", "gemini") else "source.jsonl"
    if not stage:
        return _native_projection(path, parent, cfg)[0]
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        out = Path(temp)/"archive"
        out.mkdir(mode=0o700)
        handoff._private(out, create=True, inherit=True)
        with (out/name).open("xb") as f:
            report, derived = _native_projection(path, parent, cfg, f)
        hashes = {name: pin}
        for filename, raw in derived.items():
            (out/filename).write_bytes(raw)
            hashes[filename] = hashlib.sha256(raw).hexdigest()
        require(hashes == {p.name: sha(p) for p in out.iterdir()} and not os.path.lexists(dest),
                "archive drift or occupied destination")
        out.rename(dest)
        require(hashes == {p.name: sha(p) for p in dest.iterdir()}, "archive changed")
        return dict(report, writes=True, folder=dest.name, files=hashes)


def _native_projection(path, parent, cfg, copy=None):
    source, pin = cfg["source"], cfg["sha256"]
    count, patches, data = _scan(path, pin, source, copy=copy)
    report = dict(source=source, sourceSha256=pin, target="native-archive", records=count,
                  patches=len(patches), privateOnly=True, projection="archive-only",
                  externalConversion=False, clientRecognition=None, resumed=False,
                  profileWrites=False, toolsExecuted=0, writes=False)
    derived = {}
    if source == "gemini" or patches:
        report.update(repository=AGENT, revision=REV, license="CC BY-SA 4.0", adapterSha256=PARTS[source][0])
    if source == "gemini":
        canonical, ir = _gemini(data, _helpers(parent, source))
        report.update(projection="rewound-ir", messages=len(canonical["messages"]),
                      originalEvents=_summary(ir)[0], lossyProjectionPossible=True)
        derived["projected-ir.json"] = _dump(ir)
    elif patches:
        projected = _patches(parent, patches)
        report.update(projection="inert-patches", hunks=sum(len(r["hunks"]) for r in projected))
        derived["patches.json"] = _dump(projected)
    elif source == "ir":
        report["originalEvents"] = _summary(data)[0]
    require(sum(map(len, derived.values())) <= MAX, "oversized projection")
    return report, derived


def _stage(base, path, parent, cfg, report, runtime, sidecar=None):
    exe = base/runtime.name
    exe.write_bytes(transfer.read_bound(runtime, reader_pin(runtime), 32 << 20))
    work = base/"work"
    work.mkdir()
    out = base/"archive"
    out.mkdir()
    source, target = report["source"], report["target"]
    media = Counter() if (source, target) == ("codex", "claude") else None
    with (work/"input").open("xb") as f:
        count, patches, data = _scan(path, cfg["sha256"], source, f, media)
    report.update(records=count, patches=len(patches))
    original = "source.json" if source in ("ir","gemini") else "source.jsonl"
    if source == "gemini":
        canonical, ir = _gemini(data, _helpers(parent, source))
        report["gemini"] = _invoke(exe, base/"gemini", source, "parse", _dump(canonical))
        (work/"input").rename(out/original)
        (work/"input").write_bytes(_dump(ir))
        source = "ir"
    if patches:
        projected = _patches(parent, patches)
        (out/"patches.json").write_bytes(_dump(projected))
        report["hunks"] = sum(len(r["hunks"]) for r in projected)
    import transcript_media as tm
    if media is not None:
        report["boundImages"] = tm.bind(cfg, path, work/"input", media, _media)
    report["reader"] = _invoke(exe, base, source, target)
    if media is not None:
        tm.restore(work/"input")
    if report["source"] != "gemini":
        (work/"input").rename(out/original)
    (work/"events.json").rename(out/"events.json")
    ir = _json((out/"events.json").read_bytes())
    report["originalEvents"] = _summary(ir)[0]
    if target != "ir":
        if target == "claude":
            text = (work/"target.jsonl").read_text(encoding="utf8")
            before = norm._rows(text)
            if media is not None:
                _local_refs(before)
                text = "".join(_dump(row).decode()+"\n" for row in before)
            after = norm._rehearse(norm._source(parent), text)
            changes = norm._compare(before, after)
            if media is not None:
                report["preamble"] = tm.preserve(before,changes,out,exe,_invoke)
            require(not changes["duplicateUuids"], "duplicate Claude identifiers")
            report["normalization"] = changes
            payload = b"".join(_dump(r)+b"\n" for r in after)
            report["normalizedReader"] = _invoke(exe, base/"normalized", "claude","ir",payload)
            (out/"target.jsonl").write_bytes(payload)
            (base/"normalized/work/events.json").rename(out/"readback.json")
        else:
            for name in ("target.jsonl","readback.json"):
                (work/name).rename(out/name)
        readback = _json((out/"readback.json").read_bytes())
        report.update(_projection(ir, readback))
        if media is not None:
            images = report["media"] = _compare_media(media, readback)
            if images["missing"] or images["added"] or report["normalization"]["removedLeading"]:
                report["projection"] = "changed"
        report["toolRecovery"] = _tool_roundtrip(base, exe, out, ir, readback, target)
    else:
        report["projection"] = "ir-only"
        if sidecar is not None:
            (out/"tool-values.json").write_bytes(sidecar)
            report["toolRecovery"] = _restore_values(base, exe, out, ir, _json(sidecar),
                                                     source, cfg["sha256"])
    reader = report["reader"]
    report["unsupported"] = dict(source=reader["unsupported"], target=reader["targetUnsupported"],
                                 normalized=report.get("normalizedReader", {}).get("unsupported", 0))
    require(sha(out/original) == sha(path) == cfg["sha256"], "archive drift")
    return out


def run(plan, action):
    require(action in ("transcript-archive-review","transcript-archive-stage")
            and set(plan) == {"owner","schema","journal","transcriptArchive"} and plan["schema"] == 1
            and type(plan["owner"]) is str and plan["owner"].strip(), "separate archive plan required")
    cfg = plan["transcriptArchive"]
    if type(cfg) is dict and cfg.get("source") == "cursor":
        import transcript_cursor
        return transcript_cursor.run(plan, action)
    if type(cfg) is dict and cfg.get("target") == "stream":
        import transcript_stream
        return transcript_stream.run(plan, action)
    require(type(cfg) is dict and cfg.keys()-{"target","runtime","restoreTools","localImages"} ==
            {"originalRoot","root","closed","source","file","sha256"} and cfg["closed"] is True
            and all(type(v) is str for k,v in cfg.items() if k not in ("closed","restoreTools","localImages")), "closed export required")
    source = cfg["source"]
    target = cfg.get("target", "codex" if source=="claude" else "claude")
    require(source in ("codex","claude","gemini","ir") and target in ("codex","claude","ir","native-archive")
            and target != source and re.fullmatch("[0-9a-f]{64}", cfg["sha256"]), "format or pin")
    # A previous conversion may need to finish from sealed segments alone.
    # Preserve the exact authorization digest, even for automatic routing.
    incremental = (source in ("codex","claude") and target in ("codex","claude")
                   and not cfg.keys() & {"runtime","restoreTools","localImages"})
    journal = _detached_folder(plan["journal"])
    if incremental and os.path.lexists(journal/"transcript"):
        transfer._directory(journal/"transcript")
        if os.path.lexists(journal/"transcript"/"stream.json"):
            import transcript_stream
            return transcript_stream.run(plan,action,effective=dict(cfg,target="stream",convertTo=target))
    root = _detached_folder(cfg["root"])
    parent = clean(_path(cfg["originalRoot"]))
    for a,b in ((root,journal),(parent,journal),(root,parent)):
        require(not a.is_relative_to(b) and not b.is_relative_to(a), "separate roots required")
    _owned(root, plan["owner"])
    path = root/_path(cfg["file"], True)
    if incremental:
        import transcript_stream
        transfer._directory(path.parent)
        if transfer._ordinary(path).st_size > MAX:
            return transcript_stream.run(plan,action,effective=dict(cfg,target="stream",convertTo=target))
    import transcript_media as tm
    tm.validate(cfg, path, target)
    dest = journal/"transcript"
    require(not os.path.lexists(dest), "fresh journal required")
    if target == "native-archive":
        require(not cfg.keys() & {"runtime", "restoreTools", "localImages"},
                "conversion options are not valid for a native archive")
        try:
            return _native_archive(path, parent, cfg, dest, action.endswith("-stage"))
        except (KeyError, TypeError, RecursionError, AttributeError, IndexError, OverflowError):
            raise ValueError("invalid closed transcript or projection") from None
    windows_root("The pinned transcript reader")
    runtime = _path(cfg["runtime"]) if "runtime" in cfg else RUNTIME
    require(re.fullmatch("[a-zA-Z]:", runtime.drive) and runtime.name in READERS, "local reader")
    transfer._directory(runtime.parent)
    transfer._ordinary(runtime)
    if "runtime" in cfg:
        require(list(runtime.parent.iterdir()) == [runtime], "dedicated runtime directory required")
    actual_pin = reader_pin(runtime)
    report = dict(source=source, target=target, sourceSha256=cfg["sha256"], readerSha256=actual_pin,
                  privateOnly=True, lossyProjectionPossible=True, clientRecognition=None,
                  projection="pending", unsupported=None, resumed=False,
                  toolsExecuted=0, profileWrites=False)
    try:
        sidecar = None
        if "restoreTools" in cfg:
            ref = cfg["restoreTools"]
            require(source in ("claude", "codex") and target == "ir" and type(ref) is dict
                    and set(ref) == {"file", "sha256"} and type(ref["file"]) is str
                    and re.fullmatch("[0-9a-f]{64}", ref["sha256"]), "pinned tool copy required")
            sidepath = root/_path(ref["file"], True)
            require(sidepath != path, "separate values required")
            sidecar = transfer.read_bound(sidepath, ref["sha256"], MAX)
            _validate_values(_json(sidecar), source, cfg["sha256"])
            report["toolRecovery"] = dict(status="pending")
        if action.endswith("-review"):
            count, patches, _ = _scan(path, cfg["sha256"], source)
            return dict(report, records=count, patches=len(patches), writes=False, readerPending=True)
        with tempfile.TemporaryDirectory(dir=journal) as temp:
            out = _stage(Path(temp), path, parent, cfg, report, runtime, sidecar)
            hashes = {p.name:sha(p) for p in out.iterdir()}
            require(not os.path.lexists(dest), "occupied archive")
            out.rename(dest)
            require(hashes == {p.name:sha(p) for p in dest.iterdir()}, "archive changed")
            return dict(report, writes=True, folder="transcript", files=hashes)
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError, IndexError,
            subprocess.TimeoutExpired, OverflowError):
        raise ValueError("invalid or unsupported transcript, source or projection") from None
