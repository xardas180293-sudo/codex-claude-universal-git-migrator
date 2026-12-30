"""Round-trip one closed export via several native session-migrate codecs.

formatReview = {root,file,sha256,closed:true,source,targets}. Only aggregate
comparisons leave the isolated worker. Images are compared as MIME + decoded
bytes, independently of their event positions. Remote references are never read.
"""
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

import formats
from native import windows_root, require
from original_read import _input, _unique
from resources import _direct, _owned, _path

_SOURCES = {"claude", "codex", "pi"}
_TARGETS = _SOURCES | {"opencode", "kilo", "muse", "qwen"}
_LIMIT = 1048576


def _evidence(session):
    from session_migrate.formats.common import portable_data_image
    images, associations, tools = [], [], []
    counts = dict(inlineImages=0, resultImages=0, unresolvedImages=0, documents=0, opaqueResultBlocks=0)

    def image(value, binding):
        parsed = portable_data_image(value)
        if parsed:
            try:
                raw = base64.b64decode(parsed[1], validate=True)
            except (binascii.Error, ValueError):
                raw = None
            if raw:
                images.append((parsed[0], hashlib.sha256(raw).digest()))
                associations.append(binding)
                counts["inlineImages"] += 1
                return
        counts["unresolvedImages"] += 1

    for index, event in enumerate(session.events):
        payload, kind = event.payload, event.kind.value
        if kind == "context" and payload.get("block_type") == "image":
            image(payload.get("image_url"), (index, event.role, None, None))
        elif kind == "context" and payload.get("block_type") == "document":
            counts["documents"] += 1
        elif kind == "tool_call":
            tools.append((kind, event.tool_call_id, event.tool_name,
                          json.dumps(payload.get("input"), sort_keys=True, ensure_ascii=True)))
        elif kind == "tool_result":
            tools.append((kind, event.tool_call_id, event.text, payload.get("is_error")))
            for pos, block in enumerate(payload.get("content_blocks") or []):
                if block.get("type") == "image":
                    counts["resultImages"] += 1
                    image(block.get("image_url") or block.get("url"),
                          (index, event.role, event.tool_call_id, pos))
                elif block.get("type") == "opaque":
                    counts["opaqueResultBlocks"] += 1
    return dict(counts=counts, images=images, associations=associations, tools=tools,
                order=[(e.kind.value,e.role,e.tool_call_id,e.payload.get("block_type")) for e in session.events],
                messages=formats._messages(session))


def _comparison(source, projected):
    def compare(field):
        a, b = source[field], projected[field]
        return a == b if a or b else None

    return dict(counts=projected["counts"], eventOrderEqual=compare("order"), dialogueEqual=compare("messages"),
                toolFieldsEqual=compare("tools"), decodedImagesEqual=compare("images"),
                imagePositionsEqual=compare("associations"))


def _round(c, session, target, folder):
    folder.mkdir(mode=0o700)
    dest = c.TargetFormat(target)
    artifact = c.convert_session(session, c.ConversionOptions(
        dest, cwd=folder, target_cli_version=c._pinned_target_version(dest), session_id=str(uuid.uuid4())))
    # Single-file native exports only. Never invoke an installed client or resolve its home.
    output = folder / ("export.json" if target in {"opencode", "kilo"} else "session.jsonl")
    require(len(artifact.native_bytes) <= 16 * _LIMIT, "oversize projection")
    with output.open("xb") as stream:
        stream.write(artifact.native_bytes)
    parsed = c.load_session(output, c.AgentFormat(target))
    require(parsed.session_id == artifact.session_id and formats.sha(output) == artifact.target_sha256,
            "native identity or bytes changed")
    return parsed, dict(dropped=sum(artifact.dropped.values()), warnings=len(artifact.warnings))


def _worker():
    require(sys.flags.isolated and sys.flags.no_site, "isolated process required")
    request = json.load(sys.stdin)
    folder = Path.cwd()
    c = formats._library(Path(request["install"]))
    path = folder / "source.jsonl"
    require(formats.sha(path) == request["sha256"], "copy drift")
    original = c.load_session(path, c.AgentFormat(request["source"]))
    expected = _evidence(original)
    require(expected["messages"] and original.session_id, "missing dialogue or identity")
    results = []
    for target in request["targets"]:
        try:
            peer, outbound = _round(c, original, target, folder / target)
            returned, inbound = _round(c, peer, request["source"], folder / (target + "-return"))
            outbound.update(_comparison(expected, _evidence(peer)))
            inbound.update(_comparison(expected, _evidence(returned)))
            results.append(dict(target=target, completed=True, outbound=outbound, returned=inbound))
        except (ValueError, RuntimeError, OSError, TypeError, KeyError, c.SessionMigrateError):
            results.append(dict(target=target, completed=False))
    require(any(r["completed"] for r in results), "no readable round trip")
    print(json.dumps(dict(sourceCounts=expected["counts"], routes=results)))


def _check_input(raw, source):
    rows = [json.loads(line, object_pairs_hook=_unique, parse_constant=lambda _: require(False, "number"))
            for line in raw.decode("utf8").split("\n") if line.strip()]
    require(0 < len(rows) <= 4096 and all(isinstance(r, dict) for r in rows), "records")
    if source == "claude":
        for row in rows:
            require(not row.get("isSidechain"), "main conversation only")
            if row.get("type") in ("user","assistant"):
                require(row.get("sessionId") and isinstance(row.get("message"),dict)
                        and row["message"].get("role") == row["type"], "unbound message")
        ids = {r["sessionId"] for r in rows if "sessionId" in r}
        require(len(ids) == 1 and all(isinstance(k, str) and k.strip() for k in ids)
                and not any(r.get("type") in ("session_meta", "response_item", "event_msg", "session")
                            for r in rows), "single Claude session required")
    else:
        header = "session_meta" if source == "codex" else "session"
        require(rows[0].get("type") == header and not any(
            r.get("type") in ("session", "session_meta", "user", "assistant") for r in rows[1:]),
            "single session required")
        if source == "codex":
            require(isinstance(rows[0].get("payload"), dict) and
                    rows[0]["payload"].get("history_base") is None and
                    rows[0]["payload"].get("history_mode","legacy") == "legacy", "inherited rollout")
        meta = rows[0]["payload"] if source == "codex" else rows[0]
        require(isinstance(meta.get("id"),str) and meta["id"].strip()
                and not meta.get("parentSession"), "session identity required")


def _worker_env(folder):
    env = {k: str(folder) for k in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")}
    if os.name == "nt":
        env["SystemRoot"] = windows_root("Format review worker")
    return env


def run(plan, action):
    require(action == "format-review", "read-only review required")
    cfg = plan.get("formatReview")
    require(isinstance(cfg, dict) and set(cfg) == {"root", "file", "sha256", "closed", "source", "targets"}
            and cfg["closed"] is True and all(isinstance(cfg[k], str) for k in ("root", "file", "sha256", "source"))
            and re.fullmatch("[0-9a-f]{64}", cfg["sha256"]) and cfg["source"] in _SOURCES
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,112}\.jsonl", cfg["file"]),
            "explicit closed export required")
    targets = cfg["targets"]
    require(isinstance(targets, list) and 1 <= len(targets) < len(_TARGETS)
            and all(isinstance(t, str) and t in _TARGETS and t != cfg["source"] for t in targets)
            and len(targets) == len(set(targets)), "distinct supported targets required")
    root = _path(cfg["root"])
    require(not {p.casefold() for p in root.parts} & {".codex", ".claude", ".gemini", ".git",
            ".agents", ".antigravity", ".config", ".pi", ".omp", "windowsapps"}
            and not any(root.is_relative_to(Path(os.environ[k]).resolve()) for k in
                        ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "PI_CODING_AGENT_DIR")
                        if os.environ.get(k)), "offline export only")
    _owned(_direct(root, True), plan["owner"])
    path = root / _path(cfg["file"], True)
    raw = _input(path, cfg["sha256"], _LIMIT)
    try:
        _check_input(raw, cfg["source"])
    except (ValueError, RecursionError, TypeError):
        raise ValueError("invalid or mixed format export") from None
    with tempfile.TemporaryDirectory(prefix="megahub-formats-") as tmp:
        folder = _direct(Path(tmp).resolve(), True)
        from handoff import _private
        _private(folder, create=True, inherit=True)
        with (folder / "source.jsonl").open("xb") as stream:
            stream.write(raw)
        env = _worker_env(folder)
        request = {k: cfg[k] for k in ("source", "sha256", "targets")}
        request["install"] = str(formats.INSTALL)
        entry = "import sys; sys.path.insert(0,sys.argv[1]); import format_review; format_review._worker()"
        try:
            worker = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", entry,
                                     str(Path(__file__).resolve().parent)], cwd=folder, env=env,
                                    input=json.dumps(request).encode(), capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            raise ValueError("format review timed out") from None
        require(worker.returncode == 0, "offline format review failed")
        result = json.loads(worker.stdout)
    require(_input(path, cfg["sha256"], _LIMIT) == raw, "export changed")
    return dict(result, source=cfg["source"], sourceSha256=cfg["sha256"], commit=formats.COMMIT,
                nativeResume=False, transferred=False)
