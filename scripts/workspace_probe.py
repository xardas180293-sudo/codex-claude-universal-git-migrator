"""Offline preflight of pinned export members. No profile discovery, repair or launch."""
from collections import defaultdict
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3

import portable_layout as layout
import client_matrix
import configuration
import continuity
import doctor
import mcp_compare
import session_index
import transfer
from native import require

_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,5}){1,3}")
_FORMAT_ERRORS = (ValueError, KeyError, TypeError, IndexError, AttributeError,
                  OverflowError, RecursionError, sqlite3.Error)
_SIDECARS = ("-wal", "-shm", "-journal")
_CONFIG = {"config.toml": "codex", "settings.json": "claude", ".mcp.json": "claude", "hooks.json": "codex"}


def _scope(plan):
    cfg = plan["workspaceProbe"]
    require(type(cfg) is dict and set(cfg) == {"closed", "roots"} and cfg["closed"] is True
            and type(cfg["roots"]) is list and 1 <= len(cfg["roots"]) <= 16, "closed exports required")
    homes = client_matrix._profiles() | {Path.home()/d for d in (".agents", ".ssh", ".config", ".aws", ".gnupg")}
    journal = client_matrix._detached(plan["journal"], homes)
    transfer._directory(journal)
    occupied, selected = [journal], []
    total = number = 0
    for selection in cfg["roots"]:
        require(type(selection) is dict and set(selection) == {"root","files"}
                and type(selection["files"]) is list and selection["files"], "explicit files required")
        root = client_matrix._detached(selection["root"], homes)
        require(not any(root.is_relative_to(p) or p.is_relative_to(root) for p in occupied), "overlap")
        transfer._directory(root)
        occupied.append(root)
        members = {}
        for spec in selection["files"]:
            number += 1
            require(number <= 1024 and type(spec) is dict and set(spec) == {"path","sha256"}
                    and type(spec["sha256"]) is str and re.fullmatch("[a-f0-9]{64}", spec["sha256"]),
                    "invalid selection")
            rel = doctor._relative(spec["path"])
            continuity.safe_relative(spec["path"])
            require("~" not in spec["path"] and rel not in members and (rel.suffix.lower() in {".jsonl",".json",".db",".sqlite",".sqlite3",".toml"}
                    or rel.name in {"SKILL.md","AGENTS.md","CLAUDE.md"} or rel.name.endswith(_SIDECARS)),
                    "unknown member type")
            path = root / rel
            transfer._path(str(path))
            doctor._ordinary(path)
            st = transfer._ordinary(path)
            total += st.st_size
            require(st.st_size <= session_index.MAX_FILE and total <= session_index.MAX_TOTAL, "selection too large")
            members[rel] = (path, st, spec["sha256"])
        selected.append(members)
    return selected


def _read(binding):
    path, st, pin = binding
    doctor._ordinary(path)
    with path.open("rb") as stream:
        require(os.path.samestat(st, os.fstat(stream.fileno())), "changed file")
        data = stream.read(st.st_size + 1)
    require(os.path.samestat(st, transfer._ordinary(path)) and len(data) == st.st_size and hashlib.sha256(data).hexdigest() == pin, "unbound file")
    return data


def _version(item, values):
    versions = set()
    for v in values:
        if v is not None:
            if type(v) is str and _VERSION.fullmatch(v):
                versions.add(v)
            else:
                item["issues"].add("unrecognized-client-version")
    if len(versions) > 1:
        item["issues"].add("multiple-client-versions")
    item["versions"] = sorted(versions)[:8]


def _dialogue(raw, rel, item, evidence, fmt=None):
    scan = session_index._transcript(raw, rel, {"format":fmt} if fmt else {})
    client = scan.cfg["format"]
    item.update(kind="session", client=client, records=scan.lines, messages=len(scan.messages))
    if scan.codes:
        item["issues"].add("history-diagnostics")
    if client == "antigravity":
        item["issues"].add("metadata-only")
    elif not scan.messages:
        item["issues"].add("no-visible-dialogue")
    if client in ("codex", "claude"):
        def versions():
            for _, _, _, row, err in doctor._lines(session_index._Snapshot(raw)):
                if not err:
                    if client == "codex" and row.get("type") == "session_meta":
                        yield doctor._obj(row.get("payload")).get("cli_version")
                    elif client == "claude":
                        yield row.get("version")
        _version(item, versions())
    project = scan.projects[-1] if scan.projects else None
    evidence["sessions"][client, scan.key].append((item, project))


def _index(rows, item, evidence, client):
    field = "id" if client == "codex" else "sessionId"
    entries = []
    for n,r in enumerate(rows):
        require(n < session_index.MAX_RECORDS and type(r) is dict and doctor._uuid(r.get(field)) and
                (client != "codex" or "type" not in r and "sessionId" not in r), "invalid index")
        project = r.get("projectPath", r.get("cwd"))
        require(project is None or doctor._key(project), "invalid index project")
        count = r.get("messageCount")
        require(count is None or type(count) is int and count >= 0, "invalid index count")
        entries.append((r[field], project, count))
    item.update(kind="index", client=client, entries=len(entries))
    evidence["indices"].add(client)
    for sid, project, count in entries:
        evidence["index"][client,sid].append((item,project,count))


def _settings(doc, rel, item):
    client = _CONFIG.get(rel.name)
    if rel.name == "settings.json" and rel.parent.name == ".gemini":
        client = "gemini"
    fields = {"mcpServers","mcp_servers"} & doc.keys()
    if fields:
        inferred = "claude" if "mcpServers" in fields else "codex"
        if client and client != inferred and client != "gemini":
            item["issues"].add("configuration-client-mismatch")
        client = client or inferred
        item["mcp"] = True
        section = doc[next(iter(fields))]
        require(type(section) is dict and len(section) <= 256, "invalid servers")
        if len(doc) != 1 or len(fields) != 1:
            item["issues"].add("mixed-mcp-configuration")
        else:
            report = mcp_compare.compare(doc, {"mcp_servers":{}}, [])
            item["servers"] = len(section)
            if not report["ok"] or any(f["status"] == "invalid" for f in report["findings"]):
                item["issues"].add("unsupported-mcp-configuration")
            codes = {code for entry in report["findings"] for code in entry["codes"]}
            if codes & {"disabled","command-unsafe","args-not-allowed","env-required","remote-manual"}:
                item["issues"].add("restricted-mcp-entry")
            if section:
                item["issues"].add("verify-local-programs-and-permissions")
    require(client is not None, "unidentified settings")
    item.update(kind="configuration",client=client)
    if "hooks" in doc or "permissions" in doc or "trust" in doc or "projects" in doc:
        item["issues"].add("manual-trust-review")
    if not fields:
        item["issues"].add("review-settings-manually")
    if client == "gemini":
        item["issues"].add("unsupported-configuration-client")


def _text(raw, rel, item, evidence):
    if rel.name == "SKILL.md":
        meta, body = configuration._markdown(raw.decode("utf-8-sig"))
        item.update(kind="skill",client={".claude":"claude",".codex":"codex",".agents":"codex"}.get(
                    rel.parts[-4] if len(rel.parts)>=4 and rel.parts[-3]=="skills" else "", "unknown"))
        if not (meta and meta.get("name") == rel.parent.name and meta.get("description") and body.strip()):
            item["issues"].add("skill-metadata-mismatch")
        else:
            evidence["skills"][meta["name"].casefold()].append(item)
        return
    if rel.name in ("AGENTS.md","CLAUDE.md"):
        item.update(kind="rules",client="codex" if rel.name == "AGENTS.md" else "claude")
        require(raw.decode("utf-8-sig").strip(), "empty rules")
        item["issues"].add("manual-trust-review")
        return
    if rel.suffix.lower() == ".jsonl":
        first = next(doctor._lines(session_index._Snapshot(raw)), None)
        require(first and not first[-1], "invalid first row")
        row = first[3]
        if "id" in row and "type" not in row and ("thread_name" in row or "updated_at" in row
                                                or rel.name == "session_index.jsonl"):
            def records():
                for n, _, _, obj, err in doctor._lines(session_index._Snapshot(raw)):
                    require(not err and n <= session_index.MAX_RECORDS,"invalid index")
                    yield obj
            _index(records(),item,evidence,"codex")
        else:
            _dialogue(raw,rel,item,evidence,"gemini" if "$set" in row else None)
        return
    require(rel.suffix.lower() in (".json",".toml"), "unknown type")
    doc = configuration._document(raw.decode("utf-8-sig"), rel.suffix.lower()==".toml")
    require(type(doc) is dict, "object required")
    if "entries" in doc and type(doc["entries"]) is list and (
            rel.name=="sessions-index.json" or any(type(r) is dict and "sessionId" in r for r in doc["entries"])):
        _index(doc["entries"],item,evidence,"claude")
    elif "cascadeId" in doc or "projectHash" in doc and "sessionId" in doc:
        _dialogue(raw,rel,item,evidence,"antigravity" if "cascadeId" in doc else "gemini")
    else:
        _settings(doc,rel,item)


def _database(raw, item, evidence):
    """Deserialize only the bound main file. Never let SQLite open an adjacent journal."""
    require(raw[:16] == b"SQLite format 3\0" and len(raw) >= 100, "SQLite header")
    page = int.from_bytes(raw[16:18],"big")
    page = 65536 if page == 1 else page
    require(512 <= page <= 65536 and page & (page-1) == 0 and not len(raw)%page
            and raw[18:20] in (b"\1\1", b"\2\2"), "SQLite page format")
    item.update(kind="database", pageSize=page, walMode=raw[18]==2, schema="unknown")
    if item["walMode"]:
        # A deserialized image has no VFS journal. Adapt only its in-memory header
        # and mark it as base-only, never attest that the writer checkpointed it.
        raw = raw[:18] + b"\1\1" + raw[20:]
        item["issues"].add("confirm-wal-checkpoint")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        db.execute("pragma trusted_schema=off")
        db.execute("pragma query_only=on")
        db.execute("pragma temp_store=memory")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2<<20)
        budget = iter(range(3000))
        db.set_progress_handler(lambda: next(budget,None) is None, 10000)
        require(db.execute("pragma quick_check(1)").fetchone() == ("ok",), "bad database")
        item["userVersion"] = db.execute("pragma user_version").fetchone()[0]
        tables = {r[1] for r in db.execute("pragma table_list") if r[0]=="main" and r[2]=="table"}
        if "threads" in tables:
            cols = {r[1] for r in db.execute("pragma table_info(threads)")}
            require({"id","cwd","rollout_path","archived"} <= cols, "thread schema mismatch")
            item.update(client="codex", schema="threads")
            rows = []
            for n, (sid, project, archived) in enumerate(db.execute("select id,cwd,archived from threads")):
                require(n < 100000 and doctor._uuid(sid) and doctor._key(project) and archived in (0,1),
                        "invalid thread row")
                rows.append((sid,project,archived))
            item.update(entries=len(rows), archived=sum(r[2] for r in rows))
            evidence["dbs"].append(item)
            for sid, project, archived in rows:
                evidence["db"]["codex",sid].append((item, project, archived))
        elif "settings" in tables and {"scope","key","value"} <= {r[1] for r in db.execute("pragma table_info(settings)")}:
            item.update(schema="settings")
            item["issues"].add("verify-desktop-binding")
        else:
            item["issues"].add("unsupported-sqlite-schema")


def _link(evidence):
    for entries in evidence["skills"].values():
        if len(entries)>1:
            for item in entries:
                item["issues"].add("skill-name-conflict")
    for group in ("sessions", "index", "db"):
        for instances in evidence[group].values():
            if len(instances)>1:
                for row in instances:
                    row[0]["issues"].add("duplicate-"+group)
    for key, sources in evidence["sessions"].items():
        for item, project in sources:
            for group, applicable in (("index", key[0] in evidence["indices"]),
                                      ("db", key[0] == "codex" and evidence["dbs"])):
                if not applicable:
                    continue
                rows = evidence[group].get(key, [])
                item[group+"Matches"] = len(rows)
                if len(rows) != 1:
                    item["issues"].add("missing-"+group if not rows else "duplicate-"+group)
                elif project and rows[0][1] and rows[0][1] != project:
                    item["issues"].add(group+"-project-differs")
                if group == "index" and len(rows)==1 and rows[0][2] is not None and rows[0][2]!=item["messages"]:
                    item["issues"].add("index-message-count-differs")
                if group == "db" and any(r[2] for r in rows):
                    item["issues"].add("archived-thread")


def _probe(members, ordinal):
    evidence = dict(sessions=defaultdict(list), index=defaultdict(list), indices=set(),
                    db=defaultdict(list), dbs=[], skills=defaultdict(list))
    files = {}
    for number, (rel, binding) in enumerate(members.items(), 1):
        raw = _read(binding)
        item = files[rel] = dict(ordinal=number,kind="unknown",client="unknown",issues=set())
        try:
            if rel.name.endswith(_SIDECARS):
                item.update(kind="sidecar")
                if rel.name.endswith("-wal"):
                    item["kind"]="wal"
                    try:
                        item["frames"] = doctor._check_wal(session_index._Snapshot(raw))
                        if raw:
                            item["pageSize"] = int.from_bytes(raw[8:12],"big")
                    except ValueError:
                        item["issues"].add("incomplete-or-invalid-wal")
                item["issues"].add("closed-snapshot-required")
            elif raw.startswith(b"SQLite format 3\0") or rel.suffix.lower() in (".db",".sqlite",".sqlite3"):
                item["kind"]="database"
                _database(raw,item,evidence)
            else:
                _text(raw,rel,item,evidence)
        except _FORMAT_ERRORS:
            item["issues"].add("invalid-or-unsupported-"+item["kind"])
    for rel,item in files.items():
        if item["kind"] == "database":
            # Probe only presence for the three exact SQLite siblings; never open unselected bytes.
            for suffix in _SIDECARS:
                side = Path(str(rel)+suffix)
                if side in files:
                    item["issues"].add("closed-snapshot-required")
                    if files[side].get("pageSize") and item.get("pageSize") != files[side]["pageSize"]:
                        item["issues"].add("wal-page-mismatch")
                elif os.path.lexists(str(members[rel][0])+suffix):
                    item["issues"].add("unbound-sidecar")
        elif item["kind"] in ("sidecar","wal"):
            base = Path(str(rel).rsplit("-",1)[0])
            if files.get(base,{}).get("kind") != "database":
                item["issues"].add("missing-main-database")
    _link(evidence)
    suggestions, issues = set(), set()
    for item in files.values():
        actions = set()
        flags = item["issues"]
        kind = item["kind"]
        if flags & {"incomplete-or-invalid-wal","closed-snapshot-required","unbound-sidecar",
                    "confirm-wal-checkpoint","missing-main-database"}:
            actions.add("obtain-consistent-snapshot")
        if any(f.startswith(("invalid-","unsupported-")) for f in flags):
            actions.add("check-format-and-version")
        elif kind in ("session","index"):
            actions.add("session-index")
            if item["client"] in ("codex","claude"):
                actions.add("doctor")
            if kind=="session" and not flags and item["client"]!="antigravity":
                actions.add("exchange-review" if layout.STANDALONE else "matrix-review")
        elif kind == "database" and item["schema"]=="threads" and not flags:
            actions.add("doctor")
        elif kind == "database" and item["schema"]=="settings":
            actions.add("desktop-scope")
        elif kind == "skill":
            actions.add("skill-compare")
        elif kind in ("configuration","rules"):
            actions.add("export-review" if item.get("mcp") and "mixed-mcp-configuration" not in flags
                        else "config-review")
        issues.update(flags)
        suggestions.update(actions)
        item["next"]=sorted(actions)
        item["issues"]=sorted(flags)
    return dict(ordinal=ordinal,files=list(files.values()),issues=sorted(issues),next=sorted(suggestions))


def run(plan, action):
    """Static compatibility evidence only. No raw fields or external exception details."""
    try:
        require(action=="workspace-review" and doctor._key(plan["owner"]), "review only")
        roots = [_probe(m,i) for i,m in enumerate(_scope(plan),1)]
        return dict(writes=False, approved=False, roots=roots,
                    issues=sorted({code for root in roots for code in root["issues"]}),
                    next=sorted({step for root in roots for step in root["next"]}))
    except (*_FORMAT_ERRORS, OSError, RuntimeError):
        raise ValueError("Check detached roots, closed selection, ownership, sizes and SHA-256 bindings") from None
