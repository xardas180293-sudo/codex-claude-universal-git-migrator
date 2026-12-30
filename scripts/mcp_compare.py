# mcp_compare.py
"""MCP-Konfigurationsabgleich: rein in-memory, keine Prozesse, kein Netz."""
import re

FIELDS = {
    "mcpServers": {"type", "command", "args", "env", "url", "headers", "disabled"},
    "mcp_servers": {"command", "args", "env", "env_vars", "url", "http_headers",
                    "env_http_headers", "bearer_token_env_var", "enabled"},
}
# Bewusst kleine Freigabeliste. Erweiterungen nur nach Prüfung.
SAFE_ARGS = frozenset({"--stdio", "stdio", "--read-only", "--no-color", "--quiet"})
# Shells, Interpreter und Starter sind auch dann gesperrt, wenn sie verfügbar sind.
RUNNERS = frozenset(
    "sh bash zsh fish dash ksh csh cmd powershell pwsh wsl python pythonw py node "
    "deno bun ruby perl php java lua dotnet npm npx pnpm yarn uv uvx pipx docker "
    "podman env sudo doas xargs busybox nohup osascript mshta wscript cscript "
    "rundll".split())
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}")
ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
PROGRAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}")
SECRET = re.compile(r"(?i)(sk[-_]|gh[pousr]_|github_pat_|glpat-|xox|akia|eyj)")
REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

class _Bad(Exception):
    pass

def _need(ok, code):
    if not ok:
        raise _Bad(code)

def _safe(value, pattern=NAME):
    return (isinstance(value, str) and bool(pattern.fullmatch(value))
            and not SECRET.match(value))

def _strmap(value):
    _need(isinstance(value, dict) and all(
        isinstance(x, str) for pair in value.items() for x in pair), "type")
    return dict(value)

def _strlist(value):
    _need(isinstance(value, list) and all(isinstance(x, str) for x in value), "type")
    return tuple(value)

def _parse(raw, fmt):
    _need(isinstance(raw, dict), "type")
    _need(set(raw) <= FIELDS[fmt], "unknown-field")
    toml, local = fmt == "mcp_servers", "command" in raw
    _need(local != ("url" in raw), "transport-ambiguous")
    forbidden = ({"headers", "http_headers", "env_http_headers", "bearer_token_env_var"}
                 if local else {"args", "env", "env_vars"})
    _need(not forbidden & set(raw), "transport-fields")
    if not toml:
        kind = raw.get("type")
        _need(kind != "sse", "transport-unsupported")
        _need(kind in ((None, "stdio") if local else ("http", "streamable-http")),
              "transport-ambiguous")

    command, url = raw.get("command", ""), raw.get("url", "")
    _need(isinstance(command, str) and isinstance(url, str), "type")
    _need(bool(command) if local else
          bool(re.match(r"(?i)https?://\S+$|\$\{", url)), "endpoint-invalid")
    args = _strlist(raw.get("args", []))
    env = _strmap(raw.get("env", {}))
    headers = _strmap(raw.get("http_headers" if toml else "headers", {}))

    # TOML expandiert ${...} nicht, JSON-Clients teils schon.
    literals = [command, *args]
    values = [url, *env.values(), *headers.values()]
    if toml:
        _need(not any("${" in s for s in literals + values), "interpolation-ambiguous")
    else:
        _need(not any("${" in s for s in literals), "interpolation-ambiguous")
        _need(not any("${" in REF.sub("", s) for s in values), "interpolation-ambiguous")

    required = set(env) | {n for s in values for n in REF.findall(s)}
    for name in _strlist(raw.get("env_vars", [])):
        _need(name not in env, "env-ambiguous")
        env[name] = "${" + name + "}"
        required.add(name)

    pairs = list(headers.items())
    for header, name in _strmap(raw.get("env_http_headers", {})).items():
        pairs.append((header, "${" + name + "}"))
        required.add(name)
    if "bearer_token_env_var" in raw:
        name = raw["bearer_token_env_var"]
        _need(isinstance(name, str), "type")
        pairs.append(("Authorization", "Bearer ${" + name + "}"))
        required.add(name)
    merged = {key.lower(): value for key, value in pairs}
    _need(len(merged) == len(pairs), "header-ambiguous")
    _need(all(_safe(n, ENV) for n in required), "env-name-unsafe")

    flag = raw.get("enabled", True) if toml else raw.get("disabled", False)
    _need(type(flag) is bool, "type")
    return {"transport": "stdio" if local else "http", "command": command,
            "args": args, "env": env, "url": url, "headers": merged,
            "enabled": flag if toml else not flag, "required": required}

def _load(config):
    if not isinstance(config, dict) or len(config)!=1:
        return None
    keys = [k for k in FIELDS if k in config]
    if len(keys) != 1 or not isinstance(config[keys[0]], dict):
        return None
    entries = {}
    for name, raw in config[keys[0]].items():
        try:
            entries[name] = (_parse(raw, keys[0]), None)
        except _Bad as error:
            entries[name] = (None, error.args[0])
    return keys[0], entries

def _norm(name):
    return re.sub(r"[-_. ]", "", str(name).casefold())

def _ambiguous(entries):
    norms = [_norm(n) for n in entries]
    return {n for n in norms if norms.count(n) > 1}

def _launch(entry):
    return tuple(entry[k] for k in ("transport", "command", "args", "url"))

def _runner(command):
    stem = command.casefold().removesuffix(".exe")
    if stem.endswith((".cmd", ".bat", ".com", ".ps1", ".sh", ".py", ".js", ".vbs")):
        return True
    return re.sub(r"[0-9.]+$", "", stem) in RUNNERS

def _state(entry, available):
    codes = set()
    if not entry["enabled"]:
        codes.add("disabled")
    if entry["transport"] == "stdio" and entry["command"] not in available:
        codes.add("program-missing")
    return codes

def _blockers(entry, available):
    codes = _state(entry, available)
    if entry["transport"] != "stdio":
        codes.add("remote-manual")
    else:
        if not _safe(entry["command"], PROGRAM) or _runner(entry["command"]):
            codes.add("command-unsafe")
        if not set(entry["args"]) <= SAFE_ARGS:
            codes.add("args-not-allowed")
    if entry["required"]:
        codes.add("env-required")
    return codes

def compare(source, target, available):
    loaded = {"source": _load(source), "target": _load(target)}
    errors = [side + ":root-invalid" for side, value in loaded.items() if value is None]
    if not isinstance(available, list) or not all(isinstance(x, str) for x in available):
        errors.append("available:invalid")
    if errors:
        return {"ok": False, "errors": errors, "findings": [], "proposal": {}}

    available = set(available)
    (_, src), (target_fmt, dst) = loaded["source"], loaded["target"]
    src_amb, dst_amb = _ambiguous(src), _ambiguous(dst)
    uncertain = any(error for _, error in dst.values())
    labels = {
        side: {n: n if _safe(n) else f"<{side}-{i}>" for i, n in enumerate(entries, 1)}
        for side, entries in (("source", src), ("target", dst))}
    findings, additions = [], {}

    def report(label, status, codes, required=(), **extra):
        findings.append({"name": label, "status": status, "codes": sorted(codes),
                         "env": sorted(required), **extra})

    for name, (entry, error) in src.items():
        label, codes, extra = labels["source"][name], set(), {}
        required = set(entry["required"]) if entry else set()
        if not _safe(name):
            codes.add("name-unsafe")
        if error:
            codes.add("source:" + error)
        if _norm(name) in src_amb | dst_amb:
            codes.add("name-ambiguous")
        other, other_error = dst.get(name, (None, None))
        if other_error:
            codes.add("target:" + other_error)

        if codes:
            status = "invalid"
        elif name in dst:
            codes = {"diff-" + k for k in
                     ("transport", "command", "args", "env", "url", "headers", "enabled")
                     if entry[k] != other[k]}
            status = "conflict" if codes else "same"
            codes |= _state(entry, available) | _state(other, available)
            required |= other["required"]
        else:
            aliases = [n for n, (t, _) in dst.items()
                       if _norm(n) == _norm(name) or t and _launch(t) == _launch(entry)]
            if aliases:
                status, codes = "alias", {"alias-review"}
                extra["alias_of"] = [labels["target"][n] for n in aliases]
            else:
                codes = _blockers(entry, available)
                if any(n != name and e and _launch(e) == _launch(entry)
                       for n, (e, _) in src.items()):
                    codes.add("duplicate-launch")
                if uncertain:
                    codes.add("target-uncertain")
                status = "blocked" if codes else "addable"
                if not codes:
                    additions[name] = {"command": entry["command"],
                                       "args": list(entry["args"])}
        report(label, status, codes, required, **extra)

    for name, (entry, error) in dst.items():
        if name not in src:
            codes = {"target:" + error} if error else _state(entry, available)
            if not _safe(name):
                codes.add("name-unsafe")
            if _norm(name) in dst_amb:
                codes.add("name-ambiguous")
            report(labels["target"][name], "target-only", codes,
                   entry["required"] if entry else ())

    return {"ok": True, "errors": [], "findings": findings,
            "proposal": {target_fmt: additions} if additions else {}}
