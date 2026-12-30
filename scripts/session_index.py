"""Ephemeral catalogue of individually pinned, closed session exports."""
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import io
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import client_matrix
import doctor
import extra_readers
import transfer
from native import require

FORMATS = ("codex", "claude", "gemini", "antigravity")
OPERATIONS = ("list", "search", "preview", "history", "summary", "stats", "doctor", "current", "roots",
              "digest", "discover", "status")
STATUS_KINDS = ("claude-sesh-mover", "claudeimportfromcodex", "claude-codex-bridge")
MAX_FILE = 64 * 1024**2
MAX_TOTAL = 256 * 1024**2
MAX_RECORDS = 500_000
MCP_PAGE_BYTES = 1_048_576


class _Snapshot:
    """Let Doctor parse only the verified bytes, even if a pathname changes."""
    def __init__(self, data):
        self.data = data

    def open(self, mode):
        require(mode == "rb", "read only")
        return io.BytesIO(self.data)


def _members(cfg):
    root = client_matrix._detached(cfg.get("root"), client_matrix._profiles())
    transfer._directory(root)
    owner = cfg.get("owner")
    marker = doctor._ordinary(root / ".megahub-owner")
    require(isinstance(owner, str) and owner.strip() and marker.stat().st_size <= 4096
            and marker.read_text("utf8").strip() == owner, "offline owner mismatch")
    sources = cfg.get("sources")
    require(type(sources) is list and 1 <= len(sources) <= 1024, "explicit source list required")
    reports = cfg.get("statusFiles", [])
    require(type(reports) is list and len(reports) <= len(STATUS_KINDS)
            and all(type(r) is dict and r.get("kind") in STATUS_KINDS for r in reports)
            and len({r["kind"] for r in reports}) == len(reports), "invalid status files")
    specs = [*sources, *reports, *(cfg[k] for k in ("index", "claudeIndex") if k in cfg)]
    allowed = {"path", "sha256", "format", "sessionId"}
    paths, total = {}, 0
    for i, spec in enumerate(specs):
        index = i >= len(sources) + len(reports)
        report = i >= len(sources) and not index
        fields = {"path", "sha256", "kind"} if report else {"path", "sha256"} if index else allowed
        require(type(spec) is dict and set(spec) <= fields
                and isinstance(spec.get("sha256"), str) and re.fullmatch("[0-9a-f]{64}", spec["sha256"])
                and spec.get("format", "codex") in FORMATS
                and ("sessionId" not in spec or doctor._uuid(spec["sessionId"])), "invalid member binding")
        path = root / doctor._relative(spec.get("path"))
        suffixes = ((".json",) if report or spec is cfg.get("claudeIndex") else
                    (".jsonl",) if index else (".jsonl", ".json"))
        require(path not in paths and path.suffix.lower() in suffixes
                and not {p.casefold() for p in path.parts} & {".codex", ".claude", ".gemini", ".git",
                    ".agents", ".antigravity", ".config", ".rulesync", "windowsapps"}, "invalid export path")
        size = doctor._ordinary(path).stat().st_size
        total += size
        require((size or index) and size <= MAX_FILE and total <= MAX_TOTAL, "export size limit")
        paths[path] = spec
    return paths


def _stamp(raw):
    if not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo:
            return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        pass
    return None


def _dialogue(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content if isinstance(b, dict)
                         and b.get("type") in ("text", "input_text", "output_text")
                         and isinstance(b.get("text"), str) and not b.get("thought"))
    return ""


class _Scan(doctor.Scan):
    def __init__(self, fmt, sid):
        super().__init__({"format": fmt, "session": sid})
        self.messages, self.mirrors, self.projects = [], [], []
        self.start = self.end = None
        self.totals, self.edits = {}, {}
        self.branches, self.models = {}, {}
        self.operations, self.files = Counter(), set()
        self.initial_project = None
        self.sidechains = set()
        self._segment = 0
        self._previous_role = None
        self._turn = 0
        self.excluded_blocks = Counter()

    def merge_mirrors(self):
        # A Codex export can switch event representations mid-conversation.
        # Consume only matching pairs, retaining all unmatched occurrences.
        if self.mirrors:
            unmatched = defaultdict(deque)
            for msg in self.messages:
                unmatched[msg.pop("_segment"), msg["role"], msg["text"]].append(msg)
            for mirror in self.mirrors:
                matches = unmatched[mirror.pop("_segment"), mirror["role"], mirror["text"]]
                if matches:
                    msg = matches.popleft()
                    msg["mirrorPosition"] = mirror["position"]
                else:
                    self.messages.append(mirror)
            self.messages.sort(key=lambda m: m["position"])
        # A question in a closed turn must not use a later turn's answer.
        previous = None
        for msg in self.messages:
            msg.pop("_segment", None)
            turn = msg.pop("_turn", None)
            if previous is not None and msg["role"] == "assistant" and previous != turn:
                self.flag("dialogue-across-turns", msg["position"])
            previous = turn if msg["role"] == "user" else None

    def record(self, record, line, role, content, payload):
        model = doctor._key(self.last.get("model", (None,))[0])
        if model:
            self.models[model] = None
        stamp = _stamp(record.get("timestamp")) or _stamp(payload.get("timestamp"))
        if stamp:
            self.start = min(self.start or stamp, stamp)
            self.end = max(self.end or stamp, stamp)
        elif "timestamp" in record or "timestamp" in payload:
            self.flag("invalid-timestamp", line)
        project = doctor._key(self.last.get("cwd", (None,))[0])
        if project and (not self.projects or self.projects[-1] != project):
            self.projects.append(project)
        if role in ("user", "assistant") and content:
            target = self.mirrors if record.get("type") == "event_msg" else self.messages
            # Equal text in another turn or after a role switch is a real
            # occurrence, even if the client changed persistence format.
            msg = dict(position=line, role=role, timestamp=stamp, text=content)
            if self.cfg["format"] == "codex":
                if role != self._previous_role:
                    self._segment += 1
                    self._previous_role = role
                msg["_turn"] = self._turn
                msg["_segment"] = self._segment
            target.append(msg)

    def visit(self, record, line):
        require(line <= MAX_RECORDS, "too many records")
        super().visit(record, line)
        if self.cfg["format"] == "claude" and record.get("isSidechain"):
            self.sidechains.add(line)
        p = doctor._obj(record.get("payload"))
        msg = doctor._obj(record.get("message"))
        kind = record.get("type")
        branch = doctor._key(record.get("gitBranch")) or doctor._key(doctor._obj(p.get("git")).get("branch"))
        if branch:
            self.branches[branch] = None
        if line == 1 and kind == "session_meta":
            self.initial_project = doctor._key(p.get("cwd"))
        for item in doctor._items(record):
            if item.get("type") not in doctor.CALLS:
                continue
            name = doctor._key(item.get("name")) or "unknown"
            self.operations[name] += 1
            inputs = item.get("input", item.get("arguments"))
            if isinstance(inputs, str) and len(inputs) <= 65536:
                try:
                    inputs = doctor._decode(inputs)
                except (ValueError, RecursionError):
                    continue
            for field in ("file_path", "path", "notebook_path"):
                value = doctor._key(doctor._obj(inputs).get(field))
                if value:
                    self.files.add(value)
        role, text = None, ""
        if self.cfg["format"] == "codex":
            if kind == "event_msg" and p.get("type") in (
                    "task_started", "task_complete", "turn_complete", "turn_aborted", "task_aborted"):
                self._segment += 1
                self._turn += 1
            if kind == "response_item" and p.get("type") == "message":
                role, text = p.get("role"), _dialogue(p.get("content"))
            elif kind == "event_msg":
                if p.get("type") in ("user_message", "agent_message"):
                    role = "user" if p["type"] == "user_message" else "assistant"
                    text = doctor._key(p.get("message")) or ""
                elif p.get("type") == "token_count":
                    usage = doctor._obj(doctor._obj(p.get("info")).get("total_token_usage"))
                    if usage:
                        self.totals["cumulative"] = usage
        elif kind in ("user", "assistant"):
            require(msg.get("role", kind) == kind, "conflicting message role")
            role, text = kind, _dialogue(msg.get("content"))
            if kind == "assistant" and doctor._obj(msg.get("usage")):
                # A streaming response may repeat a cumulative sample for one ID.
                self.totals[doctor._key(msg.get("id")) or line] = msg["usage"]
        # The rehearsal intentionally projects visible text only. Count omitted
        # blocks using fixed categories, never caller-controlled keys or payloads.
        content = (p if kind == "response_item" else msg).get("content")
        if kind == "response_item" and p.get("type") == "reasoning":
            self.excluded_blocks["reasoning"] += 1
        elif role in ("user", "assistant") and isinstance(content, list):
            for block in content:
                block = doctor._obj(block)
                block_type = block.get("type")
                if block.get("thought") or block_type in ("thinking", "redacted_thinking"):
                    self.excluded_blocks["reasoning"] += 1
                elif block_type in ("input_image", "image", "document", "input_file", "file"):
                    self.excluded_blocks["media"] += 1
                elif block_type not in ("text", "input_text", "output_text"):
                    self.excluded_blocks["other"] += 1
        self.record(record, line, role, text, p)

    def usage_totals(self):
        counts = Counter()
        for usage in self.totals.values():
            for field in ("input_tokens", "output_tokens", "total_tokens", "cache_read_input_tokens",
                          "cache_creation_input_tokens", "cached_input_tokens", "reasoning_output_tokens"):
                if field in usage:
                    if type(usage[field]) is int and usage[field] >= 0:
                        counts[field] += usage[field]
                    else:
                        self.flag("invalid-usage")
        return dict(counts)


def _gemini(data, extension):
    meta, messages, edits, count = extra_readers._records(data, extension)
    require(doctor._uuid(meta.get("sessionId")) and count <= MAX_RECORDS, "Gemini identity or size")
    project = meta.get("projectHash")
    require(isinstance(project, str) and re.fullmatch("[0-9a-f]{64}", project), "Gemini project hash")
    scan = _Scan("gemini", meta["sessionId"])
    scan.lines, scan.edits = count, edits
    scan.projects.append("sha256:" + project)
    scan.start = scan.end = _stamp(extra_readers._stamp(meta.get("startTime")))
    for pos, msg in enumerate(messages, 1):
        kind = msg.get("type")
        if kind in ("user", "gemini"):
            parts = extra_readers._parts(msg.get("content", []), scan.codes)
            role = "assistant" if kind == "gemini" else "user"
            if doctor._key(msg.get("model")):
                scan.last["model"] = msg["model"], pos
            scan.record(msg, pos, role, "\n".join(parts), {})
            tokens = doctor._obj(msg.get("tokens"))
            if tokens:
                scan.totals[pos] = {f + "_tokens": tokens[f] for f in ("input", "output", "total") if f in tokens}
        else:
            scan.flag("other-message", pos)
    return scan


def _trajectory(data, path):
    """Metadata-only subset of agy-reader's trajectory-sidecar.schema.json."""
    doc = doctor._decode(data.decode("utf-8-sig"))
    require(type(doc) is dict and doctor._uuid(doc.get("cascadeId")), "invalid cascade ID")
    sid = doc["cascadeId"]
    require(path.name == sid + ".trajectory.json", "trajectory filename mismatch")
    scan = _Scan("antigravity", sid)
    metadata, reader = doc.get("metadata", {}), doc.get("agyReader", {})
    require(type(metadata) is dict and type(reader) is dict, "invalid trajectory metadata")
    parent, trajectory = reader.get("parentCascadeId"), doc.get("trajectoryId")
    require(("parentCascadeId" not in reader or doctor._uuid(parent) and parent != sid)
            and ("trajectoryId" not in doc or doctor._uuid(trajectory)), "invalid trajectory relationship")
    steps = doc.get("steps", [])
    require(type(steps) is list and len(steps) <= MAX_RECORDS, "invalid trajectory length")
    scan.start = scan.end = _stamp(metadata.get("createdAt"))
    scan.lines = len(steps)
    for pos, step in enumerate(steps, 1):
        require(type(step) is dict and doctor._key(step.get("type")) and doctor._key(step.get("status")),
                "invalid trajectory step")
        meta = doctor._obj(step.get("metadata"))
        require(doctor._key(meta.get("source")) and doctor._key(meta.get("createdAt")),
                "missing trajectory step metadata")
        scan.record({"timestamp": meta["createdAt"]}, pos, None, "", {})
    scan.trajectory = dict(trajectoryId=trajectory, parentCascadeId=parent, metadataOnly=True)
    return scan


def _transcript(data, path, spec):
    fmt = spec.get("format")
    if fmt == "antigravity" or path.name.endswith(".trajectory.json"):
        scan = _trajectory(data, path)
    elif fmt == "gemini" or path.suffix.lower() == ".json":
        scan = _gemini(data, path.suffix.lower())
    else:
        snapshot = _Snapshot(data)
        for pos, _, _, row, error in doctor._lines(snapshot):
            require(pos <= MAX_RECORDS, "too many records")
            if error:
                continue
            if row.get("type") == "session_meta":
                kind, sid = "codex", doctor._obj(row.get("payload")).get("id")
                break
            if row.get("type") in ("user", "assistant") and "sessionId" in row:
                kind, sid = "claude", row["sessionId"]
                break
        else:
            raise ValueError("unidentified transcript")
        require(doctor._uuid(sid), "invalid session ID")
        scan = _Scan(kind, sid)
        scan.transcript(snapshot)
        require(not ({"foreign-session", "unidentified-message", "unbound-session"} & scan.codes.keys()),
                "mixed or missing session identity")
        scan.merge_mirrors()
    require((fmt is None or fmt == scan.cfg["format"]) and spec.get("sessionId", scan.key) == scan.key,
            "source format or session mismatch")
    return scan


def _row(scan, spec, number):
    messages = scan.messages
    if not messages and scan.cfg["format"] != "antigravity":
        scan.flag("no-visible-dialogue")
    return dict(source=number, sha256=spec["sha256"], sessionId=scan.key, format=scan.cfg["format"],
                branches=list(scan.branches), models=list(scan.models),
                projects=scan.projects, model=doctor._key(scan.last.get("model", (None,))[0]),
                first=scan.start, last=scan.end, records=scan.lines, edits=scan.edits,
                messages=len(messages), roles=dict(Counter(m["role"] for m in messages)),
                toolCalls=len(scan.calls) if scan.cfg["format"] in ("claude", "codex") else None,
                usage=scan.usage_totals(), issues=dict(scan.codes), **getattr(scan, "trajectory", {}))


def _excerpt(msg, length, include, query=""):
    result = {k: v for k, v in msg.items() if k != "text"}
    if include:
        text = msg["text"]
        start = 0
        if query:
            # A folded match offset is not necessarily a Unicode source offset.
            target = text.casefold().find(query)
            for i, char in enumerate(text):
                if target < len(char.casefold()):
                    start = max(0, i - length // 4)
                    break
                target -= len(char.casefold())
        result.update(text=text[start:start+length], offset=start, truncated=len(text) > length)
    return result


def _bound(value, upper=False):
    require(isinstance(value, str), "date required")
    if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        value += "T23:59:59.999999Z" if upper else "T00:00:00Z"
    stamp = _stamp(value)
    require(stamp, "invalid timezone or date")
    return stamp


def _under(project, cwd):
    # Pure paths keep transcript data away from filesystem resolution.
    cls = PurePosixPath if cwd.startswith("/") else PureWindowsPath
    root, path = cls(cwd), cls(project)
    return root.is_absolute() and ".." not in path.parts and path.is_relative_to(root)


def _span(value, count):
    require(isinstance(value, str) and re.fullmatch(r"(?:[1-9]\d{0,5}(?:-[1-9]\d{0,5}|-)?|-[1-9]\d{0,5})", value),
            "invalid message range")
    first, sep, last = value.partition("-")
    lo, hi = int(first or 1), int(last or count) if sep else int(first)
    require(lo <= hi <= count, "message range out of bounds")
    return lo, hi


def _status(kind, data, rows):
    doc = doctor._decode(data.decode("utf-8-sig"))
    require(type(doc) is dict, "invalid status document")
    if kind == "claude-sesh-mover":
        state = doc["hubState"]
        require(doc["command"] == "hub-status" and doc["success"] is True
                and state in (None, "ok", "no-directory", "not-a-hub", "unresponsive", "identity-changed")
                and doc["reachable"] is (state == "ok"), "inconsistent hub status")
        result = dict(hubState=state, reachable=doc["reachable"])
        for field in ("machineRegistered", "machinesKnown"):
            if field in doc:
                value = doc[field]
                require(type(value) is bool if field == "machineRegistered" else
                        type(value) is int and value >= 0, "invalid machine status")
                result[field] = value
        if not doc["reachable"]:
            require(not result.get("machineRegistered") and not result.get("machinesKnown"),
                    "inconsistent offline machine state")
        if "project" in doc:
            require(type(doc["project"]) is dict and type(doc["project"]["linked"]) is bool,
                    "invalid project status")
            result["projectLinked"] = doc["project"]["linked"]
        if "warnings" in doc:
            require(type(doc["warnings"]) is list, "invalid warnings")
            result["warningCount"] = len(doc["warnings"])
        return result
    by_id = defaultdict(list)
    for row in rows:
        by_id[row["format"], row["sessionId"]].append(row)
    if kind == "claude-codex-bridge":
        active = doc["active_agent"]
        require(active in (None, "claude", "codex") and type(doc["sessions"]) is dict
                and doctor._key(doc["project"]), "invalid bridge status")
        matches = {}
        for fmt in ("claude", "codex"):
            session = doc["sessions"][fmt]
            if session is None:
                matches[fmt] = None
                continue
            require(type(session) is dict and doctor._uuid(session["id"]), "invalid bridge identity")
            matches[fmt] = sum(doc["project"] in r["projects"] for r in by_id[fmt, session["id"]])
        result = dict(activeAgent=active, projectMatches=matches)
        handoff = doc.get("last_handoff")
        if handoff is not None:
            require(type(handoff) is dict and (handoff["source"], handoff["target"]) in
                    (("claude","codex"), ("codex","claude")), "invalid handoff")
            result["lastDirection"] = [handoff["source"], handoff["target"]]
        if doc.get("continuity") is not None:
            tasks = doc["continuity"]["tasks"]
            require(type(tasks) is dict, "invalid tasks")
            result["taskCount"] = len(tasks)
        return result
    require(len(doc) <= 10000, "ledger size")
    counts = Counter()
    for sid, entry in doc.items():
        require(doctor._uuid(sid) and type(entry) is dict and doctor._uuid(entry["claudeSessionId"]),
                "invalid import identity")
        source, target = by_id["codex", sid], by_id["claude", entry["claudeSessionId"]]
        size = entry.get("sourceBytes")
        require(size is None or type(size) is int and size >= 0, "invalid ledger bytes")
        digest = entry.get("sourceSha256")
        require(digest is None or isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest),
                "invalid ledger digest")
        if not source or not target:
            counts["incomplete"] += 1
        elif len(source) != 1 or len(target) != 1:
            counts["ambiguous"] += 1
        elif size is not None and size != source[0]["bytes"]:
            counts["sourceSizeChanged"] += 1
        elif digest is not None and digest != source[0]["sha256"]:
            counts["ledgerHashMismatch"] += 1
        else:
            counts["pairPresent"] += 1
    return dict(imports=len(doc), counts=dict(counts), desktopVerified=False)


_CORRECTION = re.compile(
    r"^\s*(?:no\b|nein\b|stop\b|stopp\b|(?:please\s+)?(?:don't|do not|never|instead)\b|"
    r"(?:bitte\s+)?(?:nicht|niemals|stattdessen|korrigiere)\b)", re.I)


def _claude_visibility(data, rows, facts):
    """Compare metadata only. The index may never direct a filesystem read."""
    from claude_chain import _path_key
    doc = doctor._decode(data.decode("utf-8-sig"))
    require(type(doc) is dict and type(doc.get("version")) is int and doc["version"] == 1
            and type(doc.get("entries")) is list and len(doc["entries"]) <= 10000,
            "expected Claude v1 index")
    entries = defaultdict(list)
    for entry in doc["entries"]:
        require(type(entry) is dict and doctor._uuid(entry.get("sessionId")), "invalid Claude index identity")
        entries[entry["sessionId"]].append(entry)
    seen = set()
    for row in rows:
        if row["format"] != "claude":
            continue
        sid = row["sessionId"]
        seen.add(sid)
        path, project, count, side = facts[row["source"]]
        found = entries.get(sid, [])
        issues = []
        if side:
            issues.append("sidechain")
        elif count is None:
            issues.append("unverified-dialogue")
        if not found and not side:
            issues.append("missing")
        elif len(found) > 1:
            issues.append("duplicate")
        elif found:
            entry = found[0]
            key = _path_key(project)
            if not key or _path_key(entry.get("projectPath")) != key or _path_key(doc.get("originalPath", project)) != key:
                issues.append("project-mismatch")
            if _path_key(entry.get("fullPath")) != _path_key(path):
                issues.append("copy-path-mismatch")
            if entry.get("isSidechain", False) is not side:
                issues.append("visibility-mismatch")
            if count is not None and (type(entry.get("messageCount")) is not int or entry["messageCount"] != count):
                issues.append("count-mismatch")
        row["claudeIndexIssues"] = issues
    return dict(indexOnly=sorted(entries.keys() - seen),
                duplicateIndexIds=sorted(k for k, entries_for_id in entries.items() if len(entries_for_id) > 1),
                unindexed=sorted({r["sessionId"] for r in rows if "missing" in r.get("claudeIndexIssues", [])}))


def _run(cfg):
    op = cfg.get("operation", "list")
    require(op in OPERATIONS and cfg.get("closed") is True, "operation or closed export required")
    query, sid, project = cfg.get("query"), cfg.get("sessionId"), cfg.get("project")
    include, length = cfg.get("includeText", False), cfg.get("chars", 240)
    offset, limit = cfg.get("offset", 0), cfg.get("limit", 50)
    require(type(include) is bool and type(length) is int and 1 <= length <= 4096
            and type(offset) is int and offset >= 0 and type(limit) is int and 1 <= limit <= 500,
            "invalid page or excerpt size")
    require((op == "search" and doctor._key(query) and len(query) <= 512)
            or (op != "search" and "query" not in cfg), "literal search query required")
    require(("sessionId" not in cfg or doctor._uuid(sid)) and ("project" not in cfg or doctor._key(project))
            and ("format" not in cfg or cfg["format"] in FORMATS), "invalid filter")
    expected = cfg.get("expectedSessionIds", [])
    require(type(expected) is list and len(expected) <= 10000 and all(map(doctor._uuid, expected)),
            "invalid expected session IDs")
    require("source" not in cfg or type(cfg["source"]) is int and 0 <= cfg["source"] < len(cfg["sources"]),
            "invalid source number")
    if "matchText" in cfg:
        require(op == "current" and doctor._key(cfg["matchText"]) and len(cfg["matchText"]) <= 512
                and not any(c in cfg["matchText"] for c in "\r\n"), "invalid current match")
    extras = {"current": {"matchText"}, "status": {"statusFiles"}, "discover": {"baselineSha256"}, "history": {"range"}}.get(op, set())
    if "presentation" in cfg:
        require(op == "list" and cfg["presentation"] == "html" and not include,
                "html requires a metadata only list")
        extras.add("presentation")
    since = _bound(cfg["since"]) if "since" in cfg else None
    until = _bound(cfg["until"], True) if "until" in cfg else None
    require(not (since and until and since > until), "inverted dates")
    require(all(doctor._key(cfg[k]) and len(cfg[k]) <= 1024 for k in ("cwd", "git_branch", "model") if k in cfg),
            "invalid metadata filter")
    require("cwd" not in cfg or _under(cfg["cwd"], cfg["cwd"]), "absolute cwd required")
    require(type(cfg.get("mcpPrefixes", False)) is bool, "invalid prefix permission")
    require(type(cfg.get("mcpTxcript", False)) is bool, "invalid txcript permission")
    ranked = None
    if op == "search" and cfg.get("mcpTxcript"):
        from codec_stdio import RankedSearch
        ranked = RankedSearch()
    prefix = cfg.get("sessionPrefix")
    if "sessionPrefix" in cfg:
        require(op == "history" and cfg.get("mcpPrefixes") and isinstance(prefix, str)
                and 8 <= len(prefix) < 36 and doctor._uuid(prefix + "00000000-0000-0000-0000-000000000000"[len(prefix):]),
                "invalid session prefix")
    approved = cfg.get("mcpTitles", {})
    require(type(approved) is dict and len(approved) <= 1024 and (not approved or "index" in cfg)
            and all(doctor._uuid(key) and doctor._key(title) and len(title) <= 480 and title.isprintable()
                    for key, title in approved.items()), "invalid title permissions")
    titles = set(approved.values())
    require(len(titles) == len(approved), "ambiguous title permissions")
    require("range" not in cfg or sid or prefix, "range needs session ID")
    baseline = cfg.get("baselineSha256", [])
    require(op != "discover" or project and type(baseline) is list and len(baseline) <= 1024
            and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in baseline),
            "discovery needs project and valid baseline")
    require(type(cfg.get("newestFirst", False)) is bool and ("newestFirst" not in cfg or op == "list"),
            "list ordering only")
    require(set(cfg) <= extras | {"cwd", "git_branch", "model", "since", "until", "newestFirst",
                        "owner", "closed", "root", "sources", "index", "claudeIndex", "operation", "query", "sessionId", "source",
                        "project", "format", "expectedSessionIds", "includeText", "limit", "offset", "chars",
                        "mcpPrefixes", "mcpTitles", "sessionPrefix", "mcpTxcript"},
            "unknown option")
    rows, page, index, bad = [], [], Counter(), []
    claude_facts, claude_index = {}, None
    reports = {}
    query = query.casefold() if query else ""
    found = total_bytes = records = 0
    for number, (path, spec) in enumerate(_members(cfg).items()):
        with doctor._hold(path):
            if spec is cfg.get("index") and not doctor._ordinary(path).stat().st_size:
                data = b""
                require(doctor._digest(data) == spec["sha256"], "empty index digest")
            else:
                data = transfer.read_bound(path, spec["sha256"], MAX_FILE)
        total_bytes += len(data)
        require(total_bytes <= MAX_TOTAL, "export size limit")
        if "kind" in spec:
            reports[spec["kind"]] = _status(spec["kind"], data, [r for r in rows if r.get("selected")])
            continue
        if spec is cfg.get("claudeIndex"):
            claude_index = _claude_visibility(data, rows, claude_facts)
            continue
        if spec is cfg.get("index"):
            for line, _, _, row, error in doctor._lines(_Snapshot(data)):
                require(records + line <= MAX_RECORDS, "too many records")
                if error or not doctor._uuid(row.get("id")):
                    bad.append(line)
                else:
                    index[row["id"]] += 1
                    if row["id"] in approved:
                        require(row.get("thread_name") == approved[row["id"]], "unverified index title")
                    elif approved and isinstance(row.get("thread_name"), str):
                        require(row["thread_name"] not in titles, "ambiguous index title")
            continue
        scan = _transcript(data, path, spec)
        records += scan.lines
        require(records <= MAX_RECORDS, "too many records")
        row = _row(scan, spec, number)
        row["bytes"] = len(data)
        if "claudeIndex" in cfg and row["format"] == "claude":
            from claude_reindex import _records
            project_path = next(iter(row["projects"]), None)
            count, side = None, False
            if project_path:
                try:
                    details, _ = _records(data, scan.key, project_path)
                    side = details is None
                    if not side:
                        count = details[0]
                except (KeyError, TypeError, ValueError, RecursionError):
                    pass  # Keep a damaged export visible, without certifying it.
            claude_facts[number] = (str(path), project_path, count, side)
        rows.append(row)
        if (cfg.get("source", number) != number or sid and scan.key != sid or project and project not in row["projects"]
                or prefix and not scan.key.startswith(prefix)
                or "cwd" in cfg and not any(_under(p, cfg["cwd"]) for p in row["projects"])
                or "git_branch" in cfg and cfg["git_branch"] not in row["branches"]
                or "model" in cfg and not any(cfg["model"].casefold() in m.casefold() for m in row["models"])
                or since and (not row["first"] or row["first"] < since)
                or until and (not row["first"] or row["first"] > until)
                or op == "discover" and (row["format"] != "codex" or scan.initial_project != project
                                         or spec["sha256"] in baseline)
                or cfg.get("format", row["format"]) != row["format"]):
            continue
        if "matchText" in cfg:
            # Search only visible dialogue. Never turn hidden tool arguments into a search oracle.
            if row["format"] != "claude" or not any(
                    m["position"] > scan.lines - 50 and cfg["matchText"] in m["text"] for m in scan.messages):
                continue
        row["selected"] = True
        if ranked is not None:
            ranked.add(row, scan.messages)
            continue
        if op in ("summary", "current", "status") and not row.get("metadataOnly"):
            row["turns"] = row["roles"].get("user", 0)
            if row["format"] in ("claude", "codex"):
                row.update(toolOperations=dict(scan.operations), referencedFileCount=len(scan.files),
                           pendingTools=len(scan.pending), compactBoundaries=scan.boundaries)
            if include and op == "summary" and "toolOperations" in row:
                row["referencedFiles"] = sorted(scan.files)[:100]
        if op in ("history", "search", "digest"):
            hits = 0
            lo, hi = _span(cfg["range"], len(scan.messages)) if "range" in cfg else (1, len(scan.messages))
            for ordinal, m in enumerate(scan.messages, 1):
                if not lo <= ordinal <= hi:
                    continue
                if op == "digest" and (m["position"] in scan.sidechains or m["role"] != "user" or not _CORRECTION.match(m["text"])):
                    continue
                if query and query not in m["text"].casefold():
                    continue
                if offset <= found < offset + limit:
                    page.append(dict(source=number, sessionId=scan.key, messageNumber=ordinal,
                                     **_excerpt(m, length, include, query)))
                hits += 1
                found += 1
            row["hits"] = hits
        elif op in ("preview", "summary", "current") and scan.messages:
            msgs = scan.messages
            chosen = [msgs[-1]] if op == "current" or len(msgs) == 1 else [msgs[0], msgs[-1]]
            if op == "summary":
                chosen = [next(m for m in reversed(msgs) if m["role"] == role) for role in row["roles"]]
                chosen.sort(key=lambda m: m["position"])
            row["excerpts"] = [_excerpt(m, length, include) for m in chosen]
        elif op == "doctor":
            row["samples"] = scan.samples
    known = Counter(r["sessionId"] for r in rows)
    codex = {r["sessionId"] for r in rows if r["format"] == "codex"}
    diagnostics = dict(expectedMissing=sorted(set(expected) - known.keys()),
                       duplicateSessions=sorted(k for k, n in known.items() if n > 1),
                       invalidIndexLines=bad, duplicateIndexIds=sorted(k for k, n in index.items() if n > 1),
                       indexOnly=sorted(index.keys() - codex),
                       unindexed=sorted(codex - index.keys()) if "index" in cfg else None)
    if claude_index is not None:
        diagnostics["claude"] = claude_index
    selected = [r for r in rows if r.pop("selected", False)]
    if approved:
        require(not bad and all(index[key] == 1 and key in codex for key in approved), "unverified index title")
    if prefix:
        require(len(selected) == 1 and ("source" in cfg or known[selected[0]["sessionId"]] == 1),
                "ambiguous session prefix")
    if cfg.get("format") == "antigravity" or cfg.get("newestFirst"):
        selected.sort(key=lambda r: r["last"] or "", reverse=True)
    result = dict(operation=op, writes=False, nativeResume=False, adapters=list(FORMATS), checked=len(rows),
                  diagnostics=diagnostics, matched=len(selected),
                  metadataOnlySources=[r["source"] for r in selected if r.get("metadataOnly")])
    if "range" in cfg:
        require(len(selected) == 1, "range needs one matching source")
    if op == "status":
        result.update(statusReports=reports, liveVerified=False)
    if op == "discover":
        result["uniqueSource"] = selected[0]["source"] if len(selected) == 1 else None
    if ranked is not None:
        page, found, result["searchBinding"] = ranked.search(
            cfg["query"], offset, limit, lambda m: _excerpt(m, length, include, query))
    if op in ("history", "search", "digest"):
        result["sources"] = [r for r in selected if r["hits"]]
        result["matched"] = len(result["sources"])
    else:
        if op == "current":
            latest = max((r["last"] for r in selected if r["last"]), default=None)
            selected = [r for r in selected if latest and r["last"] == latest]
        elif op == "roots":
            counts = Counter(root for r in selected for root in set(r["projects"]))
            selected = [dict(project=k, sessions=counts[k]) for k in sorted(counts)]
        elif op == "stats":
            usage = defaultdict(Counter)
            for item in selected:
                usage[item["format"]].update(item["usage"])
            result["statistics"] = dict(messages=sum(r["messages"] for r in selected),
                                        records=sum(r["records"] for r in selected),
                                        byFormat=dict(Counter(r["format"] for r in selected)),
                                        usageByFormat={k: dict(v) for k, v in usage.items()},
                                        missingUsage=sum(not r["usage"] for r in selected))
        found, page = len(selected), selected[offset:offset+limit]
    result.update(items=page, total=found, next=offset+limit if offset+limit < found else None)
    if "presentation" in cfg:
        from session_view import render
        return render(result, offset)
    return result


def run(options: dict) -> dict:
    """No implicit discovery. Keep paths, raw payloads and parser errors out of CLI failures."""
    require(type(options) is dict, "sessionIndex options required")
    try:
        return _run(options)
    except (OSError, UnicodeError, RecursionError, OverflowError, TypeError, KeyError, AttributeError):
        raise ValueError("invalid or inaccessible offline export") from None
    except ValueError as exc:
        # Filesystem and decoder errors may contain private source details.
        if not re.fullmatch("[A-Za-z0-9 ,_-]{1,90}", str(exc)):
            raise ValueError("invalid or changed offline export") from None
        raise


def browse(plan, *, read=input, write=print):
    """Use the same checked dispatcher as the JSON command. No shell or pager."""
    import migrate
    require(type(plan) is dict and type(plan.get("sessionIndex")) is dict, "session plan required")
    base = plan["sessionIndex"].copy()
    require(base.get("operation", "list") == "list" and "query" not in base and "presentation" not in base, "start from a list plan")
    base.setdefault("limit", 10)
    base.setdefault("chars", 160)
    options = base.copy()
    while True:
        if options.get("operation", "list") != "list":
            options.pop("newestFirst", None)
        page = migrate.request("session-index", dict(plan, sessionIndex=options))
        offset = options.get("offset", 0)
        write(f"{page['operation']}  {offset + 1 if page['items'] else 0}–{offset + len(page['items'])}"
              f" / {page['total']}")
        for item in page["items"]:
            # ASCII JSON escapes terminal controls, bidi marks and newlines from session data.
            write(json.dumps(item, ensure_ascii=True, separators=(",", ":")))
        if page["operation"] == "doctor":
            write(json.dumps(page["diagnostics"], ensure_ascii=True))
        try:
            command = read("n next | p previous | l list | d doctor | c current | s summary | g digest | t status | h SOURCE | /text | q quit > ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if command == "q":
            return
        if command == "n" and page["next"] is not None:
            options["offset"] = page["next"]
        elif command == "p" and offset:
            options["offset"] = max(0, offset - options["limit"])
        elif command in ("l", "d", "c", "s", "g", "t"):
            mode = dict(l="list", d="doctor", c="current", s="summary", g="digest", t="status")
            options = dict(base, offset=0, operation=mode[command])
        elif command.startswith("/") and 0 < len(command[1:].strip()) <= 512:
            options = dict(base, offset=0, operation="search", query=command[1:].strip())
        elif re.fullmatch(r"h [0-9]{1,4}", command):
            selected = next((r for r in page["items"] if r["source"] == int(command[2:])), None)
            if selected and selected["source"] not in page["metadataOnlySources"]:
                options = dict(base, offset=0, operation="history", sessionId=selected["sessionId"],
                               source=selected["source"])
            else:
                write("No dialogue selected.")
        else:
            write("No such page or command.")


def registration_scope(plan):
    journal = Path(plan["journal"])
    roots = plan["sessionRoots"]
    require(type(roots) is dict and 1 <= len(roots) <= 64, "named offline roots required")
    seen = set()
    for name,cfg in roots.items():
        require(re.fullmatch(r"[a-z][a-z0-9_-]{0,47}",name) and type(cfg) is dict
                and set(cfg) <= {"closed","root","sources","index","expectedSessionIds"}
                and cfg.get("closed") is True, "invalid registered root")
        path = transfer._path(cfg["root"])
        require(not journal.is_relative_to(path) and not path.is_relative_to(journal)
                and path not in seen, "duplicate or overlapping root")
        seen.add(path)


def registration(plan,action):
    """The registered files themselves are ordinary reusable read plans. No implicit profile scan."""
    import os
    import sessions
    import migrate
    registration_scope(plan)
    journal = Path(plan["journal"])
    active, retired = journal/"roots", journal/"retired-roots"
    pending = journal/"staged-roots"
    plans = {name+".json":dict(schema=1,owner=plan["owner"],journal=str(journal),sessionIndex=cfg)
             for name,cfg in plan["sessionRoots"].items()}
    def verify(path):
        transfer._directory(path)
        require({f.name for f in path.iterdir()} == set(plans), "changed registered plans")
        for name,value in plans.items():
            raw = json.dumps(value,ensure_ascii=False,sort_keys=True).encode()
            file = path/name
            transfer._ordinary(file)
            require(file.stat().st_size == len(raw) and file.read_bytes() == raw, "changed registered plan")
    occupied = os.path.lexists(active)
    if occupied:
        verify(active)
    if action == "session-unregister":
        require(occupied and not os.path.lexists(retired), "no removable registration")
        active.rename(retired)
        verify(retired)
        return dict(retired=True, roots=len(plans))
    if not occupied:
        require(not os.path.lexists(retired) and not os.path.lexists(pending), "retain existing root journal")
        for value in plans.values():
            migrate.request("session-index",value)
        if action == "session-register":
            pending.mkdir(mode=0o700)
            for name,value in plans.items():
                sessions.create(pending/name,value)
            verify(pending)
            require(not os.path.lexists(active), "registration conflict")
            pending.rename(active)
            verify(active)
            occupied = True
    return dict(registered=occupied,plans=sorted(plans),files=sum(len(p["sessionIndex"]["sources"]) for p in plans.values()))


def _read_reference(cfg, opts, value):
    """Keep title lookups separate from UUIDs, never search dialogue for a name."""
    if value.startswith("title:"):
        label = value[6:]
        matches = [(key, label[len(title):]) for key, title in cfg.get("mcpTitles", {}).items()
                   if label == title or label.startswith(title + "#")]
        require(len(matches) == 1 and opts.get("format", "codex") == "codex", "invalid title")
        key, suffix = matches[0]
        opts["format"] = "codex"
        value = key + suffix
    key, separator, span = value.partition("#")
    if separator:
        opts["range"] = span
    if doctor._uuid(key):
        require(cfg.get("sessionId", key) == key, "fixed identity")
        opts["sessionId"] = key
    else:
        opts["sessionPrefix"] = key  # Validated against the complete filtered selection by _run.
    return key


def _read_chunks(page):
    """Budget the same ASCII JSON as the MCP text field, including its page envelope."""
    items = page["items"]
    chunks = []
    start = items[0]["messageNumber"]
    size = 0
    for item in items:
        number = item["messageNumber"]
        cost = len(json.dumps(item, ensure_ascii=True)) + 2
        # total and next are bounded by MAX_RECORDS. Reserve space for both and the object keys.
        require(cost + 128 <= MCP_PAGE_BYTES, "single item too large")
        if size + cost + 128 > MCP_PAGE_BYTES:
            chunks.append((start, number - 1))
            start, size = number, 0
        size += cost
    chunks.append((start, number))
    require(len(chunks) <= 12, "too many ranges")
    return dict(items=[], total=page["total"], next=page["next"], oversized=True,
                suggestedIds=[f"{items[0]['sessionId']}#{lo}-{hi}" for lo, hi in chunks])


def stdio(plan, incoming, emit):
    """Minimal local MCP tools transport. The caller cannot select paths or expand text rights."""
    import migrate
    from configuration import _unique
    cfg = plan["sessionIndex"]
    require(cfg.get("operation","list") == "list" and not {"query", "range", "sessionPrefix", "presentation"} & cfg.keys(),
            "list plan required")
    ceiling = min(cfg.get("limit", 50), 100)
    specs = {"list_sessions": ("list",None), "search_sessions": ("search","pattern"),
             "read_session": ("history","id"), "summarize_session": ("summary","id"),
             "current_session": ("current",None), "session_digest": ("digest","id")}
    tools = []
    aliases = {"from": "format", "cwd": "cwd", "git_branch": "git_branch", "model": "model",
               "since": "since", "until": "until"}
    schemas = {}
    for name,(op,field) in specs.items():
        props = {"limit":dict(type="integer",minimum=1,maximum=ceiling),
                 "offset":dict(type="integer",minimum=0), "from":dict(type="string",enum=list(FORMATS))}
        if op in ("list", "search"):
            props["cwd"] = dict(type="string",minLength=1,maxLength=1024)
        if op == "search":
            props.update({k:dict(type="string",minLength=1,maxLength=1024)
                          for k in ("git_branch","model","since","until")})
            props["tool_output"] = dict(type="boolean",enum=[False])
        if field:
            props[field] = dict(type="string",minLength=1,maxLength=512)
        if op == "history":
            props["id"]["description"] = ("Session UUID"
                + (" or unique UUID prefix (8+ characters)" if cfg.get("mcpPrefixes") is True else "")
                + (" or title:approved exact name" if cfg.get("mcpTitles") else "")
                + ", optionally followed by #first-last. Retry suggestedIds with offset 0.")
        schemas[name] = props
        description = "Read only the approved offline session selection: " + op
        if op == "search" and cfg.get("mcpTxcript"):
            description += ". txcript ranked literal line search over visible dialogue only."
        tools.append(dict(name=name,description=description,
                          inputSchema=dict(type="object",properties=props,additionalProperties=False,
                                           required=[field] if field else [])))
    initialized = ready = False
    while raw := incoming.readline(65537):
        if len(raw) > 65536:
            return
        ident = None
        try:
            msg = json.loads(raw,object_pairs_hook=_unique)
            require(type(msg) is dict and msg.get("jsonrpc") == "2.0", "protocol")
            method, params = msg["method"],msg.get("params",{})
            if "id" not in msg:
                if method == "notifications/initialized" and initialized:
                    ready = True
                continue
            require(type(msg["id"]) in (int,str), "RPC identifier")
            ident = msg["id"]
            if method == "initialize" and not initialized:
                result = dict(protocolVersion="2025-06-18",capabilities={"tools":{}},
                              serverInfo=dict(name="offline-session-index",version=migrate.VERSION))
                initialized = True
            elif method == "ping":
                result = {}
            elif ready and method == "tools/list":
                result = dict(tools=tools)
            elif ready and method == "tools/call":
                op, field = specs[params["name"]]
                args = params.get("arguments",{})
                require(type(args) is dict and set(args) <= schemas[params["name"]].keys()
                        and args.get("tool_output",False) is False,
                        "fixed session selection")
                limit = args.get("limit",ceiling)
                require(type(limit) is int and 1 <= limit <= ceiling, "page size")
                opts = dict(cfg,operation=op,limit=limit,offset=args.get("offset",0))
                if op == "list":
                    opts.setdefault("newestFirst", True)
                else:
                    opts.pop("newestFirst", None)
                for key, target in aliases.items():
                    if key in args:
                        require(opts.get(target, args[key]) == args[key], "fixed metadata filter")
                        opts[target] = args[key]
                if field:
                    value = args[field]
                    require(isinstance(value,str) and 0 < len(value) <= 512, "filter")
                    if op == "history":
                        value = _read_reference(cfg, opts, value)
                    elif field == "id":
                        require(cfg.get("sessionId",value) == value, "fixed identity")
                        opts["sessionId"] = value
                    else:
                        opts["query"] = value
                page = migrate.request("session-index",dict(plan,sessionIndex=opts))
                if op == "history" and args["id"].startswith("title:"):
                    require(page["matched"] == 1, "unavailable title")
                if field == "id":
                    require(page["matched"] <= 1 and
                            ("source" in opts or value not in page["diagnostics"]["duplicateSessions"]),
                            "ambiguous session")
                fields = ("items", "total", "next", "searchBinding")
                data = json.dumps({k: page[k] for k in fields if k in page}, ensure_ascii=True)
                if op == "history" and len(data) > MCP_PAGE_BYTES:
                    data = json.dumps(_read_chunks(page), ensure_ascii=True)
                require(len(data) <= MCP_PAGE_BYTES, "result too large")
                result = dict(content=[dict(type="text",text=data)])
            else:
                emit(dict(jsonrpc="2.0",id=ident,error=dict(code=-32601,message="Method unavailable")))
                continue
            emit(dict(jsonrpc="2.0",id=ident,result=result))
        except (ValueError,KeyError,TypeError,OSError,RecursionError,RuntimeError,OverflowError):
            emit(dict(jsonrpc="2.0",id=ident,error=dict(code=-32602,message="Invalid request or scope")))


if __name__ == "__main__":
    import argparse
    import sessions
    parser = argparse.ArgumentParser(description="Browse a private offline session-index list plan")
    parser.add_argument("plan", type=Path)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--stdio-plan-sha256")
    output.add_argument("--html-plan-sha256", help="Render a pinned list plan with presentation=html to UTF-8 stdout")
    args = parser.parse_args()
    try:
        if args.stdio_plan_sha256 is not None or args.html_plan_sha256 is not None:
            from configuration import _unique
            pin = args.html_plan_sha256 if args.html_plan_sha256 is not None else args.stdio_plan_sha256
            raw = transfer.read_bound(args.plan.resolve(strict=True), pin, 4*1024**2)
            plan = json.loads(raw, object_pairs_hook=_unique)
            if args.html_plan_sha256 is not None:
                import migrate
                require(type(plan["sessionIndex"]) is dict and plan["sessionIndex"].get("presentation") == "html",
                        "html list plan required")
                page = migrate.request("session-index", plan)
                sys.stdout.buffer.write(page["html"].encode("utf8"))
            else:
                stdio(plan, sys.stdin.buffer, lambda row: print(json.dumps(row, ensure_ascii=True), flush=True))
        else:
            browse(sessions.read(args.plan.resolve(strict=True)))
    except (ValueError, KeyError, TypeError, OSError, RuntimeError):
        parser.exit(2, "Session browser stopped. Verify the plan and all source bindings.\n")
