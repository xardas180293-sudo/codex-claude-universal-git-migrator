"""Read approved recovery repositories, static exports and tool installations offline."""
import portable_layout as layout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
import time
import tomllib
import zipfile

import drill
import bounded_zip
import rebuild
import resources as r
import transfer as t
from native import sha
from transfer import _require as check


def _fields(obj, required, optional=()):
    check(type(obj) is dict and set(required) <= obj.keys() <= set(required) | set(optional),
          "unexpected or missing inspection fields")


def _root(raw):
    path = t._path(raw)
    protected = [Path.home() / name for name in (
        ".codex", ".claude", ".agents", ".ssh", ".config", ".aws", ".gnupg", ".gemini")]
    protected += [Path(os.environ[name]).absolute() for name in
                  ("CODEX_HOME", "CLAUDE_CONFIG_DIR") if os.environ.get(name)]
    check(all(not path.is_relative_to(p) and not p.is_relative_to(path) for p in protected),
          "use a detached export outside profiles")
    t._directory(path)
    return path


def _pin(path, digest, maximum=4*1024*1024):
    check(t._ordinary(path).st_size <= maximum and t._owned(path), "oversize or foreign file")
    data = r._direct(path).read_bytes()
    check(hashlib.sha256(data).hexdigest() == digest, "file pin changed")
    return data


_MEMBER_LIMIT = 64 * 1024 * 1024


def _selection(opts):
    if "verifyMembers" not in opts:
        return []
    pins = opts["verifyMembers"]
    check(type(pins) is list and 1 <= len(pins) <= 16
          and all(type(pin) is str and re.fullmatch("[a-f0-9]{64}", pin) for pin in pins)
          and len(set(pins)) == len(pins), "select 1 to 16 distinct drill object hashes")
    return pins


def _hash_stream(stream, pin, remaining):
    check(type(remaining) is int and 0 <= remaining <= _MEMBER_LIMIT, "invalid drill object byte budget")
    digest, size = hashlib.sha256(), 0
    while True:
        block = stream.read(min(1024 * 1024, remaining - size + 1))
        if not block:
            break
        size += len(block)
        check(size <= remaining, "selected drill objects exceed byte budget")
        digest.update(block)
    check(digest.hexdigest() == pin, "selected drill object missing or changed")
    return size


def _verify_members(engine, work, repo, password, snapshot, pins, total):
    # rebuild._native captures stdout in full. Here stdout is untrusted binary
    # data, so retain its isolated environment and CLI flags but stream the pipe.
    exe = rebuild._tool(engine)
    env = rebuild._environment(work)
    if engine == "restic":
        env["RESTIC_PASSWORD"] = password
        prefix = [exe, "--no-cache", "--repo", str(repo), "--no-lock", "dump", snapshot]
    else:
        env.update(KOPIA_PASSWORD=password, KOPIA_CHECK_FOR_UPDATES="false")
        prefix = [exe, "--config-file", str(work / "repository.config"), "--no-progress",
                  "--no-persist-credentials", "--no-use-credential-manager",
                  "--disable-file-logging", "--disable-content-log", "show"]
    deadline, used, verified = time.monotonic() + 120, 0, []
    for pin in pins:
        member = "/drill-objects/" + pin
        operand = member if engine == "restic" else snapshot + member
        remaining = deadline - time.monotonic()
        check(remaining > 0, "drill object verification timed out")
        with subprocess.Popen([*prefix, operand], cwd=work, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as reader:
            timer = threading.Timer(remaining, reader.kill)
            timer.start()
            try:
                size = _hash_stream(reader.stdout, pin, min(_MEMBER_LIMIT, total) - used)
                check(reader.wait() == 0 and time.monotonic() <= deadline,
                      "native drill object read failed or timed out")
            finally:
                timer.cancel()
                timer.join()
                if reader.poll() is None:
                    reader.kill()
        used += size
        verified.append(dict(sha256=pin, bytes=size))
    return dict(count=len(verified), bytes=used, members=verified)


def _repository(opts, work):
    _fields(opts, ("engine", "recovery"), ("baseline", "pattern", "verifyMembers"))
    members = _selection(opts)
    plan = opts["recovery"]
    _fields(plan, ("owner", "journal", "rebuild"), ("schema",))
    check(plan.get("schema", 1) == 1 and isinstance(plan["owner"], str)
          and plan["owner"].strip(), "recovery coordinator required")
    spec, journal, _, repo, key = rebuild._paths(plan)
    engine = opts["engine"]
    check(spec["engine"] == engine and (engine == "restic" or "pattern" not in opts),
          "wrong repository or query")
    token = drill._digest([plan["owner"], spec, str(journal)])
    record = t._load(journal / "encrypted-copy.json", token)
    revision, runtime, _ = rebuild._PINS[engine]
    check(record and record["engine"] == engine and record["tip"] == spec["tip"]
          and record["revision"] == revision and record["runtime"] == runtime,
          "missing or stale recovery receipt")
    target = record["snapshot"]
    ids = [target]
    if "baseline" in opts:
        check(opts["baseline"] != target, "distinct snapshot required")
        ids.insert(0, opts["baseline"])
    length = 64 if engine == "restic" else 32
    check(all(re.fullmatch(r"[a-f0-9]{%s}" % length, name) for name in ids),
          "full snapshot IDs required")
    _root(str(repo))
    # Do not let a native reader follow a redirected local backend or a remote store.
    for directory, dirs, files in os.walk(repo, onerror=_walk_error):
        for name in dirs:
            t._ordinary(Path(directory) / name, directory=True)
        for name in files:
            t._ordinary(Path(directory) / name)
    password = rebuild._read_key(key, token)
    go = rebuild._native(engine, work, repo, password)
    report = dict(snapshot=target, tip=spec["tip"], revision=revision)
    if engine == "restic":
        pattern = opts.get("pattern", "*")
        check(isinstance(pattern, str) and re.fullmatch(r"[\w.*?][\w. *?-]{0,127}", pattern),
              "use a basename glob")
        def query(*args):
            return go(*args, "--no-lock", "--json")
        snapshots = json.loads(query("snapshots", *ids))
        check({s["id"] for s in snapshots} == set(ids), "snapshot not found")
        report["snapshots"] = [dict(id=s["id"], time=s["time"], tree=s["tree"]) for s in snapshots]
        report["stats"] = json.loads(query("stats", target))
        listing = map(json.loads, query("ls", target).splitlines())
        report["entries"] = [{k: row[k] for k in ("path", "type", "size", "mtime", "mode") if k in row}
                             for row in listing if "path" in row]
        report["matches"] = [m["path"] for group in json.loads(
            query("find", "--snapshot", target, pattern)) for m in group["matches"]]
        if len(ids) == 2:
            report["diff"] = list(map(json.loads, query("diff", *ids).splitlines()))
        files = [entry for entry in report["entries"] if entry["type"] == "file"]
        count, size = len(files), sum(entry.get("size", 0) for entry in files)
    else:
        go("repository", "connect", "filesystem", "--path", str(repo), "--readonly",
           "--cache-directory", str(work / "cache"), "--no-check-for-updates", "--no-enable-actions")
        rows = {s["id"]: s for s in json.loads(go("snapshot", "list", "--all", "--json"))
                if s["id"] in ids}
        check(rows.keys() == set(ids), "snapshot not found")
        objects = [rows[name]["rootEntry"]["obj"] for name in ids]
        check(all(re.fullmatch("[a-z0-9]{20,128}", obj) for obj in objects)
              and objects[-1] == record["object"], "unexpected Kopia root")
        report["snapshots"] = [dict(id=name, time=rows[name]["startTime"], object=obj,
                                    stats=rows[name]["stats"]) for name, obj in zip(ids, objects)]
        if len(ids) == 2:
            report["diff"] = go("diff", *objects).decode("utf8").splitlines()
        stats = rows[target]["stats"]
        count, size = stats["fileCount"], stats["totalSize"]
    check((count, size) == (record["files"], record["bytes"]), "snapshot and receipt disagree")
    if members:
        check(type(size) is int and size >= 0, "invalid snapshot byte count")
        if engine == "restic":
            paths = {"/drill-objects/" + pin for pin in members}
            selected = [entry for entry in files if entry["path"] in paths]
            check(sorted(entry["path"] for entry in selected) == sorted(paths),
                  "selected drill object missing or changed")
            check(all(type(entry.get("size", 0)) is int and entry.get("size", 0) >= 0 for entry in selected)
                  and sum(entry.get("size", 0) for entry in selected) <= _MEMBER_LIMIT,
                  "selected drill objects exceed byte budget")
        report["verifiedMembers"] = _verify_members(engine, work, repo, password,
                                                     target if engine == "restic" else objects[-1], members, size)
    return report


def _walk_error(error):
    raise error


def _plain_member(name, source):
    """Allow static nested dotfiles only, not chezmoi control files or attributes."""
    path = drill._rel(name)
    prefix = "dot_" if source else "."
    start, *rest = path.parts
    check(1 <= len(rest) <= 16 and start.startswith(prefix)
          and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", start[len(prefix):]), "static dot directory required")
    root = "." + start[len(prefix):]
    check(root.casefold() not in {".ssh", ".gnupg", ".aws", ".git", ".codex", ".claude", ".agents"},
          "sensitive dot directory")
    for item in rest:
        # A leading underscore or any chezmoi attribute may change native semantics.
        check(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", item)
              and not item.casefold().endswith(".tmpl")
              and not re.match(r"(?i)(?:dot|private|readonly|create|empty|executable|encrypted|"
                               r"modify|remove|run|symlink|exact|external|literal|once|before|after)_", item),
              "unsafe static member")
    target = Path(root, *rest)
    drill._not_private(Path(root))
    drill._not_private(target)
    return path, target.as_posix()


def _dotfiles(opts, work):
    _fields(opts, ("engine", "root", "desired", "current"), ("tree",))
    tree = opts.get("tree", False)
    check(type(tree) is bool, "boolean tree mode required")
    root = _root(opts["root"])
    exe = rebuild._tool("chezmoi")
    src, dest = work / "plain", work / "user"
    config = work / "empty.toml"
    config.write_bytes(b"")
    expected = {}
    for folder, files in ((src, opts["desired"]), (dest, opts["current"])):
        check(type(files) is dict and len(files) <= 128 and (files or folder == dest),
              "expected explicit static dotfile pins")
        folder.mkdir()
        for name, pin in files.items():
            if tree:
                leaf, target = _plain_member(name, folder == src)
            else:
                leaf = drill._rel(name).name
                prefix = "dot_" if folder == src else "."
                check(leaf.startswith(prefix) and re.fullmatch(r"[\w][\w.-]*", leaf[len(prefix):])
                      and not leaf.lower().endswith(".tmpl"), "unsafe static name")
                target = "." + leaf[len(prefix):]
                drill._not_private(Path(target))
            if folder == src:
                expected[target] = pin
            else:
                check(target in expected, "unmanaged current file")
            data = _pin(r._file(root, name), pin, 256*1024)
            (folder / leaf).parent.mkdir(exist_ok=True, parents=True)
            with (folder / leaf).open("xb") as out:
                out.write(data)
    def invoke(*args):
        process = subprocess.run([exe, "--no-pager", "--no-tty", "--refresh-externals=never",
                                  "--config", config, "--persistent-state", work / "state",
                                  "--cache", work / "cache", "--source", src, "--destination", dest,
                                  *args], cwd=work, env=rebuild._environment(work),
                                 input=b"", capture_output=True, timeout=60)
        check(process.returncode == 0, "native static inspection failed")
        return process.stdout
    status = invoke("status").decode("utf8").splitlines()
    diff = invoke("diff")
    # Preserve the useful edit locations without echoing any removed or proposed settings.
    hunks = [line.decode("ascii") for line in re.findall(
        rb"(?m)^@@ -[0-9,]+ \+[0-9,]+ @@", diff)]
    archive = invoke("archive", "--format", "zip")
    original = hashlib.sha256(archive).hexdigest()
    with bounded_zip.open_zip(archive, 128 * 256 * 1024) as bundle:
        # chezmoi on Windows marks directories with S_IFDIR but omits their
        # trailing slash. ZIP readers that rely on the slash create files
        # instead. Omit these redundant entries in nested archives only.
        dirs = {p.as_posix() for key in expected for p in Path(key).parents if p != Path(".")}
        seen = set()
        for info in bundle.infolist():
            name = info.filename.removesuffix("/")
            check(name not in seen, "duplicate dotfile archive member")
            seen.add(name)
            if name in dirs:
                check(stat.S_ISDIR(info.external_attr >> 16) and info.file_size == 0
                      and not bounded_zip.member(archive, bundle, info),
                      "invalid dotfile archive directory")
            else:
                check(name in expected and info.file_size <= 256 * 1024 and not info.is_dir()
                      and not stat.S_ISLNK(info.external_attr >> 16)
                      and hashlib.sha256(bounded_zip.member(archive, bundle, info)).hexdigest() == expected[name],
                      "dotfile archive readback differs")
        check(set(expected) <= seen, "dotfile archive incomplete")
        if tree and dirs & seen:
            normalized = io.BytesIO()
            with zipfile.ZipFile(normalized, "w", compression=zipfile.ZIP_DEFLATED) as out:
                for key in sorted(expected):
                    body = bounded_zip.member(archive, bundle, bundle.getinfo(key))
                    out.writestr(zipfile.ZipInfo(key), body, compress_type=zipfile.ZIP_DEFLATED)
            archive = normalized.getvalue()
            with bounded_zip.open_zip(archive, 128 * 256 * 1024) as reread:
                check({item.filename: hashlib.sha256(bounded_zip.member(archive, reread, item)).hexdigest()
                       for item in reread.infolist()}
                      == expected, "portable dotfile archive differs")
    # Keep raw diff and archive bytes out of coordinator reports.
    return dict(status=status, diffSha256=hashlib.sha256(diff).hexdigest(),
                diffBytes=len(diff), hunks=hunks, files=expected, zipBytes=len(archive),
                zipSha256=hashlib.sha256(archive).hexdigest(), nativeZipSha256=original,
                revision=rebuild._PINS["chezmoi"][0]), archive


def static_archive(options):
    """Return a verified ZIP in memory. The caller owns any separately authorized persistence."""
    check(type(options) is dict and options.get("engine") == "chezmoi", "static archive only")
    with tempfile.TemporaryDirectory() as temp:
        return _dotfiles(options, Path(temp))[1]


def _winget_inventory(opts):
    """Compare offline WinGet exports without registering or contacting any source."""
    _fields(opts, ("engine", "root", "manifest", "sha256"), ("current",))
    root = _root(opts["root"])

    def distinct(entries):
        result = {}
        for k, v in entries:
            check(k not in result, "duplicate WinGet field")
            result[k] = v
        return result

    def read(spec):
        _fields(spec, ("manifest", "sha256"))
        name = drill._rel(spec["manifest"])
        drill._not_private(name)
        check(name.suffix.lower() == ".json", "expected a WinGet JSON export")
        data = _pin(r._file(root, name), spec["sha256"])
        try:
            doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=distinct)
        except (UnicodeError, json.JSONDecodeError, RecursionError):
            raise ValueError("invalid WinGet JSON export") from None
        check(type(doc) is dict and type(doc.get("Sources")) is list
              and len(doc["Sources"]) <= 256, "invalid WinGet sources")
        packages = {}
        for number, source in enumerate(doc["Sources"]):
            check(type(source) is dict and type(source.get("Packages")) is list,
                  "missing WinGet package list")
            details = source.get("SourceDetails", {})
            check(type(details) is dict, "invalid WinGet source details")
            # The argument may contain internal URLs or credentials. Never open or echo it.
            identity = [details.get(k, "") for k in ("Identifier", "Type", "Argument")]
            check(all(type(v) is str and len(v) <= 4096 for v in identity), "invalid WinGet source")
            binding = hashlib.sha256(json.dumps(identity).encode()).hexdigest() if identity[0].strip() else None
            for index, item in enumerate(source["Packages"]):
                check(type(item) is dict and type(item.get("PackageIdentifier")) is str and
                      re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,255}", item["PackageIdentifier"]),
                      "invalid WinGet package identifier")
                key = item["PackageIdentifier"].casefold()
                version = item.get("Version")
                check(version is None or type(version) is str and len(version) <= 256 and version.isprintable(),
                      "invalid WinGet package version")
                if version is not None and version.strip().casefold() in ("", "unknown", "latest"):
                    version = None
                check(key not in packages and len(packages) < 20000, "ambiguous or excessive WinGet packages")
                packages[key] = (number, index, version, binding)
        return packages

    desired = read({k: opts[k] for k in ("manifest", "sha256")})
    check(desired, "empty desired WinGet export")
    compare = "current" in opts
    current = read(opts["current"]) if compare else {}
    counts = dict(matched=0, missing=0, sourceChanged=0, versionChanged=0, unresolved=0,
                  extra=0, pinned=0)
    differences = []
    for key in sorted(desired.keys() | current.keys()):
        wanted, found = desired.get(key), current.get(key)
        source, package, version, binding = wanted or found
        if not wanted:
            status = "extra"
        elif compare and not found:
            status = "missing"
        elif not binding or not version or (compare and not all(found[2:])):
            status = "unresolved"
        elif not compare:
            status = "pinned"
        elif binding != found[3]:
            status = "sourceChanged"
        elif version != found[2]:
            status = "versionChanged"
        else:
            status = "matched"
        counts[status] += 1
        if status not in ("matched", "pinned"):
            differences.append(dict(export="desired" if wanted else "current", source=source,
                                    package=package, status=status))
    return dict(compared=compare, counts=counts, differences=differences, desired=len(desired),
                current=len(current) if compare else None, imported=False, installed=False)


def _winget(opts, work):
    _fields(opts, ("engine", "queries"))
    commands = {"version": ["--version"], "import-help": ["import", "--help"],
                "export-help": ["export", "--help"]}
    queries = opts["queries"]
    check(type(queries) is list and queries and len(set(queries)) == len(queries)
          and set(queries) <= commands.keys(), "choose version and/or import-help, export-help")
    base = layout.PROGRAMS/"WindowsApps/Microsoft.DesktopAppInstaller_1.30.320.0_x64__8wekyb3d8bbwe"
    check(os.name == "nt" and
          r._sha(base / "winget.exe") == "2f155b10016ba21f6f4e6311b2ca1bde21bca6c073d947ece4a4bdff95640a47"
          and r._sha(base / "WindowsPackageManager.dll") ==
          "62645f06b56cdae4af6efa01ca69fcb983818ba38e63b25733dee3961e97b90c",
          "unverified Windows Package Manager")
    env = rebuild._environment(work)
    env.update(WINGET_DISABLE_TELEMETRY="1", PATH=str(base))
    answers = {}
    for key in queries:
        result = subprocess.run([base / "winget.exe", *commands[key]], cwd=work, env=env,
                                input=b"", capture_output=True, timeout=30)
        value = result.stdout.decode("utf8").strip()
        check(result.returncode == 0 and "v1.30.320" in value, "WinGet query failed")
        answers[key] = value
    return dict(answers=answers)


def _mise(opts):
    _fields(opts, ("engine", "root", "manifest", "sha256", "installs"), ("verifyFiles",))
    root, installs = _root(opts["root"]), _root(opts["installs"])
    name = opts["manifest"]
    check(drill._rel(name).name in ("mise.toml", ".mise.toml"), "explicit mise manifest required")
    data = _pin(r._file(root, name), opts["sha256"])
    try:
        # Parse only the already pinned bytes. Never run tasks or evaluate interpolations.
        declared = tomllib.loads(data.decode("utf-8-sig"))["tools"]
    except (UnicodeError, tomllib.TOMLDecodeError, RecursionError):
        raise ValueError("invalid mise manifest") from None
    check(type(declared) is dict and 0 < len(declared) <= 256 and
          len({key.casefold() for key in declared}) == len(declared), "invalid mise selection")
    tools = {}
    requested_pairs = set()
    for name, value in declared.items():
        check(re.fullmatch(r"[\w][\w.-]{0,80}", name), "simple mise tool names required")
        versions = value if type(value) is list else [value]
        versions = [v["version"] if type(v) is dict and set(v) == {"version"} else v for v in versions]
        check(0 < len(versions) <= 32 and all(type(v) is str and
              re.fullmatch(r"\d+(?:\.\d+){2,}(?:[-+][\w.-]+)?", v) for v in versions)
              and len(set(versions)) == len(versions), "mise profile requires resolved versions")
        requested_pairs.update((name, version) for version in versions)
        directory = installs / drill._rel(name)
        available = []
        if os.path.lexists(directory):
            t._directory(directory)
            for child in directory.iterdir():
                if re.fullmatch(r"\d+(?:\.\d+){2,}(?:[-+][\w.-]+)?", child.name):
                    t._ordinary(child, directory=True)
                    if any(child.iterdir()):
                        available.append(child.name)
        missing = [v for v in versions if v not in available]
        tools[name] = dict(requested=versions if type(value) is list else versions[0],
                           installedDirectories=sorted(available), matched=not missing, missing=missing)
    checks = opts.get("verifyFiles", {})
    check(type(checks) is dict and len(checks) <= 256, "invalid mise file selection")
    verified, remaining = 0, 1 << 30
    for relative, pin in checks.items():
        path = drill._rel(relative)
        check(len(path.parts) >= 3 and path.parts[:2] in requested_pairs, "unrequested mise version")
        drill._not_private(path)
        source = r._file(installs, path)
        size = source.stat().st_size
        check(t._owned(source) and 0 < size <= min(remaining, 512 << 20) and r._sha(source) == pin,
              "mise installed file differs")
        verified += 1
        remaining -= size
    return dict(tools=tools, verifiedFiles=verified, activated=False)


def _version(opts):
    _fields(opts, ("engine", "root", "sha256", "expected"))
    data = json.loads(_pin(_root(opts["root"]) / "package.json", opts["sha256"]))
    check(data["name"] == "git-worktree-organize" and all(
        re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.-]+)?", v)
        for v in (data["version"], opts["expected"])), "invalid package or version")
    return dict(package=data["name"], version=data["version"],
                matched=data["version"] == opts["expected"])


def _lfs(opts, work):
    _fields(opts, ("engine", "root", "pointers"))
    root, pins = _root(opts["root"]), opts["pointers"]
    check(type(pins) is dict and 0 < len(pins) <= 1024, "explicit LFS pointers required")
    binary = layout.PROGRAMS/"Git/ucrt64/bin"
    check(os.name == "nt" and
          r._sha(binary / "git-lfs.exe") == "7b38b496056a452ef1ce7df3e3b5f18ef5e252c943f754cf22bfddb59ca4db1c"
          and sha(binary / "git.exe") == "9c75f3f41eb5686bacde4b7c4fdfcd7970e8b699ee05c8d7a0cc9c8a7ddaffe8",
          "unverified Git or Git LFS")
    env = rebuild._environment(work)
    env.update(PATH=str(binary), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1",
               GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
               GIT_AUTHOR_EMAIL="offline@localhost", GIT_COMMITTER_EMAIL="offline@localhost")
    def execute(tool, *args):
        process = subprocess.run([binary / tool, *args], input=b"", cwd=work, env=env,
                                 capture_output=True, timeout=90)
        check(process.returncode == 0, "Git LFS isolated verification failed")
        return process.stdout
    execute("git.exe", "init", "--template=", "-q")
    assets = {}
    for index, (name, pin) in enumerate(pins.items()):
        source = root / drill._rel(name)
        drill._not_private(source)
        data = _pin(r._file(root, name), pin, 1024)
        match = re.fullmatch(rb"version https://git-lfs.github.com/spec/v1\r?\n"
                             rb"oid sha256:([a-f0-9]{64})\r?\nsize (\d+)\r?\n?", data)
        check(match, "expected standard LFS pointer")
        oid, size = match[1].decode(), int(match[2])
        relative = Path(".git/lfs/objects") / oid[:2] / oid[2:4] / oid
        src = r._direct(root / relative)
        check(src.stat().st_size == size and t._owned(src), "wrong LFS object size or owner")
        if oid not in assets:
            (work / relative).parent.mkdir(parents=True, exist_ok=True)
            r._copy(src, work / relative)
            assets[oid] = size
        (work / f"pointer-{index}").write_bytes(data)
    execute("git.exe", "add", "--", "pointer-*")
    execute("git.exe", "-c", "core.hooksPath=" + os.devnull, "commit", "-qm", "offline pointers")
    proof = execute("git-lfs.exe", "fsck", "--objects", "--dry-run", "HEAD")
    check(b"OK" in proof and all(r._sha(work / ".git/lfs/objects" / oid[:2] / oid[2:4] / oid)
                                 == oid for oid in assets), "corrupt isolated LFS object")
    return dict(pointers=len(pins), objects=len(assets), bytes=sum(assets.values()), verified=True)


def run(options):
    """No user command strings, profile searches, activation, or persistent writes."""
    try:
        check(type(options) is dict, "expected backup inspection options")
        options = options.copy()
        engine = options["engine"]
        if "owner" in options:
            owner = options.pop("owner")
            check(isinstance(owner, str) and owner.strip(), "coordinator required")
            if engine in ("restic", "kopia"):
                check(owner == options["recovery"]["owner"], "different recovery coordinator")
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            if engine in ("restic", "kopia"):
                report = _repository(options, work)
            elif engine == "chezmoi":
                report, _ = _dotfiles(options, work)
            elif engine == "winget":
                report = _winget_inventory(options) if "manifest" in options else _winget(options, work)
            elif engine == "mise":
                report = _mise(options)
            elif engine == "git-worktree-organize":
                report = _version(options)
            elif engine == "git-lfs":
                report = _lfs(options, work)
            else:
                raise ValueError("unsupported backup inspection")
        return dict(report, engine=engine, writes=False)
    except (OSError, KeyError, TypeError, IndexError, AttributeError, zipfile.BadZipFile,
            subprocess.SubprocessError) as error:
        raise ValueError("invalid input or required local runtime unavailable") from error
