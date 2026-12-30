"""Lossless, private JSONL transport. Parts are not standalone transcripts.

One session validator spans all parts. Neither tools nor native projectors
consume fragments. A new stage rebuilds the exact source from disk before
publication. Re-stage can recover a missing reconstruction without the input
file, even after loss of the source directory, with the original journal approval.
"""
import hashlib
import os
from pathlib import Path
import re
import tempfile

import doctor
import json
from client_matrix import _profiles, _detached
import transfer
import secure_io
from native import clean, require, sha
from resources import _owned, _path
from continuity import _detached_folder

MAX_BYTES = 256 << 20
LINE = 32 << 20
PART = 8 << 20
MAX_PARTS = 256
RESTORED = "source.jsonl"


def _dump(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _depth(obj, level=0):
    require(level <= 48, "export nesting")
    if type(obj) in (dict, list):
        for item in (obj.values() if type(obj) is dict else obj):
            _depth(item, level+1)


def _record(raw):
    row = doctor._decode(raw.decode("utf8"))
    require(type(row) is dict, "record required")
    _depth(row)
    return row


def _approved(journal, plan):
    from migrate import digest
    receipt = journal/"approved-plan.json"
    require(_record(secure_io.read_bytes(receipt, 65536, private=True, journal=True)) ==
            dict(plan=digest(plan), owner=plan["owner"]),
            "original approval required")


def _lines(path, limit):
    initial = transfer._ordinary(path)
    require(0 < initial.st_size <= limit, "stream size")
    with path.open("rb") as f:
        require(os.path.samestat(initial, os.fstat(f.fileno())), "changed file")
        size = 0
        while raw := f.readline(LINE + 1):
            size += len(raw)
            require(len(raw) <= LINE and size <= initial.st_size, "stream limit")
            yield raw
        require(size == initial.st_size and os.path.samestat(initial, transfer._ordinary(path)),
                "changed file")


def _records(folder, names):
    # Only generated names are opened. Never take paths or offsets from disk.
    for index in range(len(names)):
        name = f"part-{index:04d}.bin"
        require(name in names, "missing part")
        for raw in _lines(folder/name, max(PART, LINE)):
            yield index, raw


def _scan(rows, source, pin, *, folder=None, output=None, context=None):
    """Derive the same canonical manifest from input and independent readback."""
    digest = hashlib.sha256()
    parts, seen = [], set()
    session = None
    sink = None
    size = count = 0
    try:
        for index, raw in rows:
            size += len(raw)
            count += 1
            require(count <= 100000 and size <= MAX_BYTES, "stream limit")
            row = _record(raw)
            tag = row["type"]
            require(type(tag) is str and tag, "record type")
            if source == "codex":
                require((count == 1) == (tag == "session_meta"), "mixed Codex export")
                if count == 1:
                    session = row["payload"]["id"]
                elif tag == "response_item":
                    require(type(row["payload"]) is dict, "Codex payload")
            else:
                require(tag not in ("session_meta", "response_item", "event_msg", "turn_context"),
                        "mixed export")
                if "sessionId" in row:
                    sid = row["sessionId"]
                    require(type(sid) is str and sid.strip() and session in (None, sid),
                            "mixed Claude export")
                    session = sid
                if tag in ("user", "assistant"):
                    require(row["sessionId"] and type(row["message"]["content"]) in (str, list),
                            "Claude record")
                    if uid := row.get("uuid"):
                        require(type(uid) is str and len(uid) <= 256 and uid not in seen,
                                "invalid or duplicate message")
                        seen.add(uid)
            if context is not None:
                from stream_codec import observe
                observe(context, row, source)
            del row
            if not parts or parts[-1]["size"] + len(raw) > PART:
                require(len(parts) < MAX_PARTS, "too many parts")
                if parts:
                    parts[-1]['sha256'] = block.hexdigest()
                if sink:
                    sink.close()
                if folder is not None:
                    sink = (folder/f"part-{len(parts):04d}.bin").open("xb")
                parts.append(dict(first=count, size=0, records=0))
                block = hashlib.sha256()
            require(index is None or index == len(parts)-1, "part boundary")
            block.update(raw)
            digest.update(raw)
            entry = parts[-1]
            entry["records"] += 1
            entry["size"] += len(raw)
            if sink:
                sink.write(raw)
            if output:
                output.write(raw)
    finally:
        if sink:
            sink.close()
    require(type(session) is str and session.strip() and digest.hexdigest() == pin,
            "session binding or source drift")
    parts[-1]["sha256"] = block.hexdigest()
    return dict(schema=1, source=source, sourceSha256=pin, records=count,
                size=size, parts=parts, segmentBytes=PART)


def _manifest(data, plan):
    cfg = plan['transcriptArchive']
    binding = _dump([plan['owner'], cfg['file']])
    return _dump(dict(data, selection=hashlib.sha256(binding).hexdigest()))


def _verify(folder, source, pin, plan, output=None, *, context=None):
    transfer._directory(folder)
    names = set()
    for path in folder.iterdir():
        require(len(names) < MAX_PARTS + 3, "unexpected files")
        names.add(path.name)
    names.discard(RESTORED)
    if context is not None:
        names.discard("target.jsonl")
    require("stream.json" in names, "missing manifest")
    names.remove("stream.json")
    data = _scan(_records(folder, names), source, pin, output=output, context=context)
    expected = _manifest(data, plan)
    manifest = folder/"stream.json"
    require(transfer._ordinary(manifest).st_size == len(expected)
            and sha(manifest) == hashlib.sha256(expected).hexdigest(), "manifest drift")
    return data


def _check_restore(folder, data):
    path = folder/RESTORED
    require(transfer._ordinary(path).st_size == data["size"]
            and sha(path) == data["sourceSha256"], "reconstruction drift")


def run(plan, action, effective=None):
    require(action in ("transcript-archive-review", "transcript-archive-stage")
            and set(plan) == {"owner", "schema", "journal", "transcriptArchive"}
            and plan["schema"] == 1 and type(plan["owner"]) is str and plan["owner"].strip(),
            "separate archive plan required")
    cfg = plan["transcriptArchive"] if effective is None else effective
    require(type(cfg) is dict and cfg.keys()-{"originalRoot", "convertTo"} ==
            {"target", "root", "closed", "source", "file", "sha256"} and cfg["closed"] is True
            and all(type(v) is str for k, v in cfg.items() if k != "closed")
            and cfg["target"] == "stream" and cfg["source"] in ("claude", "codex")
            and re.fullmatch("[0-9a-f]{64}", cfg["sha256"]), "closed JSONL export required")
    source, pin = cfg["source"], cfg["sha256"]
    project = "convertTo" in cfg
    context = {} if project else None
    if project:
        require(cfg["convertTo"] == ("claude" if source == "codex" else "codex"),
                "opposite client required")
    journal = _detached_folder(plan["journal"])
    root = _detached(cfg["root"], _profiles() | {Path.home()/".agents"})
    require(not root.is_relative_to(journal) and not journal.is_relative_to(root),
            "separate roots required")
    if "originalRoot" in cfg:
        parent = clean(_path(cfg["originalRoot"]))
        for p in (root, journal):
            require(not p.is_relative_to(parent) and not parent.is_relative_to(p), "separate roots")
    path = root/_path(cfg["file"], True)
    dest = journal/"transcript"
    stage = action.endswith("-stage")
    existing = os.path.lexists(dest)
    missing = False
    if existing:
        try:
            root.lstat()
        except FileNotFoundError:
            # Never follow dangling links or treat denied access as a lost copy.
            transfer._directory(root.parent)
            _approved(journal, plan)
            missing = True
    if not missing:
        _detached_folder(cfg["root"])
        _owned(root, plan["owner"])
        transfer._directory(path.parent)
    restored = writes = False
    try:
        if existing:
            transfer._directory(dest)
            if not missing and os.path.lexists(path):
                require(transfer._ordinary(path).st_size <= MAX_BYTES and sha(path) == pin,
                        "source drift")
            if stage and not os.path.lexists(dest/RESTORED):
                with tempfile.TemporaryDirectory(dir=journal) as temp:
                    tmp = Path(temp)
                    with (tmp/RESTORED).open("xb") as f:
                        data = _verify(dest, source, pin, plan, f, context=context)
                    _check_restore(tmp, data)
                    # Atomic no-clobber publication, even on POSIX.
                    os.link(tmp/RESTORED, dest/RESTORED)
                    writes = True
            else:
                data = _verify(dest, source, pin, plan, context=context)
        elif stage:
            with tempfile.TemporaryDirectory(dir=journal) as temp:
                out = Path(temp)/"archive"
                out.mkdir(mode=0o700)
                data = _scan(((None, r) for r in _lines(path, MAX_BYTES)), source, pin, folder=out, context=context)
                (out/"stream.json").write_bytes(_manifest(data, plan))
                with (out/RESTORED).open("xb") as f:
                    require(_verify(out, source, pin, plan, f) == data, "readback drift")
                _check_restore(out, data)
                require(not os.path.lexists(dest) and sha(path) == pin, "archive or source drift")
                out.rename(dest)
                writes = True
        else:
            data = _scan(((None, r) for r in _lines(path, MAX_BYTES)), source, pin, context=context)
        if existing or stage:
            restored = os.path.lexists(dest/RESTORED)
            require(restored or not stage, "missing reconstruction")
            if restored:
                _check_restore(dest, data)
        extra = {}
        if project:
            import stream_codec
            def rows():
                if existing or stage:
                    parts = {f"part-{i:04d}.bin" for i in range(len(data["parts"]))}
                    for _, raw in _records(dest, parts):
                        yield raw
                else:
                    yield from _lines(path, MAX_BYTES)

            result = stream_codec.convert(journal, cfg, rows, stage, context)
            extra["conversion"] = result
            writes |= result["writes"]
        return dict(**extra, source=source, sourceSha256=pin, target="stream", records=data["records"],
                    bytes=data["size"], segments=len(data["parts"]), writes=writes,
                    folder="transcript" if existing or stage else None, privateOnly=True,
                    projection=("offline-conversion" if result["verified"] else "pending")
                    if project else "archive-only", clientRecognition=None, profileWrites=False,
                    toolsExecuted=0, verifiedSegments=existing or stage, exactRestore=restored)
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError, IndexError, OverflowError):
        raise ValueError("invalid or changed transcript, segments or reconstruction") from None