"""Read-only triage and isolated, lossless recovery. No transcript is executed.

Called by migrate after its ordinary owner/plan check and, for writes, the
coordinator lock. Only explicit pinned members of an offline export are read.
"""
from collections import Counter
import contextlib
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import time
import uuid

import desktop
from native import identity, require, sha
import transfer

READ = ("doctor", "guard")
WRITE = ("recover", "treat", "reload")
MEMBERS = ("transcript", "index", "database", "wal", "desktop", "team", "baseline")
CHUNK = 1024 * 1024
MALFORMED = (ValueError, UnicodeError, RecursionError, OverflowError)


def dependencies(route, feature, sources, original):
    """Local component checks, without invoking a candidate or reading a user profile."""
    import platform
    import host_discovery as host
    import portable_layout as layout
    import original_matrix

    action, source, needs = route["action"], route["source"], route["needs"]
    checks = {}
    system = platform.system()
    machine = platform.machine().lower()
    windows = system == "Windows" and machine in ("amd64", "x86_64")
    support = "recorded" if system in feature["verifiedOS"] else "unconfirmed"

    def add(name, stage, fix, **details):
        checks[name] = dict(stage=stage, **details)
        if stage != "verified":
            checks[name]["next"] = fix

    def verify(name, probe, fix, **details):
        try:
            probe()
            stage = "verified"
        except FileNotFoundError:
            stage = "missing"
        except (ValueError, OSError, RuntimeError, ImportError):
            stage = "unverified"
        add(name, stage, fix, **details)

    def runtime(repo):
        nonlocal support
        if repo in checks:
            return
        row = sources[repo]
        spec = row.get("runtime")
        if not spec:
            add(repo, "review", "Review the action-specific adapter and its approved plan.")
            return
        if spec["kind"] == "binary" and spec["file"].endswith(".exe") and not windows:
            support = "unsupported"
        verify(repo, lambda: original_matrix._installed(layout.RUNTIME, {repo: row}),
               "Select the approved component under MEGAHUB_RUNTIME and recheck its digest.",
               revision=row["revision"], binding=spec)

    def backup(engine):
        import rebuild
        revision, pin, license_pin = rebuild._PINS[engine]
        verify(engine, lambda: rebuild._tool(engine),
               "Set MEGAHUB_BACKUP to the directory containing the pinned .exe and .LICENSE.",
               revision=revision, sha256=pin, licenseSha256=license_pin)

    native = {"Git": "git", "Codex CLI": "codex", "matching Codex CLI": "codex",
              "SQLite CLI": "sqlite3", "Node.js": "node", "pinned Node.js": "node"}
    for need in needs:
        if need in native:
            import repair
            name = native[need]
            pin = repair.BINARIES.get(name)
            path = os.environ.get("MEGAHUB_NODE") if name == "node" else None
            if name == "node" and need == "Node.js" and action != "repair-stage":
                pin = os.environ.get("MEGAHUB_NODE_SHA256", "")
                if not re.fullmatch("[a-f0-9]{64}", pin):
                    pin = None
            if path:
                target = host._local(Path(path)) if host._absolute(path) else None
                valid = target and target == Path(path) and target.name.lower() in ("node", "node.exe")
                stage = host._candidate(target, "explicit", pin)["stage"] if valid else "unverified"
            else:
                tools, _, _ = host.selected_tools([name], pins={name: pin} if pin else {})
                stage = tools[name]["stage"]
                if stage == "verified" and (tools[name]["multiple"] or name == "node"):
                    stage = "binding-required"
            fix = ("Bind MEGAHUB_NODE and MEGAHUB_NODE_SHA256 to the reviewed local runtime."
                   if name == "node" else "Verify the native executable and version before using the plan.")
            add(name, stage, fix, sha256=pin)
        elif need == "cryptography":
            module = host._modules()["cryptography"]
            add(need, module["stage"], "Verify the package for this isolated interpreter.",
                version=module["version"])
        elif need in ("restic", "kopia", "chezmoi", "Restic or Kopia"):
            if not windows:
                support = "unsupported"
            if need == "Restic or Kopia":
                backup("restic")
                if checks["restic"]["stage"] != "verified":
                    backup("kopia")
                    if checks["kopia"]["stage"] == "verified":
                        del checks["restic"]
            else:
                backup(need)
        elif need == "matching PostgreSQL utilities":
            import postgres_drill
            if not windows:
                support = "unsupported"
            verify(need, postgres_drill._tools, "Bind MEGAHUB_POSTGRES to the reviewed PostgreSQL bin directory.",
                   files=postgres_drill._PINS)
        elif need in ("Windows x64", "Linux x86_64 or WSL Ubuntu 24.04"):
            if need == "Windows x64":
                if not windows:
                    support = "unsupported"
            elif system != "Linux" or machine != "x86_64":
                add(need, "review", "Verify the isolated Ubuntu 24.04 WSL guest before use.")
        elif need.endswith(" checkout"):
            add(need, original["stage"], "Pass the direct offline parent directory as the last argument.")
        elif need == "pinned skillshare and agentsync binaries":
            runtime("runkids/skillshare")
            runtime("dallay/agentsync")
        elif need == "pinned txcript and pass-the-thread":
            import providers
            runtime("skillsynchq/txcript")
            for package, files in providers.FILES.items():
                def codec_files(files=files):
                    for relative, expected in files.items():
                        require(sha(layout.RUNTIME / relative) == expected, "codec file changed")
                verify("codec: " + package, codec_files,
                       "Bind MEGAHUB_RUNTIME to the reviewed codec files.")
        elif need == "pinned pass-the-thread":
            runtime("Agentryx-ai/pass-the-thread")
        elif need == "pinned agentswap":
            runtime("bojieli/agentswap")
        elif need == "pinned Node.js and Rulesync tree":
            runtime("dyoshikawa/rulesync")
            add("guest Node.js", "review", "Check the pinned Node interpreter inside the isolated guest.")
        elif need in ("pinned Git for Windows", "pinned Git LFS"):
            if not windows:
                support = "unsupported"
            name, pin = (("git-lfs.exe", "7b38b496056a452ef1ce7df3e3b5f18ef5e252c943f754cf22bfddb59ca4db1c")
                         if need == "pinned Git LFS" else
                         ("git.exe", "9c75f3f41eb5686bacde4b7c4fdfcd7970e8b699ee05c8d7a0cc9c8a7ddaffe8"))
            verify(name, lambda: require(sha(layout.PROGRAMS / "Git/ucrt64/bin" / name) == pin, "Git changed"),
                   "Review the Git for Windows distribution and LFS pins.", sha256=pin)
        elif need == "winget-cli":
            if not windows:
                support = "unsupported"
            base = layout.PROGRAMS / "WindowsApps/Microsoft.DesktopAppInstaller_1.30.320.0_x64__8wekyb3d8bbwe"
            for name, pin in (("winget.exe", "2f155b10016ba21f6f4e6311b2ca1bde21bca6c073d947ece4a4bdff95640a47"),
                              ("WindowsPackageManager.dll", "62645f06b56cdae4af6efa01ca69fcb983818ba38e63b25733dee3961e97b90c")):
                verify(name, lambda: require(sha(base / name) == pin, "WinGet changed"),
                       "Check the approved Desktop App Installer version 1.30.320.0.", sha256=pin)
        elif need == "pinned offline archive reader":
            import transcript_archive
            verify(transcript_archive.RUNTIME.name, lambda: transcript_archive.reader_pin(transcript_archive.RUNTIME),
                   "Bind MEGAHUB_DEPENDENCIES to the directory containing the reviewed reader.",
                   sha256=transcript_archive.PIN)
        elif need == "pinned transcript28 renderer, audit and target readers":
            import transcript_tools
            for adapter in transcript_tools.AUDIT:
                verify("audit: " + adapter,
                       lambda: transcript_tools._installed(adapter, layout.RUNTIME / "transcript28"),
                       "Verify the selected audit package under MEGAHUB_RUNTIME/transcript28.")
            add("renderer and target", "review", "Check the chosen conversion direction, renderer and target readers in the plan.")
        elif need in (
                "selected skills", "matching interpreter or binary",
                "Git and verified checkouts for patches, rewinds or Claude output"):
            add(need, "review", "Review the selected action's exact inputs, platform and pins before execution.")
        elif "txcript" in need:
            runtime("skillsynchq/txcript")
        else:
            runtime(source)
    if route["state"] in ("blocked", "excluded"):
        state = route["state"]
    elif support == "unsupported":
        state = "unsupported"
    elif any(c["stage"] != "verified" for c in checks.values()) or original["stage"] in ("missing", "unverified"):
        state = "needs-review"
    else:
        state = "components-verified" if checks else "no-optional-components"
    return dict(state=state, components=checks, host=dict(system=system, architecture=machine,
                support=support, tested=feature["verifiedOS"]), rights="Only approved closed copies. Review the license and plan before execution.",
                effects="Read-only inspection. No setup, profile changes or original program execution.")


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _json(obj):
    return json.dumps(obj, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("ambiguous key")
        result[key] = value
    return result


def _finite(value):
    n = float(value)
    require(math.isfinite(n), "nonfinite")
    return n


def _decode(raw):
    obj = json.loads(raw, object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)
    # Reject escaped lone surrogates as well as invalid input bytes.
    json.dumps(obj, ensure_ascii=False).encode()
    return obj


def _relative(value):
    require(isinstance(value, str) and value and not re.search(r'[\\:\x00-\x1f]', value)
            and all(s and s not in (".", "..") and not s.endswith((" ", "."))
                    and not Path(s).is_reserved() for s in value.split("/")), "unsafe member path")
    return Path(value)


def _ordinary(file):
    transfer._directory(file.parent)
    transfer._ordinary(file)
    require(transfer._owned(file), "different member owner")
    return file


def _root(value):
    path = transfer._path(value)
    homes = {Path.home() / ".codex", Path.home() / ".claude"}
    homes.update(Path(os.environ[k]).resolve() for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR")
                 if os.environ.get(k))
    require(all(not path.is_relative_to(h) and not h.is_relative_to(path) for h in homes),
            "offline export outside live profiles required")
    return path


def _members(cfg):
    files = {k: cfg[k] for k in MEMBERS if k in cfg}
    copies = cfg.get("copies", [])
    require(isinstance(copies, list) and "transcript" in files, "explicit transcript required")
    files.update({f"copy{i}": value for i, value in enumerate(copies)})
    paths = set()
    for spec in files.values():
        require(isinstance(spec, dict) and isinstance(spec.get("sha256"), str)
                and re.fullmatch("[0-9a-f]{64}", spec["sha256"]), "missing member pin")
        path = _relative(spec["path"])
        require(path not in paths and path != Path(".megahub-owner"), "duplicate or reserved member")
        paths.add(path)
    if "wal" in files:
        require("database" in files and files["wal"]["path"] == files["database"]["path"] + "-wal",
                "unbound WAL")
    return files


def _lines(file):
    """JSONL uses LF only. Do not split valid U+2028 or U+0085 inside strings."""
    with file.open("rb") as stream:
        offset = 0
        for line, raw in enumerate(stream, 1):
            try:
                content = raw.decode("utf-8-sig" if line == 1 else "utf-8")
                obj = _decode(content)
                require(isinstance(obj, dict), "not an object")
                error = None
            except MALFORMED as exc:
                obj = None
                if isinstance(exc, json.JSONDecodeError):
                    error = ("ambiguous-line" if exc.msg == "Extra data" else
                             "torn-tail" if not raw.endswith(b"\n") else "invalid-json")
                else:
                    error = ("ambiguous-key" if str(exc) == "ambiguous key" else
                             "unreadable-line" if isinstance(exc, UnicodeError) else "invalid-json")
            yield line, offset, raw, obj, error
            offset += len(raw)


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _obj(value):
    return value if isinstance(value, dict) else {}


def _key(value):
    return value if isinstance(value, str) and value.strip() else None


def _items(record):
    """Logical content blocks, including Codex response_item variants."""
    if record.get("type") == "response_item":
        yield _obj(record.get("payload"))
    msg = _obj(record.get("message"))
    blocks = msg.get("content", record.get("content"))
    if isinstance(blocks, list):
        yield from (b for b in blocks if isinstance(b, dict))


CALLS = ("function_call", "custom_tool_call", "tool_use", "server_tool_use")
RESULTS = ("function_call_output", "custom_tool_call_output", "tool_result", "tool_search_tool_result",
           "web_search_tool_result", "web_fetch_tool_result", "code_execution_tool_result")


class Scan:
    """Collect locations and counts only. Untrusted text never enters the report."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.key = cfg["session"]
        self.codes, self.samples = Counter(), []
        self.pending, self.calls, self.results = {}, set(), set()
        self.parents, self.nodes, self.children = {}, {}, Counter()
        self.partial = False
        self.active, self.background = set(), set()
        self.retry, self.last, self.controls = {}, {}, set()
        self.lines = self.valid = self.match = self.boundaries = self.usage = 0
        self.history_mode = None
        self.projectable = True
        self.frozen = False

    def flag(self, code, line=0, *, member="transcript", loss=False, freeze=False, **where):
        self.codes[code] += 1
        self.projectable &= not loss
        self.frozen |= freeze
        if len(self.samples) < 128:
            self.samples.append(dict(code=code, member=member, line=line, **where))

    def tool(self, item, line):
        kind = item.get("type")
        if kind in CALLS:
            key = _key(item.get("call_id") if kind in CALLS[:2] else item.get("id"))
            if not key or not _key(item.get("name")):
                self.flag("invalid-tool-call", line, loss=True)
                return
            if key in self.calls:
                self.flag("duplicate-tool-id", line, loss=True)
                return
            self.calls.add(key)
            self.pending[key] = (line, kind)
            if kind in CALLS[2:]:
                args = item.get("input")
                if not isinstance(args, dict):
                    self.flag("invalid-tool-input", line, loss=True)
                elif args.get("run_in_background") is True:
                    self.background.add(key)
        elif kind in RESULTS:
            key = _key(item.get("call_id") if kind in RESULTS[:2] else item.get("tool_use_id"))
            if not key or key not in self.pending:
                self.flag("duplicate-result" if key in self.results else "orphan-result", line, loss=True)
                return
            start, call_kind = self.pending.pop(key)
            if (start >= line or (kind in RESULTS[:2] and call_kind + "_output" != kind)
                    or (kind not in RESULTS[:2] and call_kind not in CALLS[2:])):
                self.flag("parallel-result-conflict", line, loss=True, callLine=start)
            self.results.add(key)

    def visit(self, record, line):
        t = _key(record.get("type"))
        p, msg = _obj(record.get("payload")), _obj(record.get("message"))
        event = _key(p.get("type")) if t == "event_msg" else t
        sid = [record[k] for k in ("sessionId", "session_id", "thread_id") if k in record]
        if t == "session_meta":
            sid.append(p.get("id"))
            if line == 1 and self.cfg["format"] == "codex":
                mode = p.get("history_mode", "legacy")
                if mode in ("legacy", "paginated"):
                    self.history_mode = mode
                else:
                    self.flag("unsupported-history-mode", line, loss=True)
            if line != 1 and self.cfg["format"] == "codex":
                self.flag("multiple-session-headers", line, loss=True)
        if "thread_id" in p:
            sid.append(p["thread_id"])
        if any(s != self.key for s in sid):
            self.flag("foreign-session", line, loss=True, freeze=True)
        if self.cfg["format"] == "claude" and t in ("assistant", "user") and not sid:
            self.flag("unidentified-message", line, loss=True, freeze=True)
        self.match += int(self.key in sid)
        if line == 1 and self.cfg["format"] == "codex" and t != "session_meta":
            self.flag("missing-session-header", line, loss=True)
        if not t:
            self.flag("missing-record-type", line, loss=True)
        if t in ("assistant", "user") and self.cfg["format"] == "claude" and "uuid" not in record:
            self.flag("missing-uuid", line, loss=True)
        if "uuid" in record:
            uid = record["uuid"]
            if not _uuid(uid):
                self.flag("invalid-uuid", line, loss=True)
            elif uid in self.nodes:
                self.flag("duplicate-uuid", line, loss=True, firstLine=self.nodes[uid])
            else:
                self.nodes[uid] = line
                self.parents[uid] = (record.get("parentUuid"), record.get("logicalParentUuid"))
                if t in ("assistant", "user") and "parentUuid" not in record:
                    self.flag("missing-parent-field", line, loss=True)
        if t == "compacted" or record.get("subtype") == "compact_boundary" or event == "context_compacted":
            self.boundaries += 1
            if not self.controls:
                self.flag("precompact-history-unverified", line)
        role = _key(msg.get("role")) or _key(p.get("role")) or t
        if role in ("assistant", "user"):
            self.controls.add(role)
        for obj in (record, p, _obj(p.get("thread_settings")), _obj(p.get("sandbox_policy")), msg):
            for name in ("model_provider", "model", "cwd", "writable_roots",
                         "runtime_workspace_roots", "runtimeWorkspaceRoots"):
                if name in obj and obj[name] is not None:
                    self.last[name] = (obj[name], line)
        usage = _obj(msg.get("usage"))
        value = usage.get("input_tokens", _obj(_obj(p.get("info")).get("last_token_usage")).get("total_tokens"))
        if type(value) is int and value >= 0:
            self.usage = value
        items = list(_items(record))
        if self.pending and (any(b.get("type") in CALLS for b in items)
                             or (role == "assistant" and not items and t == "assistant")
                             or event in ("task_complete", "turn_complete", "task_started")):
            # Consecutive calls are valid before the first result of a parallel group.
            if not any(b.get("type") in CALLS for b in items) or self.partial:
                self.flag("incomplete-parallel-group", line, loss=True)
        if not self.pending:
            self.partial = False
        for item in items:
            self.tool(item, line)
            if item.get("type") in RESULTS:
                self.partial = True
        if event == "task_started":
            self.active.add(_key(p.get("turn_id")) or "")
        if event in ("turn_aborted", "task_complete", "turn_complete", "task_aborted"):
            self.active.discard(_key(p.get("turn_id")) or "")
        if event in ("turn_aborted", "task_aborted", "request_aborted", "error") or record.get("isApiErrorMessage"):
            self.flag("request-aborted", line)
        if record.get("subtype") == "api_error" or event in ("retry", "request_retry"):
            retry = p if t == "event_msg" else record
            key = _key(retry.get("requestId")) or _key(retry.get("request_id")) or ""
            number, maximum = retry.get("retryAttempt", retry.get("attempt")), retry.get("maxRetries")
            if (type(number) is not int or number < 1 or number != self.retry.get(key, 0) + 1
                    or (type(maximum) is int and number > maximum)):
                self.flag("retry-sequence", line, loss=True)
            self.retry[key] = number if type(number) is int else 0
        elif (role == "assistant" and not record.get("isApiErrorMessage")) or event == "task_complete":
            self.retry.pop(_key(record.get("requestId")) or _key(p.get("request_id")) or "", None)
        if t in ("task_notification", "task-notification") and record.get("status") in ("completed", "failed", "stopped"):
            self.background.discard(_key(record.get("tool_use_id")))

    def transcript(self, file):
        for line, offset, raw, record, error in _lines(file):
            self.lines = line
            if error:
                self.flag(error, line, loss=True, offset=offset, size=len(raw), sha256=_digest(raw))
                continue
            self.valid += 1
            self.visit(record, line)
        if not self.match or not self.valid:
            self.flag("unbound-session", loss=True, freeze=True)
        for uid, parents in self.parents.items():
            for i, parent in enumerate(parents):
                if parent is None:
                    continue
                line = self.nodes[uid]
                if not _uuid(parent):
                    self.flag("invalid-parent", line, loss=True)
                elif parent not in self.nodes:
                    self.flag("unpersisted-parent" if not i else "missing-logical-parent", line, loss=True)
                elif self.nodes[parent] >= line:
                    self.flag("parent-order-or-cycle", line, loss=True, parentLine=self.nodes[parent])
                elif not i:
                    self.children[parent] += 1
        for uid, count in self.children.items():
            if count > 1:
                self.flag("multiple-branches", self.nodes[uid], count=count)
        for line, _ in self.pending.values():
            self.flag("orphan-call", line, loss=True)
        if self.active or self.background:
            self.flag("in-flight", loss=True, freeze=True)
        if self.retry:
            self.flag("retry-unresolved", loss=True)
        expected = self.cfg.get("expected", {})
        for key, name, code in (("cwd", "cwd", "stale-worktree"), ("model", "model", "model-filter"),
                                ("model_provider", "provider", "provider-filter"),
                                ("writable_roots", "writableRoots", "stale-writable-roots")):
            if name in expected:
                value, line = self.last.get(key, (None, 0))
                if value != expected[name]:
                    self.flag(code, line)
        if "workspaceRoots" in expected:
            value, line = max((self.last.get(k, (None, 0)) for k in
                               ("runtime_workspace_roots", "runtimeWorkspaceRoots")), key=lambda v: v[1])
            if value != expected["workspaceRoots"]:
                self.flag("stale-workspace-roots", line)


def _index(scan, file):
    matches = []
    for line, offset, raw, row, error in _lines(file):
        if error or not _uuid(row.get("id")):
            scan.flag("damaged-index", line, member="index", offset=offset, size=len(raw))
        elif row["id"] == scan.key:
            matches.append(row)
    if not matches:
        scan.flag("absent-index-entry", member="index")
    elif len(matches) > 1:
        scan.flag("multiple-index-entries", member="index", count=len(matches))
    if matches:
        for key in ("thread_name", "updated_at"):
            if key in scan.cfg.get("expected", {}) and scan.cfg["expected"][key] != matches[-1].get(key):
                scan.flag("stale-index-entry", member="index")
    return len(matches)


def _team(scan, file):
    try:
        team = _decode(file.read_bytes())
        require(isinstance(team, dict) and team.get("leadSessionId", team.get("sessionId")) == scan.key,
                "team identity")
        members = team.get("members", team.get("agents"))
        tasks = team.get("tasks", [])
        require(isinstance(members, list) and isinstance(tasks, list), "team schema")
        ids = set()
        for m in members:
            require(isinstance(m, dict), "team member")
            key = _key(m.get("agentId")) or _key(m.get("id"))
            require(key and key not in ids, "team id")
            ids.add(key)
            if (m.get("isActive") is True or (m.get("isActive") is not False
                    and m.get("status") not in ("idle", "done", "stopped", "completed", "shutdown"))):
                scan.flag("active-or-unknown-agent", member="team", freeze=True)
        parents = {}
        for m in members:
            if "parentId" in m and (m["parentId"] not in ids and m["parentId"] != scan.key):
                scan.flag("orphan-agent", member="team", freeze=True)
            if "parentId" in m:
                parents[_key(m.get("agentId")) or _key(m.get("id"))] = m["parentId"]
        verified = {scan.key}
        for child in parents:
            branch = set()
            while child in parents and child not in verified:
                if child in branch:
                    scan.flag("agent-parent-cycle", member="team", freeze=True)
                    break
                branch.add(child)
                child = parents[child]
            verified.update(branch)
        for task in tasks:
            require(isinstance(task, dict), "team task")
            if task.get("owner") not in ids:
                scan.flag("orphan-team-task", member="team", freeze=True)
            if task.get("status") not in ("completed", "cancelled", "deleted"):
                scan.flag("unfinished-team-task", member="team", freeze=True)
        return {"members": len(ids), "tasks": len(tasks)}
    except (TypeError, *MALFORMED):
        scan.flag("unverified-team", member="team", freeze=True)
        return None


def _check_wal(file):
    """SQLite file-format WAL section. Validate sequence, salts and rolling checksums.
    Even a complete sequence does not certify the corresponding database snapshot.
    """
    with file.open("rb") as stream:
        header = stream.read(32)
        if not header:
            return 0
        require(len(header) == 32, "torn WAL header")
        magic, version, page = struct.unpack(">III", header[:12])
        require(magic in (0x377F0682, 0x377F0683) and version == 3007000
                and 512 <= page <= 65536 and page & (page - 1) == 0, "WAL format")
        order = "<II" if magic == 0x377F0682 else ">II"
        a = b = 0

        def update(data):
            nonlocal a, b
            for x, y in struct.iter_unpack(order, data):
                a = (a + x + b) & 0xFFFFFFFF
                b = (b + y + a) & 0xFFFFFFFF
            return struct.pack(">II", a, b)

        require(update(header[:24]) == header[24:], "WAL header checksum")
        count = committed = 0
        while frame := stream.read(24):
            data = stream.read(page)
            require(len(frame) == 24 and frame[8:16] == header[16:24] and len(data) == page
                    and int.from_bytes(frame[:4]) and update(frame[:8] + data) == frame[16:],
                    "incomplete, stale or damaged frame")
            count += 1
            if int.from_bytes(frame[4:8]):
                committed = count
        require(committed == count, "uncommitted WAL tail")
        return count


def _thread_db(scan, db):
    cols = {row[1] for row in db.execute("pragma table_info(threads)")}
    require({"id", "cwd", "rollout_path", "archived"} <= cols, "thread columns")
    names = [name for name in ("cwd", "rollout_path", "model_provider", "model", "archived") if name in cols]
    rows = db.execute("select " + ",".join(names) + " from threads where id=?", (scan.key,)).fetchmany(2)
    if not rows:
        scan.flag("missing-thread-row", member="database")
    elif len(rows) != 1:
        scan.flag("ambiguous-thread-row", member="database")
    else:
        row = dict(zip(names, rows[0]))
        if row["archived"]:
            scan.flag("archived-thread", member="database")
        expected = scan.cfg.get("expected", {})
        for key, name, code in (("cwd", "cwd", "stale-database-root"),
                                ("rollout_path", "rollout", "stale-rollout-path"),
                                ("model_provider", "provider", "database-provider-filter"),
                                ("model", "model", "database-model-filter")):
            wanted = expected.get(name, scan.last.get(key, (None,))[0])
            if wanted is not None and row.get(key) != wanted:
                scan.flag(code, member="database")


def _desktop_db(scan, db):
    cfg = scan.cfg["desktop"]
    if desktop.is_single(cfg["keys"]):
        require(scan.cfg["format"] == "codex", "Codex desktop registration required")
        desktop.read_single(db, cfg, scan.key, scan.cfg["expected"]["cwd"], cfg["host"])
        return
    fields, owner = desktop.desktop_fields(cfg["keys"])
    labels = {}
    for pair, label in fields.items():
        rows = db.execute("select value from settings where scope=? and key=?", pair).fetchmany(2)
        require(len(rows) == 1, "desktop registration")
        labels[label] = _decode(rows[0][0])
    cwd = scan.cfg["expected"]["cwd"]
    legacy = cfg["legacy"]
    project = cfg["projectId"]
    host = cfg["host"] if owner else "local"
    assigned = labels[desktop.ASSIGNMENTS][scan.key]
    if owner:
        require(assigned.get("projectKind") == "local" and assigned.get("projectId") == legacy,
                "assignment")
    else:
        require(assigned in (legacy, project), "assignment")
    require(labels[desktop.ASSOCIATIONS][host][legacy] == project and
            labels["local-projects"][legacy]["rootPaths"] == [cwd] and
            labels[desktop.HINTS][scan.key] == cwd and
            any(_decode(k) == ["local", Path(cwd).as_posix()] for k in labels[desktop.MATRIX]) and
            any(row.get("hostId") == "local" and row.get("root") == cwd
                for row in labels[desktop.PREFS]), "incomplete desktop registration")


def _database(scan, files, name):
    file = files[name]
    sidecars = {suffix for suffix in ("-wal", "-journal", "-shm") if os.path.lexists(str(file) + suffix)}
    if sidecars:
        scan.flag("snapshot-required", member=name)
        if name != "database" or "wal" not in files or sidecars != {"-wal"}:
            scan.flag("unbound-sidecar", member=name, freeze=True)
        return
    try:
        # immutable prevents SQLite from creating sidecars or participating in a live WAL.
        with contextlib.closing(sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("pragma trusted_schema=off")
            db.execute("pragma query_only=on")
            db.execute("pragma temp_store=memory")
            require(db.execute("pragma integrity_check(1)").fetchone() == ("ok",), "integrity")
            table = "threads" if name == "database" else "settings"
            require(db.execute("select type from sqlite_schema where name=?", (table,)).fetchall()
                    == [("table",)], "schema")
            if name == "database":
                _thread_db(scan, db)
            else:
                _desktop_db(scan, db)
    except (sqlite3.Error, TypeError, KeyError, AttributeError, *MALFORMED):
        single = name == "desktop" and desktop.is_single(scan.cfg["desktop"].get("keys"))
        scan.flag("sqlite-unverified" if name == "database" else "desktop-incomplete", member=name,
                  freeze=single)


def _stats(file):
    st = _ordinary(file).stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


@contextlib.contextmanager
def _hold(file):
    """Block conflicting Windows writers and respect POSIX advisory locks."""
    if os.name == "nt":
        import ctypes as c
        from ctypes import wintypes as w
        api = c.WinDLL("kernel32", use_last_error=True)
        handle = api.CreateFileW
        handle.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
        handle.restype = w.HANDLE
        h = handle(str(file), 0x80000000, 1, None, 3, 0x00200000, None)
        if h == c.c_void_p(-1).value:
            raise c.WinError(c.get_last_error())
        try:
            yield
        finally:
            api.CloseHandle(w.HANDLE(h))
    else:
        import fcntl
        with file.open("rb") as src:
            fcntl.flock(src, fcntl.LOCK_SH | fcntl.LOCK_NB)
            yield


def _is_prefix(shorter, longer):
    with shorter.open("rb") as a, longer.open("rb") as b:
        while raw := a.read(CHUNK):
            if b.read(len(raw)) != raw:
                return False
        return bool(b.read(1))


def _inspect(scan, root, specs, holds):
    cfg = scan.cfg
    sources, stats, sizes, seen = {}, {}, {}, set()
    report = {"session": scan.key, "format": cfg["format"], "writes": False}
    duplicate = 0
    for name, spec in specs.items():
        path = root / _relative(spec["path"])
        try:
            stats[name] = _stats(path)
            holds.enter_context(_hold(path))
            require(sha(path) == spec["sha256"], "member pin changed")
            sources[name] = path
            sizes[name] = stats[name][2]
            if spec["sha256"] in seen:
                duplicate += sizes[name]
                scan.flag("duplicate-copy", member=name)
            seen.add(spec["sha256"])
        except FileNotFoundError:
            scan.flag("missing-file", member=name, freeze=True)
        except (PermissionError, OSError):
            scan.flag("access-denied-or-locked", member=name, freeze=True)
    if cfg.get("closed") is not True:
        scan.flag("writer-unverified", freeze=True)
    for lock in cfg.get("locks", []):
        path = root / _relative(lock)
        transfer._directory(path.parent)
        if os.path.lexists(path):
            scan.flag("writer-lock", freeze=True)
    if "transcript" in sources:
        scan.transcript(sources["transcript"])
        size = sizes["transcript"]
        budget = cfg.get("maxBytes", 64 * CHUNK)
        require(type(budget) is int and budget > 0, "byte budget")
        if size > budget:
            scan.flag("oversize-context")
        if "maxAgeDays" in cfg:
            days = cfg["maxAgeDays"]
            require(type(days) is int and days >= 0, "age threshold")
            if time.time_ns() - stats["transcript"][3] > days * 86400 * 10**9:
                scan.flag("old-context")
        report.update(lines=scan.lines, valid=scan.valid, toolCalls=len(scan.calls),
                      results=len(scan.results), boundaries=scan.boundaries,
                      observedInputTokens=scan.usage or None)
    if "baseline" in sources:
        prior = Scan(cfg)
        prior.transcript(sources["baseline"])
        if prior.frozen or not prior.projectable:
            scan.flag("baseline-unverified", member="baseline", freeze=True)
        elif ("transcript" in sources and scan.codes["torn-tail"] == 1
              and prior.lines == scan.lines and scan.valid == scan.lines - 1
              and _is_prefix(sources["transcript"], sources["baseline"])):
            report["verifiedTail"] = True
        elif scan.boundaries and prior.nodes.keys() - scan.nodes.keys():
            scan.flag("precompact-records-missing", member="baseline",
                      count=len(prior.nodes.keys() - scan.nodes.keys()))
        elif prior.lines > scan.lines:
            scan.flag("shorter-than-baseline", member="baseline")
    if "index" in sources:
        report["indexMatches"] = _index(scan, sources["index"])
    if "team" in sources:
        report["team"] = _team(scan, sources["team"])
    if "wal" in sources:
        try:
            report["walFrames"] = _check_wal(sources["wal"])
        except ValueError:
            scan.flag("wal-damaged-or-incomplete", member="wal")
    for name in ("database", "desktop"):
        if name in sources:
            _database(scan, sources, name)
    for name, file in sources.items():
        if stats[name] != _stats(file):
            scan.flag("concurrent-change", member=name, freeze=True)
    report.update(issues=dict(scan.codes), evidence=scan.samples, sizes=sizes, duplicateBytes=duplicate,
                  eligibleForProjection=not scan.frozen and scan.projectable,
                  eligibleForRecovery=not scan.frozen,
                  unchecked=[k for k in ("index", "database", "desktop", "team") if k not in sources],
                  nativeFirst=True)
    if cfg["format"] == "codex":
        lost = {"damaged-index", "absent-index-entry", "multiple-index-entries", "stale-index-entry",
                "missing-thread-row", "stale-rollout-path"}
        report["nativeHistory"] = dict(mode=scan.history_mode, checked=False,
            sidecarsRequired=scan.history_mode == "paginated",
            review="reindex-review" if scan.history_mode == "paginated" or lost.intersection(scan.codes) else None)
    return report, sources, stats


def _pack(pool, file, pin, size, *, restore=None):
    """Deduplicate by raw digest. Check even existing objects before trusting them."""
    blob = pool / (pin + ".gz")
    created = False
    if restore is None and not os.path.lexists(blob):
        with file.open("rb") as src, blob.open("xb") as dst:
            with gzip.GzipFile(filename="", mode="wb", fileobj=dst, mtime=0) as packed:
                shutil.copyfileobj(src, packed, CHUNK)
            dst.flush()
            os.fsync(dst.fileno())
        created = True
    digest, count = hashlib.sha256(), 0
    with gzip.open(_ordinary(blob), "rb") as src:
        while block := src.read(CHUNK):
            count += len(block)
            require(count <= size, "archive length")
            digest.update(block)
            if restore is not None:
                restore.write(block)
    require(count == size and digest.hexdigest() == pin, "archive content changed")
    return blob.stat().st_size if created else 0


def _write(file, data):
    with file.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    require(sha(file) == _digest(data), "readback")
    return _digest(data)


def _projection(file, target, scan, optimize):
    """A reading aid, never native records. Every original line has an address."""
    total = retained = refs = gaps = 0
    limit = scan.cfg.get("referenceBytes", 8192)
    require(type(limit) is int and limit > 0, "reference threshold")
    with target.open("xb") as out:
        for line, offset, raw, record, error in _lines(file):
            total += 1
            if error:
                gaps += 1
                obj = {"kind": "damaged-span", "synthetic": True, "reason": error}
            elif optimize and len(raw) >= limit and (
                    record.get("type") == "progress"
                    or _only_results(record)):
                refs += 1
                obj = {"kind": "archive-reference", "synthetic": True,
                       "links": {k: record[k] for k in ("uuid", "parentUuid", "logicalParentUuid")
                                 if k in record},
                       "resultFor": [b.get("tool_use_id", b.get("call_id")) for b in _items(record)
                                     if b.get("type") in RESULTS]}
            else:
                retained += 1
                out.write(raw.removeprefix(b"\xef\xbb\xbf"))
                continue
            obj.update(line=line, offset=offset, size=len(raw), sha256=_digest(raw))
            ref = _json({"offlineProjection": obj}) + b"\n"
            if optimize and len(ref) >= len(raw):
                refs -= 1
                retained += 1
                out.write(raw)
            else:
                out.write(ref)
        out.flush()
        os.fsync(out.fileno())
    require(total == scan.lines and (not optimize or gaps == 0), "projection coverage")
    # Prove every retained record or span is recoverable, including the final line.
    with target.open("rb") as out:
        for line, offset, raw, record, error in _lines(file):
            projected = _decode(out.readline().decode())
            if not error and record == projected:
                continue
            meta = projected["offlineProjection"]
            require((meta["line"], meta["offset"], meta["size"], meta["sha256"])
                    == (line, offset, len(raw), _digest(raw)), "projection mismatch")
        require(not out.read(1), "extra projection record")
    return dict(lines=total, retained=retained, references=refs, damaged=gaps,
                sha256=sha(target), bytes=target.stat().st_size, replayable=False)


def _only_results(record):
    blocks = list(_items(record))
    if not blocks or not all(b.get("type") in RESULTS for b in blocks):
        return False
    content = _obj(record.get("message")).get("content", record.get("content"))
    return record.get("type") == "response_item" or (isinstance(content, list) and len(content) == len(blocks))


def _reload(base, pool, specs, cfg, key):
    # Recover independently of the export. The original plan fixes all raw
    # hashes. Never allow a manifest to name a destination or change a pin.
    manifest = _decode(_ordinary(base / "archive.json").read_bytes())
    require(manifest["binding"] == key and set(manifest["sizes"]) == set(specs), "archive plan")
    sizes = manifest["sizes"]
    for name, spec in specs.items():
        require(type(sizes[name]) is int and sizes[name] >= 0, "archive size")
        _pack(pool, None, spec["sha256"], sizes[name], restore=_DISCARD)
    target = base / "reload"
    target.mkdir(mode=0o700)
    for name, spec in specs.items():
        file = target / _relative(spec["path"])
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        transfer._directory(file.parent)
        with file.open("xb") as dst:
            _pack(pool, None, spec["sha256"], sizes[name], restore=dst)
            dst.flush()
            os.fsync(dst.fileno())
        require(sha(file) == spec["sha256"], "reload verification")
    result = dict(writes=True, restored=len(specs), bytes=sum(sizes.values()), binding=key,
                  session=cfg["session"], target="doctor/reload", nativeResume=False)
    _write(base / "reload.json", _json(result))
    return result


class _Discard:
    def write(self, block):
        pass


_DISCARD = _Discard()


def run(plan, action):
    """Return JSON-compatible findings without payload text. Never inspect a live home."""
    with contextlib.ExitStack() as holds:
        return _run(plan, action, holds)


def _run(plan, action, holds):
    require(action in READ + WRITE and plan.get("schema") == 1, "doctor action or schema")
    cfg = plan["doctor"]
    require(isinstance(cfg, dict) and cfg["format"] in ("codex", "claude")
            and identity(cfg["session"]) == cfg["session"], "exact session required")
    root, journal = _root(cfg["root"]), _root(plan["journal"])
    require(not journal.is_relative_to(root) and not root.is_relative_to(journal), "journal overlap")
    transfer._directory(journal)
    specs = _members(cfg)
    base, pool = journal / "doctor", journal / "doctor/objects"
    key = _digest(json.dumps([plan["owner"], cfg], sort_keys=True, ensure_ascii=True).encode())
    if action == "reload":
        transfer._directory(pool)
        return _reload(base, pool, specs, cfg, key)
    transfer._directory(root)
    require(plan["owner"].strip() and _ordinary(root / ".megahub-owner").read_text("utf8").strip()
            == plan["owner"], "offline owner mismatch")
    scan = Scan(cfg)
    result, files, stats = _inspect(scan, root, specs, holds)
    result["action"] = action
    if action in READ:
        return result
    require(not scan.frozen, "unsafe source, writer or team; inspect doctor evidence")
    require(action != "treat" or scan.projectable, "ambiguous or damaged session; recover first")
    if not os.path.lexists(base):
        base.mkdir(mode=0o700)
    transfer._directory(base)
    if not os.path.lexists(pool):
        pool.mkdir(mode=0o700)
    transfer._directory(pool)
    manifest = _json(dict(binding=key, sizes=result["sizes"]))
    if os.path.lexists(base / "archive.json"):
        require(_ordinary(base / "archive.json").read_bytes() == manifest, "archive binding")
    archive_bytes = sum(_pack(pool, file, specs[name]["sha256"], stats[name][2])
                        for name, file in files.items())
    if not os.path.lexists(base / "archive.json"):
        _write(base / "archive.json", manifest)
    target = base / action
    target.mkdir(mode=0o700)
    projection = _projection(files["transcript"], target / "projection.jsonl", scan, action == "treat")
    # This side index is a new, private lookup. Never edit or merge a client index.
    lookup = dict(session=scan.key, source=specs["transcript"]["sha256"], projection=projection,
                  nativeIndex=False, format=cfg["format"])
    if "baseline" in files:
        lookup["separateHistory"] = specs["baseline"]["sha256"]
    if action == "recover" and result.get("verifiedTail") and cfg.get("recoverTail") is True:
        # A separately pinned same-session backup must differ only in the
        # suffix of the final damaged line. Never splice in a divergent turn.
        completed = target / "verified-tail.jsonl"
        with files["baseline"].open("rb") as src, completed.open("xb") as dst:
            shutil.copyfileobj(src, dst, CHUNK)
            dst.flush()
            os.fsync(dst.fileno())
        require(sha(completed) == specs["baseline"]["sha256"], "tail readback")
        lookup["recoveredTailSha256"] = result["recoveredTailSha256"] = specs["baseline"]["sha256"]
    pin = _write(target / "lookup.json", _json(lookup))
    for name, file in files.items():
        require(stats[name] == _stats(file) and sha(file) == specs[name]["sha256"], "source drift")
    require(not any(os.path.lexists(root / _relative(path)) for path in cfg.get("locks", [])), "writer appeared")
    result.update(writes=True, projection=projection, archiveAddedBytes=archive_bytes,
                  contextBytesSaved=result["sizes"]["transcript"] - projection["bytes"],
                  lookupSha256=pin, target="doctor/" + action, binding=key)
    _write(target / "receipt.json", _json(result))
    return result
