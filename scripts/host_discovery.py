"""Read-only local dependency inventory. Findings are never execution approvals."""
from collections import Counter
import hashlib
import importlib.machinery
import importlib.metadata
from itertools import islice
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import struct
import sys

TOOLS = {
    "codex": "Codex CLI", "claude": "Claude Code", "git": "Git worktrees and bundles",
    "node": "JavaScript adapters", "sqlite3": "SQLite shell adapters", "rg": "literal search",
    "pwsh": "PowerShell adapters", "restic": "Restic repositories", "kopia": "Kopia repositories",
    "chezmoi": "configuration review", "gemini": "Gemini CLI", "agy": "Antigravity CLI",
}
WINDOWS = os.name == "nt"


# User locations, relative to the current account. Never derive write paths from
# executable candidates, a plan-supplied profile, or a CLI wrapper.
SKILL_LOCATIONS = {"codex": ".agents/skills", "codex-legacy": ".codex/skills",
                   "claude-code": ".claude/skills"}


def skill_roots(client):
    """Return the chosen default and any competing default for that client."""
    if type(client) is not str or client not in SKILL_LOCATIONS:
        raise ValueError("choose a supported user skill location")
    home = Path.home()
    if home == home.parent or not _absolute(str(home)) or _local(home, folder=True) != home:
        raise ValueError("a direct local user home is required")
    key, default = (("CLAUDE_CONFIG_DIR", ".claude") if client == "claude-code"
                    else ("CODEX_HOME", ".codex"))
    if os.environ.get(key) and Path(os.environ[key]) != home / default:
        raise ValueError("custom client profile configured; automatic user installation unavailable")
    other = {"codex": "codex-legacy", "codex-legacy": "codex"}.get(client)
    return home / SKILL_LOCATIONS[client], (home / SKILL_LOCATIONS[other] if other else None)


def _absolute(value, *, windows=WINDOWS):
    """No implicit current directory, shell expansion, network or device namespace."""
    if not value or len(value) > 4096 or any(ord(c) < 32 for c in value) or '"' in value:
        return False
    if not windows:
        return value.startswith("/") and not value.startswith("//") and ".." not in value.split("/")
    path = PureWindowsPath(value)
    return (path.is_absolute() and bool(re.fullmatch(r"[a-zA-Z]:", path.drive))
            and all(part != ".." and not part.endswith((".", " "))
                    and not set(part).intersection(':*?<>|')
                    and not re.fullmatch(r"(?:con|nul|aux|prn|com[0-9]|lpt[0-9])(?:\..*)?", part, re.I)
                    for part in path.parts[1:]))


def _local(path, *, folder=False):
    """Inspect one component at a time; refuse Windows reparse points before traversal."""
    if not _absolute(str(path)):
        return None
    if WINDOWS:
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6):
            return None
    try:
        # On Unix /bin and packaged commands are commonly symlinks. No target is executed.
        if not WINDOWS:
            path = path.resolve(strict=True)
        if WINDOWS:
            for directory in reversed(path.parents):
                if getattr(directory.lstat(), "st_file_attributes", 0) & 0x400:
                    return None
        info = path.lstat()
        if getattr(info, "st_file_attributes", 0) & 0x400:
            return None
        if folder:
            return path if stat.S_ISDIR(info.st_mode) else None
        if stat.S_ISREG(info.st_mode) and info.st_size and (WINDOWS or os.access(path, os.X_OK)):
            return path
    except (OSError, ValueError, RuntimeError, OverflowError):
        pass
    return None


def _version(path):
    """Read numeric PE resource data without loading a candidate as a library."""
    if not WINDOWS or path.suffix.lower() != ".exe":
        return None
    import ctypes as c
    try:
        api = c.WinDLL("version.dll", winmode=0x800)  # System32 only
        name = str(path)
        size = api.GetFileVersionInfoSizeExW(2, name, None)
        if not 0 < size <= 1048576:
            return None
        data = c.create_string_buffer(size)
        block, length = c.c_void_p(), c.c_uint()
        if (api.GetFileVersionInfoExW(2, name, 0, size, data)
                and api.VerQueryValueW(data, "\\", c.byref(block), c.byref(length))
                and length.value >= 16
                and c.addressof(data) <= block.value <= c.addressof(data) + size - 16):
            signature, _, major, minor = struct.unpack("<4I", c.string_at(block, 16))
            if signature == 0xFEEF04BD:
                return ".".join(map(str, (major >> 16, major & 65535, minor >> 16, minor & 65535)))
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None


def _roots(extra_dirs, skipped):
    for source, values in (("explicit", extra_dirs), ("path", os.environ.get("PATH", "").split(os.pathsep))):
        for index, value in enumerate(values):
            if index >= 256:
                skipped["truncated"] += 1
                break
            value = os.fspath(value)
            if not isinstance(value, str):
                skipped["unsafe"] += 1
                continue
            if WINDOWS and value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            if not _absolute(value):
                skipped["unsafe"] += 1
                continue
            yield source, Path(value), TOOLS
    home = os.environ.get("USERPROFILE" if WINDOWS else "HOME", "")
    if _absolute(home):
        yield "local-bin", Path(home) / ".local/bin", TOOLS
    if not WINDOWS:
        for folder in ("/usr/local/bin", "/usr/bin", "/opt/homebrew/bin"):
            yield "system", Path(folder), TOOLS
        return
    local = os.environ.get("LOCALAPPDATA", "")
    if _absolute(local):
        local = Path(local)
        yield "winget-link", local / "Microsoft/WinGet/Links", TOOLS
        yield "local-git", local / "Programs/Git/cmd", ("git",)
        for directory, prefix, name in ((local / "OpenAI/Codex/bin", "", "codex"),
                                        (local / "Microsoft/WinGet/Packages", "sqlite.sqlite_", "sqlite3")):
            if _local(directory, folder=True):
                try:
                    for entry in islice(directory.iterdir(), 256):
                        if entry.name.lower().startswith(prefix):
                            yield "package", entry, (name,)
                except OSError:
                    skipped["inaccessible"] += 1
    program = os.environ.get("ProgramFiles", "")
    if _absolute(program):
        yield "system-git", Path(program) / "Git/cmd", ("git",)
        yield "system-node", Path(program) / "nodejs", ("node",)
    roaming = os.environ.get("APPDATA", "")
    if _absolute(roaming):
        yield "npm", Path(roaming) / "npm", ("claude", "codex", "gemini")


def _candidate(path, source, pin):
    version = _version(path)
    shim = WINDOWS and path.suffix.lower() != ".exe"
    stage = "wrapper" if shim else "present"
    if pin and not shim:
        try:
            if path.stat().st_size > 512 * 1024**2:
                stage = "oversize"
            else:
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                stage = "verified" if digest == pin else "changed"
        except OSError:
            stage = "inaccessible"
    compatibility = {"verified": "exact-pin", "changed": "pin-mismatch",
                     "wrapper": "requires-native-path"}.get(stage, "unverified")
    return dict(path=str(path), source=source, stage=stage, compatibility=compatibility, version=version,
                versionSource="file-resource" if version else None)


def _modules():
    modules = {}
    for name, package in (("cryptography", "cryptography"), ("PIL", "Pillow")):
        try:
            present = importlib.machinery.PathFinder.find_spec(name) is not None
            try:
                version = importlib.metadata.version(package) if present else None
                if not isinstance(version, str) or not re.fullmatch(r"[0-9][A-Za-z0-9.+_-]{0,62}", version):
                    version = None
            except importlib.metadata.PackageNotFoundError:
                version = None
            modules[name] = dict(stage="present" if present else "missing", package=package, version=version)
        except (OSError, ValueError, ImportError):
            modules[name] = dict(stage="unreadable", package=package, version=None)
    return modules


def selected_tools(names, *, pins=None, extra_dirs=()):
    """Optional SHA-256 bindings come from the trusted installer, never a request or PATH."""
    names = tuple(names)
    if not names or not set(names) <= TOOLS.keys():
        raise ValueError("unknown tool")
    if isinstance(extra_dirs, (str, bytes, os.PathLike)):
        raise ValueError("expected a sequence of local directories")
    pins = {} if pins is None else pins
    if not isinstance(pins, dict) or any(not isinstance(p, str) or not re.fullmatch("[0-9a-f]{64}", p)
                                         for p in pins.values()):
        raise ValueError("invalid tool binding")
    skipped, seen = Counter(), set()
    tools = {name: dict(candidates=[]) for name in names}
    for source, directory, available in _roots(extra_dirs, skipped):
        if not tools.keys() & set(available):
            continue
        root = _local(directory, folder=True)
        if root is None:
            skipped["unavailable"] += 1
            continue
        for name in names:
            if name not in available:
                continue
            if (root, name) in seen and source != "winget-link":
                continue
            seen.add((root, name))
            for suffix in ((".exe", ".cmd", ".bat") if WINDOWS else ("",)):
                entry = root / (name + suffix)
                path = _local(entry)
                if not path and WINDOWS and source == "winget-link" and name in pins:
                    # Only inspect the final WinGet link, never an app-execution alias.
                    try:
                        link = os.readlink(entry).removeprefix("\\\\?\\")
                        if _absolute(link) and Path(link).name.casefold() == name + suffix:
                            path = _local(Path(link))
                    except OSError:
                        pass
                if not path:
                    continue
                choices = tools[name]["candidates"]
                if any(c["path"] == str(path) for c in choices):
                    continue
                if len(choices) >= 8:
                    skipped["truncated"] += 1
                    continue
                choices.append(_candidate(path, source, pins.get(name)))
    diagnostics = []
    for name, tool in tools.items():
        rows = tool["candidates"]
        stages = {r["stage"] for r in rows}
        stage = next((s for s in ("verified", "present", "changed", "wrapper", "oversize", "inaccessible")
                      if s in stages), "missing")
        tool.update(stage=stage, multiple=len(rows) > 1, use=TOOLS[name])
        if stage not in ("verified", "present"):
            diagnostics.append(dict(component=name, reason=stage, affects=TOOLS[name],
                                    action="Supply a trusted local executable and verify its version and digest."))
        if len(rows) > 1:
            diagnostics.append(dict(component=name, reason="multiple", action="Select an explicit verified path."))
    return tools, skipped, diagnostics


def detect(*, pins=None, extra_dirs=()):
    tools, skipped, diagnostics = selected_tools(TOOLS, pins=pins, extra_dirs=extra_dirs)
    modules = _modules()
    for name, use in (("cryptography", "encrypted exchange"), ("PIL", "media decoding")):
        if modules[name]["stage"] != "present":
            diagnostics.append(dict(component=name, reason=modules[name]["stage"], affects=use,
                                    action="Provide " + modules[name]["package"] + " for the selected interpreter."))
    compatible = sys.version_info >= (3, 12)
    if not compatible:
        diagnostics.append(dict(component="python", reason="version", action="Use Python 3.12 or newer."))
    try:
        import sqlite3
        sqlite = dict(stage="available", version=sqlite3.sqlite_version, threadsafety=sqlite3.threadsafety)
    except (ImportError, OSError):
        sqlite = dict(stage="missing")
        diagnostics.append(dict(component="sqlite", reason="missing", action="Use a Python build with SQLite."))
    system = dict(platform=sys.platform, bits=struct.calcsize("P") * 8)
    if WINDOWS:
        import sysconfig
        system.update(architecture=sysconfig.get_platform(),
                      version=".".join(map(str, sys.getwindowsversion()[:3])))
    else:
        system.update(architecture=os.uname().machine, version=os.uname().release)
    return dict(system=system,
                python=dict(version=sys.version.split()[0], executable=sys.executable,
                            compatible=compatible, isolated=bool(sys.flags.isolated)),
                sqlite=sqlite, modules=modules, tools=tools, path=dict(skipped=dict(skipped)),
                diagnostics=diagnostics, writes=False, executed=False)
