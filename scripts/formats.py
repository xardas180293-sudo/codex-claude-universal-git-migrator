"""Pin and stage session-migrate's native format projections. Never import into a live client."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from dataclasses import replace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portable_layout as layout
import transfer
from native import require, sha


COMMIT = "fefb719088dc0157b16f071065daa30434a0b980"
WHEEL = "b3d6ec7cd16522dc6d8314e76bd0ab990cf3ab4442eb98e6bcffe9d9628b1f44"
PACKAGE = "6c07afdeef2668b586c1e913099a08c48f8fbdaf9f6965c9ad2337c5d3d78164"
INSTALL = layout.RUNTIME / "session-migrate"
DIRECTORIES = {"vibe", "kimi", "grok", "openhands"}
DATABASES = {"cursor", "antigravity", "hermes", "mastracode", "devin"}
SHARED = {"hermes", "mastracode", "devin"}
NATIVE_DIR = DIRECTORIES | {"copilot"}


def _tree(root, *, source_entries=False):
    """No links, hardlinks, redirected directories or implicit sidecar selection."""
    transfer._directory(root)
    result = {}
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            if source_entries:
                from continuity import safe_relative
                safe_relative(path.relative_to(root).as_posix())
            if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
                raise ValueError("linked source or package entry")
            if path.is_dir():
                transfer._ordinary(path, directory=True)
                pending.append(path)
            else:
                transfer._ordinary(path)
                result[path.relative_to(root).as_posix()] = sha(path)
    require(result, "empty tree")
    return result


def _digest(items):
    return hashlib.sha256("".join(f"{key}:{items[key]}\n" for key in sorted(items)).encode()).hexdigest()


def _library(root):
    # The wheel has no runtime dependencies. Reject additional files, including cached bytecode.
    package = root / "session_migrate"
    require(_digest({"session_migrate/" + k: v for k, v in _tree(package).items()}) == PACKAGE,
            "session-migrate installed modules do not match the reviewed wheel")
    require(sys.dont_write_bytecode, "start the migration coordinator with -B")
    if "session_migrate" not in sys.modules:
        spec = importlib.util.spec_from_file_location("session_migrate", package / "__init__.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(spec.name, None)
            raise
    require(Path(sys.modules["session_migrate"].__file__) == package / "__init__.py",
            "foreign session-migrate package")
    from session_migrate import conversion
    require(conversion.__version__ == "0.13.0" and
            Path(conversion.__file__) == package / "conversion.py", "foreign session-migrate")
    return conversion


def _fingerprint(source, fmt):
    from continuity import safe_relative
    safe_relative(source.name)
    if source.is_dir():
        require(fmt in NATIVE_DIR | {"omp"}, "select a single session file")
        return _digest(_tree(source, source_entries=True))
    require(fmt not in DIRECTORIES, "select the full native conversation directory")
    transfer._directory(source.parent)
    transfer._ordinary(source)
    if fmt in DATABASES:
        require(not any(os.path.lexists(str(source) + name) for name in ("-wal", "-shm", "-journal")),
                "use an offline, consistent SQLite backup")
    if fmt == "copilot":
        require(not os.path.lexists(source.parent / "workspace.yaml"),
                "select the entire Copilot session directory including workspace.yaml")
    return sha(source)


def _review(plan):
    conf = plan["formats"]
    require(isinstance(conf, dict) and set(conf) <= {
        "source", "sha256", "sourceFormat", "targetFormat", "sourceId", "cwd", "targetVersion", "preserveIdentity"
    }, "unknown format option")
    source, cwd, journal = map(transfer._path, (conf["source"], conf["cwd"], plan["journal"]))
    transfer._directory(cwd)
    transfer._directory(journal)
    require(not source.is_relative_to(journal) and not journal.is_relative_to(source)
            and not journal.is_relative_to(cwd) and not cwd.is_relative_to(journal),
            "isolated journal required")
    c = _library(INSTALL)
    fmt = c.AgentFormat(conf["sourceFormat"]).value
    dest = c.TargetFormat(conf["targetFormat"])
    profiles = {c.default_target_home(f) for f in c.TargetFormat if f.value not in {"opencode", "kilo"}}
    profiles.update(Path.home() / name for name in (
        ".codex", ".claude", ".local/share/opencode", ".local/share/kilo", ".omp", ".pi"))
    require(not any(p.is_relative_to(home) or home.is_relative_to(p) for p in (source, journal) for home in profiles),
            "use detached source material and a journal outside client profiles")
    same = fmt == dest.value
    require(conf.get("preserveIdentity", False) is same, "same-agent move requires explicit identity preservation")
    require(not same or "targetVersion" not in conf, "an exact copy cannot change the client version")
    require("sourceId" not in conf or (fmt in SHARED and isinstance(conf["sourceId"], str)
            and conf["sourceId"].strip()), "sourceId selects a shared database session")
    version = c._pinned_target_version(dest)
    if "targetVersion" in conf:
        selected = conf["targetVersion"]
        require(selected == version or (dest.value == "opencode" and
                selected in c.opencode_v2.VALIDATED_VERSIONS) or (dest.value == "antigravity" and
                selected in c.antigravity.SUPPORTED_ANTIGRAVITY_BUILDS), "unverified target version")
        version = selected
    digest = _fingerprint(source, fmt)
    require("sha256" not in conf or conf["sha256"] == digest, "source fingerprint mismatch")
    target = journal / "formats-stage"
    require(not os.path.lexists(target), "occupied stage, keep it and inspect the journal")
    return dict(adapter="session-migrate", version=c.__version__, commit=COMMIT, wheel=WHEEL,
                sourceFormat=fmt, sourceSha256=digest, sourceBound="sha256" in conf,
                targetFormat=dest.value, targetVersion=version, nativeResume=False, writes=False)


def _vibe_files(root):
    # Vibe follows file-valued media references. Limit resolution to the verified offline copy.
    def check(value):
        if isinstance(value, dict):
            if value.get("kind") == "file" and isinstance(value.get("path"), str):
                rel = Path(value["path"])
                require(not rel.anchor and not str(rel).startswith("~") and ".." not in rel.parts
                        and not any(":" in p for p in rel.parts)
                        and (root / rel).resolve().is_relative_to(root) and (root / rel).is_file(),
                        "Vibe external media reference")
            for child in value.values():
                check(child)
        elif isinstance(value, list):
            for child in value:
                check(child)
    with (root / "messages.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                check(json.loads(line))


def _load(c, conf, scratch):
    source = Path(conf["source"])
    fmt = c.AgentFormat(conf["sourceFormat"])
    # Kimi validates the absolute homedir recorded in state.json against its parent.
    # Its parser only opens the two fixed names beneath this verified directory.
    if fmt.value == "kimi":
        state = json.loads((source / "state.json").read_bytes())
        location = Path(state["agents"]["main"]["homedir"])
        require(not location.anchor or location == source / "agents/main",
                "Kimi agent directory is outside this snapshot")
        return c.load_session(source, fmt)
    data = scratch / "source"
    data.mkdir(mode=0o700)
    path = data / source.name
    if source.is_dir():
        shutil.copytree(source, path, symlinks=True, copy_function=shutil.copyfile)
    else:
        if fmt.value == "omp":
            path = data / "sessions" / source.name
            path.parent.mkdir(mode=0o700)
        shutil.copyfile(source, path, follow_symlinks=False)
    require(_fingerprint(path, fmt.value) == conf["sha256"], "copy differs from approved source")
    if fmt.value == "vibe":
        _vibe_files(path)
    elif fmt.value == "copilot" and path.is_dir():
        path /= "events.jsonl"
    elif fmt.value == "omp" and path.is_dir():
        sessions = list((path / "sessions").rglob("*.jsonl"))
        require(len(sessions) == 1, "one Oh My Pi journal with its blobs required")
        path = sessions[0]
    elif fmt.value in SHARED:
        return getattr(c, fmt.value).parse_session(path, conf.get("sourceId"))
    return c.load_session(path, fmt)


def _windows_io(c):
    """Adapt only the worker's module references. No edits to the installed package or stdlib."""
    class ClosingConnection(sqlite3.Connection):
        def __exit__(self, *args):
            try:
                return super().__exit__(*args)
            finally:
                self.close()

    class WindowsSQLite:
        def __getattr__(self, name):
            return getattr(sqlite3, name)

        def connect(self, *args, **kwargs):
            return sqlite3.connect(*args, factory=ClosingConnection, **kwargs)

    # Upstream relies on POSIX unlink semantics. A connection context only commits or
    # rolls back in Python. Its still-open handle prevents removal of the temporary DB.
    for module in (c.antigravity, c.cursor, c.devin, c.hermes, c.mastracode):
        module.sqlite3 = WindowsSQLite()

    def flush_database(folder):
        # Windows does not permit os.open on directories. Flush the completed file.
        path = c.devin.database_path(folder)
        transfer._ordinary(path)
        with path.open("r+b") as stream:
            os.fsync(stream.fileno())

    c.devin._fsync_directory = flush_database

    def handle_snapshot(path):
        # On Windows 3.12 lstat can report BirthTime while fstat reports ChangeTime.
        # Preserve the upstream identity, size and timestamp checks on actual handles.
        named = transfer._ordinary(path)
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            require(os.path.samestat(named, opened) and named.st_size == opened.st_size
                    and named.st_mtime_ns == opened.st_mtime_ns, "Grok file changed on open")
            return c.grok._snapshot_from_stat(opened)

    c.grok._file_snapshot = handle_snapshot


def _emit(c, artifact, home, scratch):
    fmt = artifact.target_format.value
    if fmt in NATIVE_DIR:
        paths = c.target_import_paths(artifact, home)
        require(all(p.resolve().is_relative_to(home) for p in paths), "target path escape")
        output, manifest = getattr(c, f"install_{fmt}_artifact")(artifact, target_home=home)
    else:
        if fmt in {"opencode", "kilo", "hermes", "devin"}:
            output, manifest = home / "export.json", home / "manifest.json"
        elif fmt == "mastracode":
            output, manifest = home / "thread.db", home / "manifest.json"
        else:
            output, manifest = c.target_import_paths(artifact, home)
        require(output.resolve().is_relative_to(home) and manifest.resolve().is_relative_to(home),
                "target path escape")
        c.write_artifact(artifact, output_path=output, manifest_path=manifest)
        require(sha(output) == artifact.target_sha256, "artifact hash mismatch")
    record = json.loads(manifest.read_bytes())
    require(record["target"]["sha256"] == artifact.target_sha256 and
            record["target"]["session_id"] == artifact.session_id, "target manifest mismatch")
    if fmt == "hermes":
        checked = c.hermes.validate_native_bytes(output.read_bytes(), artifact.session_id)
        require(checked.session_id == artifact.session_id and checked.messages, "Hermes bundle empty")
        return output, None
    if fmt == "devin":
        output = c.devin.install_database(output.read_bytes(), home, artifact.session_id)
    read_path = output
    if fmt in DATABASES:
        # SQLite can create WAL / shared-memory sidecars even for mode=ro.
        # Open a byte-verified snapshot and keep sidecars out of the staged output.
        read_path = scratch / "readback" / output.name
        read_path.parent.mkdir(mode=0o700)
        shutil.copyfile(output, read_path)
        require(sha(read_path) == sha(output), "database readback snapshot mismatch")
    parsed = c.load_session(read_path, c.AgentFormat(fmt))
    require(parsed.session_id == artifact.session_id, "session identity changed on readback")
    if fmt == "kimi":
        output = output.parents[2]
    elif fmt in {"copilot", "vibe", "openhands"}:
        output = output.parent
    return output, parsed


def _messages(session):
    return [(e.role, e.text) for e in session.events if e.kind.value == "message"
            and e.role in ("user", "assistant") and e.text]


def _archive(source, fmt, pin, base):
    """Preserve exactly the authorized input before conversion, including unknown records."""
    require(_fingerprint(source, fmt) == pin, "source changed before archiving")
    archive = base / "source-archive"
    archive.mkdir(mode=0o700)
    path = archive / source.name
    if source.is_dir():
        shutil.copytree(source, path, symlinks=True, copy_function=shutil.copyfile)
    else:
        with source.open("rb") as src, path.open("xb") as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
    require(_fingerprint(path, fmt) == pin, "detached archive differs from authorized bytes")
    return path


def _fidelity(source, target):
    # Compare ordered fields, not just totals. Never log text, arguments, URLs or media.
    if target is None:
        return None
    def fields(session):
        events = session.events
        return dict(
            boundaries=[(e.kind.value, e.role) for e in events],
            timestamps=[e.timestamp for e in events],
            recordIds=[e.provenance.source_id for e in events],
            tools=[(e.kind.value, e.tool_call_id, e.tool_name, e.text, e.payload) for e in events
                   if e.kind.value in ("tool_call", "tool_result")],
            compaction=[(i, e.text, e.payload) for i, e in enumerate(events) if e.kind.value == "compaction"],
            opaque=[(i, e.provenance.record_type, e.payload) for i, e in enumerate(events)
                    if e.kind.value == "opaque"],
        )
    before, after = fields(source), fields(target)
    return {key: before[key] == after[key] if any(value is not None for fields in (before, after)
                                                    for value in fields[key]) else None for key in before}


def _stage(request):
    conf, base = request["conf"], Path(request["base"])
    _archive(Path(conf["source"]), conf["sourceFormat"], conf["sha256"], base)
    c = _library(Path(request["install"]))
    if os.name == "nt":
        _windows_io(c)
    class NoProjectCommand:
        # Select the original path-based resource ID fallback without probing Git in a project.
        SubprocessError = subprocess.SubprocessError

        @staticmethod
        def run(*args, **kwargs):
            raise FileNotFoundError("Git discovery disabled in the offline converter")

    c.mastracode.subprocess = NoProjectCommand
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        session = replace(_load(c, conf, Path(tmp)), source_path=Path(conf["source"]))
        require(_messages(session), "no portable dialogue")
        if conf.get("preserveIdentity"):
            require(session.session_id and conf["sourceFormat"] == conf["targetFormat"],
                    "same-agent session identity unavailable")
            require(conf["sourceFormat"] not in SHARED or "sourceId" in conf, "bind shared session ID")
            home = base / "projection"
            home.mkdir(mode=0o700)
            output = _archive(Path(conf["source"]), conf["sourceFormat"], conf["sha256"], home)
            return dict(sourceId=session.session_id, targetId=session.session_id,
                        sourceEvents=session.event_counts(), sourceRecords=session.raw_record_count,
                        readback="byte-identical", reviewRequired=True, artifactSha256=conf["sha256"],
                        output=output.relative_to(base).as_posix(), projectionSha256=_digest(_tree(home)),
                        classification="same-agent-snapshot", targetVersion=session.cli_version)
        artifact = c.convert_session(session, c.ConversionOptions(
            c.TargetFormat(conf["targetFormat"]), cwd=Path(conf["cwd"]),
            target_cli_version=request["version"], session_id=str(uuid.uuid4())))
        home = base / "projection"
        home.mkdir(mode=0o700)
        output, parsed = _emit(c, artifact, home, Path(tmp))
        if parsed is not None:
            require(_messages(parsed), "no dialogue on readback")
        equal = _messages(session) == _messages(parsed) if parsed else None
        fidelity = _fidelity(session, parsed)
        # All content remains in the private projection. The journal stores only a result digest.
        return dict(sourceId=session.session_id, targetId=artifact.session_id,
                    sourceEvents=session.event_counts(), sourceRecords=session.raw_record_count,
                    targetEvents=parsed.event_counts() if parsed else None,
                    targetRecords=artifact.native_record_count, dropped=artifact.dropped,
                    warnings=[warning["code"] for warning in artifact.warnings],
                    readback="session" if parsed else "bundle",
                    dialogueEqual=equal, fidelity=fidelity, reviewRequired=bool(
                        not equal or artifact.dropped or artifact.warnings or False in (fidelity or {}).values()),
                    artifactSha256=artifact.target_sha256, output=output.relative_to(base).as_posix(),
                    projectionSha256=_digest(_tree(home)), classification="semantic-projection")


def run(plan, action):
    """The coordinator owns plan confirmation, journal locking and operation logging."""
    require(action in {"formats-review", "formats-stage"}, "unknown format action")
    report = _review(plan)
    if action == "formats-review":
        return report
    require(report["sourceBound"], "bind the reviewed sha256 in the approved plan")
    base = Path(plan["journal"]) / "formats-stage"
    base.mkdir(mode=0o700)
    conf = plan["formats"]
    source = Path(conf["source"])
    saved = base / "source-archive" / source.name
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}}
    env.update({k: str(base) for k in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE")})
    request = dict(conf=conf, base=str(base), version=report["targetVersion"], install=str(INSTALL))
    entry = "import sys; sys.path.insert(0,sys.argv[1]); import formats; formats._worker()"
    worker = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", entry,
                             str(Path(__file__).resolve().parent)],
                            cwd=base, env=env, input=json.dumps(request).encode(),
                            capture_output=True, timeout=300)
    require(worker.returncode == 0, "format worker interrupted, keep the incomplete stage")
    data = json.loads(worker.stdout)
    require("error" not in data, "format projection refused at " + data.get("error", "readback"))
    require(_fingerprint(Path(conf["source"]), report["sourceFormat"]) == conf["sha256"],
            "source changed during projection")
    require(_digest(_tree(base / "projection")) == data["projectionSha256"], "output drift")
    require(_fingerprint(saved, conf["sourceFormat"]) == conf["sha256"], "archive drift")
    report.update(data, writes=True, archive=saved.relative_to(base).as_posix(), archiveSha256=conf["sha256"],
                  clientRecognition=None, newTurn=None, mediaVerified=None, branchesVerified=None, archiveStatus=None)
    return report


def _worker():
    require(sys.flags.isolated and sys.flags.no_site, "isolated process required")
    try:
        request = json.load(sys.stdin)
        require(Path(request["base"]) == Path.cwd() and Path.cwd().name == "formats-stage"
                and not any(Path.cwd().iterdir()), "fresh worker directory required")
        result = _stage(request)
    except Exception as error:
        # Never pass an upstream diagnostic containing user data or a transcript fragment.
        tb = error.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        result = {"error": f"{type(error).__name__} {Path(tb.tb_frame.f_code.co_filename).name} {tb.tb_lineno}"}
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    raise SystemExit("use migrate.py formats-review or formats-stage")
