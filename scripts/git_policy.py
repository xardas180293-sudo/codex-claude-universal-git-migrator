"""Read scalar checkout settings without importing executable Git configuration."""

import os
import subprocess
import re

SUFFIX = ".megahub-inactive"


def original_leaf(name):
    return re.sub(r"(?i)\.megahub-inactive(?:\.[0-9]+)?$", "", name)


def backup_path(rel, entries):
    # The unnumbered RC5 path always denotes generation zero. Never rename
    # or overwrite any previous copy, including identical bytes.
    candidate = rel + SUFFIX
    n = 0
    while (0, candidate) in entries:
        n += 1
        candidate = f"{rel}{SUFFIX}.{n}"
    return candidate



def checkout_options(exe, root, env):
    # GIT_DIR points to the projected repository during source inspection.
    # This read-only builtin is separate from all repository operations.
    settings = env.copy()
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM"):
        settings.pop(name, None)
        if name in os.environ:
            settings[name] = os.environ[name]
    result = subprocess.run(
        [exe, "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
         "config", "--no-includes", "--null", "--get-regexp", r"^core\.(autocrlf|eol)$"],
        cwd=root, env=settings, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    if result.returncode == 1 and not result.stdout:
        return []
    if result.returncode or len(result.stdout) > 65536:
        raise ValueError("cannot read checkout settings safely")
    opts = {}
    for pair in result.stdout.rstrip(b"\0").split(b"\0"):
        key, sep, value = pair.lower().partition(b"\n")
        if key == b"core.autocrlf":
            if not sep or value in {b"1", b"yes", b"on"}:
                value = b"true"
            elif value in {b"", b"0", b"no", b"off"}:
                value = b"false"
            if value not in {b"true", b"false", b"input"}:
                raise ValueError("unsupported core.autocrlf; check your Git settings and use true, false or input")
        elif key != b"core.eol" or value not in {b"lf", b"crlf", b"native"}:
            raise ValueError("unsupported checkout setting")
        opts[key] = value
    return [arg for key, value in opts.items() for arg in ("-c", (key + b"=" + value).decode("ascii"))]


def copied_path(rel, entries):
    """Redirect admin hooks before creating any files, never worktree data or refs."""
    if not rel.lower().startswith(".git/"):
        return rel
    parts = rel.split("/")
    for i, part in enumerate(parts):
        if part.lower() != "hooks":
            continue
        parent = "/".join(parts[:i])
        if i == 1 or (parent.lower().startswith((".git/modules/", ".git/worktrees/")) and
                      ((0, parent + "/HEAD") in entries or (0, parent + "/config") in entries)):
            return backup_path(parent + "/hooks", entries) + rel[len(parent) + 1 + len(part):]
    return rel


def destination_entries(entries):
    transformed = {(i, copied_path(path, entries)): value for (i, path), value in entries.items()}
    if len(transformed) != len(entries):
        raise ValueError("Git hook quarantine collision")
    return transformed
