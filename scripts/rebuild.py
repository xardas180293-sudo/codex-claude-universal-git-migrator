"""Second, encrypted copy of a sealed drill journal. See README.md.

No uploaded data, existing repository, account, global keyring, profile,
mount, arbitrary command or passphrase argument. A generated recovery key
must be retained privately outside the backup and coordinator directories.
"""
import portable_layout as layout
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile

import drill
import resources as r
import transfer as t
import secure_io
from transfer import _require as check


_TOOLS = layout.BACKUP
# Built with Go 1.27.5, GOOS=windows, GOARCH=amd64, CGO_ENABLED=0,
# -buildvcs=false -mod=readonly -trimpath, verified go.mod / go.sum / LICENSE.
_PINS = {
    "restic": ("eba42dac704a9731a134ac915a2b21b7bfb8faae",
               "41057e599c8de776d8496c013fbf41153592393711a9fb088cecff1d52f28e7c",
               "6f08a01a9fab5b24e139a09f15cc24a73087c7bc09e3bacf099fdf2d767bf897"),
    "kopia": ("37f2f39f64b4bee057ae712874c8102da949ba48",
              "ecd537d4f95f2f6bad077be765af44342e13c7ad5029f91101e6e8246653368c",
              "cd83acc95b12c0ee2a9271950b7f23be45294483b9e12869ef0d31fc9e8248f8"),
    "chezmoi": ("8ad55ac0c98df5a140262910fc69539345b2d340",
                "a8d3e6e17f453d57bc85009769851c247f1da4f8fd724265947fcade23c1739e",
                "6ce2375d89522ac7a1417320c8406886bc0ecb984baf41e3c27b8a07a81a30b2"),
}
_GO = {
    "version": "go1.27.5 windows/amd64",
    "sha256": "cd2b16395b939317e74e2237612ebd7a95cca6d423427f71905fb26341cdb109",
    "environment": dict(GOENV="off", GOTOOLCHAIN="local", GOWORK="off", CGO_ENABLED="0",
                        GOOS="windows", GOARCH="amd64", GOAMD64="v1"),
    "verify": ["go", "mod", "verify"],
}
_SOURCES = {
    "restic": ("restic/restic", "BSD-2-Clause", "./cmd/restic",
               "a80f1399e2400d116bb62962a16e214f398c30631bdfdbf0efd435a3447156a9",
               "af542d56407c2c20e80d549b2e6456f70778cbb986c9daa9cbab876efbdcfe3f"),
    "kopia": ("kopia/kopia", "Apache-2.0", ".",
              "79eb5c93e4d4cec3e884ae1680828480385aa7bcd9d4bcfc3fc352eccb036223",
              "0a803c68afb00701cc2bb8994a60415b0978ca7d0dda54d5cea44d018e21aa84"),
    "chezmoi": ("twpayne/chezmoi", "MIT", ".",
                "db1ef97eacf2637db8b5b761de44eb9d82e340b62f2b7066271569807ee9acad",
                "3ec44533c5998709b53d327a96e2e9ffce423dccf613ed1dd5d0623382aa682d"),
}


def _tool(engine):
    revision, digest, license_hash = _PINS[engine]
    exe = _TOOLS / (engine + ".exe")
    check(r._sha(exe) == digest and r._sha(_TOOLS / (engine + ".LICENSE")) == license_hash,
          "unverified backup runtime or license")
    return exe


def inventory():
    """Only these six public program and license files. No directory search or build."""
    rows = []
    for engine, (revision, digest, license_hash) in _PINS.items():
        repo, license_id, package, mod, sums = _SOURCES[engine]
        try:
            _tool(engine)
            status = "verified"
        except FileNotFoundError:
            status = "missing"
        except (ValueError, OSError):
            status = "unverified"
        binary = engine + ".exe"
        rows.append(dict(repository=repo, revision=revision, license=license_id,
                         goModSha256=mod, goSumSha256=sums, binary=binary,
                         sha256=digest, licenseFile=engine + ".LICENSE",
                         licenseSha256=license_hash, status=status,
                         build=["go", "build", "-buildvcs=false", "-mod=readonly",
                                "-trimpath", "-o", binary, package]))
    return dict(toolchain=_GO, programs=rows, writes=False)


def _environment(work):
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR")}
    env.update({k: str(work) for k in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
                                      "LOCALAPPDATA", "APPDATA", "XDG_DATA_HOME",
                                      "XDG_CACHE_HOME", "XDG_CONFIG_HOME")})
    return env


def static_dotfiles(root, entries, scratch):
    """Run the pinned full CLI on a new source made only of plain dotfiles."""
    exe = _tool("chezmoi")
    with tempfile.TemporaryDirectory(dir=scratch) as fresh:
        work = Path(fresh)
        src, home, config = work / "plain", work / "user", work / "empty.toml"
        src.mkdir()
        home.mkdir()
        config.write_bytes(b"")
        for row in entries:
            path = r._file(root, row["path"])
            check(re.fullmatch(r"dot_[\w][\w.-]*", path.name)
                  and not path.name.lower().endswith(".tmpl")
                  and row["target"] == "." + path.name[4:], "unsafe dotfile")
            r._copy(path, src / path.name)
            check(r._sha(src / path.name) == row["sha256"], "changed dotfile")
        for action in ("apply", "verify"):
            result = subprocess.run(
                [exe, "--no-pager", "--no-tty", "--refresh-externals=never",
                 "--config", config, "--persistent-state", work / "state",
                 "--cache", work / "cache", "--source", src, "--destination", home, action],
                cwd=work, env=_environment(work), input=b"", capture_output=True, timeout=60)
            check(result.returncode == 0, "native dotfile " + action + " failed")
        check({p.name for p in home.iterdir()} == {row["target"] for row in entries}
              and all(r._sha(home / row["target"]) == row["sha256"] for row in entries),
              "dotfile readback mismatch")
    return dict(revision=_PINS["chezmoi"][0], verified=len(entries))


_PG = layout.POSTGRES
_PG_RESTORE = "0b2cc70311888473b30a8b69aeeab8b6166ecd3d771e00551075849aab7b2d43"


def pg_catalogue(path):
    """Validate a PG custom dump without connecting to a server or executing SQL."""
    from doctor import _hold
    with _hold(path):
        digest = r._sha(path)
        result = _pg_readback(path)
        check(r._sha(path) == digest, "PostgreSQL export changed during validation")
        return result


def _pg_readback(path):
    exe = _PG / "pg_restore.exe"
    check(r._sha(exe) == _PG_RESTORE, "unverified pg_restore")
    with path.open("rb") as stream:
        check(stream.read(5) == b"PGDMP", "expected PostgreSQL custom export")
    # No paths, role names, DDL or data from the dump are echoed in the result.
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR")}
    listing = subprocess.run([exe, "--format=custom", "--list", path], env=env,
                             cwd=exe.parent, capture_output=True, input=b"", timeout=120)
    rows = [s for s in listing.stdout.splitlines() if re.match(rb"^\d+; ", s)]
    check(listing.returncode == 0 and rows, "invalid or empty PostgreSQL catalogue")
    # A --list run alone does not read the compressed table payloads.
    parsed = subprocess.run([exe, "--format=custom", "--file=" + os.devnull, path], env=env,
                            cwd=exe.parent, input=b"", stderr=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, timeout=600)
    check(parsed.returncode == 0, "truncated PostgreSQL export")
    entries = [re.sub(rb"^\d+; \d+ \d+ ", b"", row) for row in rows]
    counts = dict(tables=sum(s.startswith(b"TABLE ") and not s.startswith(b"TABLE DATA ") for s in entries),
                  tableData=sum(s.startswith(b"TABLE DATA ") for s in entries),
                  indexes=sum(s.startswith(b"INDEX ") and not s.startswith(b"INDEX ATTACH ") for s in entries),
                  constraints=sum(s.startswith((b"CONSTRAINT ", b"FK CONSTRAINT ")) for s in entries),
                  sequences=sum(s.startswith(b"SEQUENCE SET ") for s in entries))
    return dict(catalogue=len(rows), dataRead=True, imported=False, runtime=_PG_RESTORE, readback=counts)


def _native(engine, work, repo, password):
    exe = _tool(engine)
    env = _environment(work)
    if engine == "restic":
        env["RESTIC_PASSWORD"] = password
        prefix = ["--no-cache", "--repo", str(repo)]
    else:
        env["KOPIA_PASSWORD"] = password
        env["KOPIA_CHECK_FOR_UPDATES"] = "false"
        prefix = ["--config-file", str(work / "repository.config"), "--no-progress",
                  "--no-persist-credentials", "--no-use-credential-manager",
                  "--disable-file-logging", "--disable-content-log"]

    def invoke(*args, cwd=work):
        proc = subprocess.run([exe, *prefix, *args], cwd=cwd, env=env, input=b"",
                              capture_output=True, timeout=3600)
        check(proc.returncode == 0, f"{engine} {args[0]} failed ({proc.returncode})")
        return proc.stdout

    return invoke


def _paths(plan):
    spec = plan["rebuild"]
    check(isinstance(spec, dict) and set(spec)-{"files"} == {
        "engine", "archive", "repository", "key", "tip", "reviewed", "quiescent"}
          and spec["engine"] in ("restic", "kopia")
          and spec["reviewed"] is True and spec["quiescent"] is True
          and re.fullmatch("[0-9a-f]{64}", spec["tip"]), "invalid encrypted recovery plan")
    selected=_selected(spec)
    if selected is not None:
        check(spec["tip"]==drill._digest(selected),"manifest pin differs")
    journal = t._path(plan["journal"])
    src, repo, key = [t._path(spec[k]) for k in ("archive", "repository", "key")]
    protected = [_TOOLS, *(Path.home() / n for n in (".codex", ".claude", ".agents", ".ssh",
                                                    ".config", ".aws", ".gnupg"))]
    protected += [Path(os.environ[k]).absolute() for k in
                  ("CODEX_HOME", "CLAUDE_CONFIG_DIR") if os.environ.get(k)]
    for path in (journal, src, repo, key):
        check(all(not path.is_relative_to(p) and not p.is_relative_to(path)
                  for p in protected), "overlapping recovery paths")
        protected.append(path)
    t._directory(journal)
    # Neither the original disk nor the old archive parent is needed for verify.
    t._directory(repo.parent)
    t._directory(key.parent)
    check(key.parent not in (repo.parent, src.parent, journal.parent) and
          key.name.endswith(".megahub-key"), "separate private key directory required")
    return spec, journal, src, repo, key


def _payload(root, tip):
    """Bind the head and the precise transitive blob set, excluding unrelated files."""
    t._directory(root)
    header = root / "drill-head.json"
    head = json.loads(r._direct(header).read_bytes())
    check(head["tip"] == tip, "different recovery tip")
    store, chain, actual = drill._chain(root, head["plan"])
    check(head == actual, "journal changed")
    pins = set()
    for level in chain:
        pins.add(drill._digest(level))
        for rec in level["repos"].values():
            pins.update(rec[k] for k in ("bundle", "extraPack", "objects") if k in rec)
        pins.update(info[2] for _, _, info in level["files"] if info)
        for export in level.get("exports", []):
            pins.update(info[2] for _, info in export["rows"] if info)
    files = {"drill-head.json": r._sha(header)}
    for pin in sorted(pins):
        drill._blob(store, pin)
        files["drill-objects/" + pin] = pin
    return files


def _selected(spec):
    """The owner binds every relative member, never a recursive wildcard."""
    import unicodedata
    from pathlib import PureWindowsPath
    selected=spec.get("files")
    if selected is None and "files" not in spec:
        return None
    check(type(selected) is dict and 1 <= len(selected) <= 20000, "invalid manifest size")
    names={}
    for name,pin in selected.items():
        check(type(name) is str and 0<len(name)<=512 and type(pin) is str
              and re.fullmatch("[a-f0-9]{64}",pin) and "\\" not in name
              and name==unicodedata.normalize("NFC",name)
              and not re.search(r'[<>:"|?*\x00-\x1f]',name), "invalid member or digest")
        parts=name.split("/")
        check(len(parts)<=64,"manifest depth")
        for i,part in enumerate(parts):
            check(part not in ("",".","..") and not part.endswith(("."," ")) and
                  not PureWindowsPath(part).is_reserved() and
                  part.casefold() not in {".git",".ssh",".gnupg",".codex",".claude",".agents",".aws",
                    ".env",".config","credentials.json","auth.json","id_rsa","id_ed25519"} and
                  not part.casefold().endswith((".megahub-key",".pem",".pfx",".key")),
                  "protected manifest member")
            prefix="/".join(parts[:i+1])
            entry=(prefix,i==len(parts)-1)
            check(names.setdefault(prefix.casefold(),entry)==entry, "manifest collision")
    return dict(sorted(selected.items()))


def _selection(root, tip, files=None):
    if files is None:
        return _payload(root,tip)
    t._directory(root)
    check(tip==drill._digest(files), "manifest pin differs")
    for name,pin in files.items():
        check(r._sha(r._file(root,name))==pin,"selected file differs from plan")
    return files


def _readback(path, tip, digest, selected=None):
    files = _selection(path, tip, selected)
    scanned = t._scan([path])
    expected = {(0,k) for k in files}
    for name in files:
        expected.update((0,d.as_posix()) for d in Path(name).parents if d!=Path('.'))
    check(set(scanned)==expected and drill._digest(files)==digest,
          "incomplete or unexpected encrypted payload")
    return len(files)

def _write_key(key, token):
    # A new random local secret, never an existing account or profile credential.
    value = secrets.token_hex(32)
    secure_io.create_json(key, dict(schema="megahub-key", plan=token, secret=value))
    return value


def _read_key(key, token):
    info = secure_io.read_json(r._direct(key), maximum=511)
    check(isinstance(info, dict) and info.get("schema") == "megahub-key"
          and info.get("plan") == token and isinstance(info.get("secret"), str)
          and re.fullmatch("[0-9a-f]{64}", info["secret"]), "wrong recovery key")
    return info["secret"]


def _operate(spec, work, repo, password, record, source, receiver):
    engine = spec["engine"]
    native = _native(engine, work, repo, password)
    if engine == "restic":
        if source:
            native("init")
            output = native("backup", "--json", "--host", "offline", ".", cwd=source)
            row, = [j for j in map(json.loads, output.splitlines()) if j.get("message_type") == "summary"]
            record["snapshot"] = row["snapshot_id"]
        check(re.fullmatch("[a-f0-9]{64}", record["snapshot"]), "invalid restic snapshot")
        native("check", "--read-data")
        native("restore", record["snapshot"], "--target", str(receiver), "--verify")
    else:
        native("repository", "create" if source else "connect", "filesystem",
               "--path", str(repo), "--cache-directory", str(work / "cache"),
               "--no-check-for-updates", "--no-enable-actions", *([] if source else ["--readonly"]))
        if source:
            row = json.loads(native("snapshot", "create", "--json", "--fail-fast",
                                    "--force-hash=100", str(source)))
            record.update(snapshot=row["id"], object=row["rootEntry"]["obj"])
        check(re.fullmatch("[0-9a-f]{32,64}", record["snapshot"])
              and re.fullmatch("[a-z0-9]{20,128}", record["object"]), "invalid kopia snapshot")
        native("snapshot", "verify", "--verify-files-percent=100", record["snapshot"])
        native("snapshot", "restore", "--skip-owners", "--skip-permissions",
               record["object"], str(receiver))
    return _readback(receiver, spec["tip"], record["digest"],spec.get("files"))


def run(plan, action):
    check(action in ("recovery-tools", "recovery-snapshot", "recovery-verify",
                     "recovery-extract"), "invalid encrypted recovery operation")
    if action == "recovery-tools" and plan.get("rebuild") == {"inventory": True}:
        return inventory()
    spec, journal, archive, repo, key = _paths(plan)
    engine, tip = spec["engine"], spec["tip"]
    selected=_selected(spec)
    revision, runtime, _ = _PINS[engine]
    _tool(engine)
    token = drill._digest([plan["owner"], spec, str(journal)])
    receipt = journal / "encrypted-copy.json"
    if action == "recovery-tools":
        files = _selection(archive,tip,selected) if not os.path.lexists(receipt) else {}
        return dict(engine=engine, revision=revision, runtime=runtime, tip=tip,
                    sourceFiles=len(files), writes=False)
    with t._lock(journal):
        record = t._load(receipt, token)
        create = action == "recovery-snapshot" and not record
        extract = action == "recovery-extract"
        check(create or record, "missing encrypted snapshot receipt")
        if extract:
            t._directory(archive.parent)
            if os.path.lexists(archive):
                check(record.get("extracted") == t._identity(archive), "occupied archive target")
                _readback(archive,tip,record["digest"],selected)
                extract = False
        with tempfile.TemporaryDirectory(dir=journal) as temp:
            work, source = Path(temp), None
            if create:
                check(not os.path.lexists(repo) and not os.path.lexists(key),
                      "repository or key already exists")
                files = _selection(archive,tip,selected)
                required = sum((archive / name).stat().st_size + 4096 for name in files)
                check(shutil.disk_usage(journal).free > required * 3 and
                      shutil.disk_usage(repo.parent).free > required * 2, "insufficient archive capacity")
                source = work / "projection"
                source.mkdir()
                for name in files:
                    (source/name).parent.mkdir(parents=True,exist_ok=True)
                    r._copy(archive / name, source / name)
                record = dict(plan=token, engine=engine, tip=tip, digest=drill._digest(files),
                              runtime=runtime, revision=revision, files=len(files), bytes=required-4096*len(files))
                _readback(source,tip,record["digest"],selected)
                password = _write_key(key, token)
                repo.mkdir()
            else:
                check(record["tip"] == tip and record["runtime"] == runtime, "different engine or archive")
                t._directory(repo)
                password = _read_key(key, token)
            if extract:
                check(shutil.disk_usage(archive.parent).free > record["bytes"] + 4096 * record["files"],
                      "insufficient extraction capacity")
            # Keep partial restores private, publish only a completely verified receiver.
            with tempfile.TemporaryDirectory(dir=archive.parent if extract else work) as stage:
                receiver = Path(stage) / "receiver"
                count = _operate(spec, work, repo, password, record, source, receiver)
                check(record["files"] == count, "encrypted snapshot file count mismatch")
                if create:
                    check(files == _selection(archive,tip,selected), "source changed during encrypted snapshot")
                if extract:
                    check(not os.path.lexists(archive), "occupied archive target")
                    receiver.rename(archive)
                    record.update(extracted=t._identity(archive))
            if create or extract:
                t._save(receipt, record)
            return dict(engine=engine, revision=revision, tip=tip, files=count,
                        bytes=record["bytes"], verified=True, snapshot=record["snapshot"],
                        restored=action == "recovery-extract", reused=not (create or extract))
