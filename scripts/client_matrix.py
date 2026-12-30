"""Detached, pinned session transfers. The coordinator owns locking and confirmation."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import client_semantics
import formats
import sessions
import transfer
from continuity import safe_relative
from native import require, sha

STAGE = "matrix-transfer"
RECEIPT = "matrix-receipt.json"
COMPANIONS = {"attachment", "branch", "workspace", "plan", "subagent", "rules", "tools"}
GEMINI = "gemini"


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def _profiles(c=None):
    homes = set()
    if c is not None:
        homes.update(c.default_target_home(f) for f in c.TargetFormat if f.value not in {"opencode", "kilo"})
    homes.update(Path.home() / s for s in (".codex", ".claude", ".gemini", ".antigravity",
                                         ".cursor", ".config/Cursor", "Library/Application Support/Cursor",
                                         ".local/share/opencode", ".local/share/kilo"))
    homes.update(Path(os.environ[k]).resolve() for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME",
                                                        "AGY_DATA_DIR") if os.environ.get(k))
    for k in ("APPDATA", "LOCALAPPDATA"):
        if os.environ.get(k):
            homes.update(Path(os.environ[k]) / s for s in ("Antigravity", "Claude", "Codex", "Cursor"))
    if os.environ.get("XDG_CONFIG_HOME"):
        homes.add(Path(os.environ["XDG_CONFIG_HOME"])/"Cursor")
    return homes


def _detached(raw, homes):
    p = transfer._path(raw)
    require(not any(p.is_relative_to(h) or h.is_relative_to(p) for h in homes), "use detached copies")
    return p


def _verify(journal, owner, pin, plan_hash=None):
    """Cold verification. No source, working tree or client is needed."""
    transfer._directory(journal)
    receipt = journal / RECEIPT
    transfer._ordinary(receipt)
    require(sha(receipt) == pin, "matrix receipt changed")
    record = sessions.read(receipt)
    require(record["schema"] == 1 and record["owner"] == owner and
            (plan_hash is None or record["plan"] == plan_hash), "foreign matrix receipt")
    require(formats._tree(journal / STAGE) == record["files"], "matrix output changed")
    return record


def _review(plan):
    conf = plan["clientMatrix"]
    require(isinstance(conf, dict) and set(conf) <= {
        "source", "sourceId", "sourceProject", "sha256", "cwd", "route", "companions", "previous", "appendOrigin",
        "mapTools", "toolMapRuntime", "requireContinuity"
    } and "matrixPin" not in plan, "unknown matrix option or stale receipt")
    c = formats._library(formats.INSTALL)
    route = conf["route"]
    known = ({f.value for f in c.AgentFormat} & {f.value for f in c.TargetFormat}) | {GEMINI}
    require(isinstance(route, list) and len(route) >= 2 and
            all(isinstance(s, str) and s in known for s in route), "unsupported client or route length")
    require("hermes" not in route[1:-1], "Hermes is a terminal import bundle only")
    require(route[0] not in formats.SHARED or
            isinstance(conf.get("sourceId"), str) and conf["sourceId"].strip(), "select the database session")
    homes = _profiles(c)
    journal, source, cwd = (_detached(p, homes) for p in (plan["journal"], conf["source"], conf["cwd"]))
    transfer._directory(journal)
    transfer._directory(cwd)
    require(not any(path.is_relative_to(journal) or journal.is_relative_to(path)
                    for path in (source, cwd)), "use an isolated journal")
    require(not any(os.path.lexists(journal / name) for name in (STAGE, RECEIPT, "matrix-rollback")),
            "occupied matrix journal")
    fmt = route[0]
    digest = formats._fingerprint(source, fmt)
    require(conf.get("sha256", digest) == digest, "source changed")
    if fmt == GEMINI:
        require(source.suffix.lower() in (".json", ".jsonl") and source.stat().st_size <= 64 * 1024**2,
                "select a Gemini snapshot or journal up to 64 MiB")
        from extra_readers import _source
        options = dict(conf, sourceFormat=GEMINI, targetFormat="omp")
        if "sourceId" in conf:
            options["sessionId"] = conf["sourceId"]
        _source(dict(journal=str(journal), readers=options))
    companions = conf.get("companions", [])
    require(isinstance(companions, list), "list the individual companion files")
    seen = set()
    for item in companions:
        require(set(item) == {"kind", "path", "sha256"} and item["kind"] in COMPANIONS,
                "unknown companion option")
        path = _detached(item["path"], homes)
        safe_relative(path.name)
        require(not path.is_relative_to(journal) and path not in seen and path != source, "overlapping input")
        transfer._directory(path.parent)
        transfer._ordinary(path)
        require(sha(path) == item["sha256"], "companion changed")
        seen.add(path)
    append = conf.get("appendOrigin", False)
    require(type(append) is bool and (not append or ("previous" in conf and
            route[-1] in {"claude", "codex"} and route[-1] not in route[:-1])),
            "append needs a previous journal and a unique final JSONL origin")
    if "previous" in conf:
        old = conf["previous"]
        require(set(old) == {"journal", "matrixPin"}, "bind the previous receipt")
        folder = _detached(old["journal"], homes)
        require(not journal.is_relative_to(folder) and not folder.is_relative_to(journal),
                "separate transfer journals required")
        previous = _verify(folder, plan["owner"], old["matrixPin"])
        require(previous["result"]["route"][-1] == fmt, "wrong continuation client")
        if append:
            first = previous["result"]["hops"][0]
            ledger = sessions.read(folder / STAGE / "ledger.json")
            require(ledger["originFormat"] == route[-1] and first["generation"] == len(ledger["inputs"])
                    and Path(ledger["inputs"][0]["cwd"]) == cwd, "wrong origin or workspace")
    return dict(route=route, appendOrigin=append, sourceSha256=digest, sourceBound="sha256" in conf,
                toolMapping=client_semantics.review(conf), requireContinuity=conf.get("requireContinuity", False),
                versions={f: ("recording-jsonl" if f == GEMINI else c._pinned_target_version(c.TargetFormat(f)))
                          for f in sorted(set(route[1:]))},
                package=formats.PACKAGE, companions=len(seen), nativeResume=False, clientRecognition=None,
                newTurn=None, reviewRequired=True, writes=False)


def _project(request):
    base = Path(request["base"])
    base.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}}
    env.update({k: str(base) for k in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE")})
    entry = "import sys; sys.path.insert(0,sys.argv[1]); import client_projection; client_projection.worker()"
    proc = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", entry, str(Path(__file__).resolve().parent)],
                          cwd=base, env=env, input=json.dumps(request).encode(), capture_output=True,
                          timeout=300 * len(request["conf"]["route"]))
    require(proc.returncode == 0, "matrix worker interrupted, keep the incomplete journal")
    result = json.loads(proc.stdout)
    require("error" not in result, "matrix projection refused at " + result.get("error", "readback"))
    return result


def run(plan, action):
    require(action in {"matrix-review", "matrix-transfer", "matrix-check", "matrix-rollback"}, "unknown action")
    journal = _detached(plan["journal"], _profiles())
    if action in {"matrix-check", "matrix-rollback"}:
        pin = plan.get("matrixPin")
        require(re.fullmatch("[0-9a-f]{64}", str(pin)), "supply the separate matrixPin")
        original = {k: v for k, v in plan.items() if k != "matrixPin"}
        record = _verify(journal, plan["owner"], pin, _hash(original))
        rollback = action == "matrix-rollback"
        if rollback:
            dest = journal / "matrix-rollback"
            require(not os.path.lexists(dest), "occupied rollback target")
            (journal / STAGE).rename(dest)
            require(formats._tree(dest) == record["files"], "quarantined output changed")
        return dict(record["result"], matrixPin=pin, rolledBack=rollback, writes=rollback, hashesVerified=True)
    report = _review(plan)
    if action == "matrix-review":
        return report
    require(report["sourceBound"], "bind the reviewed source hash")
    conf = plan["clientMatrix"]
    base = journal / STAGE
    result = _project(dict(base=str(base), conf=conf, install=str(formats.INSTALL), versions=report["versions"]))
    require(formats._fingerprint(Path(conf["source"]), conf["route"][0]) == conf["sha256"], "source drift")
    if "previous" in conf:
        previous = conf["previous"]
        _verify(Path(previous["journal"]), plan["owner"], previous["matrixPin"])
    report.update(result, writes=True)
    receipt = journal / RECEIPT
    sessions.create(receipt, dict(schema=1, owner=plan["owner"], plan=_hash(plan),
                                  files=formats._tree(base), result=report))
    return dict(report, matrixPin=sha(receipt))
