"""Aggregate-only offline readers. Never return worker text, user queries or filenames."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from native import require
import original_matrix
import portable_layout as layout
import formats
import repair
import runtime_backup
import transfer

import codec_family
import txcript_chat

SOURCES = {**dict.fromkeys(codec_family.OPERATIONS, codec_family.PACKAGE),
           "cozempic-recap": "Ruya-AI/cozempic", "session-inspect": "xhluca/session-migrate",
           "rulesync-doctor": "dyoshikawa/rulesync"}
ROOT = runtime_backup.ROOT
RECAP = """
import sys,json,re,hashlib
sys.path.insert(0,sys.argv[1])
from cozempic.recap import generate_recap
rows=[(n,json.loads(line),len(line)) for n,line in enumerate(sys.stdin.buffer) if line.strip()]
result=generate_recap(rows)
summary=re.search(r'  ([0-9]+) exchanges [|] ([0-9]+) topics',result)
if result and not summary:raise ValueError('recap format')
turns,topics=map(int,summary.groups()) if summary else (0,0)
print(json.dumps(dict(exchanges=turns,topics=topics,characters=len(result),
                      recapSha256=hashlib.sha256(result.encode()).hexdigest())))
"""
INSPECT = """
import sys,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from session_migrate.inspection import inspect_session
from session_migrate.model import AgentFormat
res=inspect_session(Path(sys.stdin.buffer.read().decode()),source_format=AgentFormat(sys.argv[2]))
print(json.dumps(dict(records=res.records,toolCalls=res.tool_calls,toolResults=res.tool_results,
                      sha256=res.sha256)))
"""


_input = transfer.read_bound


def _unique(items):
    result = dict(items)
    require(len(items) == len(result), "duplicate keys")
    return result


def _format(raw):
    lines = raw.decode("utf8").removesuffix("\n").split("\n")
    require(len(lines) <= 4096, "records")
    rows = [json.loads(line, object_pairs_hook=_unique) for line in lines if line.strip()]
    require(rows and all(type(r) is dict and isinstance(r.get("type"), str) for r in rows), "records")
    if rows[0]["type"] == "session_meta":
        require(isinstance(rows[0].get("payload"), dict) and rows[0]["payload"].get("id"), "Codex ID")
        return "codex"
    require(any(r["type"] in ("user", "assistant") and isinstance(r.get("message"), dict)
                and r.get("sessionId") for r in rows), "Claude records")
    return "claude"


def _worker(args, data, cwd, *, doctor=False):
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR")}
    env.update({k: str(cwd / ".no-profile") for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")})
    env.update(CI="1", NO_COLOR="1", DISABLE_TELEMETRY="1", NO_UPDATE_NOTIFIER="1",
               HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1")
    proc = subprocess.run(args, cwd=cwd, input=data, capture_output=True, timeout=30, env=env)
    require(proc.returncode == 0 or doctor and proc.returncode == 1, "worker")
    response = json.loads(proc.stderr if proc.returncode else proc.stdout)
    if doctor:
        if proc.returncode:
            require(response["error"]["code"] == "DOCTOR_FAILED", "doctor failure")
        info = response["error"]["details"] if proc.returncode else response["data"]
        result = {k: info["summary"][k] for k in ("errors", "warnings", "infos")}
        require(response["command"] == "doctor" and response["version"] == "56.0.1"
                and all(type(n) is int and n >= 0 for n in result.values()), "diagnostic counts")
        return dict(result, valid=proc.returncode == 0)
    return response


def _doctor(node, path, raw):
    cfg = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
    require(type(cfg) is dict and set(cfg) <= {"targets", "features", "delete", "verbose"}, "settings")
    for value in cfg.values():
        values = value if type(value) is list else [value]
        require(len(values) <= 32 and all(type(v) in (bool, int) or
                type(v) is str and re.fullmatch(r"[a-z0-9-]{1,48}", v) for v in values), "settings")
    root = ROOT / "config28/4/runtime"
    require(not re.search(r"[,?*\[\]]", str(root)), "ambiguous Node permissions")
    return _worker([node, "--permission", "--allow-fs-read=" + str(root),
                    "--allow-fs-read=" + str(path), root / "node_modules/rulesync/dist/cli/index.js",
                    "doctor", "--json", "--strict", "--config", path.name], b"", path.parent, doctor=True)


def _source(cfg, doctor=False, simple=False):
    require(re.fullmatch("[0-9a-f]{64}", cfg["sha256"]), "digest")
    path = transfer._path(cfg["path"])
    require(path.suffix.lower() == (".json" if doctor or simple else ".jsonl")
            and not path.is_relative_to(ROOT)
            and not any(path.is_relative_to(Path(os.environ[k])) for k in
                        ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME") if os.environ.get(k))
            and not (doctor and re.search(r"[,?*\[\]]", str(path)))
            and not {p.casefold() for p in path.parts} & {".codex", ".claude", ".gemini", ".git",
                ".agents", ".antigravity", ".rulesync", ".config", "windowsapps"}, "export only")
    maximum = 16384 if doctor else 1048576
    raw = _input(path, cfg["sha256"], maximum)
    return path, raw, maximum


def _codec(cfg, node, runtime):
    op = cfg["operation"]
    fields = {"operation"}
    chat = op == "txcript-harness" and "harness" in cfg
    if chat:
        require(cfg["harness"] == txcript_chat.HARNESS, "unknown harness")
        fields.add("harness")
    if op == "txcript-release":
        if "originalRoot" in cfg:
            fields.add("originalRoot")
            if "version" in cfg:
                fields.add("version")
        items = []
    elif op == "txcript-index":
        fields.add("documents")
        items = cfg["documents"]
        require(type(items) is list and 1 <= len(items) <= 16 and
                all(type(item) is dict and set(item) == {"path", "sha256"} for item in items),
                "index exports")
    else:
        fields.update(("path", "sha256"))
        items = [cfg]
    if op in ("txcript-search", "txcript-index"):
        fields.add("pattern")
        if "filters" in cfg:
            fields.add("filters")
    if op in ("txcript-corpus", "txcript-harness") and "targets" in cfg:
        fields.add("targets")
    require(set(cfg) == fields, "codec fields")
    docs, pins = [], []
    total = 0
    for item in items:
        simple = op == "txcript-harness"
        path, raw, maximum = _source(item, simple=simple)
        total += len(raw)
        require(total <= 4194304, "combined size")
        fmt = "simple" if simple else _format(raw)
        doc = dict(raw=raw.decode("utf8"), format="claude_code" if fmt == "claude" else fmt)
        if chat:
            doc = txcript_chat.project(raw, _unique)
            fmt = txcript_chat.HARNESS
        elif simple:
            doc["expected"] = codec_family.simple(raw, _unique)
        elif op != "txcript-search":
            import session_index
            scan = session_index._transcript(raw, path, {"format": fmt})
            require(scan.messages and not scan.codes, "intact visible dialogue required")
            if op == "txcript-corpus":
                doc["expected"] = [[m["role"], m["text"]] for m in scan.messages]
        docs.append(doc)
        pins.append((path, item["sha256"], maximum))
    counts = codec_family.invoke(_worker, node, ROOT / "node_modules/txcript", cfg, docs)
    if op == "txcript-release" and "originalRoot" in cfg:
        import txcript_release
        counts["verification"] = txcript_release.verify(cfg, counts["version"])
    for pin in pins:
        _input(*pin)
    result = dict(operation=op, runtimeSha256=runtime, counts=counts)
    if op == "txcript-index":
        result["inputSha256s"] = [pin[1] for pin in pins]
    elif pins:
        result.update(inputSha256=cfg["sha256"], format=fmt)
    return result


def _read(cfg, bindings=None):
    require(type(cfg) is dict, "reader plan")
    op = cfg["operation"]
    name = SOURCES[op]
    if bindings is None:
        row = original_matrix._catalogue()["sources"][name]
        bindings = original_matrix._installed(ROOT, {name: row})
    runtime = bindings[name]
    doctor = op == "rulesync-doctor"
    if doctor or op in codec_family.OPERATIONS:
        node = repair._launcher("node", {})
        require(node, "pinned Node required")
        if not doctor:
            return _codec(cfg, node, runtime)
    require(set(cfg) == {"operation", "path", "sha256"}, "reader fields")
    path, raw, maximum = _source(cfg, doctor)
    fmt = "settings" if doctor else _format(raw)
    if doctor:
        result = _doctor(node, path, raw)
    elif op == "cozempic-recap":
        require(fmt == "claude", "requires Claude records")
        root = ROOT / "recovery28/Ruya-AI--cozempic/src"
        result = _worker([sys.executable, "-I", "-B", "-c", RECAP, root], raw, root)
    else:
        root = ROOT / "session-migrate"
        # A digest over selected files alone cannot exclude extra importable
        # bytecode or extension modules alongside the verified Python sources.
        if layout.STANDALONE:
            tree = formats._tree(root / "session_migrate")
            require(formats._digest({"session_migrate/" + k: v for k,v in tree.items()}) ==
                    formats.PACKAGE, "unexpected session-migrate package entries")
        result = _worker([sys.executable, "-I", "-B", "-S", "-c", INSPECT, root, fmt], str(path).encode(), root)
        require(result.pop("sha256") == cfg["sha256"], "inspection drift")
    _input(path, cfg["sha256"], maximum)
    return dict(operation=op, runtimeSha256=runtime, inputSha256=cfg["sha256"], format=fmt, counts=result)


def run(plan, action):
    require(action == "original-read", "reader action")
    try:
        spec = plan["originalRead"]
        if type(spec) is dict and set(spec) == {"batch"}:
            batch = spec["batch"]
            require(type(batch) is list and 1 <= len(batch) <= 64, "batch limit")
            sources = original_matrix._catalogue()["sources"]
            require(all(type(item) is dict and item["operation"] not in
                        ("txcript-index", "txcript-release") for item in batch), "single-file batch")
            selected = {SOURCES[item["operation"]] for item in batch}
            bindings = original_matrix._installed(ROOT, {k:sources[k] for k in selected})
            results = [_read(item, bindings) for item in batch]
            for item in batch:
                _input(transfer._path(item["path"]), item["sha256"], 1048576)
            return dict(results=results, count=len(results), sources=len(bindings))
        return _read(spec)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, OverflowError, AttributeError,
            subprocess.SubprocessError, RecursionError):
        # Coordinator diagnostics must never include a filename, document or search term.
        raise ValueError("unverified reader, selected input or runtime") from None
