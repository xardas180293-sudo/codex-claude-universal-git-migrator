"""Offline Codex image bindings and separate, inert Claude preamble archive."""
from collections import Counter
import base64
import hashlib
import json
import re

import normalize_review as norm
import transfer
from native import require, sha
from original_read import _unique

_LIMIT = 64 << 20
_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
         "gif": "image/gif", "webp": "image/webp"}


def read_attachment(root, ref, limit):
    """Read only one named, pinned regular file below an approved export root."""
    import os
    from pathlib import Path, PureWindowsPath
    from continuity import safe_relative
    from resources import _path
    require(type(ref) is dict and set(ref) == {"file", "sha256"} and
            type(ref["file"]) is str and 0 < len(ref["file"]) <= 2048 and
            type(ref["sha256"]) is str and re.fullmatch("[0-9a-f]{64}", ref["sha256"]) and
            type(limit) is int and 0 < limit <= _LIMIT, "invalid asset binding")
    name = ref["file"]
    require(name.isprintable() and "\\" not in name and not set(name) & set('<>"|?*') and
            not PureWindowsPath(name).drive and 1 <= len(Path(name).parts) <= 32 and
            all(not PureWindowsPath(p).is_reserved() and not p.startswith(".")
                for p in Path(name).parts), "noncanonical asset path")
    safe_relative(name)
    path = root / _path(name, True)
    require(path.is_relative_to(root) and root.is_absolute(), "local export required")
    try:
        transfer._directory(path.parent)
        before = transfer._ordinary(path)
        require(transfer._owned(path) and before.st_size <= limit, "unapproved asset")
        data = transfer.read_bound(path, ref["sha256"], limit)
        transfer._directory(path.parent)
        after = transfer._ordinary(path)
        require(os.path.samestat(before, after) and before.st_mtime_ns == after.st_mtime_ns
                and before.st_size == len(data), "asset changed")
        return data
    except (OSError, ValueError):
        raise ValueError("unavailable or changed attachment") from None


def _image(path, spec):
    name, pin = spec["file"], spec["sha256"]
    require(type(name) is str and re.fullmatch(
        r"[a-zA-Z0-9_-]{1,120}\.(?:png|jpe?g|gif|webp)", name, re.ASCII | re.I)
        and not re.fullmatch(r"con|aux|nul|prn|(?:com|lpt)[0-9]", name.split(".")[0], re.I)
        and type(pin) is str and re.fullmatch("[0-9a-f]{64}", pin), "image binding")
    dest = path.parent / name
    require(dest != path, "source is not an image")
    try:
        raw = read_attachment(path.parent, dict(file=name, sha256=pin), 5 << 20)
    except (OSError, ValueError):
        raise ValueError("unavailable or changed image") from None
    mime = _MIME[name.rsplit(".", 1)[1].lower()]
    signature = {"image/png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
                 "image/jpeg": raw.startswith(b"\xff\xd8\xff"),
                 "image/gif": raw.startswith((b"GIF87a", b"GIF89a")),
                 "image/webp": raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"}
    require(signature[mime], "image signature mismatch")
    return "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")


def _convert(cfg, path, source, output=None, inventory=None, collect=None):
    rows = cfg["localImages"]
    require(type(rows) is list and 0 < len(rows) <= 64, "invalid image list")
    pending = {}
    for spec in rows:
        require(type(spec) is dict and set(spec) == {"record", "block", "file", "sha256"}
                and type(spec["record"]) is int and 2 <= spec["record"] <= 100000
                and type(spec["block"]) is int and spec["block"] >= 0, "image position")
        blocks = pending.setdefault(spec["record"], {})
        require(spec["block"] not in blocks, "duplicate image position")
        blocks[spec["block"]] = spec
    transfer._directory(source.parent)
    require(0 < transfer._ordinary(source).st_size <= _LIMIT, "source size")
    digest = hashlib.sha256()
    total = added = 0
    with source.open("rb") as stream:
        for index, line in enumerate(iter(lambda: stream.readline((32 << 20)+1), b""), 1):
            digest.update(line)
            total += len(line)
            require(total <= _LIMIT and len(line) <= 32 << 20 and index <= 100000, "input limit")
            if index in pending:
                row = json.loads(line.decode("utf8"), object_pairs_hook=_unique)
                require(type(row) is dict and row.get("type") == "response_item"
                        and type(row.get("payload")) is dict, "not a response")
                item = row["payload"]
                if item.get("type") == "message":
                    content, channel = item.get("content"), "message"
                else:
                    require(item.get("type") in ("function_call_output", "custom_tool_call_output")
                            and type(item.get("call_id")) is str and item["call_id"], "not a result")
                    content, channel = item.get("output"), ("result", item["call_id"])
                for pos, entry in pending.pop(index).items():
                    require(type(content) is list and pos < len(content), "unknown image block")
                    block = content[pos]
                    require(type(block) is dict and block.get("type") in ("input_image", "output_image")
                            and not (block.keys() - {"type","image_url","url","detail"})
                            and (("image_url" in block) ^ ("url" in block)), "ambiguous image")
                    key = "image_url" if "image_url" in block else "url"
                    require(block[key] == entry["file"], "image reference mismatch")
                    if collect:
                        removed = Counter()
                        collect(removed, channel, [block])
                        require(removed.total() == 1 and not (removed - inventory), "image not found")
                        inventory -= removed
                    url = _image(path, entry)
                    added += len(url)
                    require(added <= 24 << 20, "image budget")
                    content[pos] = dict(type="input_image", image_url=url)
                    if "detail" in block:
                        content[pos]["detail"] = block["detail"]
                    if collect:
                        collect(inventory, channel, [content[pos]])
                line = json.dumps(row, ensure_ascii=False, allow_nan=False,
                                  separators=(",", ":")).encode() + b"\n"
                require(len(line) <= 32 << 20, "bound record limit")
            if output:
                output.write(line)
                require(output.tell() <= _LIMIT, "bound session limit")
    require(not pending and digest.hexdigest() == cfg["sha256"], "missing image record or source drift")
    return len(rows)


def validate(cfg, path, target):
    if "localImages" in cfg:
        require((cfg["source"], target) == ("codex", "claude"), "Codex to Claude only")
        _convert(cfg, path, path)


def bind(cfg, path, workfile, media, collect):
    """Only alter the private staging copy. Keep the byte-identical input for archival."""
    if "localImages" not in cfg:
        return 0
    original = workfile.with_name("unmodified")
    require(not original.exists(), "occupied staging area")
    workfile.rename(original)
    with workfile.open("xb") as writer:
        return _convert(cfg, path, original, writer, media, collect)


def restore(workfile):
    original = workfile.with_name("unmodified")
    if original.exists():
        original.replace(workfile)


def preserve(before, changes, out, exe, invoke):
    """Reopen removed leading turns independently. Never prepend them to the session."""
    count = changes["removedLeading"]
    if not count:
        return dict(rows=0, verified=False)
    nodes = [r for r in before if r["type"] in ("user", "assistant", "system")][:count]
    require(len(nodes) == count and all(r["type"] == "user" for r in nodes), "unexpected leading rows")
    payload = b"".join(json.dumps(r, ensure_ascii=False, allow_nan=False,
                                  separators=(",", ":")).encode()+b"\n" for r in nodes)
    file = out/"preamble.jsonl"
    with file.open("xb") as stream:
        stream.write(payload)
    data = transfer.read_bound(file, hashlib.sha256(payload).hexdigest(), _LIMIT)
    require(norm._rows(data.decode("utf8")) == nodes, "preamble changed")
    staging = out.parent/"preamble"
    reader = invoke(exe, staging, "claude", "ir", data)
    receipt = out/"preamble-readback.json"
    (staging/"work/events.json").rename(receipt)
    events = json.loads(receipt.read_bytes(), object_pairs_hook=_unique)["events"]
    require(len(events) == count and all(e["kind"] == "message" and e["role"] == "user"
                                        for e in events), "preamble reader mismatch")
    for row, event in zip(nodes, events, strict=True):
        content = row["message"]["content"]
        blocks = [dict(type="text", text=content)] if isinstance(content, str) else content
        for expected, actual in zip(blocks, event["blocks"], strict=True):
            if expected.get("type") == "text":
                require(actual.get("text") == expected["text"], "preamble text mismatch")
            else:
                require(actual.get("kind") == expected.get("type") and
                        actual.get("data") == {k:v for k,v in expected.items() if k != "type"},
                        "preamble block mismatch")
    return dict(rows=count, verified=True, sha256=sha(file), reader=reader)
