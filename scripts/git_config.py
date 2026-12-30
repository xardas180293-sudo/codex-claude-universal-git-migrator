"""Separate exact local Git configuration from the inert, portable projection."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit
import hashlib
import os
import re
import shutil
import tempfile

from git_policy import SUFFIX, original_leaf, backup_path
import secure_io

_VIEW = ContextVar("git_read_view", default={})


def is_backup(rel):
    if not rel.lower().startswith(".git/"):
        return False
    admin, name = rel.lower().rsplit("/", 1)
    if admin != ".git" and (not admin.startswith((".git/modules/", ".git/worktrees/")) or
                            any(part in admin.split("/") for part in ("refs", "logs", "objects"))):
        return False
    return bool(re.fullmatch(r"config(?:\.worktree)?\.megahub-inactive(?:\.[0-9]+)?", name))


def verify_private(entries, base):
    for (i, rel), info in entries.items():
        if not i and info and is_backup(rel):
            secure_io.private_file(base / rel)


def credential_hint(raw):
    return bool(re.search(rb"(?i)(?:extraheader|password|(?:access[_-]?)?token\s*[:=]|authorization:|"
                          rb"(?:https?|ssh)://[^/\s]+:[^/\s]*@|https?://[^/\s]+@|"
                          rb"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_|glpat-|bearer\s+\S+|api[_-]?key\s*[:=])", raw))


def error(key, reason):
    return ValueError(f"Git configuration {key}: {reason}. Project inspection or restoration "
                      "cannot safely continue. Keep the original and review the indicated "
                      "setting in a private copy before retrying.")


def records(raw, git, root):
    # Explicit stdin and --no-includes, parsed away from the worktree.
    if b"\0" in raw:
        raise error("config [redacted]", "NUL in configuration")
    try:
        data = git(root, "config", "--no-includes", "--file", "-", "--null", "--list", data=raw)
    except RuntimeError:
        raise error("config [redacted]", "invalid Git syntax, check section and value quoting") from None
    for row in data.split(b"\0")[:-1]:
        key, sep, value = row.partition(b"\n")
        yield key, value if sep else b"true"


def _endpoint(value):
    """No discovery, executable transports, relative targets or network file shares."""
    if not value or value.strip() != value or re.search(rb"[\x00-\x1f\x7f]", value):
        return False
    if credential_hint(value) or value.startswith((b"//", b"\\\\", b"/\\", b"\\/")):
        return False
    if value.startswith(b"/") or re.match(rb"^[A-Za-z]:[/\\]", value):
        # Do not reinterpret a drive-relative, UNC or alternate data stream path.
        return Path(os.fsdecode(value)).is_absolute() and b":" not in value[2:]
    if b"://" not in value and re.fullmatch(rb"(?:git@)?[A-Za-z0-9][A-Za-z0-9.-]*:[A-Za-z0-9_~/][^\\:#?\s]*", value):
        # A leading drive letter plus ':' is ambiguous on Windows.
        return value[1:2] != b":" and b"%" not in value
    if b"\\" in value or re.search(rb"[?#\s]", value) or b"://" not in value:
        return False
    try:
        url = urlsplit(value.decode("utf8"))
        path = unquote_to_bytes(url.path)
        if re.search(rb"[\x00-\x1f\x7f\\]", path) or credential_hint(path):
            return False
        if url.scheme == "file":
            if url.netloc or not path.startswith(b"/") or path.startswith(b"//"):
                return False
            if os.name == "nt":
                if not re.match(rb"^/[A-Za-z]:/", path):
                    return False
                path = path[1:]
            return Path(os.fsdecode(path)).is_absolute() and b":" not in path[2:]
        if url.scheme not in ("https", "ssh") or not path.startswith(b"/"):
            return False
        if url.password is not None or (url.username is not None and
                                        (url.scheme != "ssh" or url.username != "git")):
            return False
        return bool(url.port != 0 and url.hostname and
                    re.fullmatch(r"[a-z0-9][a-z0-9.-]*|[0-9a-f]*:[0-9a-f:]+", url.hostname))
    except (ValueError, UnicodeError):
        return False


def _label(key):
    # Subsections, alias names and unknown keys can themselves contain secrets.
    field = key.lower()
    if re.fullmatch(rb"(?:core|user|init|pull|push|extensions|index|lfs|include)\."
                    rb"(?:autocrlf|eol|filemode|ignorecase|repositoryformatversion|bare|worktree|"
                    rb"logallrefupdates|symlinks|name|email|useconfigonly|defaultbranch|default|"
                    rb"rebase|ff|editor|pager|sshcommand|hookspath|askpass|fsmonitor|path|worktreeconfig|"
                    rb"objectformat|refstorage|locksverify|repositoryformatversion|precomposeunicode|"
                    rb"longpaths|sparsecheckout|sparsecheckoutcone|sparse)", field):
        return field.decode()
    match = re.fullmatch(rb"(remote|submodule|branch|includeif|http|url|credential|filter|diff|merge|lfs)"
                         rb"(\..+)?\.(url|pushurl|fetch|push|uploadpack|receivepack|proxy|vcs|remote|"
                         rb"pushremote|merge|rebase|active|path|extraheader|helper|insteadof|pushinsteadof|"
                         rb"clean|smudge|process|required|textconv|driver|access|locksverify)", field)
    if match:
        section, sub, leaf = match.groups()
        return (section + (b".*." if sub else b".") + leaf).decode()
    if field.startswith(b"alias."):
        return "alias.*"
    return "[redacted]"


def _blocked_remotes(items):
    # Removing a pushurl while retaining the fetch URL changes the push target.
    # Do not silently substitute a different endpoint after removing a rewrite.
    rewrites = [v for k, v in items if re.fullmatch(rb"url\..+\.(?:push)?insteadof", k.lower())]
    blocked = set()
    for key, value in items:
        group, _, name = key.lower().rpartition(b".")
        if not group.startswith((b"remote.", b"submodule.")):
            continue
        if name in (b"url", b"pushurl"):
            if not _endpoint(value) or any(value.startswith(prefix) for prefix in rewrites):
                blocked.add(group)
        elif name in (b"uploadpack", b"receivepack", b"proxy", b"vcs", b"mirror"):
            blocked.add(group)
    return blocked


def classify(key, value, root, admin, version=b"0"):
    """Only reconstruct proven scalar settings. Everything else stays private."""
    field = key.lower()
    low = value.lower()
    if not re.search(rb"[\x00-\x1f\x7f]", key + value):
        if field in (b"user.name", b"user.email") and value.strip() and not credential_hint(value):
            return "active"
        if re.fullmatch(rb"(?:remote\..+\.(?:url|pushurl)|submodule\..+\.url)", field):
            return "active" if _endpoint(value) else "sensitive"
        if field == b"pull.ff" and low in (b"true", b"false", b"only"):
            return "active"
        if re.fullmatch(rb"(?:pull|branch\..+)\.rebase", field) and low in {
                b"true", b"false", b"merges", b"preserve", b"interactive"}:
            return "active"
        if field == b"push.default" and low in {b"nothing", b"current", b"upstream", b"simple", b"matching"}:
            return "active"
        if field in (b"init.defaultbranch", b"remote.pushdefault") or re.fullmatch(rb"branch\..+\.pushremote", field):
            if re.fullmatch(rb"[A-Za-z0-9_][A-Za-z0-9_.-]*", value):
                return "active"
        if (field == b"user.useconfigonly" or re.fullmatch(rb"submodule\..+\.active", field)) and low in {
                b"true", b"false", b"yes", b"no", b"1", b"0", b"on", b"off"}:
            return "active"
        if field == b"submodule.active" and value == b".":
            return "active"
    if field == b"core.worktree":
        try:
            path = Path(value.decode("utf8"))
            valid = (root and not path.anchor and
                     Path(os.path.abspath(admin / path)) == root and b"\n" not in value)
        except (UnicodeError, OSError, ValueError):
            valid = False
        if not valid:
            raise error("core.worktree", "external worktree setting, use a mapped local checkout")
        return "active"
    if field == b"lfs.repositoryformatversion" and value == b"0":
        return "active"  # Git LFS writes this format marker on the first clean pass.
    if field == b"core.repositoryformatversion":
        if value not in (b"0", b"1"):
            raise error("core.repositoryformatversion", "unsupported repository format")
        return "active"
    if field.startswith(b"extensions."):
        if field in (b"extensions.objectformat", b"extensions.refstorage"):
            if low not in ({b"sha1", b"sha256"} if field.endswith(b"objectformat") else {b"files", b"reftable"}):
                raise error(field.decode(), "unsupported object or reference storage format")
            return "active"
        if field != b"extensions.worktreeconfig":
            if version == b"0":
                return "unknown"
            raise error("extensions.[redacted]", "unknown repository extension may change storage semantics")
    if field == b"core.eol":
        if low not in {b"lf", b"crlf", b"native"}:
            raise error("core.eol", "invalid line ending mode, use lf, crlf or native")
        return "active"
    if field == b"core.autocrlf" and low == b"input":
        return "active"
    if re.fullmatch(rb"core\.(?:bare|filemode|ignorecase|precomposeunicode|symlinks|autocrlf|"
                    rb"longpaths|sparsecheckout|sparsecheckoutcone)|index\.sparse|extensions\.worktreeconfig", field):
        if low not in {b"0", b"1", b"true", b"false", b"yes", b"no", b"off", b"on", b""}:
            raise error(field.decode(), "invalid checkout boolean, use true or false")
        if field == b"core.bare" and low in (b"true", b"1", b"yes", b"on"):
            raise error("core.bare", "a bare repository has no transferable checkout")
        return "active"
    if field == b"core.logallrefupdates" and low in {b"true", b"false", b"always"}:
        return "active"
    if re.fullmatch(rb"branch\..+\.(?:remote|merge)|remote\..+\.fetch", field):
        # Never turn a URL, remote helper or option into an active remote.
        if (b"::" not in value and not value.startswith(b"-") and
                not re.search(rb"[\x00-\x1f\x7f]", key + value) and
                (field.endswith(b".fetch") and re.fullmatch(rb"\+?refs/[^:]+:refs/remotes/[^:]+", value)
                 or field.endswith(b".merge") and value.startswith(b"refs/")
                 or field.endswith(b".remote") and not re.search(rb"[:/\\\s]", value))):
            return "active"
    if re.match(rb"(?:include(?:if)?|credential|alias|filter|diff|merge|url|remote|http|ssh|"
                rb"lfs|submodule|protocol|gpg)\.|core\.(?:fsmonitor|hookspath|sshcommand|pager|editor)", field):
        return "sensitive"
    if field.startswith((b"core.", b"branch.", b"index.", b"push.", b"pull.", b"fetch.", b"gc.")):
        return "behavior"
    return "unknown"


def quote(data):
    return b'"' + data.replace(b"\\", b"\\\\").replace(b'"', b'\\"').replace(
        b"\n", b"\\n").replace(b"\t", b"\\t").replace(b"\b", b"\\b") + b'"'


def project(raw, git, base, root, admin, counts, *, target_pair=None, report=None,
            items=None, blocked=None):
    lines = []
    dropped = credential_hint(raw)
    if items is None:
        items = list(records(raw, git, base))
    version = next((v for k, v in reversed(items) if k.lower() == b"core.repositoryformatversion"), b"0")
    if blocked is None:
        blocked = _blocked_remotes(items)
    if report is not None and credential_hint(raw):
        report["credentialsDetected"] = True
    for key, value in items:
        category = classify(key, value, root, admin, version)
        if key.lower().rpartition(b".")[0] in blocked:
            category = "sensitive"
        if report is not None:
            report["activeKeys" if category == "active" else "inactiveKeys"].add(_label(key))
            if credential_hint(key + b"=" + value):
                report["credentialsDetected"] = True
        if key.lower() == b"core.worktree" and target_pair:
            target, new_admin = target_pair
            try:
                relative = os.path.relpath(target, new_admin)
            except ValueError:
                raise error("core.worktree", "place the submodule and its Git metadata on the same volume") from None
            if Path(os.path.abspath(new_admin / value.decode("utf8"))) != target:
                value = Path(relative).as_posix().encode("utf8")
                dropped = True
        counts[category] += 1
        if category != "active":
            dropped = True
            continue
        section, _, rest = key.partition(b".")
        sub, _, name = rest.rpartition(b".")
        lines.append(b"[" + section + (b" " + quote(sub) if sub else b"") +
                     b"]\n\t" + name + b" = " + quote(value) + b"\n")
    if dropped:
        return b"".join(lines)
    return raw


class Projection:
    def __init__(self, roots, entries, links, git, pointer, read=None, *, destination_roots=None):
        self.base = base = roots[0]
        self.entries = entries
        targets = {}
        self.read = read
        self.private = set()
        self.backups = {}
        self.report = dict(activeKeys=set(), inactiveKeys=set(), credentialsDetected=False)
        self.views = {base: (".git", ".git")}
        self.views.update({roots[i]: (name, ".git") for i, name in links.items()})
        admins = {name: root for root, (name, _) in self.views.items()}
        for i, rel in entries:
            if rel.endswith("/.git"):
                root = (roots[i] / rel).parent
                if root in self.views:
                    continue
                module = pointer(root / ".git", "gitdir: ")
                if not module.is_relative_to(base / ".git") or "modules" not in module.relative_to(base).parts:
                    raise error("core.worktree", "nonlocal submodule")
                name = module.relative_to(base).as_posix()
                self.views[root] = (name, name)
                admins[name] = root
                if destination_roots is not None:
                    targets[name] = ((destination_roots[i] / rel).parent, destination_roots[0] / name)
        # Include dormant module admin files too. Never reinterpret refs named config.
        for i, rel in entries:
            if not i and rel.startswith(".git/") and rel.endswith("/HEAD") and "/modules/" in rel:
                parent = rel[:-5]
                if (0, parent + "/objects") in entries:
                    admins.setdefault(parent, None)
        names = {os.path.normcase(rel): rel for i, rel in entries if not i}
        counts = dict(active=0, sensitive=0, behavior=0, unknown=0)
        self.changed = {}
        for (i, rel), info in entries.items():
            if not i and info and is_backup(rel):
                self.private.add(rel)
                data = self._config(rel, info)
                if credential_hint(data):
                    self.report["credentialsDetected"] = True
        configs, groups = [], {}
        for name, root in admins.items():
            for leaf in ("config", "config.worktree"):
                rel = name + "/" + leaf
                rel = names.get(os.path.normcase(rel), rel)
                if (0, rel) not in entries:
                    continue
                info = entries[0, rel]
                if not info:
                    raise error(leaf, "expected a configuration file, found a directory")
                raw = self._config(rel, info)
                if hashlib.sha256(raw).hexdigest() != info[2]:
                    raise error(leaf, "configuration changed during inspection")
                common = self.views[root][1] if root is not None and root in self.views else name
                items = list(records(raw, git, base))
                groups.setdefault(common, []).extend(items)
                configs.append((name, root, rel, raw, common, items))
        # A worktree-local override can redirect the common remote. Treat
        # each repository's config and its overrides as a single policy.
        blocked = {name: _blocked_remotes(items) for name, items in groups.items()}
        for name, root, rel, raw, common, items in configs:
            active = project(raw, git, base, root, base / name, counts,
                             target_pair=targets.get(name), report=self.report, items=items,
                             blocked=blocked[common])
            if active != raw:
                self.private.add(rel)
                self.backups[rel] = backup_path(rel, entries)
                self.changed[rel] = active
        self.summary = dict(counts, files=len(self.changed),
                            inactive=sum(counts.values()) - counts["active"])

        self.summary.update(self.report, activeKeys=sorted(self.report["activeKeys"]),
                            inactiveKeys=sorted(self.report["inactiveKeys"]))
        warnings = []
        if self.report["credentialsDetected"]:
            warnings.append("Possible credentials in Git configuration, including earlier backups. "
                            "Keep the copy private or stop and remove credentials in a separate source copy.")
        if self.summary["inactive"]:
            warnings.append("Inactive settings will not run. Review helpers, hooks and filters before reuse.")
        if any(key.endswith((".url", ".pushurl")) for key in self.summary["inactiveKeys"]):
            warnings.append("Fetch, push or submodule access may be unavailable. Review relative addresses, "
                            "credentials and transport overrides before setting explicit safe URLs.")
        self.summary.update(warnings=warnings, recovery=(
            "Inspect config[.worktree].megahub-inactive[.N] privately with git config --no-includes "
            "--file <backup> --list. Restore reviewed settings individually with git config --local "
            "or --worktree. Review hooks.megahub-inactive[.N] separately."))

    def _config(self, rel, info):
        path = self.base / rel
        return self.read(path) if self.read else secure_io.read_bytes(path, info[0], data=True)

    def destination(self, entries):
        result = dict(entries)
        mode = 0o666 if os.name == "nt" else 0o600
        for rel in self.private:
            size, _, digest = result[0, rel]
            result[0, self.backups.get(rel, rel)] = size, mode, digest
        for rel, data in self.changed.items():
            result[0, rel] = len(data), mode, hashlib.sha256(data).hexdigest()
        return result

    def write(self, base):
        for rel, data in self.changed.items():
            with open(base / rel, "xb", opener=secure_io.private_opener) as stream:
                stream.write(data)

    @contextmanager
    def isolated(self):
        """Temporary private Git metadata only. Objects and working files stay in place."""
        with tempfile.TemporaryDirectory(prefix="umh-git-") as tmp:
            private = Path(tmp).resolve(strict=True)
            secure_io.private_directory(private, fresh=True)
            mapped = {}
            common_dirs = {}
            for root, (name, common) in self.views.items():
                if common not in common_dirs:
                    folder = private / str(len(common_dirs)) / ".git"
                    folder.mkdir(parents=True)
                    common_dirs[common] = folder
                    for (i, rel), info in self.entries.items():
                        if i or not rel.startswith(common + "/"):
                            continue
                        sub = rel[len(common)+1:]
                        if os.path.normcase(sub.split("/", 1)[0]) not in {
                                os.path.normcase("HEAD"), "refs", "logs", "packed-refs", "reftable", "info", "worktrees",
                                "index", "config", "config.worktree", "shallow"} and not sub.startswith("sharedindex."):
                            continue
                        if sub.startswith("worktrees/") and "/modules/" in sub:
                            continue
                        if is_backup(rel) or (sub.startswith("worktrees/") and "/hooks.megahub-inactive" in rel.lower()):
                            continue
                        path = folder / sub
                        if info is None:
                            path.mkdir(exist_ok=True, parents=True)
                        elif rel in self.changed:
                            path.write_bytes(self.changed[rel])
                        elif path.name.lower() in {"config", "config.worktree"}:
                            data = self._config(rel, info)
                            if hashlib.sha256(data).hexdigest() != info[2]:
                                raise error("config", "configuration changed during inspection")
                            path.write_bytes(data)
                        else:
                            source = self.base / rel
                            with secure_io.reader(source, source.lstat(), data=True) as f, path.open("xb") as out:
                                shutil.copyfileobj(f, out, 1024 * 1024)
                gitdir = common_dirs[common] / Path(name).relative_to(common)
                # Every copied index must recheck the working files. Its own
                # creation time would otherwise hide same-tick, equal-size edits.
                index = gitdir / "index"
                if index.is_file():
                    os.utime(index, (1, 1))
                mapped[root] = (gitdir, self.base / common / "objects", common_dirs[common].parent)
            token = _VIEW.set(mapped)
            try:
                yield
            finally:
                _VIEW.reset(token)


def git_path(path):
    """Shorten only an existing, verified alias for Git for Windows."""
    if os.name == "nt" and len(str(path)) > 150:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
        if 0 < size < len(buf) and len(buf.value) < len(str(path)) and path.samefile(buf.value):
            return buf.value
    return str(path)


def bind(root, env):
    view = _VIEW.get().get(root)
    if view:
        admin, objects, _ = view
        env.update(GIT_DIR=git_path(admin), GIT_WORK_TREE=str(root), GIT_OBJECT_DIRECTORY=git_path(objects))


def paths(root, args, data):
    if args[:2] == ("worktree", "list") and root in _VIEW.get():
        fake = _VIEW.get()[root][2]
        first, sep, rest = data.partition(b"\0")
        # Only the synthetic primary record may be replaced. On Windows,
        # Path equality also accounts for drive letter and casing differences.
        if sep and first.startswith(b"worktree ") and Path(first[9:].decode("utf8")).resolve(strict=True) == fake:
            return b"worktree " + root.as_posix().encode() + sep + rest
    return data
