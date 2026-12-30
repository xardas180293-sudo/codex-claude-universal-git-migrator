"""Rebuild only a selected, detached Claude v1 index. No hub, login, signing or live update."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

import claude_chain
import doctor
import handoff
import export_review
from google_packages import NODE, NODE_PIN
from native import require, sha
import portable_layout
import transcript_tools
import transfer


_NAME = "sessions-index.json"
_READER = r"""
import {readFileSync} from "node:fs";
import {pathToFileURL} from "node:url";
const input=JSON.parse(readFileSync(0,'utf8'));
const api=await import(pathToFileURL(input.jsonl));
const platform=await import(pathToFileURL(input.platform));
const data=input.files.map(path=>[api.countJsonlLines(path),api.readLastEntryUuid(path)]);
process.stdout.write(JSON.stringify([platform.encodeProjectPath(input.project),data]));
"""


def _audit(paths, project):
    package, proof = transcript_tools._installed("project-path", portable_layout.RUNTIME / "transcript28")
    require(sha(NODE) == NODE_PIN, "Node runtime drift")
    msg = dict(jsonl=str(package/"dist/jsonl.js"), platform=str(package/"dist/platform.js"),
               files=list(map(str, paths)), project=project)
    args = [NODE, "--permission", "--no-warnings", "--input-type=module"]
    require(all(not re.search(r"[,?*]", str(p)) for p in (package, *paths)), "ambiguous reader path")
    args.extend("--allow-fs-read=" + str(p) for p in (package, *paths))
    require(len(subprocess.list2cmdline(args)) <= 28000, "reduce selected path count")
    proc = subprocess.run([*args, "-e", _READER], cwd=NODE.parent, input=json.dumps(msg).encode(),
                          env={k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ},
                          capture_output=True, timeout=45)
    require(proc.returncode == 0, "bound Claude original could not verify the selected exports")
    encoded, hits = json.loads(proc.stdout)
    return dict(revision=proof["revision"], nodeSha256=NODE_PIN,
                encodedProjectSha256=hashlib.sha256(encoded.encode()).hexdigest()), hits


def _load(stack, root, ref, index=False):
    require(type(ref) is dict and ref.keys() == {"file", "sha256"} and
            type(ref["file"]) is str and type(ref["sha256"]) is str, "bind the export name and digest")
    name = ref["file"]
    if index:
        require(name == _NAME, "expected the v1 project index")
    else:
        require(re.fullmatch(r"[a-f0-9-]{36}\.jsonl", name) and str(uuid.UUID(name[:-6])) == name[:-6],
                "expected a canonical session file")
    path = root / name
    st = transfer._ordinary(path)
    require(transfer._owned(path) and st.st_size <= 16 << 20 and st.st_mtime_ns >= 0,
            "unowned or oversized export")
    stack.enter_context(doctor._hold(path))
    with path.open("rb") as stream:
        require(os.path.samestat(st, os.fstat(stream.fileno())), "replaced file")
        data = stream.read(st.st_size + 1)
    require(len(data) == st.st_size and hashlib.sha256(data).hexdigest() == ref["sha256"],
            "changed Claude export")
    return path, st, data


def _records(data, sid, project, index=None):
    rows = []
    physical = 0
    for line in data.split(b"\n"):
        if not line.strip():
            continue
        physical += 1
        require(physical <= 100000 and len(line) <= 4 << 20, "oversized session")
        row = export_review._json(line.decode("utf8"))
        require(type(row) is dict and row.get("sessionId", sid) == sid, "foreign session")
        if "cwd" in row:
            require(claude_chain._path_key(row["cwd"]) == claude_chain._path_key(project), "foreign project")
        if "uuid" not in row and row.get("type") in (
                "file-history-snapshot", "queue-operation", "last-prompt", "summary",
                "custom-title", "agent-name", "agent-color"):
            continue
        require(claude_chain._valid(row) and len(row["uuid"]) <= 128, "unsupported Claude record")
        rows.append(row)
    require(rows, "no conversation entries")
    if index is None and all(r.get("isSidechain") for r in rows):
        return None, [physical, rows[-1]["uuid"]]
    if index is not None:
        readback = export_review.reconcile(rows, index, project)
        require(readback["status"] == "ok" and readback["index_proposal"] is None,
                "imported conversation disagrees with index")
        return None, [physical, rows[-1]["uuid"]]
    result = claude_chain.reconcile(rows, {"entries": []}, project)
    require(result["status"] == "ok" and result["index_proposal"], "ambiguous or empty main transcript")
    return (result["index_proposal"]["messageCount"], len(result["pairs"])), [physical, rows[-1]["uuid"]]


def _counts(old, entries, excluded):
    # Compare only the rebuilt fields, strictly distinguishing booleans from integers.
    by_id = {}
    for item in old:
        if type(item) is dict and isinstance(item.get("sessionId"), str):
            by_id.setdefault(item["sessionId"], []).append(item)
    missing = stale = unchanged = 0
    for current in entries:
        found = by_id.get(current["sessionId"], [])
        if not found:
            missing += 1
        elif any(item.keys() == current.keys() and all(
                type(item[k]) is type(v) and item[k] == v for k,v in current.items()) for item in found):
            unchanged += 1
        else:
            stale += 1
    return dict(missing=missing, stale=stale, unchanged=unchanged,
                removed=len(old)-stale-unchanged, excluded=excluded)


def _source_index(prior, project, specs, root):
    key = claude_chain._path_key
    require(key(prior.get("originalPath", project)) == key(project), "foreign original project")
    selected = {ref["file"][:-6] for ref in specs}
    import uuid
    canonical = {uuid.UUID(sid):sid for sid in selected}
    require(len(canonical)==len(selected), "duplicate selected UUID")
    seen = set()
    for entry in prior["entries"]:
        require(type(entry) is dict and type(entry.get("sessionId")) is str, "invalid index entry")
        sid = entry["sessionId"]
        if sid not in selected:
            try:
                alias=uuid.UUID(sid.strip())
            except ValueError:
                continue
            require(alias not in canonical, "ambiguous session identity")
            continue
        require(sid not in seen and key(entry.get("projectPath", project)) == key(project),
                "duplicate or foreign index binding")
        seen.add(sid)
        # Compare as metadata only. Never open a path supplied by the prior index.
        if "fullPath" in entry:
            require(key(entry["fullPath"]) == key(str(root / (sid + ".jsonl"))),
                    "index references a different source copy")


def _write(path, raw, stamp=None):
    with path.open("xb") as stream:
        if os.name != "nt":
            os.chmod(path, 0o600)
        handoff._private(path, create=True)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if stamp is not None:
        os.utime(path, ns=(stamp, stamp))


def _reopen(stage, project, digest, manifest):
    """Use only the new v1 index and its own files. No fallback to source paths."""
    transfer._directory(stage)
    handoff._private(stage)
    require({p.name for p in stage.iterdir()} == {_NAME, *(sid + ".jsonl" for sid in manifest)},
            "unexpected project members")
    with ExitStack() as held:
        index, _, data = _load(held, stage, dict(file=_NAME, sha256=digest), True)
        handoff._private(index)
        parsed = export_review._json(data.decode("utf8"))
        entries = parsed["entries"]
        require(parsed["originalPath"] == project and parsed["version"] == 1
                and [e["sessionId"] for e in entries] == sorted(manifest), "foreign index")
        files, heads = [], []
        for entry in entries:
            sid = entry["sessionId"]
            name = sid + ".jsonl"
            require(entry["projectPath"] == project and entry["fullPath"] == str(stage/name),
                    "index escaped the detached set")
            pin, expected = manifest[sid]
            path, st, raw = _load(held, stage, dict(file=name, sha256=pin))
            handoff._private(path)
            require(st.st_mtime_ns // 1000000 == entry["fileMtime"], "timestamp drift")
            _, head = _records(raw, sid, project, parsed)
            require(head == expected, "changed imported head")
            files.append(path)
            heads.append(head)
        proof, observed = _audit(files, project)
        require(observed == heads, "native copy readback mismatch")
        return proof


def run(plan, action):
    require(action in ("claude-index-review", "claude-index-stage"), "unknown index action")
    cfg = plan["claudeReindex"]
    required = {"closed", "project", "root", "transcripts"}
    require(type(cfg) is dict and required <= cfg.keys() <= required | {"index", "digest", "portable"} and
            cfg["closed"] is True, "select closed Claude copies")
    portable = cfg.get("portable", False)
    require(type(portable) is bool, "portable must be boolean")
    journal = transfer._path(plan["journal"])
    transfer._directory(journal)
    root = export_review._root(cfg["root"], journal)
    require(not any(a.is_relative_to(b) or b.is_relative_to(a)
                    for a in (journal, root) for b in portable_layout.profiles()), "detached copies only")
    project = cfg["project"]
    require(claude_chain._path_key(project) and len(project) <= 2048 and project.isprintable()
            and not project.startswith(("//", "\\\\")), "absolute original project required")
    specs = cfg["transcripts"]
    require(type(specs) is list and 1 <= len(specs) <= 64, "select one to 64 transcripts")
    stage = journal / "claude-index"
    require(not os.path.lexists(stage), "retain existing index and use a fresh journal")
    with ExitStack() as held:
        old, selected, captures, seen = [], [], [], set()
        total = pairs = 0
        if "index" in cfg:
            file, st, raw = _load(held, root, cfg["index"], True)
            prior = export_review._json(raw.decode("utf-8-sig"))
            require(type(prior) is dict and type(prior.get("version")) is int and prior["version"] == 1
                    and type(prior.get("entries")) is list and len(prior["entries"]) <= 10000,
                    "expected a Claude v1 index")
            old = prior["entries"]
            selected.append((file, st, cfg["index"]["sha256"]))
        expected, manifest = [], {}
        for ref in specs:
            path, st, data = _load(held, root, ref)
            total += len(data)
            require(path not in seen and total <= 64 << 20, "duplicate or oversized selection")
            seen.add(path)
            selected.append((path, st, ref["sha256"]))
            result, head = _records(data, path.stem, project)
            expected.append(head)
            if result is not None:
                count, visible = result
                pairs += visible
                target = stage / path.name if portable else path
                manifest[path.stem] = (ref["sha256"], head)
                captures.append(dict(sessionId=path.stem, fullPath=str(target), projectPath=project,
                                     fileMtime=st.st_mtime_ns // 1000000, messageCount=count, isSidechain=False))
        require(captures, "no main sessions selected")
        proof, observed = _audit([path for path, _, _ in selected if path.suffix == ".jsonl"], project)
        require(observed == expected, "native record count or session head mismatch")
        entries = sorted(captures, key=lambda row: row["sessionId"])
        index = dict(version=1, entries=entries)
        if portable:
            if "index" in cfg:
                _source_index(prior, project, specs, root)
            index["originalPath"] = project
        body = transfer._json(index)
        digest = hashlib.sha256(body).hexdigest()
        require("digest" not in cfg or cfg["digest"] == digest, "changed index proposal")
        for path, st, pin in selected:
            current = transfer._ordinary(path)
            require(os.path.samestat(st, current) and st.st_mtime_ns == current.st_mtime_ns
                    and sha(path) == pin, "changed Claude export")
        report = dict(digest=digest, counts=_counts(old, entries, len(specs)-len(entries)),
                      entries=len(entries), visiblePairs=pairs, original=proof, writes=False,
                      liveChanged=False, hubReindex=False, scope="selected-project-copies")
        if portable:
            report.update(portable=True, copied=0, scope="detached-project-set")
        if action == "claude-index-review":
            return report
        require(cfg.get("digest") == digest, "review and bind the index digest")
        stage.mkdir(mode=0o700)
        transfer._directory(stage)
        output = stage / _NAME
        if portable:
            handoff._private(stage, create=True)
            for path, st, pin in selected:
                if path.suffix == ".jsonl" and path.stem in manifest:
                    _write(stage / path.name, transfer.read_bound(path, pin, 16 << 20), st.st_mtime_ns)
            _write(output, body)
            copy_proof = _reopen(stage, project, digest, manifest)
            require(copy_proof == proof, "reader changed during import")
            return dict(report, writes=True, verified=True, artifact="claude-index/" + _NAME,
                        copied=len(entries), detachedReader=copy_proof)
        with output.open("xb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        transfer._ordinary(output)
        require(output.read_bytes() == body, "index readback failed")
        return dict(report, writes=True, verified=True, artifact="claude-index/" + _NAME)
