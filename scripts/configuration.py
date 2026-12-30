"""Offline, bidirectional Codex/Claude configuration proposals. No activation."""
import portable_layout as layout
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tomllib

from resources import _check, _direct, _owned, _path, _sha

# Scopes start at the project or at a private mirror of the user's home.
_SKILLS = {"codex": ".agents/skills", "claude": ".claude/skills"}
_RULES = {"codex": "AGENTS.md", "claude": "CLAUDE.md"}
_EVENTS = {"PreToolUse", "PostToolUse", "Stop", "SessionStart", "UserPromptSubmit",
           "PreCompact", "PostCompact", "SubagentStart", "SubagentStop"}
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}")
_SECRET = re.compile(
    r"(?i)(?:api[ _-]?key|access[ _-]?key|password|passwd|secret|credential|authorization|"
    r"bearer\s+|token|private[ _-]?key|session[ _-]?id|ctx7sk-|sk-[a-z0-9_-]{16,}|"
    r"gh[pousr]_|github_pat_|AKIA[A-Z0-9]{16}|eyJ[\w-]{8,}\.|"
    r"[\w+.-]+://[^/\s]+@|[\w+.-]+://[^\s]*[?#]|-----BEGIN |"
    r"[\w+/-]{48,}={0,2})")
_LIMIT = 2 * 1024 * 1024


# Rules, agents and skill documentation remain inert proposals. Executable
# fields, handoffs and patch review keep their stricter, host-independent rules.
_PROSE_SECRET = re.compile(
    r"(?i)(?:api[ _-]?key|access[ _-]?key|password|passwd|secret|credential|authorization|"
    r"token|private[ _-]?key|session[ _-]?id|cookie|signature)"
    r"""["'\x60*]*\s*(?:[:=]|\bis\b)\s*\S"""
    r"|(?:--(?:password|token|api-key)|\bbearer)\s+\S+|ctx7sk-|sk-[a-z0-9_-]{16,}|"
    r"\b(?:xox[baprs]-|glpat-|npm_|pypi-)[a-z0-9_-]{12,}|"
    r"\b(?:password|passwd|api[ _-]?key|token|secret)\s+(?:[\w+/=-]{12,}|(?=[\w+/=-]*\d)[\w+/=-]+)|"
    r"\b(?:password|passwd|secret|token)\s+for\s+[^\r\n]{1,128}?\s+is\s+\S+|"
    r"gh[pousr]_|github_pat_|AKIA[A-Z0-9]{16}|eyJ[\w-]{8,}\.|"
    r"[\w+.-]{1,32}://[^/\s]+@|-----BEGIN |[?&](?:code|key|auth|sig|jwt|pwd|pass)=")
_OPAQUE = re.compile(r"[\w+/-]{48,}={0,2}")
_CHECKSUM = re.compile(r"(?i)(?:[a-f0-9]{64}|[a-f0-9]{96}|[a-f0-9]{128})")


def _safe_prose(value):
    return (isinstance(value, str) and "\0" not in value and not _PROSE_SECRET.search(value)
            and all(_CHECKSUM.fullmatch(m[0]) for m in _OPAQUE.finditer(value)))


def _sensitive_member(rel, *, document=False):
    # A slash may occur in encoded secrets, but joining fixed layout names and
    # a normal skill identifier must not turn a SKILL.md path into a credential.
    parts = PurePosixPath(rel).parts
    if len(parts) >= 4 and parts[0] in (".codex",".agents",".claude") and parts[1] == "skills":
        name = parts[2]
        if document and _NAME.fullmatch(name):
            # Keep credential-shaped filenames blocked. A public skill name
            # can still describe a concept such as tokenization.
            return bool(_PROSE_SECRET.search(name) or _OPAQUE.search(name)
                        or _SECRET.search("/".join(parts[3:])))
        return bool(_SECRET.search(name) or _SECRET.search("/".join(parts[3:])))
    return bool(_SECRET.search(rel))


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _plan_digest(plan):
    # The same confirmation token as migrate.digest, without importing the coordinator.
    return _digest(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode())


def _json(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def _unique(items):
    result = dict(items)
    _check(len(items) == len(result), "duplicate configuration key")
    return result


def _jsonc(text):
    """Mask comments outside strings. Do not join tokens or relax JSON values."""
    out, i = [], 0
    if text.startswith("\ufeff"):
        out.append(" ")
        i = 1
    while i < len(text):
        if text[i] == '"':
            start = i
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
            _check(i < len(text), "unterminated string")
            i += 1
            out.append(text[start:i])
        elif text.startswith("//", i):
            start_comment = i
            i += 2
            while i < len(text) and text[i] not in "\r\n":
                i += 1
            out.append(" " * (i - start_comment))
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            _check(end >= 0, "unterminated comment")
            out.append(re.sub(r"[^\r\n]", " ", text[i:end + 2]))
            i = end + 2
        elif text[i] in " \t\r\n":
            out.append(text[i])
            i += 1
        else:
            if text[i] in "}]":
                j = len(out) - 1
                while j >= 0 and out[j].isspace():
                    j -= 1
                if j > 0 and out[j] == ",":
                    k = j - 1
                    while k >= 0 and out[k].isspace():
                        k -= 1
                    _check(k >= 0 and out[k] not in ("[","{",","), "missing value")
                    out[j] = " "
            out.append(text[i])
            i += 1
    return "".join(out)


def _document(text, toml):
    try:
        obj = tomllib.loads(text) if toml else json.loads(_jsonc(text) if isinstance(text,str) else text, object_pairs_hook=_unique, parse_constant=lambda _: _check(False, "invalid number"))
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid JSON at line {error.lineno}, column {error.colno}") from None
    except (ValueError, RecursionError):
        raise ValueError("invalid or ambiguous configuration") from None
    _check(isinstance(obj, dict), "configuration object expected")
    return obj


def _project_checks(raw):
    """Check selected supermodo fields without returning any setting values."""
    try:
        obj = _document(raw.decode("utf-8-sig"), False)
    except UnicodeDecodeError:
        raise ValueError("configuration is not UTF-8") from None
    version = obj.get("configVersion")
    _check(type(version) is int and version == 1, "unsupported configVersion")
    commands = obj.get("commands", {})
    allowed = {"test", "testUnit", "testAll", "lint", "coverage", "mutation",
               "docsCheck", "docsGenerate"}
    _check(isinstance(commands, dict) and commands.keys() <= allowed and
           all(isinstance(args, list) and args and
               all(isinstance(arg, str) and arg.strip() for arg in args)
               for args in commands.values()), "invalid commands or argument list")
    workspace = obj.get("workspace", {})
    _check(isinstance(workspace, dict) and workspace.keys() <= {"worktree"}
           and type(workspace.get("worktree", False)) is bool, "invalid workspace")
    coverage = obj.get("coverage", {})
    _check(isinstance(coverage, dict) and coverage.keys() <= {"target"}
           and type(coverage.get("target", 1)) is int
           and 1 <= coverage.get("target", 1) <= 100, "invalid coverage")
    return dict(configVersion=1, commandCount=len(commands),
                uncheckedFields=len(obj.keys() - {"configVersion", "commands", "workspace", "coverage"}))


def _layout(host, scope):
    root = f".{host}/" if scope == "global" else ""
    return {"rule": root + _RULES[host], "skills": _SKILLS[host],
            "agents": f".{host}/agents",
            "mcp": (".codex/config.toml" if host == "codex" else
                    ".claude.json" if scope == "global" else ".mcp.json"),
            "hooks": ".codex/hooks.json" if host == "codex" else ".claude/settings.json"}


def _safe_text(value):
    return (isinstance(value, str) and "\0" not in value and not _SECRET.search(value)
            and not re.search(r"(?i)(?:[A-Z]:[\\/]|/(?:Users|home)/|~[/\\]|\$\{?\w+)", value))


def _hooks(obj):
    """Only direct event equivalents. No trust, match rewrites, env or permission hooks."""
    _check(isinstance(obj, dict), "hooks object expected")
    result = {}
    for event, groups in obj.items():
        if event not in _EVENTS or not isinstance(groups, list) or not groups:
            continue
        def supported(group):
            if (not isinstance(group, dict) or set(group) - {"matcher", "hooks"} or
                    not _safe_text(group.get("matcher", ""))):
                return False
            actions = group.get("hooks")
            return (isinstance(actions, list) and actions and
                    all(isinstance(a, dict) and set(a) == {"type", "command"}
                        and a["type"] == "command" and _safe_text(a["command"])
                        and a["command"].strip() for a in actions))
        if all(supported(g) for g in groups):
            result[event] = groups
    return result


def _mcp(obj, destination):
    """Skip whole servers with auth, constraints, trust state, or host-specific transport."""
    _check(isinstance(obj, dict), "MCP object expected")
    servers = {}
    for name, spec in obj.items():
        if (not _NAME.fullmatch(name) or not _safe_text(name) or not isinstance(spec, dict)
                or set(spec) - {"command", "args", "type"} or spec.get("type", "stdio") != "stdio"):
            continue
        command, args = spec.get("command"), spec.get("args", [])
        if (not _safe_text(command) or not _NAME.fullmatch(command) or not isinstance(args, list)
                or not all(_safe_text(a) and not re.search(
                    r"(?:^|[=\s:,;'\"])(?:[/\\]|\.\.(?:[/\\]|$)|\.[/\\]|~(?:[/\\]|$))"
                    r"|%[^%]+%|(?:^|[/\\])\.\.(?:[/\\]|$)|[\x00-\x1f]", a) for a in args)):
            continue
        servers[name] = dict(command=command, args=args)
    if not servers:
        return None, len(obj)
    if destination == "claude":
        return _json({"mcpServers": servers}), len(obj) - len(servers)
    text = "".join(f"[mcp_servers.{key}]\ncommand = {json.dumps(spec['command'], ensure_ascii=False)}\n"
                   f"args = {json.dumps(spec['args'], ensure_ascii=False)}\n"
                   for key, spec in sorted(servers.items()))
    _check(tomllib.loads(text)["mcp_servers"] == servers, "MCP roundtrip")
    return text.encode(), len(obj) - len(servers)


def _markdown(text):
    """Read only flat string metadata, never YAML tags, aliases or nested mappings."""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text
    header, sep, body = text[4:].partition("\n---\n")
    if not sep:
        return None, text
    meta = {}
    for line in header.splitlines():
        key, sep, value = line.partition(":")
        value = value.strip()
        if not sep or not _NAME.fullmatch(key) or not value or key in meta:
            return None, text
        if value[0] == '"':
            try:
                value = json.loads(value)
            except ValueError:
                return None, text
        elif value[0] in ">|&*!{[":
            return None, text
        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1].replace("''", "'")
        if not isinstance(value, str):
            return None, text
        meta[key] = value
    return meta, body


def _agent(text, source, name):
    if source == "codex":
        fields = _document(text, True)
        body = fields.pop("developer_instructions", None)
    else:
        fields, body = _markdown(text)
    if (not fields or set(fields) != {"name", "description"} or fields["name"] != name
            or not _safe_prose(fields["description"]) or not _safe_prose(body) or not body.strip()):
        return None
    description = json.dumps(fields["description"], ensure_ascii=False)
    if source == "codex":
        return f'---\nname: "{name}"\ndescription: {description}\n---\n{body}'.encode()
    return (f'name = "{name}"\ndescription = {description}\n'
            f'developer_instructions = {json.dumps(body, ensure_ascii=False)}\n').encode()


def _translate(src, dst, rel, raw, source):
    """Return one inert proposal, or a reference-only exclusion. Never pass through settings."""
    destination = "codex" if source == "claude" else "claude"
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("configuration is not UTF-8") from None
    parts = PurePosixPath(rel).parts
    if rel in (src["hooks"], src["mcp"]):
        obj = _document(text, rel.endswith(".toml"))
        if rel == src["hooks"]:
            hooks = _hooks(obj.get("hooks", {}))
            dropped = len(obj.get("hooks", {})) - len(hooks) + len(obj.keys() - {"hooks"})
            return "hooks", dst["hooks"], _json({"hooks": hooks}) if hooks else None, dropped
        key = "mcpServers" if source == "claude" else "mcp_servers"
        proposal, dropped = _mcp(obj.get(key, {}), destination)
        return "mcp", dst["mcp"], proposal, dropped + len(obj.keys() - {key})
    if not _safe_prose(text):
        return "possible-secret-or-binary", None, None, 1
    if re.search(r"(?m)^\s*@(?:[~./]|\w.*\.(?:md|txt)\b)", text):
        return "external-instruction-include", None, None, 1
    if source == "claude" and len(parts) == 3 and rel.startswith(".claude/rules/") and rel.endswith(".md"):
        # Never turn a scoped rule into a global rule.
        if not text.lstrip().startswith("---"):
            return "rule", dst["rule"], raw, 0
    if rel == src["rule"] or (source == "claude" and rel == ".claude/CLAUDE.md"):
        return "instructions", dst["rule"], raw, 0
    if len(parts) == 3 and "/".join(parts[:2]) == src["agents"]:
        stem = PurePosixPath(rel).stem
        if _NAME.fullmatch(stem) and parts[-1] == stem + (".md" if source == "claude" else ".toml"):
            data = _agent(text, source, stem)
            return "agent", dst["agents"] + "/" + stem + (".toml" if source == "claude" else ".md"), data, int(data is None)
    if len(parts) == 3 and rel.endswith(".md") and "/".join(parts[:2]) == (
            ".claude/commands" if source == "claude" else ".codex/prompts"):
        stem = PurePosixPath(rel).stem
        meta, body = _markdown(text)
        if (_NAME.fullmatch(stem) and meta is not None and not set(meta) - {"description"}
                and _safe_prose(meta.get("description", "")) and not re.search(r"(?m)^\s*!|!\x60", body)):
            if destination == "claude":
                return "prompt", ".claude/commands/" + parts[-1], raw, 0
            desc = json.dumps(meta.get("description", stem), ensure_ascii=False)
            skill = f'---\nname: "{stem}"\ndescription: {desc}\n---\n{body}'
            return "command", f"{dst['skills']}/{stem}/SKILL.md", skill.encode(), 0
    if len(parts) >= 4 and ("/".join(parts[:2]) == src["skills"] or
                           source == "codex" and parts[:2] == (".codex", "skills")):
        if _NAME.fullmatch(parts[2]) and rel.endswith((".md", ".txt")):
            if parts[3:] == ("SKILL.md",):
                meta, _ = _markdown(text)
                if (meta is None or set(meta) - {"name", "description"}
                        or not all(map(_safe_prose, meta.values())) or meta.get("name", parts[2]) != parts[2]):
                    return "skill-host-metadata", None, None, 1
            return "skill", dst["skills"] + "/" + "/".join(parts[2:]), raw, 0
    return "host-only", None, None, 1


def _validate(plan):
    cfg = plan["configuration"]
    _check(type(cfg.get("requireNative",False)) is bool and set(cfg) - {"requireNative"} == {"source", "target", "from", "to", "scope", "files"} and
           {cfg["from"], cfg["to"]} == {"codex", "claude"} and cfg["scope"] in ("project", "global"),
           "configuration scope or direction")
    _check(isinstance(plan["owner"], str) and plan["owner"].strip() == plan["owner"]
           and plan["owner"], "configuration owner")
    _check(isinstance(cfg["files"], dict) and 0 < len(cfg["files"]) <= 4096, "explicit files required")
    root, target, journal = map(_path, (cfg["source"], cfg["target"], plan["journal"]))
    _direct(journal, True)
    _check(not any(x.name.casefold() in {".codex", ".claude", ".agents", ".git"}
                   and not (x.name.casefold()==".codex" and journal.is_relative_to(x/"worktrees"))
                   for x in (journal,*journal.parents)), "profile journal")
    for folder in (target,journal):
        _check(not any(folder.is_relative_to(home) or home.is_relative_to(folder)
                       for home in layout.profiles()), "profile or active client target")
    _owned(target.parent, plan["owner"])
    for a, b in ((root, target), (root, journal), (target, journal)):
        _check(not (a.is_relative_to(b) or b.is_relative_to(a)), "overlapping configuration roots")
    for parent in (target, *target.parents):
        if parent.name.casefold() == ".codex" and target.is_relative_to(parent / "worktrees"):
            continue
        _check(parent.name.casefold() not in {".codex", ".claude", ".agents", ".git"},
               "profile target")
    _check(target != Path.home(), "profile target")
    return cfg, root, target, journal / "configuration-v1.json"


def _build(plan, cfg, root):
    _owned(root, plan["owner"])
    src, dst = (_layout(cfg[key], cfg["scope"]) for key in ("from", "to"))
    rows, output, seen = [], {}, set()
    instructions = []
    total = 0
    for rel, pin in sorted(cfg["files"].items()):
        path = _path(rel, True)
        _check(path.as_posix() == rel and "\\" not in rel and
               all(re.fullmatch(r"[a-zA-Z0-9._-]+", s) for s in path.parts)
               and not _sensitive_member(rel, document=True), "unsafe member")
        project_config = cfg["scope"] == "project" and rel == "skills.config.json"
        _check(project_config or rel in (src["rule"], src["hooks"], src["mcp"]) or
               (cfg["from"] == "claude" and rel == ".claude/CLAUDE.md") or
               rel.startswith((src["skills"] + "/", src["agents"] + "/",
                               f".{cfg['from']}/rules/", ".claude/commands/" if cfg["from"] == "claude"
                               else ".codex/prompts/")) or
               (cfg["from"] == "codex" and rel.startswith(".codex/skills/")), "unsupported configuration file")
        _check(path.suffix in {".md", ".txt", ".toml", ".rules", ".json"} and
               path.name.lower() not in {"auth.json", "credentials.json", "settings.local.json"}
               and all(not part.startswith(".") for part in path.parts[1:]), "unsafe configuration type")
        handle = _direct(root / path)
        size = handle.stat().st_size
        total += size
        _check(size <= _LIMIT and total <= _LIMIT * 16, "configuration too large")
        raw = handle.read_bytes()
        _check(len(raw) == size and _digest(raw) == pin, "configuration input changed")
        if project_config:
            rows.append(dict(source=rel, sha256=pin, kind="project-check", omitted=1,
                             checks=_project_checks(raw)))
            continue
        kind, dest, content, omitted = _translate(src, dst, rel, raw, cfg["from"])
        row = dict(source=rel, sha256=pin, kind=kind, omitted=omitted)
        if kind in ("instructions", "rule"):
            instructions.append((row, content))
        elif content is not None:
            _check(dest.casefold() not in seen, "configuration target collision")
            seen.add(dest.casefold())
            # Even a new package inside a workspace must not expose discoverable files.
            name = "quarantine/" + dest + ".proposal"
            output[name] = content
            row.update(destination=dest, proposal=name, outputSha256=_digest(content))
        rows.append(row)
    if instructions:
        _check(sum(row["kind"] == "instructions" for row, _ in instructions) <= 1,
               "configuration target collision")
        instructions.sort(key=lambda it: (it[0]["kind"] != "instructions", it[0]["source"]))
        content = b"\n\n".join(raw for _, raw in instructions)
        name = "quarantine/" + dst["rule"] + ".proposal"
        output[name] = content
        for row, _ in instructions:
            row.update(destination=dst["rule"], proposal=name, outputSha256=_digest(content))
    report = dict(schema=1, plan=_plan_digest(plan), activated=False,
                  direction=[cfg["from"], cfg["to"]], scope=cfg["scope"],
                  files=rows, proposals=len(output), omissions=sum(r["omitted"] for r in rows))
    return report, output


def _write(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    _check(_sha(path) == _digest(data), "configuration write changed")


def _check_package(target, receipt, plan):
    # Compare the complete tree, including unanticipated directories, before rollback.
    data = _direct(receipt).read_bytes()
    report = _document(data, False)
    _check(report["plan"] == _plan_digest(plan), "different configuration plan")
    expected = {"manifest.json": _digest(data)}
    for row in report["files"]:
        if "proposal" in row:
            expected[row["proposal"]] = row["outputSha256"]
    dirs = {s.as_posix() for key in expected for s in PurePosixPath(key).parents}
    stack, found = [target], set()
    while stack:
        folder = _direct(stack.pop(), True)
        for p in folder.iterdir():
            rel = p.relative_to(target).as_posix()
            if stat.S_ISDIR(p.lstat().st_mode):
                _check(rel in dirs, "unexpected configuration directory")
                stack.append(p)
            else:
                _check(rel in expected and _sha(p) == expected[rel], "configuration drift")
                found.add(rel)
    _check(found == set(expected), "configuration incomplete")
    return report



# Invoke only the pinned project-local native operations. Neither program sees
# the donor profile, its hooks or the recipient. Reuse verified output below.
_NATIVE = {
    "chasepd/AgentSync": ("47/agentsync.exe", "f8de9d8c6491a530e8772d341b7a9b38a584e086247ac1a84cfcbfccb21b7489"),
    "runkids/skillshare": ("5/skillshare.exe", "df130ce4dfffc2dbbe35d19853c9fe27fc5c97d297ce2aec39542ef8594ce30e"),
}


def _native_stage(cfg, report, output, journal):
    import subprocess
    import tempfile
    from native import clean
    tools = layout.RUNTIME/"config28"
    rules, skills = {}, {}
    for name in output:
        dest = name.removeprefix("quarantine/").removesuffix(".proposal")
        if dest == _layout(cfg["to"], cfg["scope"])["rule"]:
            rules[name] = _RULES[cfg["from"]]
        elif dest.startswith(_SKILLS[cfg["to"]] + "/"):
            skills[name] = dest[len(_SKILLS[cfg["to"]]) + 1:]
    receipts = []
    for program, selected in zip(_NATIVE, (rules, skills)):
        if not selected:
            continue
        rel, pin = _NATIVE[program]
        path = tools/rel
        if not path.is_file() and not cfg.get("requireNative"):
            receipts.append(dict(program=program, status="not-installed"))
            continue
        _check(_sha(_direct(clean(path))) == pin, "native configuration binary changed")
        with tempfile.TemporaryDirectory(dir=journal) as temp:
            box = Path(temp)
            work = box/"project"
            work.mkdir(mode=0o700)
            env = {k:v for k,v in os.environ.items() if k.upper() in ("WINDIR","SYSTEMROOT","PATHEXT")}
            env.update({k:str(box) for k in ("USERPROFILE","HOME","TMP","TEMP","APPDATA",
                       "LOCALAPPDATA","XDG_CONFIG_HOME","XDG_CACHE_HOME")})
            env.update(CI="true", NO_COLOR="1", DO_NOT_TRACK="1", SKILLSHARE_NO_UPDATE_CHECK="1")
            def invoke(*args):
                z = subprocess.run([path,*args], cwd=work, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
                _check(z.returncode == 0, "native configuration operation refused")
                return z.stdout
            if selected is rules:
                source = work
            else:
                invoke("init", "-p", "--targets", cfg["to"], "--mode", "copy")
                source = work/".skillshare/skills"
            for name, part in selected.items():
                target = source/part
                target.parent.mkdir(mode=0o700,exist_ok=True, parents=True)
                _write(target, output[name])
            if selected is skills:
                scanner = tools/"45/agentsync.exe"
                if scanner.exists() or cfg.get("requireNative"):
                    audit_pin = "6b3b1eda5423aaabe0ba8bcc8c7698b081b5ce851dd1ee4cb10fd28c651e4610"
                    _check(_sha(_direct(clean(scanner))) == audit_pin, "native scanner changed")
                    # One private input, moved between tools without duplication.
                    check_root = box/"check"
                    audit_tree = check_root/".agents/skills"
                    audit_tree.parent.mkdir(mode=0o700,parents=True)
                    from hub_install import _move
                    _move(source,audit_tree)
                    z = subprocess.run([scanner,"audit","--all","--format","json"],
                        cwd=check_root, env=env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
                    _check(z.returncode == 0, "native skill scan failed")
                    report_data = json.loads(z.stdout)
                    coverage = report_data["coverage"]
                    _check(not report_data["summary"]["error"] and not report_data["scan_errors"],
                           "native skill scan incomplete or findings require review")
                    complete = (report_data["status"]=="complete" and not coverage["files_skipped"]
                                and coverage["files_scanned"] == len(selected))
                    _check(complete or not cfg.get("requireNative"), "incomplete native audit")
                    report["nativeAudit"] = dict(program="dallay/agentsync", sha256=audit_pin,
                        complete=complete, coverage=coverage, findings=report_data["summary"])
                    from hub_install import _move
                    _move(audit_tree,source)
            if selected is rules:
                scan = json.loads(invoke("scan", "--scope", "project", "--json"))
                agents = sorted({row["agent"] for row in scan["resources"]
                                 if row["scope"] == "project" and row["kind"] == "rule_set"
                                 and row["path"] == _RULES[cfg["from"]]})
                _check(scan["scope"] == "project" and cfg["from"] in agents, "native rule scan mismatch")
                report["agentScan"] = dict(agents=agents, rule=_RULES[cfg["from"]])
                invoke("sync", "--all", "--from", cfg["from"], "--to", cfg["to"], "--write")
            else:
                expected = sorted({part.split("/")[0] for part in selected.values()
                                   if part.count("/") == 1 and part.endswith("/SKILL.md")})
                if expected and all(part.split("/")[0] in expected for part in selected.values()):
                    def inspect_diff():
                        targets = json.loads(invoke("diff", "-p", "--json"))["targets"]
                        _check(len(targets) == 1 and targets[0]["name"] == cfg["to"], "skill target drift")
                        return targets[0]
                    listing = json.loads(invoke("list", "-p", "--json"))
                    _check(sorted(row["relPath"] for row in listing) == expected, "skill list mismatch")
                    audit = json.loads(invoke("audit", "-p", "--json"))["results"]
                    _check(sorted(row["skillName"] for row in audit) == expected, "skill audit mismatch")
                    pending = inspect_diff()
                    _check(not pending["synced"] and sorted(row["name"] for row in pending["items"]
                           if row["action"] == "add") == expected, "skill diff mismatch")
                    report["skillshare"] = dict(names=expected, additions=len(expected),
                        audit=[dict(name=row["skillName"], risk=row["riskScore"],
                                    findings=len(row["findings"] or ())) for row in audit])
                check = json.loads(invoke("sync", "-p", "--json"))
                if "skillshare" in report:
                    after = inspect_diff()
                    _check(after["synced"] and not after["items"], "skill copy differs")
                    report["skillshare"]["remaining"] = 0
                _check(check["targets"] == 1 and not check["dry_run"] and check["details"][0]["mode"] == "copy",
                       "no native skill copy")
            checked = 0
            for name in selected:
                rel = name.removeprefix("quarantine/").removesuffix(".proposal")
                dest = work/(_RULES[cfg["to"]] if selected is rules else rel)
                if dest.is_file():
                    data = _direct(dest).read_bytes()
                    if data == output[name]:
                        output[name] = data
                        checked += 1
            _check(checked == len(selected) or not cfg.get("requireNative"), "native conversion not lossless")
            receipts.append(dict(program=program, sha256=pin, selected=len(selected), exact=checked,
                                 preserved=len(selected)-checked, status="compared"))
    report["native"] = receipts


def run(plan, action):
    """Use through the coordinator for plan confirmation, audit and writer exclusion."""
    _check(action in ("config-review", "config-stage", "config-check", "config-rollback"),
           "unknown configuration action")
    cfg, root, target, receipt = _validate(plan)
    if action in ("config-review", "config-stage"):
        report, output = _build(plan, cfg, root)
        _check(not os.path.lexists(target) and not os.path.lexists(receipt), "configuration already exists")
        if action == "config-review":
            return dict(report, writes=False)
        _check(output, "no safe configuration proposals")
        # No client reads these proposals. Keep the sources and independent receipt intact.
        _native_stage(cfg, report, output, receipt.parent)
        target.mkdir(mode=0o700)
        for name, content in output.items():
            dest = target / name
            dest.parent.mkdir(mode=0o700,parents=True, exist_ok=True)
            _direct(dest.parent, True)
            _write(dest, content)
        _write(target / "manifest.json", _json(report))
        _write(receipt, _json(report))
    report = _check_package(target, receipt, plan)
    if action == "config-rollback":
        backup = target.with_name(".megahub-rolled-back-" + report["plan"][:16])
        _check(not os.path.lexists(backup), "configuration rollback already exists")
        from hub_install import _move
        _move(target,backup)
        _check_package(backup, receipt, plan)
        return dict(report, preservedAt=str(backup), rolledBack=True)
    return dict(report, verified=True)

