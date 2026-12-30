"""Offline, ordered Git bundles plus a content-addressed sidecar. See README.md.

The coordinator owns approval. The caller must keep all writers stopped and
authorize the *entire* project, ignored files and history included. No importing
profiles, invoking project commands or fetching missing objects.
"""
from release_scope import PROTECTED_WORKTREES
from pathlib import Path
import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import tomllib
import uuid

import resources as r
import transfer as t
from transfer import _require as check, _git as git


def _digest(value):
    return t._digest(t._json(value))


def _blob(store, pin):
    check(isinstance(pin, str) and re.fullmatch("[0-9a-f]{64}", pin), "invalid artifact pin")
    path = store / pin
    check(r._sha(path) == pin, "drill artifact changed")
    return path


def _put(store, path, pin):
    dest = store / pin
    if not os.path.lexists(dest):
        with t.secure_io.reader(path, t._ordinary(path, data=True), data=True) as src, open(
                dest, "xb", opener=t._private_copy) as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
    _blob(store, pin)
    return pin


def _store_bytes(store, data):
    pin = t._digest(data)
    if not os.path.lexists(store / pin):
        with open(store / pin, "xb", opener=t._private_copy) as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    _blob(store, pin)
    return pin


def _chain(journal, token):
    """Read only the committed chain. Interrupted builds leave unused blobs."""
    store = journal / "drill-objects"
    head = t._load(journal / "drill-head.json", token)
    result = []
    if head:
        t._directory(store)
        pin = head["tip"]
        while pin:
            level = json.loads(_blob(store, pin).read_bytes())
            check(level["plan"] == token and level["level"] == head["level"] - len(result)
                  and level["level"] > 0, "discontinuous bundle chain")
            result.append(level)
            pin = level["parent"]
        check(result and result[-1]["level"] == 1, "base bundle missing")
    return store, list(reversed(result)), head


# These are explicit project files, never paths collected from live profiles.
_GROUPS = {"os", "toolchains", "packageManagers", "build", "sdks", "compilers",
           "containerImages", "containerVolumes", "wsl", "virtualEnvironments",
           "configuration", "databases", "saves", "localData", "drives",
           "mise", "winget", "chezmoi", "postgresql"}
_VERSIONS = {"os", "toolchains", "packageManagers", "build", "sdks", "compilers",
             "virtualEnvironments"}


def _export(path, kind):
    """Stream regular members without creating files or resolving archive links."""
    if kind == "wsl" and path.suffix.lower() == ".vhdx":
        with path.open("rb") as f:
            check(f.read(8) == b"vhdxfile", "invalid VHDX signature")
        return dict(format="vhdx-signature")
    limit = path.stat().st_size
    # Python 3.12 lacks stream=True. Discard each processed header explicitly
    # and use next() so traversal never relies on the retained member index.
    with tarfile.open(path, mode="r|") as archive:
        count = 0
        image = False
        total = 0
        contents = hashlib.sha256()
        for item in iter(archive.next, None):
            archive.members.clear()
            if not item.isfile():
                continue
            count += 1
            if item.name.removeprefix("./") in {"manifest.json", "index.json"}:
                image = True
            # Uncompressed project exports only. Refuse unbounded expansion
            # from sparse members and reject a short final payload.
            check(0 <= item.size <= limit - total, "invalid or expanded archive member")
            member = hashlib.sha256()
            size = 0
            with archive.extractfile(item) as stream:
                while block := stream.read(1024 * 1024):
                    member.update(block)
                    size += len(block)
            check(size == item.size, "short archive member")
            total += size
            contents.update(_digest([item.name, size, member.hexdigest()]).encode("ascii"))
        check(count and (kind != "containerImages" or image), "missing archive data or image index")
    return dict(format="tar-headers", readback=dict(files=count, bytes=total, sha256=contents.hexdigest()))


def _profile_item(kind, path, root, scratch):
    if kind in _VERSIONS:
        spec = json.loads(path.read_text(encoding="utf8"))
        check(isinstance(spec, dict) and spec and all(
            re.fullmatch(r"[\w.+ -]{1,80}", key) and isinstance(value, str)
            and re.fullmatch(r"[\w.+-]{1,80}", value) and re.search(r"\d", value)
            for key, value in spec.items()), "a project component requires a fixed version")
        return dict(versions=spec)
    if kind == "drives":
        mapping = json.loads(path.read_text(encoding="utf8"))
        check(isinstance(mapping, dict) and mapping, "logical drive mapping required")
        for key, value in mapping.items():
            check(re.fullmatch(r"[\w-]{1,40}", key), "invalid logical drive")
            directory = root / _rel(value)
            check(".git" not in directory.relative_to(root).parts, "invalid data location")
            t._directory(directory)
        return dict(locations=mapping)
    if kind in ("containerImages", "containerVolumes", "wsl"):
        return _export(path, kind)
    if kind == "postgresql":
        from rebuild import pg_catalogue
        return pg_catalogue(path)
    if kind == "chezmoi":
        # A deliberate subset of chezmoi's source state. No scripts/templates.
        check(re.fullmatch(r"dot_[\w][\w.-]*", path.name) and not path.name.endswith(".tmpl"),
              "only static chezmoi dotfiles supported")
        target = "." + path.name[4:]
        if scratch:
            home = scratch / "profile-preview"
            home.mkdir(exist_ok=True)
            r._copy(path, home / target)
            check(r._sha(home / target) == r._sha(path), "dotfile readback failed")
        return dict(target=target)
    return {}


def _profile(root, spec, scratch=None):
    check(isinstance(spec, dict) and spec and spec.keys() <= _GROUPS,
          "provide a project restart profile")
    groups = {}
    seen = set()
    for kind, names in spec.items():
        check(isinstance(names, list) and names, "empty profile group")
        rows = groups[kind] = []
        for name in names:
            path = r._file(root, name)
            check(path not in seen and ".git" not in path.relative_to(root).parts,
                  "duplicate or administrative profile file")
            seen.add(path)
            row = dict(path=name, sha256=r._sha(path), bytes=path.stat().st_size)
            check(row["bytes"] > 0, "empty restart artifact")
            row.update(_profile_item(kind, path, root, scratch))
            if kind == "winget":
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                packages = [(p["PackageIdentifier"], p.get("Version"))
                            for source in data["Sources"] for p in source["Packages"]]
                check(packages and all(key and v and v != "Unknown" for key, v in packages),
                      "WinGet export needs exact installed versions")
                row["packages"] = len(packages)
            elif kind == "mise":
                tools = tomllib.loads(path.read_text(encoding="utf8"))["tools"]
                check(tools and all(isinstance(v, str) and re.fullmatch(
                    r"\d+(?:\.\d+){2,}(?:[-+][\w.-]+)?", v) for v in tools.values()),
                    "mise profile requires resolved versions")
                row["tools"] = tools
            elif kind == "databases":
                check(not any(os.path.lexists(str(path) + suffix)
                              for suffix in ("-wal", "-shm", "-journal")),
                      "database not closed, use the resources adapter first")
                with path.open("rb") as f:
                    check(f.read(16) == b"SQLite format 3\0", "expected SQLite")
                if scratch:
                    row["readback"] = r._probe(path, scratch)
            rows.append(row)
    runtime = dict(system=platform.system(), release=platform.release(),
                   machine=platform.machine(), python=platform.python_version(),
                   git=git(root, "--version").decode().strip())
    return dict(groups=groups, undeclared=sorted(_GROUPS - spec.keys()), runtime=runtime)


def _repositories(src, entries):
    repos = {".git": src[0]}
    for (i, rel), info in entries.items():
        if info and rel.endswith("/.git"):
            pointer = src[i] / rel
            admin = t._pointer(pointer, "gitdir: ")
            check(not Path(pointer.read_text("utf8")[8:].strip()).is_absolute(),
                  "nonportable submodule administration")
            repos[admin.relative_to(src[0]).as_posix()] = pointer.parent
    return repos


def _sidecar(entries, admins, links):
    """Exclude Git's replaceable object storage and machine-specific backlinks."""
    omitted = {(i, ".git") for i in links} | {(0, a + "/gitdir") for a in links.values()}
    objects = tuple(a + "/objects/" for a in admins)
    return [[i, rel, info] for (i, rel), info in sorted(entries.items())
            if (i, rel) not in omitted and not (i == 0 and (rel + "/").startswith(objects))]


def _not_private(path):
    check(not re.fullmatch(r"(?i)(?:\.env(?:\..*)?|\.netrc|\.git-credentials|"
                           r"id_(?:rsa|ed25519|ecdsa|dsa)|\.?credentials\.json|auth\.json|"
                           r"\.npmrc|\.pypirc|.*\.(?:pfx|p12|key|megahub-key))",
                           path.name), "remove private credentials before the drill")


def _security(src, entries, hooks):
    # No automatic secret discovery. Exclude common credential files, credentialed
    # URLs and unreviewed hooks before writing any blob. Config is projected separately.
    found = {}
    for (i, name), info in entries.items():
        if not info:
            continue
        path = src[i] / name
        _not_private(path)
        if i == 0 and name.startswith(".git/"):
            if "/hooks/" in name and not name.endswith(".sample"):
                found[name] = info[2]
            if t.git_config.original_leaf(path.name.lower()) in ("config", "config.worktree"):
                raw = t.secure_io.read_bytes(path, info[0], data=True)
                check(not t.git_config.credential_hint(raw), "keep credentials out of the backup")
                for key, val in t.git_config.records(raw, git, src[0]):
                    if (re.search(rb"(?i)(?:^credential\\.(?!helper$)|extraheader|password|token)", key)
                            or re.search(rb"://[^/\\s]+@", val + b" " + key)):
                        raise t.git_config.error("config [credential redacted]",
                                                 "private credentials must stay out of the backup")
    check(found == hooks, "unreviewed or missing Git hook")


def _additional(plan, src, dst, journal):
    """Only explicit, disjoint project exports. Never infer a live profile."""
    spec = plan["drill"].get("directories", [])
    check(isinstance(spec, list), "expected a list of exported directories")
    reserved = [*src, *dst, journal, *(Path.home() / s for s in
                (".codex", ".claude", ".agents", ".ssh", ".aws", ".gnupg", ".config"))]
    reserved += [Path(os.environ[key]).absolute() for key in
                 ("CODEX_HOME", "CLAUDE_CONFIG_DIR") if os.environ.get(key)]
    if plan.get("home"):
        reserved.append(t._path(plan["home"]))
    roots, targets = [], []
    for pair in spec:
        check(isinstance(pair, dict) and {"source", "target"} <= pair.keys()
              <= {"source", "target", "databases", "verifyTables"}, "invalid export mapping")
        for key, group in (("source", roots), ("target", targets)):
            path = t._path(pair[key])
            check(all(not path.is_relative_to(p) and not p.is_relative_to(path)
                      for p in reserved), "overlapping directory, project or profile")
            reserved.append(path)
            group.append(path)
        dbs = pair.get("databases", [])
        check(isinstance(dbs, list) and all(isinstance(s, str) for s in dbs)
              and len({s.casefold() for s in dbs}) == len(dbs), "invalid database list")
        for name in dbs:
            _rel(name)
        checks = pair.get("verifyTables", {})
        check(isinstance(checks, dict) and checks.keys() <= set(dbs), "undeclared SQLite export")
        for names in checks.values():
            check(type(names) is list and 0 < len(names) <= 64 and
                  all(type(n) is str and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,127}", n)
                      and not n.lower().startswith("sqlite_") for n in names)
                  and len(set(n.lower() for n in names)) == len(names), "invalid SQLite table selection")
    return roots, targets


def _exports(roots, options, scratch=None, proofs=None):
    """Record files and modes, also empty folders. Validate WAL on private copies."""
    def approved_file(path):
        check(path.name.casefold() != ".git", "a directory export cannot contain Git administration")
        _not_private(path)

    reports = []
    for root, spec in zip(roots, options.get("directories", []), strict=True):
        entries = t._scan([root], before_read=approved_file)
        rows = [[rel, info] for (_, rel), info in sorted(entries.items())]
        databases = []
        for name in spec.get("databases", []):
            db = r._file(root, name)
            with db.open("rb") as stream:
                check(stream.read(16) == b"SQLite format 3\0", "invalid SQLite export")
            check(not os.path.lexists(str(db) + "-journal"), "pending SQLite rollback journal")
            row = dict(source=name, sha256=entries[0, name][2])
            wal = entries.get((0, name + "-wal"))
            if wal:
                row.update(walBytes=wal[0], wal=wal[2])
            if scratch:
                with tempfile.TemporaryDirectory(dir=scratch) as work:
                    clean = r._database(root, row, Path(work))
                    r._probe(clean, Path(work))
                    names = spec.get("verifyTables", {}).get(name)
                    if names:
                        from sqlite_readback import compare_backup
                        check(proofs is not None, "missing SQLite proof collector")
                        proof = compare_backup(Path(work) / "source.db", clean, names)
                        proofs.append(dict(directory=len(reports), database=len(databases), tables=proof))
            databases.append(row)
        reports.append(dict(rows=rows, databases=databases, digest=t._hash(entries),
                            files=sum(bool(info) for _, info in rows),
                            bytes=sum(info[0] for _, info in rows if info)))
    return reports


def _directory_results(reports, targets):
    return [dict(target=str(path), files=report["files"], bytes=report["bytes"],
                 digest=report["digest"], databases=len(report["databases"]))
            for path, report in zip(targets, reports, strict=True)]


def _capacity(targets, estimates, *, new):
    required, available = {}, {}
    for path, estimate in zip(targets, estimates, strict=True):
        t._directory(path.parent)
        if new:
            check(not os.path.lexists(path), "restore target exists")
        device = path.parent.stat().st_dev
        available[device] = shutil.disk_usage(path.parent).free
        required[device] = required.get(device, 0) + estimate + 4096
    check(all(available[d] >= size for d, size in required.items()),
          "insufficient restoration capacity")


def _sizes(entries, count, exports):
    sizes = [0] * count
    for (tree, _), info in entries.items():
        sizes[tree] += 4096 + (info[0] if info else 0)
    return sizes + [row["bytes"] + len(row["rows"]) * 4096 for row in exports]


def _runtimes(root, options, *, restored):
    """Resolve each executable on this side only. Never invoke project binaries."""
    spec = options.get("runtimes", {})
    check(isinstance(spec, dict) and spec.keys() <= set(r._TOOL) | {"git-lfs"},
          "unrecognized runtime")
    report = {}
    for kind, row in spec.items():
        check(isinstance(row, dict) and set(row) in (
            {"relative", "sha256"}, {"source", "target", "sha256"}), "invalid runtime mapping")
        if "relative" in row:
            path = _rel(row["relative"])
            check(all(p.casefold() != ".git" for p in path.parts), "administrative runtime")
            exe = root / path
            shared = False
        else:
            exe = t._path(row["target" if restored else "source"])
            check(not exe.is_relative_to(root), "use a relative path for a project runtime")
            shared = True
        check(r._sha(exe) == row["sha256"] and os.access(exe, os.X_OK),
              "changed or unavailable runtime " + kind)
        report[kind] = dict(executable=str(exe), shared=shared, sha256=row["sha256"])
    return report


def _objects(repo):
    raw = git(repo, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
    return set(raw.decode("ascii").splitlines())


def _lines(values):
    return "".join(x + "\n" for x in sorted(values)).encode("ascii")


def _git_recovery(roots, state, options):
    root = roots[0]
    registrations = t._registrations(roots)
    stashes, requested = [], options.get("stashCommits", [])
    check(type(requested) is list and all(type(oid) is str and
          re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", oid) for oid in requested)
          and len(set(requested)) == len(requested), "explicit distinct stash commits required")
    if state["stashes"] or requested:
        # A reflog walk can list the same commit at several different ordinals.
        rows = git(root, "stash", "list", "--format=%H%x00%T%x00%P").splitlines()
        check(len(rows) == state["stashes"], "stash count changed")
        # A dropped stash no longer has a reflog ordinal. Never infer one or search
        # unrelated unreachable objects. Require exact preselected commit IDs.
        if requested:
            batch = _lines(requested)
            present = git(root, "cat-file", "--batch-check=%(objectname) %(objecttype)", data=batch)
            check(present == _lines(oid + " commit" for oid in requested), "selected stash commit missing")
            named = git(root, "log", "--no-walk=unsorted", "--no-show-signature",
                        "--format=%H%x00%T%x00%P", "--stdin", data=batch).splitlines()
            by_id = {row.partition(b"\0")[0].decode("ascii"): row for row in named}
            check(set(by_id) == set(requested), "selected stash commits differ")
            rows.extend(by_id[oid] for oid in requested)
        parents = set()
        for ordinal, row in enumerate(rows):
            oid, tree, parent_ids = row.decode("ascii").split("\0")
            ids = parent_ids.split()
            check(all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", k) for k in [oid, tree, *ids]),
                  "invalid stash object")
            entry = dict(ordinal=ordinal, commit=oid, worktree=tree, standard=len(ids) in (2, 3))
            if ordinal >= state["stashes"]:
                entry["ordinal"] = None
                check(entry["standard"] and
                      git(root, "rev-list", "--parents", "-1", ids[1]).decode().split() == [ids[1], ids[0]]
                      and (len(ids) == 2 or
                           git(root, "rev-list", "--parents", "-1", ids[2]).decode().split() == [ids[2]]),
                      "selected commit lacks stash parent structure")
            if entry["standard"]:
                entry.update(baseCommit=ids[0], indexCommit=ids[1],
                             untrackedCommit=ids[2] if len(ids) == 3 else None)
                parents.update(ids)
            stashes.append(entry)
        check(t._digest(b"".join((s["commit"]+"\n").encode() for s in stashes[:state["stashes"]]))
              == state["stashDigest"],
              "stash order changed")
        if parents:
            query = _lines({oid + "^{tree}" for oid in parents})
            replies = git(root, "cat-file", "--batch-check=%(objectname) %(objecttype)", data=query)
            trees = {}
            for oid, row in zip(sorted(parents), replies.splitlines(), strict=True):
                tree, kind = row.decode("ascii").split()
                check(kind == "tree", "missing stash parent tree")
                trees[oid] = tree
            for stash in stashes:
                if stash["standard"]:
                    for part in ("base", "index", "untracked"):
                        stash[part] = trees.get(stash[part + "Commit"])
    # Local equality of tips only. Never infer approval or a remote merge.
    heads = {}
    raw = t._git_readback(root, "for-each-ref", "--format=%(refname)%00%(objectname)",
                          "refs/pull", "refs/merge-requests")
    for record in raw.splitlines():
        name, oid = record.split(b"\0")
        match = re.fullmatch(rb"refs/(pull|merge-requests)/([1-9][0-9]{0,18})/head", name)
        if match:
            heads.setdefault(oid.decode("ascii"), []).append(
                dict(namespace=match[1].decode("ascii"), number=int(match[2])))
    matches = [dict(worktree=i, requests=heads[item["head"]])
               for i, item in enumerate(registrations) if item["head"] in heads]
    return dict(localRequestHeads=sum(map(len, heads.values())), matchingTips=matches,
                worktrees=registrations, stashes=stashes[:state["stashes"]],
                selectedStashes=stashes[state["stashes"]:])


def _replay_stash_trees(bare, recovery):
    """Use only the disposable bare index. Never apply a stash or materialize checkout paths."""
    check(not os.path.lexists(bare / "index"), "expected a fresh replay index")
    replayed = set()
    for entry in recovery["stashes"] + recovery["selectedStashes"]:
        for part in ("base", "index", "worktree", "untracked"):
            tree = entry.get(part)
            if tree is None or tree in replayed:
                continue
            check(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", tree), "invalid stash tree")
            git(bare, "read-tree", tree)
            check(git(bare, "write-tree").decode("ascii").strip() == tree,
                  "stash index tree differs after replay")
            replayed.add(tree)
    return len(replayed)


def _bundle(repo, store, work, previous):
    """Use only previous commits still present in this repository as exclusions."""
    obj = _objects(repo)
    fmt = git(repo, "rev-parse", "--show-object-format").decode().strip()
    tips = set(git(repo, "for-each-ref", "--format=%(objectname)").decode().splitlines())
    if git(repo, "rev-parse", "--revs-only", "HEAD").strip():
        tips.add(git(repo, "rev-parse", "HEAD").decode().strip())
    check(tips, "an initial local Git revision is required")
    old = set(previous["tips"]) & obj if previous else set()
    excluded = set()
    if old:
        for record in git(repo, "cat-file", "--batch-check", data=_lines(old)).splitlines():
            oid, kind, _ = record.split()
            if kind == b"commit":
                excluded.add(oid.decode())
    result = dict(format=fmt, tips=sorted(tips), objects=_store_bytes(store, _lines(obj)))
    if not previous or not tips.issubset(old):
        bundle = work / "changes.bundle"
        # Moving refs back, without introducing any objects, needs only a sidecar.
        exclusions = _lines({"^" + oid for oid in excluded})
        if git(repo, "rev-list", "--objects", "--all", "HEAD", "--stdin",
               "--no-object-names", data=exclusions):
            git(repo, "bundle", "create", str(bundle), "--all", "HEAD",
                "--stdin", data=exclusions)
            result.update(bundle=_put(store, bundle, r._sha(bundle)),
                          incremental=bool(excluded), bundleBytes=bundle.stat().st_size)
    return result


def _import(store, chain, name, bare):
    """This path has no argument for a source checkout, alternate or remote."""
    fmt = chain[-1]["repos"][name]["format"]
    check(fmt in ("sha1", "sha256"), "unsupported Git object format")
    git(bare, "init", "-q", "--bare", "--template=", "--object-format=" + fmt)
    for level in chain:
        record = level["repos"].get(name, {})
        if record.get("bundle"):
            bundle = str(_blob(store, record["bundle"]))
            git(bare, "bundle", "verify", bundle)
            git(bare, "bundle", "unbundle", bundle)
    return set(_blob(store, chain[-1]["repos"][name]["objects"]).read_text("ascii").splitlines())


def _pack_extras(repo, common, record, expected, bare, store):
    # Index-only blobs, older stashes and expired branch tips are not necessarily
    # advertised by a bundle. Preserve exactly the objects the bundle omitted.
    missing = expected - _objects(bare)
    if missing:
        # Feed supplemental objects through the existing LFS batch reader too.
        # A dropped stash may contain the only pointer to a required local asset.
        rows = (b"100644 " + oid.encode("ascii") + b" 0\t" for oid in missing)
        record["extraLfs"] = t._lfs(repo, common, rows, {})
        # A filename argument makes Git create a temporary pack inside the
        # source object store, then attempt a rename across volumes. Streaming
        # is essential both for a read-only source and for drive migration.
        pack = bare / "extras.pack"
        cmd, env = t._git_command(repo, "pack-objects", "--stdout")
        with pack.open("xb") as writer:
            p = subprocess.run(cmd, input=_lines(missing), cwd=repo, env=env,
                               stdout=writer, stderr=subprocess.PIPE)
            check(p.returncode == 0, "supplemental Git pack stream failed")
            writer.flush()
            os.fsync(writer.fileno())
        record.update(extraPack=_put(store, pack, r._sha(pack)), extraObjects=len(missing))


def _complete(bare, record, expected, store):
    if record.get("extraPack"):
        pack = bare / "objects/pack/supplement.pack"
        r._copy(_blob(store, record["extraPack"]), pack)
        git(bare, "index-pack", str(pack))
    check(expected <= _objects(bare), "missing objects after isolated bundle import")
    git(bare, "fsck", "--full", "--no-dangling", "--no-reflogs")


def _dependencies(root, entries, spec):
    """Resolve the approved graph against the existing scan, never the PATH."""
    check(isinstance(spec, dict) and spec.keys() == {"entrypoints", "files"},
          "invalid dependency graph")
    starts, files = spec["entrypoints"], spec["files"]
    check(isinstance(files, dict) and isinstance(starts, list) and starts
          and all(isinstance(s, str) for s in starts) and len(starts) == len(set(starts)),
          "invalid dependency entrypoints")
    seen, spellings = set(), {}
    pending = starts.copy()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        path = _rel(name)
        check(all(p.casefold() != ".git" for p in path.parts), "administrative dependency path")
        for i in range(1, len(path.parts) + 1):
            part = "/".join(path.parts[:i])
            check(spellings.setdefault(part.casefold(), part) == part, "ambiguous dependency path")
        row = files.get(name)
        check(isinstance(row, dict) and row.keys() == {"bytes", "sha256", "needs"},
              "incomplete dependency graph")
        item = entries.get((0, name))
        check(item and type(row["bytes"]) is int and row["bytes"] == item[0]
              and row["sha256"] == item[2], "missing or changed dependency")
        needs = row["needs"]
        check(isinstance(needs, list) and all(isinstance(s, str) for s in needs)
              and len(needs) == len(set(needs)), "invalid dependency edges")
        seen.add(name)
        pending.extend(needs)
    check(seen == files.keys(), "unreachable dependency")
    return dict(files=len(seen), digest=_digest(spec),
                entrypoints=[str(root / name) for name in starts])


def verify_groups(current, saved):
    """Keep immutable pre-2.3.3 backups usable without discarding new evidence."""
    check(current.keys() == saved.keys(), "restart profile changed")
    for kind, rows in current.items():
        for row, prior in zip(rows, saved[kind], strict=True):
            proof = dict(row)
            if "readback" not in prior:
                proof.pop("readback", None)
            check(proof == prior, "restart profile changed")


def _verify(src, entries, last, work, options):
    t.git_config.verify_private(entries, src[0])
    links = t._links(src)
    repos = _repositories(src, entries)
    check(set(repos) == set(last["repos"]) and
          {str(i): a for i, a in links.items()} == last["links"], "Git administration changed")
    check(_digest(_sidecar(entries, repos, links)) == _digest(last["files"]),
          "project bytes, index, config, hooks or reflogs changed")
    check(not t._projection(src, entries).changed, "unreviewed active Git settings in restoration")
    state, _ = t._state(src, entries)
    check(all(state[k] == v for k, v in last["state"].items()), "Git status or refs changed")
    if "gitRecovery" in last:
        recovery = _git_recovery(src, state, options)
        if "localRequestHeads" not in last["gitRecovery"]:  # earlier receipts
            recovery.pop("matchingTips")
            recovery.pop("localRequestHeads")
        check(recovery == last["gitRecovery"], "stash or worktree bindings changed")
    for name, repo in repos.items():
        check(t._digest(_lines(_objects(repo))) == last["repos"][name]["objects"],
              "Git object set changed")
    spec = {k: [row["path"] for row in rows] for k, rows in last["profile"]["groups"].items()}
    report = _profile(src[0], spec, work)
    verify_groups(report["groups"], last["profile"]["groups"])
    _postgres_minimum(report, options)
    result = dict(verified=True, git=last["state"], level=last["level"],
                  profile=report, runtimeMatch=report["runtime"] == last["profile"]["runtime"],
                  databasesReopened=len(spec.get("databases", [])), hostImports=0)
    if "gitRecovery" in last:
        result.update(gitRecovery=last["gitRecovery"], stashTreesVerified=last["stashTreesVerified"])
    if "runtimes" in options:
        result["runtimes"] = _runtimes(src[0], options, restored=True)
    if "dependencies" in options:
        result["dependencies"] = _dependencies(src[0], entries, options["dependencies"])
    if options.get("nativeChezmoi") is True:
        from rebuild import static_dotfiles
        result["chezmoi"] = static_dotfiles(src[0], report["groups"]["chezmoi"], work)
    targets = [t._path(pair["target"]) for pair in options.get("directories", [])]
    proofs = []
    restored = _exports(targets, options, work, proofs)
    check(proofs == last.get("sqliteReadback", []), "SQLite records or relationships differ")
    if proofs:
        result["sqliteReadback"] = proofs
    check(_digest(restored) == _digest(last.get("exports", [])), "exported directory changed")
    result["directories"] = _directory_results(restored, targets)
    result["databasesReopened"] += sum(len(e["databases"]) for e in restored)
    return result


def _postgres_minimum(profile, options):
    """Require the selected catalogue classes before advancing a backup tip."""
    if "postgresMinimum" not in options:
        return
    spec = options["postgresMinimum"]
    items = {r["path"]: r["readback"] for r in profile["groups"].get("postgresql", [])}
    check(type(spec) is dict and spec and spec.keys() <= items.keys(), "undeclared PostgreSQL dump")
    for path, minimum in spec.items():
        check(type(minimum) is dict and minimum and minimum.keys() <= items[path].keys()
              and all(type(n) is int and n > 0 for n in minimum.values()),
              "invalid PostgreSQL catalogue requirement")
        check(all(items[path][kind] >= n for kind, n in minimum.items()),
              "PostgreSQL catalogue below required minimum")


def _source(plan, src, dst):
    for root in src:
        t._directory(root)
    t._ordinary(src[0] / ".git", directory=True)
    for root in src[1:]:
        t._ordinary(root / ".git")
    entries = t._scan(src, before_read=_not_private)
    _security(src, entries, plan["drill"].get("hooks", {}))
    files, links, summary = t._preflight(src, dst)
    check(files == entries, "source changed during review")
    profile = _profile(src[0], plan["drill"]["profile"])
    _postgres_minimum(profile, plan["drill"])
    if plan["drill"].get("nativeChezmoi") is True:
        from rebuild import _tool
        check("chezmoi" in profile["groups"], "explicit dotfiles required")
        _tool("chezmoi")
    return entries, links, summary, profile


def _intact(store, chain):
    # A cached success is insufficient if an artifact is missing or damaged.
    seen = set()
    for level in chain:
        for record in level["repos"].values():
            for key in ("bundle", "extraPack", "objects"):
                if key in record:
                    seen.add(record[key])
        seen.update(info[2] for _, _, info in level["files"] if info)
        for export in level.get("exports", []):
            seen.update(info[2] for _, info in export["rows"] if info)
    for pin in seen:
        _blob(store, pin)


def _backup(plan, src, dst, journal, token, store, chain, head, scratch):
    entries, links, summary, profile = _source(plan, src, dst)
    config = t._projection(src, entries)
    with config.isolated():
        return _backup_project(plan, src, dst, journal, token, store, chain, head, scratch,
                               entries, links, summary, profile, config)


def _backup_project(plan, src, dst, journal, token, store, chain, head, scratch,
                    entries, links, summary, profile, config):
    dirs, targets = _additional(plan, src, dst, journal)
    proofs = []
    exports = _exports(dirs, plan["drill"], scratch, proofs)
    if plan["drill"].get("nativeChezmoi") is True:
        from rebuild import static_dotfiles
        static_dotfiles(src[0], profile["groups"]["chezmoi"], scratch)
    sizes = _sizes(entries, len(src), exports)
    _capacity(dst + targets, sizes, new=True)
    if "dependencies" in plan["drill"]:
        _dependencies(src[0], entries, plan["drill"]["dependencies"])
    _runtimes(src[0], plan["drill"], restored=False)
    # A torn page can retain the SQLite signature. Test a private replica
    # before advancing the journal tip, including when reusing an old archive.
    for row in profile["groups"].get("databases", []):
        try:
            row["readback"] = r._probe(r._file(src[0], row["path"]), scratch)
        except (sqlite3.DatabaseError, ValueError) as error:
            raise ValueError("SQLite restart probe failed") from error
    _intact(store, chain)
    if head and chain[-1].get("sqliteReadback", []) == proofs and chain[-1]["source"] == t._hash(entries) and (
            _digest(chain[-1].get("exports", [])) == _digest(exports)):
        return dict(head, reused=True)
    if not os.path.lexists(store):
        store.mkdir()
    t._directory(store)
    check(shutil.disk_usage(journal).free > sum(sizes) * 2,
          "insufficient space for archive and isolated import")
    repos = _repositories(src, entries)
    sizes[0] += sum(4096 + len(data) for data in config.changed.values())
    files = _sidecar(config.destination(entries), repos, links)
    level = dict(plan=token, level=len(chain) + 1, parent=head["tip"] if head else None,
                 source=t._hash(entries), profile=profile, files=files, repos={}, gitConfig=config.summary,
                 gitRecovery=_git_recovery(src, summary, plan["drill"]),
                 exports=exports, sizes=sizes, sqliteReadback=proofs,
                 links={str(i): a for i, a in links.items()},
                 state={k: v for k, v in summary.items()
                        if k not in ("ok", "digest", "files", "bytes", "freeBytes", "gitConfig", "directoryDigest")})
    originals = {backup: source for source, backup in config.backups.items()}
    for i, name, info in files:
        if info:
            if i == 0 and name in config.changed:
                check(_store_bytes(store, config.changed[name]) == info[2], "projection mismatch")
            else:
                origin = originals.get(name, name) if not i else name
                _put(store, src[i] / origin, info[2])
    for root, export in zip(dirs, exports, strict=True):
        for name, info in export["rows"]:
            if info:
                _put(store, root / _rel(name), info[2])
    for n, (name, repo) in enumerate(repos.items()):
        work = scratch / str(n)
        work.mkdir()
        prev = chain[-1]["repos"].get(name) if chain else None
        record = level["repos"][name] = _bundle(repo, store, work, prev)
        bare = work / "git"
        bare.mkdir()
        expected = _import(store, chain + [level], name, bare)
        _pack_extras(repo, src[0] / name, record, expected, bare, store)
        _complete(bare, record, expected, store)
        if name == ".git":
            level["stashTreesVerified"] = _replay_stash_trees(bare, level["gitRecovery"])
    check(t._scan(src, before_read=_not_private) == entries, "source changed during backup")
    check(_exports(dirs, plan["drill"]) == exports, "directory changed during backup")
    tip = _store_bytes(store, t._json(level))
    result = dict(plan=token, level=level["level"], tip=tip,
                  stashTreesVerified=level["stashTreesVerified"],
                  directories=_directory_results(exports, targets),
                  bundles=sum("bundle" in rec for rec in level["repos"].values()),
                  incremental=sum(bool(rec.get("incremental")) for rec in level["repos"].values()),
                  extraObjects=sum(rec.get("extraObjects", 0) for rec in level["repos"].values()))
    if proofs:
        result["sqliteReadback"] = proofs
    t._save(journal / "drill-head.json", result)
    return dict(result, reused=False)


def _rel(name):
    rel = r._path(name, True)
    check(rel.as_posix() == name and not set(s.lower() for s in rel.parts).intersection(PROTECTED_WORKTREES),
          "invalid or protected path in sidecar")
    return rel


def _project_archive(store, last, dst):
    """Project pre-RC5 backups in memory before any destination exists."""
    entries = {(i, name): info for i, name, info in last["files"]}
    links = {int(i): rel for i, rel in last["links"].items()}

    def read(path):
        for i, root in enumerate(dst):
            if path.is_relative_to(root):
                return _blob(store, entries[i, path.relative_to(root).as_posix()][2]).read_bytes()
        raise t.git_config.error("config", "foreign archive path")

    def pointer(path, prefix):
        data = read(path).decode("utf8").rstrip("\r\n")
        check(data.startswith(prefix), "invalid archived Git pointer")
        return Path(os.path.abspath(path.parent / data[len(prefix):]))

    config = t.git_config.Projection(dst, entries, links, git, pointer, read)
    if not config.changed and not config.private:
        return last
    files = [[i, name, info] for (i, name), info in sorted(config.destination(entries).items())]
    result = dict(last, files=files, projectedConfig=config.changed)
    if "sizes" in last:
        result["sizes"] = list(last["sizes"])
        result["sizes"][0] += sum(4096 + len(data) for data in config.changed.values())
    return result


def _restore(dst, store, chain, work, options, attempt, receipt):
    last = chain[-1]
    targets = [t._path(pair["target"]) for pair in options.get("directories", [])]
    all_roots = dst + targets
    sizes = last.get("sizes")
    if sizes is None:  # pre-directory v2.1 backups
        sizes = _sizes({(i, name): info for i, name, info in last["files"]}, len(dst), [])
    check(len(sizes) == len(all_roots) and all(type(n) is int and n >= 0 for n in sizes),
          "invalid restore capacity")
    _capacity(all_roots, sizes, new=True)
    # Verify everything before creating even the first destination.
    generated = last.get("projectedConfig", {})
    for i, name, info in last["files"]:
        check(type(i) is int and 0 <= i < len(dst), "invalid checkout")
        _rel(name)
        if info and (i or name not in generated):
            _blob(store, info[2])
    for target, export in zip(targets, last.get("exports", []), strict=True):
        for name, info in export["rows"]:
            _rel(name)
            if info:
                _blob(store, info[2])
    sources = {}
    for n, (name, record) in enumerate(last["repos"].items()):
        check(name == ".git" or name.startswith(".git/"), "nonlocal Git directory")
        _rel(name)
        bare = work / str(n)
        bare.mkdir()
        expected = _import(store, chain, name, bare)
        _complete(bare, record, expected, store)
        if name == ".git" and "gitRecovery" in last:
            check(_replay_stash_trees(bare, last["gitRecovery"]) == last["stashTreesVerified"],
                  "stash replay coverage changed")
        sources[name] = bare, expected
    t._save(receipt, attempt)
    try:
        for root in all_roots:
            root.mkdir()
            attempt["created"].append(t._identity(root))
            t._save(receipt, attempt)
        for i, name, info in last["files"]:
            path = dst[i] / _rel(name)
            if info is None:
                path.mkdir()
            elif i == 0 and name in generated:
                with open(path, "xb", opener=t._private_copy) as stream:
                    stream.write(generated[name])
                path.chmod(info[1])
            else:
                if i == 0 and t.git_config.is_backup(name):
                    original = _blob(store, info[2])
                    with t.secure_io.reader(original, t._ordinary(original)) as reader, open(
                            path, "xb", opener=t._private_copy) as writer:
                        shutil.copyfileobj(reader, writer)
                else:
                    r._copy(_blob(store, info[2]), path)
                path.chmod(info[1])
        for target, export in zip(targets, last.get("exports", []), strict=True):
            for name, info in export["rows"]:
                path = target / _rel(name)
                if info is None:
                    path.mkdir()
                else:
                    r._copy(_blob(store, info[2]), path)
                    path.chmod(info[1])
        for name, (bare, expected) in sources.items():
            obj = dst[0] / _rel(name) / "objects"
            (obj / "pack").mkdir(parents=True)
            (obj / "info").mkdir()
            # Repack exactly the last snapshot. Deleted history from early levels
            # must not silently reappear as extra objects in the restored repo.
            # Keep Git's rename on the scratch volume. The project may be on
            # an entirely different filesystem from its backup journal.
            suffix = git(bare, "pack-objects", str(bare / "pack"),
                         data=_lines(expected)).decode().strip()
            check(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", suffix), "invalid pack identifier")
            for ext in (".pack", ".idx", ".rev"):
                artifact = bare / ("pack-" + suffix + ext)
                if ext != ".rev" or artifact.exists():
                    r._copy(artifact, obj / "pack" / artifact.name)
        for i, name in last["links"].items():
            admin = dst[0] / _rel(name)
            link = dst[int(i)] / ".git"
            with link.open("x", encoding="utf8", newline="\n") as f:
                f.write("gitdir: " + admin.as_posix() + "\n")
            with (admin / "gitdir").open("x", encoding="utf8", newline="\n") as f:
                f.write(link.as_posix() + "\n")
        result = _verify(dst, t._scan(dst), last, work, options)
        attempt.update(phase="verified")
        t._save(receipt, attempt)
        return result
    except BaseException:
        t._isolate(all_roots, receipt, attempt)
        raise


def run(plan, action):
    """Call from the approved migration coordinator. Only drill-inspect is read-only."""
    src, dst, journal, project = t._plan(plan)
    options = plan.get("drill", {})
    check(plan.get("schema") == 1 and options.get("reviewed") is True
          and options.get("quiescent") is True, "review and writer exclusion required")
    token = _digest([project, options])
    roots, targets = _additional(plan, src, dst, journal)
    if action == "drill-inspect":
        _, chain, _ = _chain(journal, token)
        entries, _, summary, profile = _source(plan, src, dst)
        exports = _exports(roots, options)
        sizes = _sizes(entries, len(src), exports)
        _capacity(dst + targets, sizes, new=True)
        check(shutil.disk_usage(journal).free > sum(sizes) * 2, "insufficient archive capacity")
        with t._projection(src, entries).isolated():
            recovery = _git_recovery(src, summary, options)
        result = dict(git=summary, profile=profile, levels=len(chain), writes=False,
                      gitRecovery=recovery,
                      directories=_directory_results(exports, targets))
        if "dependencies" in options:
            result["dependencies"] = _dependencies(src[0], entries, options["dependencies"])
        if "runtimes" in options:
            result["runtimes"] = _runtimes(src[0], options, restored=False)
        return result
    check(action in ("drill-backup", "drill-restore", "drill-check", "drill-rollback"),
          "unknown drill action")
    with t._lock(journal):
        store, chain, head = _chain(journal, token)
        with tempfile.TemporaryDirectory(dir=journal, prefix="trial-") as tmp:
            work = Path(tmp)
            if action == "drill-backup":
                return _backup(plan, src, dst, journal, token, store, chain, head, work)
            check(head, "no verified bundle chain")
            if targets or "recoveryTip" in plan or action == "drill-rollback":
                check(plan.get("recoveryTip") == head["tip"], "independent recovery tip mismatch")
            _intact(store, chain)
            chain[-1] = _project_archive(store, chain[-1], dst)
            receipt = journal / "drill-attempt.json"
            previous = t._load(receipt, token)
            all_roots = dst + targets
            if previous:
                check(previous["tip"] == head["tip"] or previous["phase"] == "isolated",
                      "different restoration in progress")
            if action == "drill-rollback":
                check(previous and previous["tip"] == head["tip"], "no matching restore attempt")
                if previous["phase"] == "verified":
                    check(previous["created"] == [t._identity(root) for root in all_roots],
                          "different destination")
                    _verify(dst, t._scan(dst), chain[-1], work, options)
                if previous["phase"] != "isolated":
                    t._isolate(all_roots, receipt, previous)
                return dict(tip=head["tip"], isolated=len(previous["created"]))
            if action == "drill-check" or (
                    targets and previous and previous["phase"] == "verified"
                    and any(os.path.lexists(p) for p in all_roots)):
                if previous:
                    check(previous["phase"] == "verified" and
                          previous["created"] == [t._identity(root) for root in all_roots],
                          "different destination")
                result = _verify(dst, t._scan(dst), chain[-1], work, options)
                result["reused"] = True
            else:
                if previous and previous["phase"] in ("restoring", "isolating"):
                    t._isolate(all_roots, receipt, previous)
                attempt = dict(plan=token, tip=head["tip"], attempt=uuid.uuid4().hex,
                               phase="restoring", created=[])
                result = _restore(dst, store, chain, work, options, attempt, receipt)
                result["reused"] = False
            return dict(result, tip=head["tip"])
