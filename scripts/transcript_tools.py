"""Bound original renderers for detached sessions. No shell, account, global catalog or live profile access."""
from pathlib import Path
from types import SimpleNamespace
import json
import os
import subprocess
import sys
import uuid

import continuity as ct
import formats
from native import clean, identity, require, sha


# Exports of the complete original Git trees, including licenses and tests.
# A Git symlink in the bridge's skill documentation is stored as inert blob text.
RENDERERS = {
    "threadpass": ("Agentryx-ai/pass-the-thread", "Apache-2.0",
                   "d690ef466c173790094e1d30a9fe49cdaca21257",
                   "ea34347fb7c572b0255e46726382f22a523d4d716250e268ff57ae4cbdaf0183"),
    "teleporter": ("aviadr1/claude-session-teleporter", "MIT",
                   "81246a2379710e1dbc3880871f8585d478f7af54",
                   "dc9b4fde01c3e023a7ed069adb100b2eea026379b5da0f6cd6cad7386c2bf392"),
    "session-bridge": ("connectwithprakash/agent-session-bridge", "MIT",
                       "0e23f6c94306d11867a5b8913c62c6fceebbaa02",
                       "ab1325fa9a96f44396f60a6f86118eebb84ac7b23fb68d764ea35c3e1ddee999"),
}


READBACK = {
    "claude-codex-bridge": ("nerln/claude-codex-bridge", "MIT",
                            "56e0776b3aa8a8ffe42c55c78b1c508b8811440a",
                            "12d6230af70e1851c4eeef8c7f18923d0032301f9c84ce794230ff797cb77e6c"),
    "claudeimportfromcodex": ("FredrikAhman/claudeimportfromcodex", "MIT",
                            "4da558547805aadeb297b0293dbf419f0bb3ab1b",
                            "fc52c865e520457b4830ef85f09a647385d2ae39db2de8938a4ff23a7bcea70f"),
    "skein": ("wan-you/skein", "MIT", "2ef41b25b98a26492c777281cbc08e1a91a26e5c",
              "4b624881f1959613aac173850f3bb2ac0e98e327cfb12f51de3605d54714cb03"),
    "cc-codex-switch": ("Enderfga/cc-codex-switch", "MIT",
                        "176194aafb63e2321bf287269360a1ccd7750885",
                        "54a1660625c396adec58764ca50f10b7f53c14def6de538ab10683add5ca26ad"),
}


AUDIT = {
    "project-path": ("Sertelegger/claude-sesh-mover", "MIT", "5a0b854859d58da4c244be74313e0582a72f7a9b",
                     "e081c6b30483e77ecd6efdea7a67c30032ae58b2be230c6222200d3df4937ccc"),
    "prefix": ("Jettlin927/agentcarry", "Apache-2.0", "c8eec1a8cff72bafa84e4d6ce902fda520fc9bd3",
               "1dccded877ac922cdc194ab921e82f7971cc8c5fae0f7d261f4fbb43b27f6d50"),
    "blocks": ("bohdanpodvirnyi/agent-session-bridge", "MIT", "2604c7ab3f4b9704ae7c4b829a1eb450ee18566e",
               "8aa808decc40069a000214d5c0f1153f5cd3f8e005a15913300a744ee40d808f"),
    "archive": ("saieeshb/unabridged", "MIT", "05f9d9f846ab521e00d5983004cbada9555ab992",
                "cb8f51cfadabad938dbc4b26b731394ecfa19135d6f86d8cfb13fb374930d885"),
}


def audit(cfg, row, src):
    """Read only the single bound file, no catalog, account or inferred attachments."""
    require(sha(src) == row["sha256"], "snapshot changed before audit")
    result = ct.adapter(cfg, "source-audit", file=str(src), host=row["from"],
                        cwd=cfg["cwd"], pin=row["sha256"])
    require(result["records"] and sha(src) == row["sha256"], "snapshot changed during audit")
    return result


BRANCH_CHECK = dict(repository="bojieli/agentswap", license="MIT",
                    revision="8b3bba0c102dc971c5a19479c97486d098829d21",
                    executable="09b21a0cbeaa0a3046090cc44993c484424d30caa3422ae8569228aa310bee06")


def check_branches(cfg, base, cwd, row, paths):
    """Use only the original local compatibility dry run on the enumerated staged Codex copy."""
    import re
    runtime, _ = ct.reg(cfg)
    binary = clean(runtime / "transcript28/agentswap.exe")
    require(os.name == "nt" and sha(binary) == BRANCH_CHECK["executable"], "unverified branch reader")
    home = base / "private"
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    env.update({k: str(home) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")})
    env.update(CODEX_HOME=str(home / ".codex"), CLAUDE_CONFIG_DIR=str(home / ".claude"),
               AGENTSWAP_HOME=str(home / ".agentswap"), PATH="")
    before = formats._tree(home)
    require({k for k in before if k.startswith(".codex/sessions/")} ==
            {p.relative_to(home).as_posix() for p in paths}, "unexpected branch files")
    proc = subprocess.run([binary, "teleport", "codex", "claude", "--dry-run", "--session", row["id"],
                           "--cwd", str(cwd)], cwd=home, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=90)
    require(proc.returncode == 0 and b"Nothing was written." in proc.stdout and
            formats._tree(home) == before, "branch reader failed or changed its input")
    found = re.findall(rb"^Delegated agent runs: (\d+) ", proc.stdout, re.M)
    if len(paths) > 1:
        require(len(found) == 1 and int(found[0]) == len(paths) - 1, "disconnected or missing branch")
    else:
        require(not found, "unexpected child session")
    events = re.findall(rb"^Dry run succeeded: (\d+) events can be teleported to Claude Code\.\r?$",
                        proc.stdout, re.M)
    require(len(events) == 1 and int(events[0]) > 0, "missing or ambiguous native event count")
    return dict(BRANCH_CHECK, dryRun=True, branches=len(paths) - 1, events=int(events[0]),
                warnings=len(re.findall(rb"^warning:", proc.stderr, re.M)))


def _single_preview(cfg, count):
    """Check the same closed, visible Codex projection that will reach the renderer."""
    from tempfile import TemporaryDirectory
    row, = cfg["sessions"]
    src = ct.selected(Path(cfg["root"]), row)
    dialogue = ct.messages(ct.inspect_source(cfg, row, src)["common"])
    require(count and count == len(dialogue), "source dialogue drift")
    with TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        ct.workspace_env(base)
        staged = ct.rollout(base, row["id"])
        staged.parent.mkdir(parents=True, mode=0o700)
        _history(src, staged, dialogue, single=(row["id"], cfg["cwd"]))
        require(sha(src) == row["sha256"], "source drift")
        proof = check_branches(cfg, base, cfg["cwd"], row, [staged])
        require(proof["events"] >= count, "native preview lost dialogue events")
        return dict(proof, dialogue=count, sourceSha256=row["sha256"], projectionSha256=sha(staged))



def _verify(request):
    """Independent structural and message checks on the closed new history only."""
    from types import SimpleNamespace
    path = Path(request["readback"])
    tools = Path(request["tools"])
    packages = {name: _installed(name, tools)[0] for name in READBACK}
    sys.path[:0] = [str(packages["claudeimportfromcodex"] / "src"), str(packages["skein"]),
                    str(packages["cc-codex-switch"] / "scripts"),
                    str(packages["claude-codex-bridge"] / "skills/switch-agent/scripts")]
    import transcode
    import codex_import
    import agent_switch
    from skein.sources.claude_code import ClaudeCodeSource
    rows = [ct.unpack(raw) for raw in path.read_bytes().splitlines() if raw.strip()]
    require(rows and not codex_import.validate(rows), "broken Claude message or tool chain")
    require(all(row.get("sessionId") == request["id"] and row.get("uuid") for row in rows),
            "missing or mixed native IDs")
    main, cwd = transcode.claude_visible_message_rows(
        rows, path, request["id"], transcode.Transcript("", "claude", request["id"]))
    require(main == [r for r in rows if r["type"] in ("user", "assistant")] and
            Path(cwd) == Path(request["cwd"]), "branch or workspace ambiguity")
    read = ClaudeCodeSource(path.parent).messages(SimpleNamespace(path=path))
    chain = agent_switch.load_claude(path)
    require(chain.session_id == request["id"], "readback ID disagreement")
    return dict(validatedRecords=len(rows), turns=len(chain.turns), visible=len(read),
                dialogue=ct.digest(ct.encode(read)))


def _call(request, base):
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    env.update({k: str(base) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP")})
    code = "import sys;sys.path.insert(0,sys.argv[1]);import transcript_tools as t;t._worker()"
    worker = subprocess.run([sys.executable, "-I", "-B", "-S", "-X", "utf8", "-c", code, str(ct.ROOT)],
                            env=env, cwd=base, input=ct.encode(request), capture_output=True, timeout=120)
    require(worker.returncode == 0, "native renderer or independent validation refused this transcript")
    return ct.unpack(worker.stdout)


def _installed(name, folder):
    repo, license_id, revision, pin = (RENDERERS | READBACK | AUDIT)[name]
    package = clean(folder / (repo.replace("/", "--") if name in AUDIT else repo.split("/")[1]))
    require(formats._digest(formats._tree(package)) == pin, "transcript tool package drift")
    return package, dict(renderer=name, repository=repo, license=license_id, revision=revision, tree=pin)


def check(cfg, row):
    name = row["renderer"]
    require(name in RENDERERS and not row.get("previous"), "use the verified delta for return")
    require((row["from"], row["to"]) == ("codex", "claude_code") or
            name == "teleporter" and (row["from"], row["to"]) == ("claude_code", "codex"),
            "unsupported original renderer direction")
    require(row.get("historyOnly") is True and not row.get("activateGoals") and
            row.get("archived") is False and row.get("deleted") is False, "active history snapshot required")
    root, _ = ct.reg(cfg)
    package, proof = _installed(name, root / "transcript28")
    proof["auditors"] = [_installed(key, package.parent)[1] for key in AUDIT
                         if key != "prefix" or row["from"] == "codex"]
    if row["to"] == "claude_code":
        proof["validators"] = [_installed(k, package.parent)[1] for k in READBACK]
    return package, proof


def _python_render(request):
    """Call only the selected in-memory reader/writer. Never apply upstream project or registry changes."""
    from dataclasses import replace
    name = request["renderer"]
    package, _ = _installed(name, Path(request["tools"]))
    source, cwd = Path(request["file"]), request["cwd"]
    if name == "teleporter":
        sys.path.insert(0, str(package))
        import claude_sessions as api
        target = request["target"]
        plan = api.plan_teleport(SimpleNamespace(
            to=target, target_home=str(Path.cwd()), target_host=None, desktop_partition=None,
            codex_project="none" if target == "codex" else None, codex_bin="codex",
            codex_sqlite_home=None, transcript=str(source), cwd=cwd))
        require(plan.session.session_id == request["id"] and plan.codex_project is None and
                len(plan.files) == 1 and not plan.existing, "ambiguous import")
        return {"id": plan.session_id, "body": plan.files[0][1], "notices": sum(plan.session.notices.values())}
    require(name == "session-bridge", "unknown python renderer")
    sys.path.insert(0, str(package / "src"))
    from session_bridge.convert import read_session, WRITERS
    incoming = read_session("codex", source)
    require(incoming.meta.session_id == request["id"] and incoming.pending.is_empty(),
            "foreign session or pending work")
    meta = replace(incoming.meta, session_id=request["key"], cwd=cwd,
                   permission_mode=None, system_instructions=None)
    # The original writer otherwise emits sb-NNNNNN strings. Supply native target UUIDs
    # through its own IR API, preserving source-specific IDs in the encrypted checkpoint.
    require(not any(m.parent_uid for m in incoming.messages), "branch selection required")
    target_messages = tuple(replace(m, uid=str(uuid.uuid5(uuid.UUID(request["key"]), str(i))))
                            for i, m in enumerate(incoming.messages))
    records, report = WRITERS["claude-code"](replace(
        incoming, meta=replace(meta, version="0.0.0-session-bridge"), messages=target_messages))
    return {"id": meta.session_id, "body": ct.lines(records).decode(), "notices": len(report.warnings)}


def _worker():
    require(sys.flags.isolated and sys.flags.no_site, "isolated process required")
    request = json.load(sys.stdin)
    if request.get("projectProbe") is True:
        import teleport_project
        result = teleport_project.probe(request)
    else:
        result = _verify(request) if "readback" in request else _python_render(request)
    print(json.dumps(result, ensure_ascii=True))


def _history(source, path, dialogue, *, single=None):
    """Select original Codex records matching verified dialogue, never replay developer controls."""
    import re
    # A resumed/forked rollout filename can differ from its header. Never hide that by restaging.
    filename_id = re.search(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", source.stem, re.I)
    expected = ct.fingerprints(dialogue)
    selected, seen, headers, calls = [], [], 0, set()
    known = set(expected)
    with source.open("rb") as stream:
        for line in stream:
            if not line.strip():
                continue
            record = ct.unpack(line)
            payload = record.get("payload")
            if single and record["type"] == "event_msg":
                require(not payload.get("new_thread_id"), "use branch review for delegated sessions")
            if record["type"] == "session_meta":
                if single:
                    require(payload.get("id") == single[0] and payload.get("cwd") and
                            ct.native.norm(payload["cwd"]) == ct.native.norm(single[1]),
                            "preview session or workspace mismatch")
                headers += 1
                require(not filename_id or filename_id.group() == payload["id"], "fork identity conflict")
                selected.append(line)
            elif record["type"] == "response_item":
                typ = payload.get("type")
                if typ == "message" and payload.get("role") in ("user", "assistant"):
                    blocks = payload["content"]
                    require(isinstance(blocks, list), "unknown content representation")
                    parts = [dict(type="text", text=p["text"]) for p in blocks
                             if p.get("type") in ("input_text", "output_text", "text")
                             and isinstance(p.get("text"), str) and p["text"].strip()]
                    fingerprint, = ct.fingerprints([dict(role=payload["role"], content=parts)])
                    if fingerprint in known:
                        selected.append(line)
                        seen.append(fingerprint)
                elif typ in ("function_call", "function_call_output"):
                    key = payload["call_id"]
                    require(isinstance(key, str) and key and (key in calls) == (typ == "function_call_output"),
                            "unpaired historical tool")
                    if typ == "function_call":
                        calls.add(key)
                    else:
                        calls.remove(key)
                    selected.append(line)
    require(headers == 1 and not calls and seen == expected, "ambiguous native dialogue")
    ct.newfile(path, b"".join(selected))
    return path


def render(cfg, base, cwd, src, row, dialogue):
    package, proof = check(cfg, row)
    name = row["renderer"]
    key = str(uuid.uuid5(uuid.UUID(row["logical"]), row["to"]))
    target = "claude" if row["to"] == "claude_code" else "codex"
    proof["sourceAudit"] = audit(cfg, row, src)
    project = proof["sourceAudit"].pop("encoded")
    import re
    require(re.fullmatch(r"[A-Za-z0-9-]{1,210}", project), "unsafe project encoding")
    from tempfile import TemporaryDirectory
    with TemporaryDirectory(dir=base) as tmp:
        inbound = _history(src, Path(tmp) / "history.jsonl", dialogue) if row["from"] == "codex" else src
        request = dict(renderer=name, file=str(inbound), id=row["id"], key=key, cwd=str(cwd),
                       target=target, tools=str(package.parent))
        input_pin = sha(inbound)
        result = ct.adapter(cfg, "threadpass", **request) if name == "threadpass" else _call(request, base)
        require(sha(inbound) == input_pin, "projected input changed")
    key = identity(result["id"])
    require(key != row["id"] and sha(src) == row["sha256"], "identity collision or source changed")
    path = (base / "private/.claude/projects" / project / (key + ".jsonl")
            if target == "claude" else ct.rollout(base, key))
    ct.newfile(path, result["body"].encode("utf-8"))
    if target == "claude":
        status = _call(dict(readback=str(path), id=key, cwd=str(cwd), tools=str(package.parent)), base)
        expected = [(m["role"], "\n".join(p["text"] for p in m["content"]).strip()) for m in dialogue]
        status["readerAgrees"] = status.pop("dialogue") == ct.digest(ct.encode(expected))
        # Skein suppresses messages beginning with "<". Keep the strict comparison in project().
        proof["readback"] = status
    return key, path, dict(proof, notices=result["notices"], inputSha256=input_pin)


def run(plan, action):
    require(action in ("transcript-review", "transcript-convert"), "unknown transcript action")
    cfg = plan["continuity"]
    if ct.layout.STANDALONE:
        require(set(plan) - {"teleportDryRun"} == {"schema", "owner", "journal", "continuity"}
                and cfg.get("offline") is True
                and all("renderer" in row for row in cfg["sessions"]),
                "only detached rendered histories are supported")
    bindings = [check(cfg, row)[1] for row in cfg["sessions"] if "renderer" in row]
    require(bindings, "select an original renderer or use continuity-review")
    if "offlineProject" in plan:
        import teleport_project
        proof = teleport_project.review(plan)
    preview = plan.get("teleportDryRun", False)
    require(type(preview) is bool, "boolean teleportDryRun required")
    if preview:
        require(cfg.get("offline") is True and len(cfg["sessions"]) == 1 and
                cfg["sessions"][0]["from"] == "codex" and not cfg["sessions"][0].get("assets"),
                "single closed Codex source without sidecars required")
    if preview or action == "transcript-review":
        result = ct.run(plan, "continuity-review", renderers=True)
    if preview:
        dry = _single_preview(cfg, result["dialogue"][0])
    if action == "transcript-convert":
        result = ct.run(plan, "convert", renderers=True)
    if preview:
        result["teleportDryRun"] = dry
    if action == "transcript-review":
        results = [audit(cfg, row, ct.selected(Path(cfg["root"]), row))
                   for row in cfg["sessions"] if "renderer" in row]
        for report in results:
            report["encodedLength"] = len(report.pop("encoded"))
        result["sourceAudit"] = results
    if "offlineProject" in plan:
        result["offlineProject"] = proof if action == "transcript-review" else teleport_project.verify(
            plan, result, proof)
    return dict(result, originals=bindings, clientRecognition=None, newTurn=None)
