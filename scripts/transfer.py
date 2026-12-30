"""Copy a quiescent, explicitly enumerated Git project, including its linked trees.

The caller coordinates writer shutdown. No checkout, reset, prune, push, source
repair or remote fetch is performed. The journal must be private and independent.
"""
import portable_layout as layout
from git_policy import checkout_options, copied_path, destination_entries
import git_config
import secure_io
from lfs_transfer import indexed_assets, lfs_status
from contextlib import contextmanager
import hashlib
import json
import os
from release_scope import PROTECTED_WORKTREES
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time
import uuid


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _owned(path):
    return secure_io.owned(path)


def _ordinary(path, *, directory=False, data=False):
    return secure_io.ordinary(path, directory=directory, data=data)


def _directory(path, *, project_warnings=None):
    for p in [*reversed(path.parents), path]:
        _ordinary(p, directory=True)
    direct = path.resolve(strict=True)
    _require((direct == path or (os.name == "nt" and direct.samefile(path))) and
             (_owned(path) if project_warnings is None else secure_io.owned(path, project_warnings=project_warnings)),
             "use a directly accessible local directory owned by this user "
             "without write access for other users")


def _path(raw, *, source=False):
    _require(isinstance(raw, str) and not re.search(r"[\x00-\x1f]", raw), "invalid path")
    path = layout.local_path(raw)
    layout.separate(path, git_source=source)
    _require(path.is_absolute() and path.parent != path and not path.drive.startswith("\\\\")
             and all(part.lower() not in ("..", *PROTECTED_WORKTREES) and
                     not part.endswith((" ", ".")) and ":" not in part
                     for part in path.parts[1:]), "absolute, local, unprotected path required")
    for home in {Path.home() / ".codex", Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")}:
        _require(not (home / "worktrees").is_relative_to(path), "protected parent")
    return path


def plan_error(action, field, reason):
    # All labels are internal constants. Never include a path, user key or value.
    raise ValueError(f"{action} stopped before changes. {field}: {reason}. "
                     "Correct the plan and run review again.") from None


def require_fields(plan, action, fields):
    if type(plan) is not dict:
        plan_error(action, "plan", "expected a JSON object")
    missing = [key for key in fields if key not in plan]
    if missing:
        plan_error(action, ", ".join(missing), "missing required field(s)")


def plan_text(value, action, field):
    if not isinstance(value, str) or not value.strip() or re.search(r"[\x00-\x1f\ud800-\udfff]", value):
        plan_error(action, field, "expected a non-empty text string without control characters")


def _plan(plan, action="Git migration"):
    require_fields(plan, action, ("owner", "repository", "target", "journal"))
    owner = plan["owner"]
    plan_text(owner, action, "owner")
    if "schema" in plan and (type(plan["schema"]) is not int or plan["schema"] != 1):
        plan_error(action, "schema", "expected integer 1")
    if plan.get("venvPolicy", "reject") not in ("reject", "regenerate"):
        plan_error(action, "venvPolicy", "expected reject or regenerate")
    extra = plan.get("worktrees", {})
    if type(extra) is not dict:
        plan_error(action, "worktrees", "expected an object mapping source paths to target paths")
    if "gitAlternate" in plan and (extra or "drill" in plan):
        plan_error(action, "gitAlternate", "requires one checkout without worktrees or drill")

    def checked(raw, field):
        plan_text(raw, action, field)
        try:
            return _path(raw, source=field in ("repository", "worktrees.source"))
        except (ValueError, OSError, RuntimeError):
            plan_error(action, field, "use an absolute local path outside protected parents and profiles")

    for key in extra:
        plan_text(key, action, "worktrees.source")
    pairs = [(plan["repository"], plan["target"]), *sorted(extra.items())]
    src = [checked(a, "worktrees.source" if i else "repository") for i, (a, _) in enumerate(pairs)]
    dst = [checked(b, "worktrees.target" if i else "target") for i, (_, b) in enumerate(pairs)]
    journal = checked(plan["journal"], "journal")
    # Explicit nested mappings may only confirm their original relative position.
    # A physical root has one receipt, scan, destination mkdir and rollback rename.
    nested = set()
    for i, root in enumerate(src):
        for k, parent in enumerate(src):
            if k != i and root != parent and root.is_relative_to(parent):
                if not i or dst[i] != dst[k] / root.relative_to(parent):
                    plan_error(action, "worktrees", "keep nested checkouts at the same relative path")
                nested.add(i)
    if nested:
        if len(set(src)) != len(src):
            plan_error(action, "worktrees", "duplicate source mapping")
        requested = {src[i] for i in nested}
        src = [p for i, p in enumerate(src) if i not in nested]
        dst = [p for i, p in enumerate(dst) if i not in nested]
        if action in ("inventory", "transfer") and src[0].exists():
            _require(requested <= set(_tree_views(src, project_warnings=[])[0]), "unregistered nested worktree mapping")
    roots = src + dst + [journal]
    labels = ["repository", *(["worktrees.source"] * (len(src) - 1)),
              "target", *(["worktrees.target"] * (len(dst) - 1)), "journal"]
    binding = [owner, pairs, str(journal)]
    if plan.get("venvPolicy") == "regenerate":
        binding.append({"venvPolicy": "regenerate"})
    if _exclusions(plan):
        binding.append({"excludeRegenerable": sorted(_exclusions(plan))})
    if "gitAlternate" in plan:
        alternate = checked(plan["gitAlternate"], "gitAlternate")
        roots.append(alternate)
        labels.append("gitAlternate")
        binding.append(str(alternate))
    for i, root in enumerate(roots):
        for k, other in enumerate(roots[:i]):
            if root.is_relative_to(other) or other.is_relative_to(root):
                plan_error(action, f"{labels[k]} and {labels[i]}", "overlapping paths must be separate")
    try:
        _directory(journal)
    except (ValueError, OSError, RuntimeError):
        plan_error(action, "journal", "use an existing direct directory with the current filesystem owner")
    return src, dst, journal, _digest(_json(binding))


def _git_command(root, *args):
    # Disable optional index writes, arbitrary hooks and inherited Git settings.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_LFS_SKIP_SMUDGE="1", LC_ALL="C")
    exe = shutil.which("git")
    _require(exe and not Path(exe).resolve().is_relative_to(root), "trusted Git required")
    if args and args[0] != "config":
        git_config.bind(root, env)
    checkout = checkout_options(exe, root, env) if args and args[0] == "status" else []
    cmd = [exe, "--no-pager", *checkout, "-c", "filter.lfs.process=", "-c", "filter.lfs.clean=",
           "-c", "filter.lfs.smudge=", "-c", "filter.lfs.required=false",
           "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false",
           "-c", "core.longpaths=true", "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args]
    return cmd, env


_COMMIT_FORMAT = ("badTimezone", "badDate", "zeroPaddedDate", "missingSpaceBeforeDate",
                  "missingSpaceBeforeEmail", "missingNameBeforeEmail", "badEmail", "missingEmail")


def _git(root, *args, data=b"", format_warnings=None):
    cmd, env = _git_command(root, *args)
    if args[0] == "fsck":
        # Demote only historical author/committer syntax. Git still checks
        # object bytes, connectivity, time overflow and structural errors.
        cmd[1:1] = [arg for code in _COMMIT_FORMAT for arg in ("-c", f"fsck.{code}=warn")]
    # Parse a standalone file outside its repository. Git discovery must not
    # read unvalidated local includes during the configuration check itself.
    cwd = Path(cmd[0]).resolve().parent if args[:2] == ("config", "--no-includes") else root
    try:
        p = subprocess.run(cmd, cwd=cwd, input=data, capture_output=True, env=env, check=False,
                           timeout=_git_timeout())
    except subprocess.TimeoutExpired:
        raise ValueError("Git operation timed out. Check locks or increase MEGAHUB_GIT_TIMEOUT in seconds.") from None
    if p.returncode:
        raise RuntimeError(f"Git {args[0]} failed ({p.returncode})")
    if args[0] == "fsck":
        for line in p.stderr.splitlines():
            if not any(code.encode() + b":" in line for code in _COMMIT_FORMAT):
                continue
            match = re.match(rb"warning in commit [0-9a-f]{40,64}: (\w+):", line)
            if not match:
                raise RuntimeError("Git fsck failed outside historical commit format")
            note = f"Git fsck {match[1].decode()}: historical commit formatting. Original bytes retained."
            if format_warnings is not None and note not in format_warnings:
                format_warnings.append(note)
    return git_config.paths(root, args, p.stdout)


_READBACK_BYTES = 32 << 20
_READBACK_SECONDS = 30


def _git_readback(root, *args):
    """Bound diagnostic output only. Never return a truncated record stream."""
    cmd, env = _git_command(root, *args)
    # For the verified Git for Windows distribution run the builtin directly.
    # Otherwise a child of the cmd/git.exe launcher may outlive its parent.
    if os.name == "nt" and Path(cmd[0]) == layout.PROGRAMS/"Git/cmd/git.exe":
        direct = layout.PROGRAMS/"Git/ucrt64/bin/git.exe"
        if direct.is_file() and direct.resolve() == direct and not direct.is_relative_to(root):
            with direct.open("rb") as binary:
                if hashlib.file_digest(binary,"sha256").hexdigest() == (
                        "9c75f3f41eb5686bacde4b7c4fdfcd7970e8b699ee05c8d7a0cc9c8a7ddaffe8"):
                    cmd[0] = str(direct)
    deadline = time.monotonic() + _READBACK_SECONDS
    result = bytearray()
    with subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0) as proc:
        try:
            # A stalled writer, including one with no output, must not block read().
            os.set_blocking(proc.stdout.fileno(), False)
            while True:
                _require(time.monotonic() < deadline, "Git readback timed out")
                chunk = proc.stdout.read(min(65536, _READBACK_BYTES - len(result) + 1))
                if chunk is None:
                    time.sleep(0.001)
                    continue
                if not chunk:
                    break
                _require(len(result) + len(chunk) <= _READBACK_BYTES, "Git readback byte limit")
                result.extend(chunk)
            try:
                status = proc.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise ValueError("Git readback timed out") from None
            _require(time.monotonic() < deadline, "Git readback timed out")
            if status:
                raise RuntimeError(f"Git {args[0]} failed ({status})")
            return git_config.paths(root, args, bytes(result))
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _validate_links(entries, symlinks):
    """Resolve relative targets solely within each inventoried checkout.

    Do not call stat/resolve on a link, even to test containment. Expand
    intermediate symlinks before ".." just as the POSIX path walker does.
    """
    from collections import deque
    from graphlib import TopologicalSorter, CycleError

    # Include physical parent edges, to catch directory traversal cycles
    # such as sibling directories which each link to the other.
    graph = TopologicalSorter()
    for (i, rel), info in entries.items():
        if info is None:
            graph.add((i, rel), (i, rel.rpartition("/")[0]))
    for i, rel in symlinks:
        target = entries[i, rel][2]
        pending = deque(target.split("/"))
        parent = rel.rpartition("/")[0]
        parts = parent.split("/") if parent else []
        hops = 1
        while pending:
            part = pending.popleft()
            if part in ("", "."):
                continue
            if part == "..":
                _require(parts, f"external symbolic link: {rel}")
                parts.pop()
                continue
            _require(part.lower() != ".git", f"link into Git metadata: {rel}")
            key = i, "/".join([*parts, part])
            _require(key in entries, f"broken symbolic link: {rel}")
            info = entries[key]
            if info and info[1] == "symlink":
                hops += 1
                _require(hops <= 40, f"cyclic or excessive symbolic link chain: {rel}")
                pending.extendleft(reversed(info[2].split("/")))
            else:
                _require(info is None or not pending, f"non-directory in symbolic link: {rel}")
                parts.append(part)
        dest = i, "/".join(parts)
        if not parts or entries[dest] is None:
            graph.add(dest, (i, parent))
    try:
        graph.prepare()
    except CycleError as exc:
        raise ValueError("directory cycle through symbolic link") from exc


def _venv(path):
    """Recognize a local environment without following or launching its interpreter."""
    cfg = path / "pyvenv.cfg"
    _require(os.path.lexists(cfg) and 0 < _ordinary(cfg).st_size <= 65536,
             "expected local .venv/pyvenv.cfg")
    data = secure_io.read_bytes(cfg, 65536)
    flags = re.findall(rb"(?im)^[ \t]*include-system-site-packages\b([^\r\n]*)", data)
    _require(re.search(rb"(?im)^home[ \t]*=[ \t]*\S", data) and
             (not flags or len(flags) == 1 and re.fullmatch(rb"(?i)\s*=\s*(true|false)\s*", flags[0])),
             "invalid .venv/pyvenv.cfg")
    for folder, name in (("bin", "python"), ("Scripts", "python.exe")):
        parent = path / folder
        if not os.path.lexists(parent):
            continue
        _ordinary(parent, directory=True)
        interpreter = parent / name
        if os.path.lexists(interpreter):
            mode = interpreter.lstat().st_mode
            if stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                break
    else:
        raise ValueError("unrecognized .venv interpreter layout")
    # Keep nested projects and protected roots visible even inside ignored environments.
    pending = [path]
    while pending:
        for item in pending.pop().iterdir():
            _require(item.name.lower() not in (".git", *PROTECTED_WORKTREES),
                     "protected directory or nested repository in .venv")
            st = item.lstat()
            if stat.S_ISDIR(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 0x400:
                pending.append(item)


class _Inventory(dict):
    """Keep the original entry format for Git adapters and pin metadata separately."""
    def __init__(self):
        super().__init__()
        self.modes = {}
        self.project_warnings = None
        self.objects = {}


def _directories(entries):
    return _digest(_json(sorted((i, rel, mode) for (i, rel), mode in entries.modes.items())))


def _exclusions(plan):
    paths = plan.get("excludeRegenerable", [])
    _require(type(paths) is list and all(type(p) is str and p and p == Path(p).as_posix()
             and not Path(p).anchor and not set(p.lower().split("/")) & {"", ".", "..", ".git"}
             and not any(ch in p for ch in "\\:\0") for p in paths)
             and len(set(paths)) == len(paths), "excludeRegenerable requires unique relative directory paths")
    _require(not paths or plan.get("venvPolicy") == "regenerate",
             "excludeRegenerable requires explicit venvPolicy=regenerate")
    return set(paths)


def _cache(folder):
    # Explicit exclusion is narrow: compiled Python cache or installer-managed
    # dependency tree. Never interpret a parent path or arbitrary ignore rule.
    python = folder.name == "__pycache__"
    node = folder.name == "node_modules" and any(
        (folder / marker).is_file() and not (folder / marker).is_symlink()
        for marker in (".package-lock.json", ".modules.yaml", ".yarn-integrity"))
    _require(python or node, "expected a generated Python cache or managed node_modules")
    for parent, dirs, files in os.walk(folder, onerror=lambda e: (_ for _ in ()).throw(e)):
        for name in dirs + files:
            child = Path(parent) / name
            info = child.lstat()
            _require(name.lower() not in (".git", ".env", ".ssh", *PROTECTED_WORKTREES)
                     and not name.lower().endswith((".key", ".pem"))
                     and not getattr(info, "st_file_attributes", 0) & 0x400
                     and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)
                          or (node and stat.S_ISLNK(info.st_mode)))
                     and (not python or (stat.S_ISREG(info.st_mode) and name.endswith(".pyc"))),
                     "unexpected private or non-generated file in exclusion")


def _git_timeout():
    try:
        seconds = int(os.environ.get("MEGAHUB_GIT_TIMEOUT", "1800"))
        if not 0 < seconds <= 2147483:
            raise ValueError
        return seconds
    except ValueError:
        raise ValueError("MEGAHUB_GIT_TIMEOUT must be a positive number of seconds up to 2147483") from None


def _scan(roots, *, before_read=None, allow_alternate=False, allow_links=False, omitted=None, exclusions=(), project_warnings=None):
    symlinks = []
    entries = _Inventory()
    pending = set(exclusions)
    for i, root in enumerate(roots):
        _directory(root, project_warnings=project_warnings)
        entries.project_warnings = project_warnings
        entries.modes[i, ""] = secure_io.directory_mode(root, root.lstat())
        todo = [root]
        while todo:
            parent = todo.pop()
            for item in parent.iterdir():
                rel = item.relative_to(root).as_posix()
                st = item.lstat()
                _require(not (getattr(st, "st_file_attributes", 0) & 0x400),
                         f"Windows junction or reparse point unsupported: {rel}")
                explicit = i == 0 and rel in pending
                if allow_links and ".git" not in rel.lower().split("/") and (
                        explicit or item.name.lower() == ".venv" or
                        (stat.S_ISDIR(st.st_mode) and os.path.lexists(item / "pyvenv.cfg"))):
                    _require(stat.S_ISDIR(st.st_mode), "expected local .venv directory")
                    _require(omitted is not None, "nonportable .venv requires explicit venvPolicy=regenerate")
                    if explicit and not os.path.lexists(item / "pyvenv.cfg"):
                        _cache(item)
                    else:
                        _venv(item)
                    pending.discard(rel)
                    omitted.append(dict(worktree=i, path=rel))
                    continue
                if stat.S_ISLNK(st.st_mode):
                    _require(allow_links and os.name == "posix" and before_read is None,
                             f"symbolic link unsupported for this operation: {rel}")
                    _require(".git" not in rel.lower().split("/"), f"Git metadata link: {rel}")
                    target = os.readlink(item)
                    _require(not os.path.isabs(target), f"absolute symbolic link: {rel}")
                    entries[i, rel] = (len(os.fsencode(target)), "symlink", target)
                    symlinks.append((i, rel))
                    continue
                if before_read:
                    before_read(item)
                if stat.S_ISDIR(st.st_mode):
                    _ordinary(item, directory=True)
                    _require(item.name.lower() not in PROTECTED_WORKTREES and
                             (item.name.lower() != ".git" or (i == 0 and rel == ".git")),
                             "protected directory or independent nested Git repository")
                    entries.modes[i, rel] = secure_io.directory_mode(item, st)
                    entries[i, rel] = None
                    todo.append(item)
                    continue
                data = allow_links and before_read is None
                _ordinary(item, data=data)
                entries.objects[i, rel] = st
                if rel.lower().startswith(".git/") and not (
                        allow_alternate and i == 0 and rel == ".git/objects/info/alternates"):
                    _require(not rel.lower().endswith((".lock", "/objects/info/alternates",
                             "/objects/info/http-alternates", ".promisor")), "active lock or external objects")
                with secure_io.reader(item, st, data=data) as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                entries[i, rel] = (st.st_size, stat.S_IMODE(st.st_mode), digest)
    _require(not pending, "missing or overlapping excludeRegenerable path")
    if symlinks:
        _validate_links(entries, symlinks)
    return entries


def _hash(entries, exclude=()):
    return _digest(_json(sorted((i, rel, val) for (i, rel), val in entries.items()
                                if (i, rel) not in exclude)))


def _index_identity(path, info):
    """Mask only the stat cache in a valid Git index. Unknown layouts stay byte-bound."""
    size, mode, digest = info
    if not isinstance(mode, int) or not 32 <= size <= 64 * 1024 * 1024:
        return info
    data = secure_io.read_bytes(path, 64 << 20, data=True)
    _require(_digest(data) == digest, "Git index changed while verifying")
    version = int.from_bytes(data[4:8], "big")
    if data[:4] != b"DIRC" or version not in (2, 3, 4):
        return info
    # Git uses the repository object format for both entry IDs and the trailer.
    for width, algo in ((20, "sha1"), (32, "sha256")):
        body = data[:-width]
        if hashlib.new(algo, body, usedforsecurity=False).digest() == data[-width:]:
            break
    else:
        return info
    stable = bytearray(body)
    pos = 12
    for _ in range(int.from_bytes(body[8:12], "big")):
        start = pos
        pos += 40 + width
        if pos + 2 > len(body):
            return info
        # Preserve mode, OID, stage, flags, paths and extensions. Stat data
        # alone may be refreshed after the checkout moves to new inodes.
        stable[start:start+24] = bytes(24)
        stable[start+28:start+40] = bytes(12)
        extended = body[pos] & 0x40
        if extended and version == 2:
            return info
        pos += 4 if extended else 2
        if version == 4:
            # Prefix-compressed names start with a variable-length strip count.
            while pos < len(body) and body[pos] & 0x80:
                pos += 1
            pos += 1
        end = body.find(b"\0", pos)
        if end < 0:
            return info
        pos = end + 1
        if version < 4:
            pos += (start - pos) % 8
        if pos > len(body):
            return info
    return (size, mode, "index-stat-v1:" + _digest(stable))


# Exact, locally measured Git LFS defaults. These files are never installed
# or executed here. A user's own Git filter may regenerate them on status.
_LFS_HOOKS = ("post-checkout", "post-commit", "post-merge", "pre-push")
_LFS_DEFAULTS = {
    # Git LFS 3.8.1 (Windows)
    ("8d606e58cce98604696a4abcf3ae1ebde6f9f31ac72bb0d44e2444cc39f26030",
     "f3eb4d1f62924c09d481a0563a84b158c66eb2feb3431cfdb3e6760aab4d661d",
     "cecb594e8fa65831654fc95e96db9f1249e09c52810c6fbb2b428280aac22158",
     "a52d0510d0f8c75e27852156ec6f7791f0d8ed65fc58fcc368dd1de0a60a1d74"),
    # Git LFS 3.4.1 (Ubuntu)
    ("791471b4ff472aab844a4fceaa48bbb0a12193616f971e8e940625498b4938a6",
     "21e961572bb3f43a5f2fbafc1cc764d86046cc2e5f0bbecebfe9684a0b73b664",
     "75da0da66a803b4b030ad50801ba57062c6196105eb1d2251590d100edb9390b",
     "df5417b2daa3aa144c19681d1e997df7ebfe144fb7e3e05138bd80ae998008e4"),
}


def _lfs_default(base, rel, info, name):
    """Recognize only Git LFS's fixed shell program, never run it.

    Packagers change the diagnostic string. It may contain plain text, but
    no substitutions, escapes, additional statements or shell metacharacters.
    """
    if base is None or info[0] > 4096:
        return False
    import secure_io
    raw = secure_io.read_bytes(base / rel, 4096)
    if _digest(raw) != info[2]:
        return False
    message = rb"""This repository is configured for Git LFS but [a-zA-Z0-9 .,'():;/_-]+"""
    return bool(re.fullmatch(
        rb'#!/bin/sh\r?\ncommand -v git-lfs >/dev/null 2>&1 \|\| \{ '
        rb'(?:printf >&2 "\\n%s\\n\\n" "|echo >&2 ")' + message +
        rb'"; exit 2; \}\r?\ngit lfs ' + re.escape(name.encode()) + rb' "\$@"\r?\n', raw))


def _regenerated_hooks(entries, base=None):
    # Bind every saved generation, even when the independently validated
    # default set was regenerated in a module or after a second migration.
    result = set()
    for i, rel in entries:
        if i or not rel.startswith(".git/") or not rel.endswith("/hooks/pre-push"):
            continue
        admin = rel.removesuffix("/hooks/pre-push")
        if admin != ".git" and not (admin.startswith((".git/modules/", ".git/worktrees/"))
                                    and (0, admin + "/HEAD") in entries):
            continue
        folder = admin + "/hooks"
        saved = {path.rsplit("/", 1)[0] for tree, path in entries if not tree and
                 path.endswith("/pre-push") and
                 git_config.original_leaf(path.rsplit("/", 1)[0]) == folder and
                 path != rel}
        if not saved:
            continue
        active = [(0, folder + "/" + name) for name in _LFS_HOOKS]
        values = [entries.get(key) for key in active]
        if not all(value and isinstance(value[1], int) for value in values):
            continue
        if not any(all(entries.get((0, backup + "/" + name)) == value
                       for name, value in zip(_LFS_HOOKS, values)) for backup in saved):
            continue
        if tuple(value[2] for value in values) not in _LFS_DEFAULTS and not all(
                _lfs_default(base, key[1], value, name)
                for key, value, name in zip(active, values, _LFS_HOOKS)):
            continue
        result.add((0, folder))
        result.update(active)
    return result


def _recovery_digest(roots, entries, indexes, *, lfs=False):
    # Only paths discovered by the original verified Git walk can qualify.
    # A user file named index, even under a nested directory, stays literal.
    stable = dict(entries)
    for rel in indexes:
        key = (0, rel)
        _require(key in entries and entries[key] and rel.startswith(".git/")
                 and rel.endswith("/index"), "destination content changed")
        stable[key] = _index_identity(roots[0] / rel, entries[key])
    return _hash(stable, _regenerated_hooks(entries, roots[0] if roots else None) if lfs else ())


def _pointer_text(file):
    return secure_io.read_bytes(file, 65536, data=True).decode("utf-8").rstrip("\r\n")


def _pointer(file, prefix=""):
    raw = _pointer_text(file)
    _require(raw.startswith(prefix) and len(raw) > len(prefix) and "\n" not in raw,
             "invalid Git pointer")
    target = raw[len(prefix):]
    _require(not target.startswith(("//", "\\\\")) and not re.search(r"[\x00-\x1f]", target),
             "invalid or nonlocal Git pointer")
    return Path(os.path.abspath(file.parent / target))


def _tree_views(roots, *, project_warnings=None):
    """Discover registered nested views without making them separate copy roots."""
    common = roots[0] / ".git"
    for root in roots:
        try:
            _directory(root, project_warnings=project_warnings)
        except FileNotFoundError:
            raise ValueError("registered worktree or repository missing; check git worktree list, "
                             "restore the checkout or review stale registrations") from None
    if not os.path.lexists(common) or not stat.S_ISDIR(common.lstat().st_mode):
        raise ValueError("repository must be a primary Git checkout; map each linked checkout "
                         "with worktrees or --worktree FROM TO")
    _ordinary(common, directory=True)
    _require(not (common / "commondir").exists(), "external common directory")
    folder = common / "worktrees"
    registered = {}
    if os.path.lexists(folder):
        _ordinary(folder, directory=True)
        for admin in sorted(folder.iterdir()):
            _ordinary(admin, directory=True)
            try:
                backlink = _pointer(admin / "gitdir")
            except FileNotFoundError:
                raise ValueError("registered worktree metadata missing; review git worktree list "
                                 "and restore the registration before copying") from None
            root = backlink.parent
            _require(backlink.name == ".git" and root not in registered and root != roots[0]
                     and not root.is_relative_to(common), "foreign or duplicate worktree registration")
            # A registration is data, never permission to inspect an outside path.
            _require(any(root.is_relative_to(base) for base in roots),
                     "registered worktree missing from plan or orphaned; check git worktree list, "
                     "map each outside checkout or restore a missing checkout before copying")
            try:
                _directory(root, project_warnings=project_warnings)
                forward = _pointer(root / ".git", "gitdir: ")
            except FileNotFoundError:
                raise ValueError("registered worktree missing or orphaned; check git worktree list "
                                 "and restore or review the stale registration") from None
            _require(Path(_pointer_text(admin / "commondir"))
                     == Path("../.."), "nonportable common directory pointer")
            _require(forward == admin and _pointer(admin / "commondir") == common,
                     "foreign worktree link")
            registered[root] = admin.relative_to(roots[0]).as_posix()
    _require(set(roots[1:]) <= registered.keys(), "foreign or unregistered worktree in plan")
    views = list(roots) + [root for root in registered if root not in roots]
    return views, {i: registered[root] for i, root in enumerate(views) if i}


def _links(roots):
    return _tree_views(roots)[1]


def _physical(roots, path):
    return next(i for i, base in enumerate(roots) if path.is_relative_to(base))


def _mapped_roots(src, dst, views):
    mapped = []
    for view in views:
        i = _physical(src, view)
        mapped.append(dst[i] / view.relative_to(src[i]))
    return mapped


def _projection(roots, entries, destination=None):
    views, links = _tree_views(roots, project_warnings=getattr(entries, "project_warnings", None))
    targets = _mapped_roots(roots, destination, views) if destination else None
    config = git_config.Projection(views, entries, links, _git, _pointer, destination_roots=targets)
    # Submodule .git points from a checkout to its admin directory. A linked
    # checkout can move independently of the primary checkout and its modules.
    config.links_to_write = {}
    if destination:
        # Emit both directions directly into exclusive files. A temporary copy
        # of an active pointer must never lead a Git subprocess back to source.
        for n, admin in links.items():
            i = _physical(roots, views[n])
            marker = (views[n] / ".git").relative_to(roots[i]).as_posix()
            config.links_to_write[i, marker] = (
                "gitdir: " + (destination[0] / admin).as_posix() + "\n").encode("utf-8")
            config.links_to_write[0, admin + "/gitdir"] = (
                (targets[n] / ".git").as_posix() + "\n").encode("utf-8")
        for root, (admin, _) in config.views.items():
            if root in views:
                continue
            i = _physical(roots, root)
            rel = root.relative_to(roots[i])
            target = destination[i] / rel
            new_admin = destination[0] / admin
            pointer = root / ".git"
            raw = _pointer_text(pointer)[len("gitdir: "):]
            if not Path(raw).anchor and Path(os.path.abspath(target / raw)) == new_admin:
                continue
            try:
                adjusted = Path(os.path.relpath(new_admin, target))
            except ValueError:
                adjusted = new_admin  # Different Windows volumes cannot share a relative path.
            config.links_to_write[i, (rel / ".git").as_posix()] = (
                "gitdir: " + adjusted.as_posix() + "\n").encode("utf-8")
    return config


def _projected_entries(config, entries):
    projected = config.destination(destination_entries(entries))
    for key, data in config.links_to_write.items():
        projected[key] = (len(data), projected[key][1], _digest(data))
    return projected


def _lfs(root, common, entries, checked, indexed=None):
    # Include older stash entries and other reflog-only history as well as the index.
    objects = b""
    if common not in checked:
        objects = _git(root, "rev-list", "--objects", "--all", "--reflog", "--no-object-names")
        checked[common] = {}
    objects += b"".join(row.split(b" ", 2)[1] + b"\n" for row in entries if row and
                        not row.startswith(b"160000 "))
    if not objects:
        return 0
    info = _git(root, "cat-file", "--batch-check", data=objects)
    small = set()
    for line in info.splitlines():
        fields = line.split()
        _require(len(fields) == 3, "missing local Git object")
        if fields[1] == b"blob" and int(fields[2]) <= 1024:
            small.add(fields[0])
    required, pointers = {}, {}
    pointer = re.compile(rb"version https://git-lfs.github.com/spec/v1\r?\n"
                         rb"(?:ext-[^\n]*\n)*oid sha256:([a-f0-9]{64})\r?\nsize (\d+)\r?\n?")
    # Read bounded batches, respecting Git's framing. A pointer quoted inside
    # a README is not an asset dependency.
    while small:
        batch = [small.pop() for _ in range(min(len(small), 1024))]
        blobs = _git(root, "cat-file", "--batch", data=b"\n".join(batch) + b"\n")
        pos = 0
        for expected in batch:
            end = blobs.index(b"\n", pos)
            oid, kind, size = blobs[pos:end].split()
            _require(oid == expected and kind == b"blob", "Git batch mismatch")
            pos = end + 1
            match = pointer.fullmatch(blobs[pos:pos + int(size)])
            pos += int(size) + 1
            if match:
                asset, length = match[1].decode(), int(match[2])
                _require(required.get(asset, length) == length and
                         checked[common].get(asset, length) == length,
                         "conflicting sizes for the same LFS object")
                required[asset] = length
                pointers[oid] = (asset, length)
    count = 0
    for oid, size in required.items():
        if oid in checked[common]:
            continue
        path = common / "lfs/objects" / oid[:2] / oid[2:4] / oid
        _require(path.is_file() and path.stat().st_size == size, "missing or truncated local LFS object")
        with secure_io.reader(path, _ordinary(path, data=True), data=True) as f:
            _require(hashlib.file_digest(f, "sha256").hexdigest() == oid, "corrupt LFS object")
        checked[common][oid] = size
        count += 1
    if indexed is not None:
        indexed.update(indexed_assets(root, entries, pointers, _git))
    return count


def _project_status(index, status, prefix, paths):
    """Exclude only untracked omitted files. Rename records have two NUL fields."""
    def excluded(raw):
        path = (prefix / os.fsdecode(raw)).as_posix().casefold()
        return any(path == p or path.startswith(p + "/") for p in paths)

    for row in index:
        if row:
            _require(not excluded(row.split(b"\t", 1)[1]), "tracked .venv cannot be omitted")
    kept = []
    rows = iter(status.split(b"\0"))
    for row in rows:
        if row.startswith(b"? ") and excluded(row[2:]):
            continue
        kept.append(row)
        if row.startswith(b"2 "):
            old = next(rows)
            _require(not excluded(old), "tracked .venv cannot be omitted")
            kept.append(old)
        elif row.startswith(b"1 "):
            _require(not excluded(row.split(b" ", 8)[8]), "tracked .venv cannot be omitted")
    return b"\0".join(kept)


def _state(roots, entries, *, indexes=None):
    config = _projection(roots, entries)
    with config.isolated():
        return _inspect(roots, entries, config, indexes)


def _inspect(roots, entries, config, indexes, omitted=()):
    views, links = _tree_views(roots, project_warnings=getattr(entries, "project_warnings", None))
    common = roots[0] / ".git"
    listed = _git(roots[0], "worktree", "list", "--porcelain", "-z")
    actual = [Path(s[9:].decode()) for s in listed.split(b"\0") if s.startswith(b"worktree ")]
    _require(len(actual) == len(views) and set(actual) == set(views), "foreign registration")
    refs = _git(roots[0], "for-each-ref", "--format=%(refname)%00%(objectname)")
    stash = _git(roots[0], "stash", "list", "--format=%H")
    states, submodules, lfs, checked = [], 0, 0, {}
    markers = set()
    for view in views[1:]:
        i = _physical(roots, view)
        markers.add((i, (view / ".git").relative_to(roots[i]).as_posix()))
    nested = {(i, rel) for (i, rel) in entries if rel.lower().endswith("/.git")} - markers
    uninitialized = 0

    def inspect(i, root, admin, gitdir):
        nonlocal submodules, lfs, uninitialized
        if indexes is not None:
            rel = (admin / "index").relative_to(roots[0]).as_posix()
            if (0, rel) in entries:
                indexes.append(rel)
        if admin == gitdir:
            _git(root, "fsck", "--full", "--no-dangling", format_warnings=getattr(entries, "project_warnings", None))
        index = _git(root, "ls-files", "--stage", "-z").split(b"\0")
        indexed = {}
        lfs += _lfs(root, gitdir, index, checked, indexed)
        status = _git(root, "status", "--porcelain=v2", "--branch", "-z",
                      "--untracked-files=all", "--ignore-submodules=all")
        status = lfs_status(status, indexed, entries, i, root.relative_to(roots[i]))
        paths = {v["path"].casefold() for v in omitted if v["worktree"] == i}
        if paths:
            status = _project_status(index, status, root.relative_to(roots[i]), paths)
        states.append(dict(status=_digest(status), index=_digest(b"\0".join(index)),
                           untracked=sum(x.startswith(b"? ") for x in status.split(b"\0"))))
        for row in index:
            if not row.startswith(b"160000 "):
                continue
            meta, name = row.split(b"\t", 1)
            _require(meta.endswith(b" 0"), "conflicting submodule index; resolve the Git conflict first")
            path = Path(name.decode())
            _require(path.parts and not path.anchor and ".." not in path.parts and
                     all(part.casefold() != ".git" for part in path.parts), "invalid submodule path")
            sub = root / path
            key = i, (sub / ".git").relative_to(roots[i]).as_posix()
            if key not in nested:
                # A normal clone/worktree has an absent or empty module checkout.
                # Never initialize it or contact the remote during migration.
                _require(not os.path.lexists(sub / ".git") and
                         (not os.path.lexists(sub) or entries.get((i, sub.relative_to(roots[i]).as_posix())) is None),
                         "unexpected submodule checkout; check for local work or conflicting paths")
                uninitialized += 1
                continue
            nested.remove(key)
            module = _pointer(sub / ".git", "gitdir: ")
            _require(module.is_relative_to(admin / "modules") and
                     not (module / "commondir").exists() and not (module / "worktrees").exists(),
                     "nonlocal submodule")
            submodules += 1
            inspect(i, sub, module, module)

    for n, root in enumerate(views):
        inspect(_physical(roots, root), root, roots[0] / links[n] if n else common, common)
    _require(not nested, "unregistered nested repository")
    excluded = markers | {(0, a + "/gitdir") for a in links.values()}
    projected = _projected_entries(config, entries)
    return dict(digest=_hash(projected, excluded), worktrees=len(views), refs=len(refs.splitlines()),
                refDigest=_digest(refs), stashes=len(stash.splitlines()), stashDigest=_digest(stash),
                lfs=lfs, submodules=submodules, states=states, fsck=True,
                **({"uninitializedSubmodules": uninitialized} if uninitialized else {})), links


def _preflight(src, dst, alternate=None, venv_policy="reject", exclusions=()):
    warnings = []
    for target in dst:
        _directory(target.parent, project_warnings=warnings)
        _require(not os.path.lexists(target), "target already exists. Inspect the journal and use project rollback for an interrupted copy, or choose an empty destination")
    # Establish the main checkout and its complete ownership boundary before
    # reading or hashing project data.
    _, links = _tree_views(src, project_warnings=warnings)
    _require(not links or alternate is None, "gitAlternate requires a single checkout")
    try:
        for item in ("objects", "refs"):
            _ordinary(src[0] / ".git" / item, directory=True)
        for admin in (".git", *links.values()):
            head = _pointer_text(src[0] / admin / "HEAD")
            _require(re.fullmatch(r"ref: +refs/[^\x00-\x20]+|[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", head),
                     "invalid Git HEAD; select an actual local checkout")
    except FileNotFoundError:
        raise ValueError("incomplete Git metadata; select the root of a local Git checkout") from None
    omitted = [] if venv_policy == "regenerate" else None
    entries = _scan(src, allow_links=True, project_warnings=warnings, allow_alternate=alternate is not None, omitted=omitted, exclusions=exclusions)
    if alternate is not None:
        from git_modes import snapshot
        store = snapshot(src[0], alternate)
    need, free = {}, {}
    for i, target in enumerate(dst):
        dev = target.parent.stat().st_dev
        free[dev] = shutil.disk_usage(target.parent).free
        need[dev] = need.get(dev, 0) + 4096 + sum(
            4096 + (v[0] if v else 0) for (tree, _), v in entries.items() if tree == i)
    if alternate is not None:
        # A self-contained pack can also include local objects reachable from these refs.
        need[dst[0].parent.stat().st_dev] += store["bytes"] + sum(
            v[0] for (_, path), v in entries.items() if v and path.startswith(".git/objects/"))
    config = _projection(src, entries, dst)
    need[dst[0].parent.stat().st_dev] += sum(4096 + len(data) for data in config.changed.values())
    _require(all(free[d] >= n for d, n in need.items()), "insufficient destination capacity")
    with config.isolated():
        state, links = _inspect(src, entries, config, None, omitted or ())
    summary = dict(ok=True, gitConfig=config.summary, files=sum(v is not None for v in entries.values()),
                   bytes=sum(v[0] for v in entries.values() if v),
                   freeBytes=sum(free.values()), **state)
    if alternate is not None:
        summary["alternate"] = store
    if os.name == "posix":
        count = sum(bool(mode & stat.S_ISGID) for mode in entries.modes.values())
        if count:
            warnings.append(f"Copy will omit setgid on {count} directories. Source permissions remain unchanged.")
    if warnings:
        summary["warnings"] = warnings
    summary["directoryDigest"] = _directories(entries)
    if omitted is not None:
        summary["venvRegeneration"] = sorted(omitted, key=lambda v: (v["worktree"], v["path"]))
    return entries, links, summary


def _registrations(roots):
    """Bind branch identities to plan order, never to the old absolute worktree paths."""
    root = roots[0]
    branches = dict(row.split(b"\0", 1) for row in _git_readback(
        root, "for-each-ref", "--format=%(refname)%00%(objectname)", "refs/heads").splitlines())
    registered = {}
    for record in _git_readback(root, "worktree", "list", "--porcelain", "-z").split(b"\0\0"):
        if not record:
            continue
        fields = dict(line.partition(b" ")[::2] for line in record.split(b"\0") if line)
        path = Path(fields[b"worktree"].decode())
        head, branch = fields[b"HEAD"], fields.get(b"branch")
        unborn = not head.strip(b"0")
        _require(path not in registered and (branch is not None) != (b"detached" in fields),
              "ambiguous worktree HEAD")
        if branch is not None:
            _require(branch.startswith(b"refs/heads/") and
                  (branch not in branches if unborn else branches.get(branch) == head),
                  "worktree branch and HEAD disagree")
        registered[path] = dict(head=head.decode("ascii"), detached=branch is None,
                                branchSha256=_digest(branch) if branch else None, unborn=unborn)
    _require(set(registered) == set(roots), "changed worktree registration")
    return [registered[p] for p in roots]


def inventory(plan):
    """Perform read-only source, ownership, Git and space checks."""
    src, dst, _, _ = _plan(plan, "inventory")
    import git_stages
    entries, _, summary = _preflight(src, dst, plan.get("gitAlternate"), plan.get("venvPolicy"), _exclusions(plan))
    with _projection(src, entries).isolated():
        return _details(src, summary, git_stages)


def _details(src, summary, git_stages):
    src, _ = _tree_views(src, project_warnings=[])
    items = _registrations(src)
    primary = items[0]
    for root, item in zip(src, items, strict=True):
        item["indexStages"] = git_stages.summarize(_git_readback(root, "ls-files", "--stage", "-z"))
        if not primary["unborn"] and not item["unborn"]:
            behind, ahead = map(int, _git_readback(src[0], "rev-list", "--left-right", "--count",
                                         primary["head"] + "..." + item["head"]).split())
            item.update(aheadOfMain=ahead, behindMain=behind)
    summary["worktreeDetails"] = items
    return summary


def _private_copy(path, flags):
    return secure_io.private_opener(path, flags)


def _copy(src, dst, entries, links):
    config = _projection(src, entries, dst)
    expected = _projected_entries(config, entries)
    for (i, rel), info in entries.items():
        old, new = src[i] / rel, dst[i] / copied_path(rel, entries)
        if i == 0 and rel in config.changed:
            new = dst[0] / config.backups[rel]
        if info is None:
            new.mkdir(mode=0o700)
            if os.name == "posix" and new.lstat().st_mode & stat.S_ISGID:
                new.chmod(0o700)
        elif info[1] == "symlink":
            _require(os.readlink(old) == info[2], "source symbolic link changed")
            os.symlink(info[2], new)
        else:
            initial = entries.objects[i, rel]
            # Keep O_EXCL and request private permissions at creation.
            # Only the completed copy receives the verified source mode.
            with secure_io.reader(old, initial, data=True) as reader, open(new, "xb", opener=_private_copy) as writer:
                if (i, rel) in config.links_to_write:
                    writer.write(config.links_to_write[i, rel])
                else:
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
            if i != 0 or rel not in config.private:
                os.chmod(new, info[1])
                os.utime(new, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    config.write(dst[0])
    if os.name == "posix":
        for (i, rel), mode in reversed(entries.modes.items()):
            if rel:
                location = dst[i] / copied_path(rel, entries)
                _ordinary(location, directory=True)
                os.chmod(location, mode & 0o1777)
                _require(stat.S_IMODE(location.stat().st_mode) == (mode & ~stat.S_ISGID),
                         "special directory permissions require manual review")
    _require(_scan(dst, allow_links=True) == expected, "copy verification failed")
    _require(_links(dst) == links, "worktree registration changed during copy")


def _identity(path, *, project_warnings=None):
    _directory(path, project_warnings=project_warnings)
    st = path.stat()
    return [st.st_dev, st.st_ino]


def _private_journal(journal):
    secure_io.private_directory(journal)


@contextmanager
def _lock(journal, *, coordinator=False):
    _private_journal(journal)
    with secure_io.journal_lock(journal, coordinator):
        yield


def _save(file, record):
    previous = secure_io.private_file(file, journal=True) if os.path.lexists(file) else None
    tmp = file.with_name("git-" + uuid.uuid4().hex + ".tmp")
    with open(tmp, "xb", opener=_private_copy) as stream:
        stream.write(_json(record))
        stream.flush()
        os.fsync(stream.fileno())
        written = os.fstat(stream.fileno())
    _require(os.path.samestat(written, secure_io.private_file(tmp)), "temporary receipt changed")
    if previous is not None:
        _require(os.path.samestat(previous, secure_io.private_file(file, journal=True)), "receipt changed")
    else:
        _require(not os.path.lexists(file), "unexpected receipt")
    tmp.replace(file)


def _load(file, token):
    if not os.path.lexists(file):
        return None
    record = secure_io.read_json(file, maximum=256 << 20, journal=True)
    _require(record["plan"] == token, "different plan or coordinator")
    return record


def _isolate(dst, file, record):
    # Rename within the same parent. Never remove originals or partial copies.
    pending = record.get("pendingRoot")
    if pending:
        slot = len(record["created"])
        _require(slot < len(dst), "invalid pending root")
        root = dst[slot]
        temp = root.with_name(".hub-copy-" + record["attempt"] + "-" + str(slot))
        if os.path.lexists(root) and not os.path.lexists(temp):
            _require(_identity(root) == pending, "unrelated target after interruption, keep both copies")
            record["created"].append(pending)
        else:
            _require(os.path.lexists(temp) and _identity(temp) == pending,
                     "unknown staging directory, preserve for manual review")
        del record["pendingRoot"]
    if record.get("phase") == "isolating" and "destination" in record:
        # A previous rollback may have moved only some verified trees. Check
        # their actual locations in plan order, before another rename. Running
        # git here would follow worktree pointers to the old locations.
        locations = []
        _require(len(record["created"]) == len(dst), "incomplete destination identities")
        for root, identity in zip(dst, record["created"]):
            saved = root.with_name(root.name + ".aborted-" + record["attempt"])
            _require(os.path.lexists(root) != os.path.lexists(saved),
                     "ambiguous rollback location, manual review required")
            location = root if os.path.lexists(root) else saved
            _require(_identity(location) == identity, "target identity changed, manual review required")
            locations.append(location)
        remaining = _scan(locations, allow_links=True)
        _require(_hash(remaining) == record["destination"] and
                 ("directoryDigest" not in record or _directories(remaining) == record["directoryDigest"]),
                 "destination content changed during rollback; preserve local work before retrying")
    record["phase"] = "isolating"
    _save(file, record)
    for root, identity in zip(dst, record["created"]):
        quarantine = root.with_name(root.name + ".aborted-" + record["attempt"])
        if not os.path.lexists(root) and os.path.lexists(quarantine):
            _require(_identity(quarantine) == identity, "unexpected quarantine identity")
            continue
        _require(_identity(root) == identity and not os.path.lexists(quarantine),
                 "target identity changed, manual review required")
        from hub_install import _move
        _move(root,quarantine)
    record["phase"] = "isolated"
    _save(file, record)


def _check_sources(plan, src, record):
    alternate = plan.get("gitAlternate")
    omitted = [] if plan.get("venvPolicy") == "regenerate" else None
    scanned = _scan(src, allow_links=True, project_warnings=[], allow_alternate=alternate is not None,
                    omitted=omitted, exclusions=_exclusions(plan))
    _require([_identity(p, project_warnings=[]) for p in src] == record["origins"] and
             _hash(scanned) == record["sourceDigest"] and
             ("sourceModes" not in record or record["sourceModes"] == _directories(scanned)) and
             (omitted is None or sorted(omitted, key=lambda v: (v["worktree"], v["path"]))
              == record["summary"]["venvRegeneration"]),
             "source changed since transfer")
    if alternate is not None:
        from git_modes import snapshot
        _require(snapshot(src[0], alternate) == record["summary"]["alternate"],
                 "alternate changed since transfer")


def verify_origins(plan):
    """The original must still be the same checkout before either live switch."""
    src, _, journal, token = _plan(plan, "verify_origins")
    record = _load(journal / "git-transfer.json", token)
    _require(record and record["phase"] == "verified", "no completed transfer")
    _check_sources(plan, src, record)


def _matches_lfs_modes(entries, record, base):
    if not record["summary"].get("lfs") or not _regenerated_hooks(entries, base):
        return False
    saved = {k: entries.modes.pop(k) for k in _regenerated_hooks(entries, base) if k in entries.modes}
    try:
        return _directories(entries) == record["directoryDigest"]
    finally:
        entries.modes.update(saved)


def verify(plan, *, _rollback_record=None):
    """Re-establish destination integrity using only the journal and new roots."""
    _, dst, journal, token = _plan(plan, "verify")
    file = journal / "git-transfer.json"
    record = _load(file, token)
    _require(record and record["phase"] == "verified", "no completed transfer")
    _require([_identity(d) for d in dst] == record["created"], "different destination")
    entries = _scan(dst, allow_links=True)
    git_config.verify_private(entries, dst[0])
    if "directoryDigest" in record:
        _require(_directories(entries) == record["directoryDigest"] or
                 _matches_lfs_modes(entries, record, dst[0]), "destination content changed (directory permissions changed)")
    raw = _hash(entries)
    refreshed = raw != record["destination"]
    if refreshed:
        _require(record.get("indexes") and
                 _recovery_digest(dst, entries, record["indexes"], lfs=record["summary"].get("lfs"))
                 == record.get("recoveryDigest"),
                 "destination content changed; back up new work separately before retrying")
        if record["summary"].get("lfs"):
            for key in _regenerated_hooks(entries, dst[0]):
                entries.pop(key, None)
    current, _ = _state(dst, entries)
    _require(all(record["summary"][k] == v for k, v in current.items()
                 if k != "digest" or not refreshed), "Git verification failed")
    if _rollback_record is not None:
        _require(_rollback_record == record, "receipt changed during verification")
        # A partial rename cannot run Git again. Pin exact bytes for resume.
        _rollback_record["destination"] = raw
        _rollback_record["directoryDigest"] = _directories(entries)
    return dict(record["summary"], verified=True, reused=True, receipt=str(file))


def rollback(plan):
    """Quarantine unchanged copies only. Call before restarting any writers."""
    _, dst, journal, token = _plan(plan, "rollback")
    file = journal / "git-transfer.json"
    with _lock(journal):
        record = _load(file, token)
        _require(record is not None, "no transfer")
        if record["phase"] == "verified":
            verify(plan, _rollback_record=record)
        if record["phase"] != "isolated":
            _isolate(dst, file, record)
        return {"ok": True, "isolated": len(record["created"]), "receipt": str(file)}


def transfer(plan):
    """Create exclusive targets, preserve every source byte and prove Git parity."""
    src, dst, journal, token = _plan(plan, "transfer")
    file = journal / "git-transfer.json"
    with _lock(journal):
        record = _load(file, token)
        if record and record["phase"] == "verified":
            result = verify(plan)
            if any(os.path.lexists(p) for p in src):
                _require(all(os.path.lexists(p) for p in src), "source changed since transfer")
                _check_sources(plan, src, record)
            return result
        if record and record["phase"] in ("copying", "isolating"):
            _isolate(dst, file, record)
        alternate = plan.get("gitAlternate")
        entries, links, summary = _preflight(src, dst, alternate, plan.get("venvPolicy"), _exclusions(plan))
        record = dict(plan=token, attempt=uuid.uuid4().hex, phase="copying", created=[],
                      origins=[_identity(p, project_warnings=[]) for p in src], sourceDigest=_hash(entries), sourceModes=_directories(entries))
        _save(file, record)
        try:
            for root in dst:
                from hub_install import _move
                temp = root.with_name(".hub-copy-" + record["attempt"] + "-" + str(len(record["created"])))
                temp.mkdir(mode=0o700)
                if os.name == "posix" and temp.lstat().st_mode & stat.S_ISGID:
                    temp.chmod(0o700)
                secure_io.private_directory(temp, fresh=True)
                record["pendingRoot"] = _identity(temp)
                _save(file, record)
                _move(temp, root)
                _require(_identity(root) == record["pendingRoot"], "destination replaced")
                record["created"].append(record.pop("pendingRoot"))
                _save(file, record)
            if alternate is not None:
                from git_modes import POINTER, materialize, snapshot
                import copy
                local = copy.copy(entries)
                del local[0, POINTER]
                _copy(src, dst, local, links)
                _require(snapshot(src[0], alternate) == summary["alternate"], "alternate changed")
                config = _projection(src, entries)
                with config.isolated():
                    copied = materialize(src[0], dst[0], config.destination(destination_entries(local)))
                summary.update(sourceDigest=summary["digest"], digest=_hash(copied),
                               files=sum(v is not None for v in copied.values()),
                               bytes=sum(v[0] for v in copied.values() if v))
            else:
                _copy(src, dst, entries, links)
                copied = _scan(dst, allow_links=True)
            indexes = []
            state, repaired = _state(dst, copied, indexes=indexes)
            _require(links == repaired and all(summary[k] == v for k, v in state.items()),
                     "destination Git or file state differs")
            _check_sources(plan, src, dict(record, summary=summary))
            record.update(phase="verified", summary=summary, destination=_hash(copied), directoryDigest=_directories(copied),
                          indexes=indexes, recoveryDigest=_recovery_digest(dst, copied, indexes))
            _save(file, record)
        except BaseException:
            _isolate(dst, file, record)
            raise
        return dict(summary, verified=True, reused=False, receipt=str(file))

def read_bound(path, pin, maximum):
    _directory(path.parent)
    raw = secure_io.read_bytes(path, maximum)
    _require(raw and hashlib.sha256(raw).hexdigest() == pin, "digest")
    return raw
