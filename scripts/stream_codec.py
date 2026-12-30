"""Incremental offline Codex/Claude projection. Never open media or run tools.

The original stream, including non-portable client records, remains the
authoritative copy. Derived files are for offline consumers, not activation.
"""
import base64
import hashlib
import json
import os
import re
import claude_chain
from session_index import _dialogue
from pathlib import Path
import tempfile
import uuid

import doctor
import transfer
from native import require, sha
import transcript_stream as stream


def observe(context, row, source):
    """Bind a single project even if early records omit the working directory."""
    payload = row.get("payload") if source == "codex" else None
    payload = payload if type(payload) is dict else {}
    if row["type"] == "response_item" and payload.get("type") == "message":
        # Match the session-index mirror convention, retaining only fingerprints.
        key = (payload.get("role"), hashlib.sha256(_dialogue(payload.get("content")).encode()).digest())
        messages = context.setdefault("messages", {})
        messages[key] = messages.get(key, 0) + 1
    for item in (row, payload, payload.get("thread_settings")):
        if type(item) is not dict:
            continue
        cwd = item.get("cwd")
        if cwd not in (None, ""):
            require(type(cwd) is str and len(cwd) <= 4096 and claude_chain._path_key(cwd),
                    "invalid project metadata")
            require(claude_chain._path_key(context.setdefault("cwd", cwd)) == claude_chain._path_key(cwd),
                    "mixed projects")
        for field in ("thread_id", "session_id", "sessionId"):
            if field in item:
                require(context.setdefault("id", item[field]) == item[field], "mixed sessions")
    if row["type"] == "session_meta":
        require(context.setdefault("id", payload["id"]) == payload["id"], "mixed sessions")


def _image(block):
    """Common representation for image blocks, including nested tool output."""
    detail = block.get("detail")
    if block["type"] == "image":
        src = block["source"]
        if src["type"] == "base64":
            url = "data:" + src["media_type"] + ";base64," + src["data"]
        else:
            require(src["type"] == "url", "unknown image source")
            url = src["url"]
    else:
        require(("image_url" in block) ^ ("url" in block), "ambiguous image")
        url = block.get("image_url", block.get("url"))
        if type(url) is dict:
            require(detail is None or url.get("detail", detail) == detail, "conflicting image detail")
            detail = url.get("detail", detail)
            url = url["url"]
    require(type(url) is str and url, "missing image reference")
    if url.startswith("data:"):
        mime, encoded = url[5:].split(";base64,", 1)
        require(mime.startswith("image/") and encoded, "bad image")
        base64.b64decode(encoded, validate=True)
        src = dict(type="base64", media_type=mime, data=encoded)
    else:
        # Even file references stay inert; no filesystem lookup or remote fetch.
        src = dict(type="url", url=url)
    return dict(type="image", source=src, **({"detail": detail} if detail is not None else {}))


def _document(block):
    """Transport only literal bytes or an inert reference. Never resolve a URL or file ID."""
    if block["type"] == "document":
        require(not block.keys() - {"type", "source", "title"}, "unsupported document metadata")
        source = block["source"]
        title = block.get("title")
    else:
        require(not block.keys() - {"type", "filename", "file_url", "file_data", "offlineTextEncoding"} and
                ("file_url" in block) != ("file_data" in block), "ambiguous attachment")
        title = block.get("filename")
        if "file_data" in block:
            data = block["file_data"]
            require(data.startswith("data:"), "missing file type")
            mime, raw = data[5:].split(";base64,", 1)
            source = dict(type="base64", media_type=mime, data=raw)
        else:
            source = dict(type="url", url=block["file_url"])
        if "offlineTextEncoding" in block:
            require(block["offlineTextEncoding"] == "utf8-v1" and source["type"] == "base64" and
                    source["media_type"] == "text/plain", "bad text attachment")
            source.update(type="text", data=base64.b64decode(source["data"], validate=True).decode("utf8"))
    if source["type"] == "text":
        require(set(source) == {"type", "media_type", "data"} and
                source["media_type"] == "text/plain" and type(source["data"]) is str,
                "bad text attachment")
    elif source["type"] == "base64":
        require(set(source) == {"type", "media_type", "data"} and
                re.fullmatch(r"[a-zA-Z0-9.+-]{1,64}/[a-zA-Z0-9.+-]{1,128}", source["media_type"]) and
                type(source["data"]) is str and source["data"], "bad inline document")
        base64.b64decode(source["data"], validate=True)
    else:
        require(set(source) == {"type", "url"} and source["type"] == "url" and
                type(source["url"]) is str and source["url"], "bad document reference")
    require(title is None or type(title) is str, "bad attachment name")
    return dict(type="document", source=source, **({"title": title} if title is not None else {}))


def _codex_block(block, role):
    if block["type"] == "text":
        return dict(type="output_text" if role == "assistant" else "input_text", text=block["text"])
    src = block["source"]
    url = src.get("url") if src["type"] == "url" else (
        "data:" + src["media_type"] + ";base64," + src["data"])
    if block["type"] == "document":
        item = {"file_url" if src["type"] == "url" else "file_data": url}
        if src["type"] == "text":
            item["file_data"] = "data:text/plain;base64," + base64.b64encode(src["data"].encode()).decode()
            item["offlineTextEncoding"] = "utf8-v1"
        if "title" in block:
            item["filename"] = block["title"]
        return dict(type="input_file", **item)
    return dict(type="input_image", image_url=url,
                **({"detail":block["detail"]} if "detail" in block else {}))


def _block(block):
    if block["type"] in ("text", "input_text", "output_text"):
        require(type(block["text"]) is str, "bad text")
        return dict(type="text", text=block["text"])
    if block["type"] in ("document", "input_file"):
        return _document(block)
    require(block["type"] in ("image", "input_image", "output_image"), "unknown block")
    return _image(block)


def _blocks(value):
    return type(value) is list and all(type(b) is dict and "type" in b for b in value)


def _structured(value):
    return type(value) is not str and not _blocks(value)


def _failure(value):
    """Codex uses a status in the output, not a standardized error bit."""
    if type(value) is dict:
        if value.get("timed_out") is True:
            return True
        code = doctor._obj(value.get("metadata")).get("exit_code")
        if type(code) is int:
            return code != 0
        return False if value.get("timed_out") is False else None
    if _structured(value):
        return None
    text = value if type(value) is str else next(
        (b["text"] for b in value if b.get("type") == "text"), "")
    if text.lstrip().startswith("{"):
        try:
            obj = doctor._decode(text)
        except (ValueError, RecursionError):
            obj = {}
        if (error := _failure(obj)) is not None:
            return error
    first = text.partition("\n")[0].strip()
    match = re.fullmatch(r"Exit code:?\s*([+-]?\d+)", first)
    if match:
        return int(match[1]) != 0
    if first.startswith(("execution error:", "Script failed", "Script terminated",
                         "apply_patch verification failed:", "aborted by user after",
                         "<tool_use_error>", "failed to parse function arguments:",
                         "Internal Error", "collab tool failed:", "collab spawn failed:",
                         "resources/read failed:", "unable to locate image at",
                         "unable to process image at", "invalid agent id",
                         "timeout_ms must be at least")) or (
                             first.startswith("LSP server ") and "timed out" in first):
        return True
    return None


_PREFIX = "execution error: historical tool result"


def _tool(item):
    kind = item["type"]
    if kind in ("tool_use", "function_call", "custom_tool_call"):
        if kind == "function_call":
            args = item["arguments"]
            if isinstance(args, str):
                args = doctor._decode(args)
        elif kind == "custom_tool_call":
            args = dict(input=item["input"])
        else:
            args = item["input"]
        require(type(args) is dict and type(item["name"]) is str and item["name"], "tool input")
        return dict(kind="tool_call", call_id=item["id" if kind == "tool_use" else "call_id"],
                    name=item["name"], arguments=args)
    if kind in ("tool_result", "function_call_output", "custom_tool_call_output"):
        result = item["content" if kind == "tool_result" else "output"]
        if _blocks(result):
            result = [_block(block) for block in result]
        status = item.get("status")
        require(status in (None, "failed", "error", "completed", "success"), "unknown result status")
        error = item.get("is_error")
        require("is_error" not in item or type(error) is bool, "error flag")
        if status in ("failed", "error"):
            require(error is not False, "conflicting tool status")
            error = True
        if kind != "tool_result" and error is None:
            error = _failure(result)
        if "offlineErrorEncoding" in item:
            encoding = item["offlineErrorEncoding"]
            require(error is True and kind in ("function_call_output", "custom_tool_call_output"),
                    "bad error binding")
            if encoding == "text-v1":
                require(type(result) is str and result.startswith(_PREFIX+"\n"), "error text")
                result = result[len(_PREFIX)+1:]
            else:
                require(encoding == "blocks-v1" and type(result) is list and result
                        and result[0] == dict(type="text", text=_PREFIX), "error block")
                result = result[1:]
        if "offlineResultEncoding" in item:
            require(item["offlineResultEncoding"] == "json-v1" and type(result) is str,
                    "bad typed result")
            result = doctor._decode(result)
            require(_structured(result), "invalid typed result")
            stream._depth(result)
        error = error is True  # Absence of an error flag is not an execution receipt.
        return dict(kind="tool_result", call_id=item["tool_use_id" if kind == "tool_result" else "call_id"],
                    output=result, is_error=error)


def tool_events(source, rows):
    """Use one iterator across all parts, preserving interleaved calls and results."""
    for row in rows:
        if source == "codex" and row["type"] == "response_item":
            blocks = [row["payload"]]
        elif source == "claude" and row["type"] in ("user", "assistant"):
            blocks = row["message"]["content"]
        else:
            continue
        if type(blocks) is list:
            for block in blocks:
                if event := _tool(block):
                    yield event


def _codex_item(event, custom=False):
    if event["kind"] == "tool_call":
        if custom:
            require(set(event["arguments"]) == {"input"}, "bad custom input")
            return dict(type="custom_tool_call", call_id=event["call_id"], name=event["name"],
                        input=event["arguments"]["input"])
        return dict(type="function_call", call_id=event["call_id"], name=event["name"],
                    arguments=stream._dump(event["arguments"]).decode())
    value = event["output"]
    if _blocks(value):
        value = [_codex_block(b, "user") for b in value]
    item = dict(type="custom_tool_call_output" if custom else "function_call_output",
                call_id=event["call_id"], is_error=event["is_error"])
    if _structured(value):
        item["offlineResultEncoding"] = "json-v1"
        value = stream._dump(value).decode()
    item["output"] = value
    if event["is_error"] and not _failure(event["output"]):
        if type(value) is list:
            item.update(offlineErrorEncoding="blocks-v1",
                        output=[dict(type="input_text", text=_PREFIX), *value])
        else:
            item.update(offlineErrorEncoding="text-v1", output=_PREFIX+"\n"+value)
    return item


def _claude_block(event, custom=False):
    meta = {"offlineToolKind": "custom-v1"} if custom else {}
    if event["kind"] == "tool_call":
        return dict(type="tool_use", id=event["call_id"], name=event["name"],
                    input=event["arguments"], **meta)
    content = event["output"]
    if _structured(content):
        meta["offlineResultEncoding"] = "json-v1"
        content = stream._dump(content).decode()
    return dict(type="tool_result", tool_use_id=event["call_id"], content=content,
                is_error=event["is_error"], **meta)


class Attachments:
    """Compare ordered blocks, including role or tool identity, without exposing content."""
    def __init__(self):
        self.digest = hashlib.sha256()
        self.images = self.documents = self.references = 0

    def add(self, channel, blocks):
        if not _blocks(blocks):
            return
        for b in blocks:
            if b["type"] not in ("image", "document"):
                continue
            self.images += b["type"] == "image"
            self.documents += b["type"] == "document"
            self.references += b["source"]["type"] == "url"
            self.digest.update(json.dumps([channel, b], sort_keys=True, ensure_ascii=False,
                                          separators=(",", ":")).encode() + b"\n")

    def read(self, row, dest):
        if dest == "codex" and row["type"] == "response_item":
            items = [row["payload"]]
        elif dest == "claude":
            items = row["message"]["content"]
            if type(items) is str:
                return
        else:
            return
        for item in items:
            if item["type"] in ("function_call_output", "custom_tool_call_output", "tool_result"):
                event = _tool(item)
                self.add(("result", event["call_id"]), event["output"])
            elif item["type"] == "message" and type(item["content"]) is list:
                self.add(item["role"], [_block(b) for b in item["content"]])
            elif item["type"] in ("image", "document"):
                self.add(row["type"], [_block(item)])

    def summary(self):
        return dict(images=self.images, documents=self.documents, references=self.references,
                    sha256=self.digest.hexdigest(), fetched=0)


class Codec:
    def __init__(self, source, context):
        self.source = source
        self.sid = self.parent = None
        self.cwd = context.get("cwd")
        self.mirrors = context.get("messages", {})
        self.matched = self.unspecified = 0
        import turn_audit
        self.audit = turn_audit.TurnAudit()
        self.pending = {}
        self.attachments = Attachments()
        self.archive_only = self.messages = 0

    def track(self, event, kind):
        key = event["call_id"]
        if event["kind"] == "tool_call":
            self.audit.add("call", key, event["name"], event["arguments"])
            self.pending[key] = kind
        else:
            self.audit.add("result", key, value=event["output"], error=event["is_error"])
            call = self.pending.pop(key)
            require(kind == ("tool_result" if call == "tool_use" else call+"_output"),
                    "tool type mismatch")
            self.attachments.add(("result", key), event["output"])

    def convert(self, row, n):
        for block in doctor._items(row):
            tag = block.get("type")
            if type(tag) is str and ("tool" in tag or tag.endswith(("_result", "_call_output"))):
                require(tag in (("tool_result", "tool_use") if self.source == "claude" else
                                ("custom_tool_call", "custom_tool_call_output", "function_call_output")),
                        "unsupported tool record")
        stamp = row.get("timestamp")
        require(stamp is None or type(stamp) is str, "timestamp")
        if self.source == "claude":
            if "sessionId" in row and self.sid is None:
                self.sid = row["sessionId"]
                yield dict(type="session_meta", timestamp=stamp,
                           payload=dict(id=self.sid, cwd=self.cwd, timestamp=stamp,
                                        originator="offline-conversion"))
            if row["type"] not in ("assistant", "user"):
                self.archive_only += 1
                return
            require(not row.get("isSidechain"), "cannot flatten branches")
            role = row["type"]
            msg = row["message"]
            require(msg.get("role", role) == role, "role conflict")
            blocks = msg["content"]
            if type(blocks) is str:
                blocks = [dict(type="text", text=blocks)]
            for block in blocks:
                if block["type"] in ("tool_use", "tool_result"):
                    event = _tool(block)
                    require((role == "assistant") == (event["kind"] == "tool_call"), "tool role")
                    custom = "offlineToolKind" in block
                    require(not custom or block["offlineToolKind"] == "custom-v1", "unknown tool binding")
                    kind = "custom_tool_call" if role == "assistant" else "custom_tool_call_output"
                    self.track(event, kind if custom else block["type"])
                    item = _codex_item(event, custom)
                elif block["type"] in ("text", "image", "document"):
                    value = _block(block)
                    self.attachments.add(role, [value])
                    item = dict(type="message", role=role, content=[_codex_block(value, role)])
                else:
                    self.archive_only += 1
                    continue
                self.messages += 1
                yield dict(type="response_item", timestamp=stamp, payload=item)
            return
        if row["type"] == "session_meta":
            self.sid = row["payload"]["id"]
            require(type(self.sid) is str and 0 < len(self.sid) <= 256, "session identity")
            return
        item = doctor._obj(row.get("payload"))
        if row["type"] == "event_msg" and item.get("type") in ("user_message", "agent_message"):
            role = "user" if item["type"] == "user_message" else "assistant"
            text = item["message"]
            require(type(text) is str, "bad mirror")
            key = (role, hashlib.sha256(text.encode()).digest())
            if self.mirrors.get(key):
                self.mirrors[key] -= 1
                self.matched += 1
                return
            item = dict(type="message", role=role, content=text)
        elif row["type"] != "response_item":
            self.archive_only += 1
            return
        if event := _tool(item):
            self.track(event, item["type"])
            if (event["kind"] == "tool_result" and "is_error" not in item and
                    not item.get("status") and _failure(event["output"]) is None):
                self.unspecified += 1
            role = "assistant" if event["kind"] == "tool_call" else "user"
            content = [_claude_block(event, item["type"].startswith("custom_tool_call"))]
        elif item["type"] == "message" and item["role"] in ("assistant", "user"):
            role = item["role"]
            content = item["content"]
            if type(content) is list:
                content = [_block(block) for block in content]
                self.attachments.add(role, content)
            require(type(content) in (str, list), "message content")
        else:
            self.archive_only += 1
            return
        uid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"offline:{self.sid}:{n}"))
        yield dict(type=role, uuid=uid, sessionId=self.sid, parentUuid=self.parent, timestamp=stamp,
                   cwd=self.cwd, isSidechain=False, message=dict(role=role, content=content))
        self.parent = uid
        self.messages += 1


def _project(rows, codec, pin):
    digest = hashlib.sha256()
    size = count = 0
    for n, raw in enumerate(rows, 1):
        digest.update(raw)
        row = stream._record(raw)
        for obj in codec.convert(row, n):
            if codec.sid is not None:
                require(type(codec.sid) is str and 0 < len(codec.sid) <= 256, "session identity")
            require(codec.cwd is None or type(codec.cwd) is str and len(codec.cwd) <= 4096,
                    "invalid project metadata")
            out = stream._dump(obj) + b"\n"
            stream._depth(obj)
            size += len(out)
            count += 1
            require(len(out) <= stream.LINE and size <= stream.MAX_BYTES and count <= 100000,
                    "converted stream limit")
            yield out
    require(digest.hexdigest() == pin and codec.sid and codec.messages and not codec.pending,
            "changed or incomplete conversation")


def _parts(rows):
    buffer = bytearray()
    for raw in rows:
        if buffer and len(buffer)+len(raw) > stream.PART:
            yield buffer
            buffer = bytearray()
        buffer.extend(raw)
    if buffer:
        yield buffer


def _save(folder, path, pieces):
    # A crash can leave only an unreferenced private temporary file, never
    # a torn published segment. Existing checkpoints are never overwritten.
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        tmp = Path(temp)/"part"
        with tmp.open("xb") as f:
            for piece in pieces:
                f.write(piece)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)


def _validated(path, size, pin):
    require(transfer._ordinary(path).st_size == size and sha(path) == pin, "projection drift")


def _joined(folder, pins):
    for name, size, pin in pins:
        path = folder/name
        _validated(path, size, pin)
        yield from stream._lines(path, size)


def convert(journal, cfg, source_rows, stage, context):
    """Resume by validating a deterministic contiguous prefix against the source."""
    import turn_audit
    folder = journal/"stream-conversion"
    target = journal/"transcript"/"target.jsonl"
    source, dest = cfg["source"], cfg["convertTo"]
    require((source, dest) in (("codex","claude"), ("claude","codex")), "opposite client required")
    present = os.path.lexists(target)
    existing = 0
    recovered = set()
    if os.path.lexists(folder):
        transfer._directory(folder)
        for path in folder.iterdir():
            if path.suffix == ".complete":
                transfer._ordinary(path)
                recovered.add(path.name)
                require(len(recovered) <= stream.MAX_PARTS, "too many partial checkpoints")
                continue
            existing += 1
            require(existing <= stream.MAX_PARTS, "unexpected checkpoints")
            transfer._ordinary(path)
        require(all(os.path.lexists(folder/f"{i:04d}.part") for i in range(existing)), "checkpoint gap")
    elif stage:
        folder.mkdir(mode=0o700)
    codec = Codec(source, context)
    pins, total, digest, count = [], 0, hashlib.sha256(), 0
    repaired = False
    for i, body in enumerate(_parts(_project(source_rows(), codec, cfg["sha256"]))):
        require(i < stream.MAX_PARTS, "target part limit")
        name, pin = f"{i:04d}.part", hashlib.sha256(body).hexdigest()
        if i < existing:
            length = transfer._ordinary(folder/name).st_size
            if length < len(body):
                # Retain a torn last checkpoint; publish its verified completion separately.
                complete = f"{i:04d}.complete"
                require(complete in recovered or i == existing-1 and not present, "partial checkpoint")
                _validated(folder/name, length, hashlib.sha256(memoryview(body)[:length]).hexdigest())
                name = complete
                if complete in recovered:
                    recovered.remove(complete)
                else:
                    repaired = True
                    if stage:
                        _save(journal, folder/name, [body])
            if not (repaired and not stage):
                _validated(folder/name, len(body), pin)
        pins.append((name, len(body), pin))
        digest.update(body)
        total += len(body)
        count += body.count(b"\n")
        if i >= existing and stage:
            _save(journal, folder/name, [body])
        if i >= existing and stage:
            _validated(folder/name, len(body), pin)
    require(not recovered and existing <= len(pins), "foreign checkpoints")
    expected = digest.hexdigest()
    planned = codec.audit.finish()
    tools = None
    if present or stage:
        def audit(path):
            _validated(path, total, expected)
            before = tool_events(source, (stream._record(raw) for raw in source_rows()))
            scan = doctor.Scan(dict(format=dest, session=codec.sid))
            attachments = Attachments()

            def reopen():
                for line, raw in enumerate(stream._lines(path, total), 1):
                    row = stream._record(raw)
                    scan.visit(row, line)
                    attachments.read(row, dest)
                    yield row

            after = tool_events(dest, reopen())
            report = turn_audit.check(before, after)
            require(attachments.summary() == codec.attachments.summary(), "attachment readback mismatch")
            require(report == planned and scan.projectable and scan.match and not scan.pending,
                    "tool readback mismatch")
            _validated(path, total, expected)
            return report
        if not present:
            with tempfile.TemporaryDirectory(dir=journal) as temp:
                tmp = Path(temp)/"target"
                with tmp.open("xb") as f:
                    for raw in _joined(folder, pins):
                        f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
                tools = audit(tmp)
                os.link(tmp, target)
            _validated(target, total, expected)
        else:
            tools = audit(target)
    return dict(target=dest, records=count, segments=len(pins), reusedSegments=existing-int(repaired),
                partialCheckpoint=repaired,
                bytes=total, sha256=expected, media=codec.attachments.images,
                attachments=codec.attachments.summary(), archiveOnly=codec.archive_only,
                mirroredMessages=codec.matched, unspecifiedResults=codec.unspecified,
                tools=tools, verified=tools is not None, writes=stage and (not present or existing < len(pins)),
                artifact="transcript/target.jsonl" if tools is not None else None,
                sessionSha256=hashlib.sha256(codec.sid.encode()).hexdigest())