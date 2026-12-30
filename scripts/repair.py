"""Offline recovery orchestrator. Never parse commands or paths from diagnostic output."""
import portable_layout as layout
import release_scope
import contextlib
import ctypes
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys

import continuity
import doctor
import native
import reindex
import sessions
import secure_io
import transfer
from native import clean, identity, require, sha


# Hash of sorted, compact JSON {relative POSIX path: SHA256} over each complete
# Git tree. Runtime files are outside both the export and the recovery journal.
TREES = {
    "ostiums--codex-resume": "3aa05d256769daebb949380abe7f7e48a97ddd7d82d259329d43ab73d2a81034",
    "xlogix--thread-project-linker-skill": "e2748c399dac256e5b8b9ef7c01012034e3df91cb0bd222503ca51e3408b1dae",
    "zhaoSimonone--codex-thread-recovery": "de3a9557da4d62652a3460a1f6011f41d7e58ea57522ae56a1ac983a0af6b8c9",
    "Ruya-AI--cozempic": "b8653678051f2fcb6495d91df97e6fc953bcbde8fecf7f36ef283d10f86c18c0",
    "IMBurbank--fix-claude-session": "4dc52756df358c44ea516f4966816f6ed208f8cd97d8cce72d135ea4b5e1f99e",
    "ymonster--cc_jsonl_fix": "5e8f58d91ca9f74951adeb9f3358d7d511e321f3f46abe74b5bc3d5a4a8d848c",
    "huima5602-collab--codex-windows-data-migration-skill": "fb965caaa0f520d435eeb3f3d0ec6c0ec2d36e80a242030c110c8c780e28b763",
}
CODEX_READERS = ("ostiums--codex-resume", "xlogix--thread-project-linker-skill",
                 "zhaoSimonone--codex-thread-recovery")
CLAUDE_READERS = ("ymonster--cc_jsonl_fix", "Ruya-AI--cozempic", "IMBurbank--fix-claude-session")
WINDOWS_PLAN = "huima5602-collab--codex-windows-data-migration-skill"
BINARIES = {
    "codex": "354298e06c4272b6e5413bfd0554bc8f35e7862bc0dabe432909948964751beb",
    "node": "c817b866ab733d09e1a996acda3ce713fb6aa57cb950a276f94da5836998bd62",
    "sqlite3": "e62172b0b2a97e408381a9fc38d3c4650bf9489966dd7d4b750a77f043aec515",
    "rg": "601f2ca742287a2cccf6ce0803d238633d00531e47a977d2ad8af76435f8adf4",
    "pwsh": "f2833e07a5a7d59153ffc63db83bd6b62f6c63ffd8b5b5099a2feadf6b605336",
    "powershell": "3247bcfd60f6dd25f34cb74b5889ab10ef1b3ec72b4d4b3d95b5b25b534560b8",
    "ccdiag": "9fbaf37c00ce10eb6c32fe778b8c1d7bf1318cfa70d1f722694ca56cf3cab907",
}
ROOT = layout.RUNTIME / "recovery28"
PY = [sys.executable, "-I", "-B", "-X", "utf8"]


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _tree(name):
    root = clean(ROOT / name)
    transfer._directory(root)
    manifest = {}
    for folder, dirs, files in os.walk(root, followlinks=False, onerror=_raise):
        for d in dirs:
            transfer._ordinary(Path(folder) / d, directory=True)
        for f in files:
            path = Path(folder) / f
            transfer._ordinary(path)
            manifest[path.relative_to(root).as_posix()] = sha(path)
    require(_digest(manifest) == TREES[name], "original tree changed")
    return root


def _raise(error):
    raise error


def _trusted_pins(name):
    # SQLite 3.53.4 x64 from the official tools archive (WinGet manifest
    # F46EE2475DE4CBE287E6E5F7D43C838796B14E7379CD216BDBB28D391429F9FC).
    pins = {BINARIES[name]}
    if name == "sqlite3" and os.name == "nt":
        pins.add("5da2398d4913b893bd1ea578d85403b3a83a06fabf9d2303ca9f63ef0849fc6f")
    if name == "codex" and os.name == "nt":
        # Verified OpenAI Windows launcher, also exercised against an offline index.
        pins.add("fec77e622ad6f7f56da64dfc0cfc52adc0b5e2d86fe05c70460c2ec1c3d2c330")
    return pins


def _program_pin(exe):
    with secure_io.reader(exe, transfer._ordinary(exe)) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _launcher(name, cfg, *, reviewing=False):
    bound = cfg.get("executables", {}).get(name)
    if bound is not None:
        require(type(bound) is dict and set(bound) == {"path", "sha256"},
                "repair.executables." + name + " requires only path and sha256")
        exe = clean(transfer._path(bound["path"]))
        require(exe.name.lower() in (name, name + ".exe") and _program_pin(exe) == bound["sha256"],
                "tool changed: " + name)
        require(reviewing or bound["sha256"] in _trusted_pins(name),
                "review and confirm the custom executable before use")
        return exe
    filename = name + ".exe" if os.name == "nt" else name
    candidates = [ROOT / filename] if name == "ccdiag" else [shutil.which(filename)]
    if name == "sqlite3":
        # No recursive profile discovery, installation, or PATH changes. Resolve
        # only known package layouts, and still require the original content pin.
        candidates.extend([ROOT / filename, layout.BACKUP / filename,
                           Path.home() / ".local/bin" / filename])
        if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            packages = Path(os.environ["LOCALAPPDATA"]) / "Microsoft/WinGet"
            candidates.append(packages / "Links" / filename)
            candidates.extend(sorted((packages / "Packages").glob("SQLite.SQLite_*/sqlite3.exe")))
    if name == "codex":
        candidates.append(Path.home() / ".local/bin" / filename)
        if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            directory = Path(os.environ["LOCALAPPDATA"]) / "OpenAI/Codex/bin"
            candidates.extend(sorted(directory.glob("*/codex.exe")))
    if name != "sqlite3":
        candidates.append(layout.BACKUP / filename)
    for path in candidates:
        if not path or not Path(path).is_file():
            continue
        try:
            # Windows may expose SDK binaries through a packaged-app projection.
            # Execute only the canonical path after matching the baked-in content pin.
            exe = clean(Path(path).resolve(strict=True))
            if exe.name.lower() in (name, name + ".exe") and _program_pin(exe) in _trusted_pins(name):
                return exe
        except (OSError, ValueError):
            continue
    return None


def _memory():
    if os.name != "nt":
        return None
    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
            (n, ctypes.c_uint64) for n in ("totalRam", "ram", "totalCommit", "commit",
                                           "virtual", "freeVirtual", "extended")]
    value = Status()
    value.length = ctypes.sizeof(value)
    require(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(value)), "memory observation unavailable")
    return {"availableCommit": value.commit, "availablePhysical": value.ram}


def _processes(*, detached=False):
    if os.name != "nt":
        return {"available": False, "exclusive": False}
    try:
        count = len(sessions.process_ids())
    except subprocess.TimeoutExpired:
        # Only the closed-export doctor can proceed without this advisory count.
        if not detached:
            raise
        return {"available": False, "exclusive": False, "reason": "process-observation-timeout"}
    return {"available": True, "observedClientProcesses": count, "exclusive": False}


def _execute(command, cwd, env, valid=(0,)):
    """No shells, no copied flags, stdin, credentials, hooks, remote fallback or text in receipts."""
    response = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
    require(response.returncode in valid, "isolated recovery operation failed")
    return response.stdout


def _startup(tools, base, env):
    exe = tools.get("codex")
    require(exe, "unbound version")
    home = Path(env["CODEX_HOME"])
    temp = home / "tmp"
    temp.mkdir(exist_ok=True)
    marker = temp / "arg0-write-check"
    with marker.open("xb") as f:
        f.write(b"local")
    require(marker.read_bytes() == b"local", "temporary directory check failed")
    result = {"tempVerified": True, "transport": "stdio", "shells": {}, "tui": False}
    for name in ("pwsh", "powershell"):
        if name in tools:
            code = ("$PSModuleAutoLoadingPreference='None';"
                    "[Console]::WriteLine($PSVersionTable.PSVersion.ToString());")
            probe = getattr(release_scope, "STORAGE_FUNCTION", None)
            if probe:
                require(re.fullmatch(r"[A-Za-z]+-[A-Za-z0-9]+", probe), "invalid shell probe")
                code += ("[Console]::WriteLine([bool](Get-Command -CommandType Function "
                         "-Name " + probe + " -ErrorAction SilentlyContinue))")
            raw = _execute([tools[name], "-NoLogo", "-NonInteractive", "-NoProfile", "-Command", code],
                           base, env).decode("ascii").splitlines()
            require(len(raw) == (2 if probe else 1) and re.fullmatch(r"\d+(?:\.\d+){1,3}", raw[0])
                    and (not probe or raw[1] in ("True", "False")), "shell capability check failed")
            result["shells"][name] = dict(version=raw[0], isolatedStorageFunction=(raw[1] == "True" if probe else None))
    if "rg" in tools:
        # Exercise path handling against real, separate plan paths using --glob.
        result["fileSearch"] = set(_execute(
            [tools["rg"], "--files", "--no-config", "--hidden", "--glob", "arg0-write-check",
             "--", temp, Path(env["TEMP"])], base, env).decode("utf8").splitlines()) == {str(marker)}
        require(result["fileSearch"], "file search coverage")
    if os.name == "nt" and "powershell" in tools:
        # Restrict the query and its serialized fields to the two client packages.
        cmd = ("$ErrorActionPreference='Stop'; foreach($name in 'OpenAI.Codex','Claude'){"
               "Get-AppxPackage -Name $name | ForEach-Object {"
               "[Console]::WriteLine(($_.Name+' '+$_.Version))}}")
        try:
            data = _execute([tools["powershell"], "-NoProfile", "-NonInteractive", "-Command", cmd], base, env)
            packages = [item.split() for item in data.decode("ascii").splitlines()]
            require(all(len(row) == 2 and row[0] in ("OpenAI.Codex", "Claude")
                        and re.fullmatch(r"\d+(?:\.\d+){1,3}", row[1]) for row in packages),
                    "unverified desktop inventory")
            result["desktopPackages"] = dict(packages)
        except (ValueError, OSError, subprocess.SubprocessError):
            result["desktopPackages"] = None
    result["version"] = native.contract(exe, home, base / "schema")
    with native.server(exe, home, base, isolated_env=env) as api:
        require(not any(api.pages("thread/loaded/list")), "active writer")
        require(not any(api.pages("thread/list", modelProviders=[], archived=False)), "unexpected profile contents")
    result.update(initialized=True, loadedThreads=0)
    return result


def _index_readback(home, key, cfg, indexed):
    """Audit the rebuilt session via native SQLite. No emulation of a missing CLI."""
    import resources
    db_path = sessions.profile(home)
    transfer._ordinary(db_path)
    for suffix in ("-wal", "-journal"):
        side = Path(str(db_path) + suffix)
        require(not os.path.lexists(side) or transfer._ordinary(side).st_size == 0,
                "checkpoint the staged index before reading it")
    before = sha(db_path)
    with contextlib.closing(sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        resources._integrity(db)
        require(not db.execute("PRAGMA foreign_key_check").fetchone(), "broken index relationships")
        rows = db.execute("SELECT id,archived,cwd,rollout_path,updated_at_ms FROM threads LIMIT 2").fetchall()
    require(len(rows) == 1 and rows[0][:2] == (key, 0), "unexpected staged session")
    _, _, cwd, rollout, stamp = rows[0]
    expected = sessions.under(home, indexed["rollout"])
    require(native.norm(cwd) == Path(cfg["cwd"]) and native.norm(rollout) == expected
            and sha(expected) == cfg["sha256"], "staged rollout or workspace differs")
    stamp = datetime.datetime.fromtimestamp(stamp / 1000, datetime.timezone.utc)
    index = home / "session_index.jsonl"
    row = sessions.read(index)
    require(row["id"] == key and row["updated_at"] == stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            and sha(index) == indexed["nameIndexSha256"] and sha(db_path) == before,
            "staged name index differs")
    return dict(backend="python-sqlite3", version=sqlite3.sqlite_version, integrity=True,
                relationships=True, threads=1, sessionIndexRows=1, rolloutVerified=True,
                timestampVerified=True, applied=False)


def _tool_counts(raw):
    labels = {"parseErrors": "Parse errors", "orphanCalls": "Orphaned tool_use (no result)",
              "orphanResults": "Orphaned tool_result (no use)", "duplicateCalls": "Duplicate tool_use IDs",
              "stringContent": "String content (not array)", "apiErrors": "API error messages",
              "sameRole": "Consecutive same-role"}
    return {name: _count(raw, label) for name, label in labels.items()}


def _repair_preview(raw, counts):
    require(_tool_counts(raw) == counts, "repair findings changed during preview")
    clean = b"No repairs needed." in raw
    require(clean != (b"DRY RUN" in raw), "unconfirmed tool repair preview")
    # The original exits before calculating fixes in dry-run mode. Map its
    # findings to its four documented passes, never claim actual edits.
    passes = (("apiErrors", "remove-api-errors"), ("stringContent", "normalize-content"),
              ("orphanCalls", "insert-synthetic-results"), ("duplicateCalls", "remap-duplicate-calls"))
    return dict(preview=True, applied=False, needsReview=not clean,
                suggestedPasses=[dict(action=action, findings=counts[name])
                                 for name, action in passes if counts[name]],
                unresolved={k: counts[k] for k in ("parseErrors", "orphanResults", "sameRole")
                            if counts[k] > (100 if k == "sameRole" else 0)})


def _cozempic(raw, diagnosis):
    # Parse only the numeric fields of the pinned presentation. In particular
    # message types, model strings, session names and paths may be private.
    data = raw.replace(b"\r", b"")
    if diagnosis:
        weight = re.search(rb"(?m)^  Weight: +[0-9.]+[A-Z]+ \(([0-9]+) messages\)$", data)
        require(weight, "missing original session weight")
        return dict(messages=int(weight[1]), progress=_count(data, "Progress ticks"),
                    fileHistory=_count(data, "File history snaps"),
                    reminders=_count(data, "System reminders"))
    if not data.strip():
        # No plan may be printed for a session that the safety checks ruled out.
        return dict(previewAvailable=False, applied=False)
    require(b"Dry run" in data and b"prescription" in data, "unconfirmed treatment preview")
    result = dict(previewAvailable=True, applied=False, requested="gentle",
                  fallback=b"applied the safe maximum" in data)
    for label in ("Before", "After"):
        row = re.search(rb"(?m)^  " + label.encode() +
                        rb" +(?:([0-9.,]+[KM]?) tokens +)?([0-9.]+[A-Z]+) +([0-9,]+) messages$", data)
        require(row, "invalid treatment summary")
        result[label.lower()] = dict(messages=int(row[3].replace(b",", b"")),
                                     displayedSize=row[2].decode("ascii"),
                                     displayedTokens=row[1].decode("ascii") if row[1] else None)
    result["strategies"] = []
    for name in ("compact-summary-collapse", "attribution-snapshot-strip", "progress-collapse",
                 "file-history-dedup", "metadata-strip"):
        row = re.search(rb"(?m)^    " + name.encode() + rb" +(-?[0-9.]+[A-Z]+) +([0-9,]+) msgs? *$", data)
        if row:
            result["strategies"].append(dict(name=name, displayedSavings=row[1].decode("ascii"),
                                              affected=int(row[2].replace(b",", b""))))
    return result


def _handoff_metadata(raw):
    # ccdiag 'full' is a handoff, not a byte-complete transcript. Its messages
    # are shortened by the upstream renderer. Keep this untrusted text inert.
    header, marker, body = raw.partition(b"## Stats")
    require(marker and header.startswith(b"# Session Recovery ") and
            b"## All User Messages" in body, "unexpected recovery format")
    stats = body.split(b"\n\n", 1)[-1].split(b"\n\n", 1)[0]
    numeric = {}
    for key, label in (("lines", b"JSONL lines"), ("user", b"User messages"),
                       ("assistant", b"Assistant messages"), ("tools", b"Tool uses")):
        row = re.search(rb"(?m)^\| " + label + rb" \| ([0-9]+) \|$", stats)
        require(row, "invalid recovery statistics")
        numeric[key] = int(row[1])
    return dict(outputBytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
                artifact="repair/ccdiag-recovery.txt", readback=True, counts=numeric,
                completeTranscript=False, toolArguments=False)


def _handoff(base, raw, receipt):
    metadata = _handoff_metadata(raw)
    path = base / "ccdiag-recovery.txt"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(sha(doctor._ordinary(path)) == receipt["sha256"], "recovery handoff changed")
    receipt.update(metadata)


def _originals(plan, base, env, tools, trees, indexed=None):
    results = {}
    def retain(mode, command, *, allowed=(0,), opts=None):
        data = _execute(command, base, opts or env, allowed)
        # Receipts contain only hashes and validated aggregates. The ccdiag handoff stays private.
        results[mode] = dict(outputBytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        return data

    if indexed is not None:
        cfg = plan["reindex"]
        key = identity(cfg["sessionId"])
        home = clean(Path(plan["journal"]) / "reindex-stage" / indexed["profile"])
        private = dict(env, CODEX_HOME=str(home))
        if WINDOWS_PLAN in trees:
            # Only the selected, newly restored session goes to the tree reader.
            # Test-MigrationPlan does not write or traverse the old profile.
            source = home / "sessions"
            destination = transfer._path(plan["repair"]["capacityTarget"])
            transfer._directory(destination.parent)
            require(not os.path.lexists(destination) and source.anchor != destination.anchor,
                    "separate new capacity target required")
            spec = base / "capacity.json"
            sessions.create(spec, dict(allowedSourceRoots=[str(source)], allowedDestinationRoots=[str(destination)],
                                       migrations=[dict(source=str(source), destination=str(destination))]))
            opts = dict(env, Plan=str(spec), Script=str(trees[WINDOWS_PLAN] / "scripts/Test-MigrationPlan.ps1"))
            command = ("$ErrorActionPreference='Stop'; & $env:Script -ConfigPath $env:Plan | "
                       "Select-Object Ready, SourceFileCount, SourceBytes, ReparsePointCount | ConvertTo-Json -Compress")
            data = continuity.unpack(retain("capacity-check", [tools["pwsh"], "-NoProfile", "-NonInteractive",
                                                               "-Command", command], opts=opts))
            require(data["Ready"] is True and data["ReparsePointCount"] == 0 and data["SourceFileCount"] == 1
                    and data["SourceBytes"] == Path(cfg["source"]).stat().st_size
                    and not os.path.lexists(destination), "capacity or selection mismatch")
            results["capacity-check"]["selectedBytes"] = data["SourceBytes"]
        # Each tool sees just this isolated profile, never a path named in a stale database.
        if "ostiums--codex-resume" in trees:
            script = trees["ostiums--codex-resume"] / "leftoff.py"
            raw = retain("leftoff-list", [*PY, script, "list", "--all", "--json"], opts=private)
            require([v["id"] for v in continuity.unpack(raw)] == [key], "original list identity mismatch")
        if "xlogix--thread-project-linker-skill" in trees:
            script = trees["xlogix--thread-project-linker-skill"] / "scripts/reassign_thread.py"
            raw = retain("linker-check", [*PY, script, "--thread", key, "--project", cfg["cwd"],
                                         "--codex-home", home, "--dry-run"], opts=private)
            require(("thread=" + key + " ").encode() in raw and b"dry_run=true" in raw, "linker mismatch")
        if "zhaoSimonone--codex-thread-recovery" in trees:
            script = trees["zhaoSimonone--codex-thread-recovery"] / "bin/codex-thread-recovery.js"
            opts = dict(private, PATH=str(tools["sqlite3"].parent))
            cmd = [tools["node"], script]
            current = continuity.unpack(retain("thread-diagnose", [*cmd, "diagnose", "--thread", key], opts=opts))
            require(current["thread"]["id"] == key and current["threads"] == 1 and
                    current["sessionIndexRows"] == 1 and not current["missingVisibleThreadsInSessionIndex"],
                    "original index check failed")
            trial = continuity.unpack(retain("thread-reindex-review", [*cmd, "reindex"], opts=opts))
            require(trial["apply"] is False, "unexpected original writer")
        require(sha(home / "session_index.jsonl") == indexed["nameIndexSha256"] and
                sessions.metadata(home, key)["id"] == key, "original changed index")
    elif plan.get("doctor", {}).get("format") == "claude":
        cfg = plan["doctor"]
        spec = cfg["transcript"]
        copy = base / (identity(cfg["session"]) + ".jsonl")
        sessions.copy_verified(Path(cfg["root"]) / doctor._relative(spec["path"]), copy, spec["sha256"])
        if "ymonster--cc_jsonl_fix" in trees:
            tool = trees["ymonster--cc_jsonl_fix"] / "repair_jsonl.py"
            raw = retain("parent-chain", [*PY, tool, copy, "--dry-run"])
            require(b"[dry-run]" in raw and sha(copy) == spec["sha256"], "unexpected original writer")
            results["parent-chain"]["remainingOrphans"] = _count(raw, "Orphan parentUuids")
            results["parent-chain"]["duplicateIds"] = _count(raw, "Duplicate UUIDs")
        if "IMBurbank--fix-claude-session" in trees:
            tool = trees["IMBurbank--fix-claude-session"] / "fix-claude-session.mjs"
            data = retain("tool-diagnose", [tools["node"], tool, "diagnose", copy])
            counts = _tool_counts(data)
            results["tool-diagnose"].update(counts)
            require(sha(copy) == spec["sha256"], "unexpected tool diagnosis write")
            trial = retain("tool-repair-review", [tools["node"], tool, "repair", copy, "--dry-run"])
            results["tool-repair-review"].update(_repair_preview(trial, counts))
            require(sha(copy) == spec["sha256"], "unexpected tool preview write")
        if "ccdiag" in tools:
            report = continuity.unpack(retain("ccdiag", [tools["ccdiag"], "-json", copy], allowed=(0, 2)))
            require(sha(copy) == spec["sha256"], "unexpected ccdiag write")
            summary = report["summary"]
            require(summary.get("session_id") in ("", cfg["session"]), "original session mismatch")
            for name in ("total_tool_calls", "orphan_tool_uses", "orphan_tool_results", "errors"):
                require(type(summary[name]) is int and summary[name] >= 0, "invalid original result")
                results["ccdiag"][name] = summary[name]
            raw = retain("ccdiag-recovery", [tools["ccdiag"], "recover", "-output", "full", "-no-tool-args", copy])
            require(sha(copy) == spec["sha256"], "unexpected ccdiag recovery write")
            _handoff(base, raw, results["ccdiag-recovery"])
        if "Ruya-AI--cozempic" in trees:
            opts = dict(env, COZEMPIC_NO_AUTO_INIT="1", COZEMPIC_NO_GLOBAL_INIT="1",
                        COZEMPIC_NO_TELEMETRY="1", COZEMPIC_NO_AUTO_UPDATE="1", COZEMPIC_NO_RECEIPTS="1")
            # Even diagnose can auto-heal. Both operations start with the
            # same pinned bytes and each receives its own isolated working copy.
            command = [*PY, "-c", "import sys;sys.path.insert(0,sys.argv.pop(1));"
                       "from cozempic.cli import main;main()", trees["Ruya-AI--cozempic"] / "src"]
            for mode, op, extra in (("cozempic-diagnose", "diagnose", []),
                                    ("cozempic-review", "treat", ["-rx", "gentle"])):
                other = base / mode / copy.name
                sessions.copy_verified(copy, other, spec["sha256"])
                output = retain(mode, [*command, op, other, *extra], opts=opts)
                results[mode]["copyChanged"] = sha(doctor._ordinary(other)) != spec["sha256"]
                results[mode].update(_cozempic(output, op == "diagnose"))
        require(sha(copy) == spec["sha256"], "unexpected original writer")
    return results


def _count(raw, label):
    match = re.search(rb"(?m)^[ \t!]*" + re.escape(label.encode()) + rb":[ \t]*(\d+)\b", raw)
    require(match, "unexpected original report")
    return int(match[1])


def _bindings(plan, tools):
    """Describe actual inputs, including the reindex CLI which supersedes discovery."""
    result = {}
    configured = plan["repair"].get("executables", {})
    for name, path in sorted(tools.items()):
        pin = _program_pin(path)
        builtin = pin in _trusted_pins(name)
        if name == "codex" and "reindex" in plan:
            source = "reindex.cli"
            expected = plan["reindex"]["cliSha256"]
        elif name in configured:
            source = "repair.executables"
            expected = configured[name]["sha256"]
        else:
            source = "local-discovery"
            expected = pin if builtin else None
        require(pin == expected, "recovery executable changed: " + name)
        item = dict(path=str(path), sha256=pin, source=source, builtIn=builtin)
        if not builtin:
            item["warning"] = ("This executable is not in the built-in trust list. "
                               "Verify its origin and SHA-256 independently before execution.")
        result[name] = item
    return result


def run(plan, action, *, trust_executables=None):
    require(action in ("repair-review", "repair-stage"), "repair action")
    cfg = plan["repair"]
    require(cfg.get("offline") is True and not ({"doctor", "reindex"} <= set(plan)),
            "select one offline source")
    require(set(cfg) <= {"offline", "executables", "capacityTarget"} and
            type(cfg.get("executables", {})) is dict and
            set(cfg.get("executables", {})) <= BINARIES.keys(), "unknown recovery executable or option")
    journal = doctor._root(plan["journal"])
    transfer._directory(journal)
    base = journal / "repair"
    kind = "reindex" if "reindex" in plan else "doctor" if "doctor" in plan else "startup"
    if "capacityTarget" in cfg:
        target = transfer._path(cfg["capacityTarget"])
        transfer._directory(target.parent)
        require(kind == "reindex" and os.name == "nt" and target.anchor != journal.anchor
                and not os.path.lexists(target), "separate new capacity target required")
    owner = _digest(plan)
    if os.path.lexists(base):
        transfer._directory(base)
        require(os.path.lexists(base / "verified.json"), "interrupted repair: retain journal for review")
        receipt = doctor._ordinary(base / "verified.json")
        receipt_bytes = receipt.read_bytes()
        attested = continuity.unpack(receipt_bytes)
        require(attested["planDigest"] == owner and attested["operation"] == kind, "repair plan changed")
        if kind == "reindex":
            home = journal / "reindex-stage/private/.codex"
            key = identity(plan["reindex"]["sessionId"])
            cfg = plan["reindex"]
            original = transfer._path(cfg["source"])
            rel = original.relative_to(original.parents[4])
            expected = {p.name: sha(p) for p in (sessions.profile(home),
                        *(home / n for n in reindex._SCHEMAS if (home / n).exists()))}
            require(sha(home / "session_index.jsonl") == attested["index"]["nameIndexSha256"] and
                    sha(sessions.under(home,rel)) == cfg["sha256"] and expected == attested["databaseHashes"] and
                    all(not os.path.lexists(str(home / n) + "-wal") or
                        Path(str(home / n) + "-wal").stat().st_size == 0 for n in expected) and
                    attested["index"]["sessionId"] == key and
                    (not original.exists() or (sha(original) == cfg["sha256"] and
                     all(n in reindex._SCHEMAS and sha(original.parents[4]/n) == h
                         for n,h in cfg.get("sidecars",{}).items()))),
                    "staged index or rollout changed")
        if kind == "doctor":
            consumed = attested.get("consumed")
            require(isinstance(consumed, dict), "invalid recovery receipt")
            handoff = base / "ccdiag-recovery.txt"
            check = base / "ccdiag-receipt.json"
            if (os.path.lexists(handoff) or os.path.lexists(check) or
                    "ccdiag" in consumed or "ccdiag-recovery" in consumed):
                # Private journal integrity check, not a signature. Never echo free-form fields.
                require(os.path.lexists(check) and os.path.lexists(handoff) and
                        continuity.unpack(doctor._ordinary(check).read_bytes()) ==
                        {"sha256": hashlib.sha256(receipt_bytes).hexdigest()},
                        "recovery receipt changed or incomplete")
                path = doctor._ordinary(handoff)
                evidence = consumed.get("ccdiag-recovery")
                require(isinstance(evidence, dict) and path.stat().st_size == evidence.get("outputBytes"),
                        "recovery handoff changed")
                raw = path.read_bytes()
                require(hashlib.sha256(raw).hexdigest() == evidence.get("sha256") and
                        _digest(evidence) == _digest(_handoff_metadata(raw)),
                        "recovery handoff changed")
            recovered = attested["recovered"]
            require(sha(journal / "doctor/recover/lookup.json") == recovered["lookupSha256"] and
                    sha(journal / "doctor/recover/projection.jsonl") == recovered["projection"]["sha256"],
                    "archive changed")
            if "recoveredTailSha256" in recovered:
                require(sha(journal / "doctor/recover/verified-tail.jsonl") == recovered["recoveredTailSha256"],
                        "tail readback")
            source = doctor._root(plan["doctor"]["root"])
            if os.path.lexists(source):
                current = doctor.run(plan, "guard")
                require(current["eligibleForRecovery"] and current["sizes"] == attested["source"]["sizes"],
                        "offline source blocked")
            for name, spec in doctor._members(plan["doctor"]).items():
                doctor._pack(journal / "doctor/objects", None, spec["sha256"], attested["source"]["sizes"][name],
                             restore=doctor._DISCARD)
        return dict(attested, writes=False, reused=True)
    needed = ["codex", "pwsh", "powershell", "rg"] if kind != "doctor" else []
    sources = []
    review = {"operation": kind, "writes": False, "desktopVerified": False, "reused": False,
              "freeBytes": shutil.disk_usage(journal).free, "memory": _memory(), "processes": _processes(detached=kind == "doctor"),
              "termDumb": os.environ.get("TERM", "").casefold() == "dumb"}
    if kind == "reindex":
        review["source"] = reindex.run(plan, "reindex-review")
        needed += ["node", "sqlite3"]
        sources = list(CODEX_READERS)
        if "capacityTarget" in cfg:
            sources.append(WINDOWS_PLAN)
    if kind == "doctor":
        review["source"] = doctor.run(plan, "doctor")
        if plan["doctor"]["format"] == "claude":
            needed += ["node", "ccdiag"]
            sources = list(CLAUDE_READERS)
    configured = cfg.get("executables", {})
    require(all(type(item) is dict for item in configured.values()),
            "repair.executables entries must specify path and sha256")
    require(set(configured) <= set(needed) and not (kind == "reindex" and "codex" in configured),
            "unused repair executable; reindex uses reindex.cli, remove unrelated overrides")
    tools = {n: path for n in needed if not (kind == "reindex" and n == "codex")
             and (path := _launcher(n, cfg, reviewing=True))}
    if kind == "reindex":
        opts = plan["reindex"]
        tools["codex"] = native.launcher(opts["cli"], opts["cliSha256"])
    trees = {n: _tree(n) for n in sources if os.path.lexists(ROOT / n)}
    missing_thread_dependencies = sorted({"node", "sqlite3", CODEX_READERS[2]} - tools.keys() - trees.keys())
    if missing_thread_dependencies:
        trees.pop(CODEX_READERS[2], None)
    if "node" not in tools:
        trees.pop("IMBurbank--fix-claude-session", None)
    if "capacityTarget" in cfg:
        require(WINDOWS_PLAN in trees and "pwsh" in tools, "pinned Windows capacity check unavailable")
    bindings = _bindings(plan, tools)
    review["executableBindings"] = bindings
    if any(not item["builtIn"] for item in bindings.values()):
        review["trustExecutables"] = _digest({"plan":owner, "bindings":bindings})
    review["available"] = sorted(tools)
    review["originals"] = sorted(trees)
    review["unavailable"] = sorted((set(needed) - tools.keys()) | (set(sources) - trees.keys()))
    if kind == "reindex" and CODEX_READERS[2] not in trees:
        review["threadInspection"] = dict(backend="python-sqlite3", original=False,
            missing=missing_thread_dependencies,
            requires="Verified codex-thread-recovery tree, Node and sqlite3 CLI with JSON support",
            route="repair.executables", cliSha256=BINARIES["sqlite3"])
    if action == "repair-review":
        return review
    require(trust_executables == review.get("trustExecutables"),
            "verify custom programs and pass --trust-executables DIGEST from the current repair-review")
    require(kind == "doctor" or "codex" in tools,
            "no verified Codex executable; bind a checked local binary in repair.executables.codex")
    require(_bindings(plan, tools) == bindings, "repair executables changed after review")
    require(kind != "doctor" or review["source"]["eligibleForRecovery"], "offline source blocked")
    base.mkdir(mode=0o700)
    env = continuity.workspace_env(base)
    env["TMPDIR"] = env["TEMP"]
    if kind != "doctor":
        review["client"] = _startup(tools, base, env)
    if kind == "reindex":
        review["index"] = reindex.run(plan, "reindex-stage")
    if kind == "doctor":
        review["recovered"] = doctor.run(plan, "recover")
    review["consumed"] = _originals(plan, base, env, tools, trees, review.get("index"))
    if kind == "reindex":
        home = journal / "reindex-stage/private/.codex"
        if "threadInspection" in review:
            try:
                review["indexReadback"] = _index_readback(
                    home, identity(plan["reindex"]["sessionId"]), plan["reindex"], review["index"])
            except (sqlite3.DatabaseError, OverflowError) as error:
                raise ValueError("unreadable restored SQLite index") from error
        review["databaseHashes"] = {p.name: sha(p) for p in (sessions.profile(home),
                                     *(home / n for n in reindex._SCHEMAS if (home / n).exists()))}
    review.update(writes=True, planDigest=owner, liveChanged=False)
    if "ccdiag-recovery" in review["consumed"]:
        # Pin the exact serialization used by sessions.create before publishing verified.json.
        expected = json.dumps(review, ensure_ascii=False, sort_keys=True).encode("utf-8")
        sessions.create(base / "ccdiag-receipt.json", {"sha256": hashlib.sha256(expected).hexdigest()})
    sessions.create(base / "verified.json", review)
    return review
