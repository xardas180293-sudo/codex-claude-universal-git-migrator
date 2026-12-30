"""Portable project skills. Archive checks for local projects.

Only selected Git blobs are exported. No checkout, filters, network, startup hooks,
module imports or discovery of other projects. See README.md for trust boundaries.
"""
from contextlib import contextmanager
from io import BytesIO
import os
from pathlib import Path
import re
import stat
import unicodedata
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from configuration import _SKILLS, _NAME, _plan_digest
from native import require, sha
from sessions import create, read
from transfer import _directory, _ordinary, _path, _git, _digest, _json, _lock

import hashlib, shutil, subprocess, sys, zipfile
from transfer import _git_command, _private_journal
_EXISTS = os.path.lexists
_PIN = re.compile("[0-9a-f]{64}")
_ID = re.compile("[0-9a-f]{40}(?:[0-9a-f]{24})?")


def _component(part):
    # Reject NTFS short names and Unicode aliases.
    require(part and not part.endswith((" ", ".")) and part.casefold() != ".git"
            and not re.search(r'[\\:<>"|?*~\x00-\x1f]', part)
            and not re.match(r"^(CON|CONIN\$|CONOUT\$|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]) *([.]|$)",
                             part, re.I)
            and unicodedata.normalize("NFC", part) == part
            and not any(unicodedata.category(c) == "Cf" for c in part), "unsafe skill path")


def _scope(spec):
    require(_ID.fullmatch(spec["commit"]), "full Git commit required")
    skills = spec["skills"]
    require(isinstance(skills, list) and 0 < len(skills) <= _limits(spec)["members"], "explicit skills required")
    names = [entry["name"] for entry in skills]
    require(all(_NAME.fullmatch(n) for n in names)
            and len({n.casefold() for n in names}) == len(names), "invalid or duplicate skill")
    for n in names:
        _component(n)
    return sorted(names)


def _limits(spec):
    # Quotas are part of the confirmed plan, never taken from the ZIP.
    caps = {"members": 100000, "archive": 4 << 30, "expanded": 8 << 30,
            "ratio": 1100, "metadata": 64 << 20, "reserve": 128 << 20}
    selected = spec.get("limits", {})
    require(type(selected) is dict and selected.keys() <= caps.keys()
            and all(type(v) is int and 0 < v < 2**63 for v in selected.values()), "invalid bundle limits")
    return caps | selected


class _Sink:
    """One deterministic non-seekable ZIP stream, including during read-only review."""
    def __init__(self, budget, dest=None):
        self.hash, self.total, self.budget, self.dest = hashlib.sha256(), 0, budget, dest

    def write(self, data):
        self.total += len(data)
        require(self.total <= self.budget, "archive too large or insufficient space")
        self.hash.update(data)
        if self.dest is not None:
            require(self.dest.write(data) == len(data), "short write")
        return len(data)

    def tell(self):
        return self.total

    def flush(self):
        if self.dest:
            self.dest.flush()


def _member(source, size, header, dest=None):
    result, start = hashlib.sha256(), bytearray()
    while size:
        block = source.read(min(size, 256 << 10))
        require(block, "incomplete member")
        size -= len(block)
        result.update(block)
        if len(start) < 128 or header:
            start.extend(block[:max(0, (1024 << 10 if header else 128) - len(start))])
            if header and re.search(br"(?m)^---[ \t]*\r?\n.+?^---[ \t]*\r?$", start, re.S):
                header = False
        if dest is not None:
            require(dest.write(block) == len(block), "short write")
    require(not start.startswith(b"version https://git-lfs.github.com/spec/"), "resolve LFS separately before export")
    return result.hexdigest(), bytes(start)


def _pins(groups):
    result = []
    for name, files in sorted(groups.items()):
        require("SKILL.md" in files, "missing skill")
        parts = re.split(br"(?m)^---[ \t]*\r?$", files["SKILL.md"][1], maxsplit=2)
        require(len(parts) == 3 and not parts[0] and
                re.findall(r"(?m)^name:[ \t]*(.*?)[ \t]*\r?$", parts[1].decode("utf8")) == [name],
                "skill name and directory must agree")
        result.append(dict(name=name, sha256=_digest(_json({f: d[0] for f, d in files.items()})),
                           executables=sorted(f for f, d in files.items() if d[2])))
    return result


def _check_path(spelling, parts):
    for i, part in enumerate(parts):
        _component(part)
        key = "/".join(parts[:i + 1])
        kind = (key, i == len(parts) - 1)
        require(spelling.setdefault(key.casefold(), kind) == kind, "ambiguous skill path")


def _unpack(raw, spec):
    return _scan_zip(BytesIO(raw), spec)


def _scan_zip(stream, spec):
    caps = _limits(spec)
    size = stream.seek(0, 2)
    require(size <= caps["archive"], "archive too large")
    stream.seek(0)
    require(hashlib.file_digest(stream, "sha256").hexdigest() == spec["sha256"], "archive seal mismatch")
    # Read bounded ZIP/ZIP64 directory metadata before ZipFile constructs objects.
    end = zipfile._EndRecData(stream)
    require(end and end[4] <= caps["members"] and end[5] <= caps["metadata"]
            and end[0] in (b"PK\x05\x06", b"PK\x06\x06"), "invalid or oversized central directory")
    groups = {name: {} for name in _scope(spec)}
    spelling, total = {}, 0
    with ZipFile(stream) as z:
        require(z.comment == spec["commit"].encode() and len(z.infolist()) == end[4], "archive commit or size")
        for item in z.infolist():
            parts = item.orig_filename.split("/")
            require(len(parts) >= 4 and len(parts) <= 256 and parts[:2] == [".agents", "skills"]
                    and parts[2] in groups, "unselected archive member")
            _check_path(spelling, parts)
            files, rel = groups[parts[2]], "/".join(parts[3:])
            mode = item.external_attr >> 16
            total += item.file_size
            require(total <= caps["expanded"] and rel not in files and item.flag_bits & 1 == 0
                    and item.compress_type in (0, ZIP_DEFLATED)
                    and item.file_size <= max(1, item.compress_size) * caps["ratio"]
                    and stat.S_ISREG(mode) and stat.S_IMODE(mode) in (0o644, 0o755),
                    "duplicate, oversized or non-regular skill member")
            with z.open(item) as src:
                pin, header = _member(src, item.file_size, rel == "SKILL.md")
                require(not src.read(1), "excess ZIP data")
            files[rel] = pin, header if rel == "SKILL.md" else b"", bool(mode & 0o111), item
    require(spec["skills"] == _pins(groups), "skill contents or executable list changed")
    return groups


def _pack(source, spec, output):
    names, commit, caps = _scope(spec), spec["commit"], _limits(spec)
    require(Path(os.fsdecode(_git(source, "rev-parse", "--show-toplevel").rstrip(b"\r\n"))) == source,
            "source must be the worktree root")
    require(_git(source, "cat-file", "-t", commit).strip() == b"commit", "source is not a commit")
    scope = _SKILLS[spec.get("client", "codex")]
    listing = _git(source, "ls-tree", "-r", "-z", "-l", commit, "--", *(scope + "/" + n for n in names))
    require(len(listing) <= caps["metadata"], "Git directory too large")
    rows, total, spelling = [], 0, {}
    for line in listing.split(b"\0"):
        if not line:
            continue
        attributes, path = line.split(b"\t", 1)
        mode, kind, oid, size = attributes.split()
        require(kind == b"blob" and mode in (b"100644", b"100755"), "linked or external Git entry")
        total += int(size)
        require(len(rows) < caps["members"] and total <= caps["expanded"], "skill export exceeds budget")
        name, relative = path.decode("utf8").removeprefix(scope + "/").split("/", 1)
        require(name in names, "unexpected Git entry")
        _check_path(spelling, [name, *relative.split("/")])
        rows.append((oid, int(size), name, relative, mode == b"100755"))
    groups = {name: {} for name in names}
    cmd, env = _git_command(source, "cat-file", "--batch")
    with subprocess.Popen(cmd, cwd=source, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as git, ZipFile(output, "w", compression=ZIP_DEFLATED) as z:
        z.comment = commit.encode()
        try:
            for oid, size, name, rel, executable in rows:
                git.stdin.write(oid + b"\n")
                git.stdin.flush()
                require(git.stdout.readline().split() == [oid, b"blob", str(size).encode()], "unexpected Git blob")
                entry = ZipInfo(f".agents/skills/{name}/{rel}")
                entry.create_system, entry.compress_type, entry.file_size = 3, ZIP_DEFLATED, size
                entry.external_attr = (0o100755 if executable else 0o100644) << 16
                with z.open(entry, "w") as dest:
                    pin, header = _member(git.stdout, size, rel == "SKILL.md", dest)
                require(git.stdout.read(1) == b"\n", "incomplete Git blob")
                groups[name][rel] = pin, header if rel == "SKILL.md" else b"", executable
            git.stdin.close()
            require(git.wait() == 0, "Git batch failed")
        finally:
            if git.poll() is None:
                git.kill()
    return dict(commit=commit, skills=_pins(groups), sha256=output.hash.hexdigest())

def _local(value):
    path = _path(value)
    profiles = [Path.home() / n for n in (".codex", ".claude", ".agents")]
    profiles += [Path(os.environ[k]).resolve() for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR") if os.getenv(k)]
    require(not any(path.is_relative_to(p) or p.is_relative_to(path) for p in profiles),
            "project paths only")
    return path


def _archive(spec, project, journal):
    archive = _local(spec["archive"])
    _directory(archive.parent)
    _component(archive.name)
    require(archive.suffix == ".zip" and not archive.is_relative_to(project)
            and not archive.is_relative_to(journal), "independent archive required")
    return archive


def _open(archive, spec):
    require(_ordinary(archive).st_size <= _limits(spec)["archive"], "archive too large")
    with archive.open("rb") as stream:
        return _scan_zip(stream, spec)


def _export(spec, source, journal, review):
    archive = _archive(spec, source, journal)
    caps, exists = _limits(spec), _EXISTS(archive)
    require(not set(spec) - {"source", "commit", "client", "archive", "skills", "sha256", "limits"},
            "unexpected export field")
    budget = min(caps["archive"], shutil.disk_usage(archive.parent).free - caps["reserve"])
    if exists or review:
        seal = _pack(source, spec, _Sink(caps["archive"] if exists else budget))
        if exists:
            # Also accept an older seekable ZIP with the exact same Git payload.
            seal["sha256"] = sha(archive)
            _open(archive, dict(seal, limits=caps))
    else:
        tmp = archive.with_name(uuid4().hex + ".tmp")
        with tmp.open("xb") as stream:
            own = os.fstat(stream.fileno())
            try:
                seal = _pack(source, spec, _Sink(budget, stream))
                stream.flush()
                os.fsync(stream.fileno())
                require(all(spec[k] == v for k, v in seal.items()), "review exact export pins")
            finally:
                stream.close()
                if sys.exc_info()[0] and os.path.samestat(own, tmp.lstat()):
                    tmp.unlink()
        try:
            _open(tmp, dict(seal, limits=caps))
            require(os.path.samestat(own, tmp.lstat()), "temporary archive changed")
            os.link(tmp, archive)
        finally:
            if os.path.samestat(own, tmp.lstat()):
                tmp.unlink()
        require(sha(archive) == seal["sha256"], "published archive changed")
    if not review or "sha256" in spec:
        require(all(spec[k] == v for k, v in seal.items()), "review exact export pins")
    return dict(seal, archive=str(archive), reused=exists)


def _folder(path, create_missing=False, *, private=False):
    if not _EXISTS(path) and create_missing:
        path.mkdir(mode=0o700)
    if _EXISTS(path):
        _directory(path)
        if private:
            _private_journal(path)
    return path


@contextmanager
def _read_lock(cache):
    """Share transfer._lock's byte without creating a file for a read-only review."""
    lock = _folder(cache, private=True) / "git-transfer.lock"
    if not _EXISTS(lock):
        yield
        require(not _EXISTS(lock), "writer appeared during review")
        return
    _ordinary(lock)
    with lock.open("rb") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBRLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("project bundle writer active") from exc
        yield


def _tree(folder):
    """Include unknown entries, empty directories, links and executable drift."""
    if not _EXISTS(folder):
        return None
    _directory(folder)
    todo, hashes, executable = [folder], {}, []
    while todo:
        current = todo.pop()
        children = list(current.iterdir())
        require(children, "unexpected empty skill directory")
        for child in children:
            if stat.S_ISDIR(child.lstat().st_mode):
                _ordinary(child, directory=True)
                todo.append(child)
            else:
                mode = _ordinary(child).st_mode
                rel = child.relative_to(folder).as_posix()
                hashes[rel] = sha(child)
                if mode & 0o111 and os.name != "nt":
                    executable.append(rel)
    return dict(sha256=_digest(_json(hashes)), executables=sorted(executable))


def _expected(spec):
    if not spec:
        return {}
    _scope(spec)
    require(_PIN.fullmatch(spec["sha256"]), "archive pin required")
    return {e["name"]: dict(sha256=e["sha256"], executables=[] if os.name == "nt" else e["executables"])
            for e in spec["skills"]}


def _move(src, dest, expected):
    require(_tree(src) == expected and not _EXISTS(dest), "bundle destination changed")
    src.rename(dest)
    require(_tree(dest) == expected, "bundle readback failed")


def _stage(base, files, expected, archive):
    stage = base / uuid4().hex
    stage.mkdir(mode=0o700)
    _directory(stage)
    _private_journal(stage)
    for rel, (pin, _, execute, item) in files.items():
        dest = stage / rel
        # parents=True applies mode only to the leaf. Check each component
        # before creating children so no intermediate directory is public.
        parent = stage
        for part in dest.parent.relative_to(stage).parts:
            parent = _folder(parent / part, True, private=True)
        with archive.open(item) as src, dest.open("xb") as out:
            actual, _ = _member(src, item.file_size, False, out)
            require(actual == pin and not src.read(1), "changed archive member")
            out.flush()
            os.fsync(out.fileno())
        if execute and os.name != "nt":
            dest.chmod(0o700)
    require(_tree(stage) == expected, "staged skill changed")
    return stage


def _receive(plan, spec, project, journal, action, groups):
    review, undo = action == "bundle-review", action == "bundle-rollback"
    previous = spec.get("previous")
    require(set(spec) - {"limits"} == {"recipient", "client", "archive", "commit", "skills", "sha256"} |
            ({"previous"} if previous else set()), "unexpected receiver field")
    require(review or undo or action == ("bundle-update" if previous else "bundle-import"),
            "wrong bundle operation")
    old, new = _expected(previous), _expected(spec)
    require(not previous or old.keys() == new.keys(), "update requires the same selection")
    token = _plan_digest(plan)
    root = _folder(_folder(project / _SKILLS[spec["client"]].split("/")[0]) / "skills")
    cache = _folder(project / ".megahub-bundles", private=True)
    vault = _folder(cache / token, private=True)
    pending = cache / "pending.json"
    if _EXISTS(pending):
        _ordinary(pending)
        require(read(pending) == {"plan": token}, "recover the unfinished project bundle first")
    receipt = journal / "bundle-started.json"
    started = _EXISTS(receipt)
    if started:
        _ordinary(receipt)
        require(read(receipt) == {"plan": token}, "foreign bundle journal")
    require(started or not _EXISTS(vault), "unexpected bundle backup")
    require(not undo or started, "no matching bundle operation")
    reverted = journal / "bundle-reverted.json"
    closing = _EXISTS(reverted)
    if closing:
        _ordinary(reverted)
        require(undo and _EXISTS(pending) and read(reverted) == {"plan": token}, "already reverted")
    changes = [n for n in new if old.get(n) != new[n]]
    states = {}
    for name in new:
        live, saved, retired = root / name, vault / ("old-" + name), vault / ("new-" + name)
        current, backup, removed = _tree(live), _tree(saved), _tree(retired)
        before, after = old.get(name), new[name]
        if current == before and backup is None and (removed is None or undo and removed == after):
            states[name] = "original"
        elif started and current == after and backup == before and removed is None:
            states[name] = "applied"
        elif started and previous and current is None and backup == before and (
                removed is None or undo and removed == after):
            states[name] = "between"
        else:
            raise ValueError("recipient or recovery copy differs from the approved version")
    result = dict(commit=spec["commit"], sha256=spec["sha256"], client=spec["client"],
                  changed=changes, unchanged=len(new) - len(changes))
    # A missing destination only denotes an unfinished move during a recorded
    # switch. Never infer that a later deletion authorizes a partial rollback.
    if started and not _EXISTS(pending):
        require(all(states[n] == "applied" for n in changes), "completed bundle destination changed")
    if closing:
        require(all(states[n] == "original" for n in changes), "restored destination changed")
    if review:
        return dict(result, states=states)
    if not _EXISTS(pending):
        marker = cache / (uuid4().hex + ".tmp")
        create(marker, {"plan": token})
        marker.rename(pending)
    if not started:
        create(receipt, {"plan": token})
    _folder(vault, True, private=True)
    if not undo:
        _folder(root.parent, True)
        _folder(root, True)
        with ZipFile(_archive(spec, project, journal)) as archive:
            staged = {n: _stage(vault, groups[n], new[n], archive) for n in changes if states[n] != "applied"}
    for name in changes:
        live, saved = root / name, vault / ("old-" + name)
        if undo:
            if states[name] == "applied":
                _move(live, vault / ("new-" + name), new[name])
            if previous and states[name] != "original":
                _move(saved, live, old[name])
        elif states[name] != "applied":
            if previous and states[name] == "original":
                _move(live, saved, old[name])
            try:
                _move(staged[name], live, new[name])
            except (OSError, ValueError):
                # Restore only a verified predecessor into a still-empty slot.
                # A concurrent edit or a completed rename must remain untouched.
                if previous and not _EXISTS(live):
                    _move(saved, live, old[name])
                raise
    expected = old if undo else new
    require(all(_tree(root / n) == expected.get(n) for n in new), "recipient verification failed")
    _ordinary(pending)
    require(read(pending) == {"plan": token}, "bundle recovery marker changed")
    if undo and not closing:
        create(reverted, {"plan": token})
    pending.rename(vault / (uuid4().hex + ".checked"))
    return dict(result, verified=len(new), reverted=undo, recovery=str(vault))


def run(plan, action):
    spec, journal = plan["bundle"], _local(plan["journal"])
    require(set(plan) == {"schema", "owner", "journal", "bundle"}, "separate bundle plan required")
    _directory(journal)
    exporting = "source" in spec
    project = _local(spec["source" if exporting else "recipient"])
    # Only the project root may inherit Windows Modify. Keep all archive,
    # program and recovery directories on the strict ownership policy.
    warnings = []
    _directory(project, project_warnings=warnings)

    def report(result):
        if warnings:
            result["warnings"] = warnings
        return result
    require(not journal.is_relative_to(project) and not project.is_relative_to(journal),
            "independent bundle journal required")
    if exporting:
        require(action in ("bundle-review", "bundle-export"), "export plan required")
        return report(_export(spec, project, journal, action == "bundle-review"))
    require(_ordinary(project / ".megahub-owner").st_size <= 4096 and
            (project / ".megahub-owner").read_text("utf8").strip() == plan["owner"], "recipient owner")
    require(action in ("bundle-review", "bundle-import", "bundle-update", "bundle-rollback"),
            "unknown bundle action")
    # Snapshot each archive exactly once. Recheck mutable destinations under the project lock.
    groups = {}
    cache = project / ".megahub-bundles"
    if action != "bundle-rollback":
        groups = _open(_archive(spec, project, journal), spec)
        usage = sum(v[3].file_size + 4096 for files in groups.values() for v in files.values())
        require(shutil.disk_usage(project).free >= usage + _limits(spec)["reserve"], "insufficient staging space")
        if previous := spec.get("previous"):
            _open(_archive(previous, project, journal), previous)
        with _read_lock(cache):
            reviewed = _receive(plan, spec, project, journal, "bundle-review", groups)
        if action == "bundle-review":
            return report(reviewed)
        require(action == ("bundle-update" if previous else "bundle-import"), "wrong bundle operation")
    else:
        require(_EXISTS(journal / "bundle-started.json") and _EXISTS(cache), "no bundle recovery point")
    with _lock(_folder(cache, True, private=True)):
        return report(_receive(plan, spec, project, journal, action, groups))
