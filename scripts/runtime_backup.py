"""Deterministic, allowlisted converter backup. Never run package installers or client code."""
import hashlib
import io
import os
from pathlib import Path
import stat
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import formats
import providers
import portable_layout as layout
import transfer
import bounded_zip
from native import clean, require


ROOT = layout.RUNTIME
DIST = "session-migrate/session_migrate-0.13.0.dist-info/"
PYROOT = "session-migrate/session_migrate/"
PYTHON = frozenset(PYROOT + name + ".py" for name in """
    __init__ __main__ catalog cli conversion discovery errors inspection jsonl model
    formats/__init__ formats/antigravity formats/claude formats/codex formats/common
    formats/copilot formats/cursor formats/devin formats/grok formats/hermes formats/kilo
    formats/kimi formats/mastracode formats/muse formats/omp formats/opencode
    formats/opencode_v2 formats/openhands formats/pi formats/qwen formats/vibe
""".split())
PINS = {
    **providers.FILES["txcript"],
    **providers.FILES["threadpass"],
    "node_modules/txcript/LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    "pass-the-thread/LICENSE": "50beaa8902957142ed4b5891d51a1b951243fd74595f9d83624f4b3dbbb5363c",
    "pass-the-thread/NOTICE": "c369f65e227e53f95f5f4928a02fed198e2b47461c22b7a4129bff56506e4faa",
    DIST + "licenses/LICENSE": "f44a6129dfbf3f2bf68e333d33489361a2113ebe2804e5852eb39adcf58bd35b",
    DIST + "METADATA": "0e57e2176262238b4877e37fcbb6de5c6063b360ed8bf859a5015cfad8f1919e",
    DIST + "WHEEL": "da266b2640c891e0e1d24f528a428ca85b913feb9aea66f822bd40b04478044c",
    DIST + "entry_points.txt": "20fd4150e5edb0489c7873978349fb0a1d197ed3ff1cdf7412b63a4363672301",
}
NAMES = sorted(PYTHON | PINS.keys())
MAX_BYTES = 4 * 1024 * 1024  # This exact release, including all uncompressed files.


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _verify(files):
    require(sorted(files) == NAMES, "unexpected runtime inventory")
    for name, pin in PINS.items():
        require(_sha(files[name]) == pin, "runtime file changed: " + name)
    modules = {name.removeprefix("session-migrate/"): _sha(files[name]) for name in PYTHON}
    require(formats._digest(modules) == formats.PACKAGE, "session-migrate module drift")
    return files


def _snapshot(root):
    # Determine the allowed names before looking at the source. Never walk the installation.
    require(root.is_dir(), "converter suite unavailable: configure MEGAHUB_RUNTIME")
    remaining = MAX_BYTES
    result = {}
    for folder in {Path(root, name).parent for name in NAMES}:
        transfer._directory(folder)
    for name in NAMES:
        path = root / name
        transfer._ordinary(path)
        with path.open("rb") as stream:
            data = stream.read(remaining + 1)
        remaining -= len(data)
        require(remaining >= 0, "oversize runtime")
        result[name] = data
    return _verify(result)


def _build(files):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", allowZip64=False) as out:
        for name in NAMES:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            out.writestr(info, files[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return archive.getvalue()


def _checked(path, pin):
    layout.separate(path)
    path = clean(path)
    transfer._directory(path.parent)
    transfer._ordinary(path)
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES and _sha(raw) == pin, "runtime archive hash mismatch")
    with bounded_zip.open_zip(raw, MAX_BYTES, len(NAMES)) as archive:
        require(archive.namelist() == NAMES and not archive.comment, "unexpected ZIP inventory")
        require(sum(f.file_size for f in archive.infolist()) <= MAX_BYTES, "oversize runtime ZIP")
        files = {}
        for item in archive.infolist():
            require(not item.extra and not item.comment and item.flag_bits == 0
                    and item.compress_type == zipfile.ZIP_DEFLATED and
                    item.external_attr == (stat.S_IFREG | 0o600) << 16, "unsafe ZIP entry")
            files[item.filename] = bounded_zip.member(raw, archive, item)
    return _verify(files), raw


def _write(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _summary(files, raw, writes):
    return dict(files=len(files), bytes=sum(map(len, files.values())), zipBytes=len(raw),
                sha256=_sha(raw), writes=writes, activated=False)


def pack(output):
    """Create exactly one new archive and re-read all pinned assets from disk."""
    output = Path(output)
    layout.separate(output)
    transfer._directory(output.parent)
    require(output.is_absolute() and ".." not in output.parts and output.suffix == ".zip"
            and not output.is_relative_to(ROOT) and not os.path.lexists(output), "new archive required")
    files = _snapshot(ROOT)
    data = _build(files)
    _write(output, data)
    verified, raw = _checked(output, _sha(data))
    return _summary(verified, raw, True)


def restore(archive, pin, target):
    """Require a new directory. No activation, replacement, installers or archive-controlled paths."""
    target = Path(target)
    layout.separate(target)
    transfer._directory(target.parent)
    require(target.is_absolute() and ".." not in target.parts and not os.path.lexists(target)
            and not target.is_relative_to(ROOT), "new isolated runtime directory required")
    files, raw = _checked(archive, pin)
    target.mkdir(mode=0o700)
    for name in NAMES:
        path = target / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        transfer._directory(path.parent)
        _write(path, files[name])
    require(formats._tree(target) == {name: _sha(data) for name, data in files.items()},
            "runtime readback differs")
    result = _summary(files, raw, True)
    result["runtime"] = str(target)
    return result


def run(plan, action):
    """Use only the coordinator's journal for output. Confirmation and locking are centralized."""
    config = plan["runtimeBackup"]
    require(type(config) is dict and set(config) in (set(), {"archive", "sha256"}),
            "use an empty backup configuration or the archive and sha256 pair")
    journal = transfer._path(plan["journal"])
    transfer._directory(journal)
    require(not journal.is_relative_to(ROOT) and not any(
        journal.is_relative_to(Path.home() / name) for name in (".codex", ".claude")),
        "use a dedicated private runtime journal")
    if config:
        archive = clean(config["archive"])
        require(not archive.is_relative_to(journal), "restore with a separate journal")
        if action == "runtime-restore":
            return restore(archive, config["sha256"], journal / "runtime-restored")
        require(action == "runtime-review", "invalid runtime restore action")
        files, raw = _checked(archive, config["sha256"])
    else:
        if action == "runtime-pack":
            return pack(journal / "runtime.zip")
        require(action == "runtime-review", "invalid runtime backup action")
        files = _snapshot(ROOT)
        raw = _build(files)
    return _summary(files, raw, False)
