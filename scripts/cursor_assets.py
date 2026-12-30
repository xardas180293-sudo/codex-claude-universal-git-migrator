"""Opt-in members of one selected Cursor export. Historical paths are data."""
import base64
import hashlib
import json
import re
from types import SimpleNamespace

from native import require
import transcript_archive as arc
import transcript_media as media

FIELDS = ("images", "relevantFiles", "attachedFiles", "context.selectedImages",
          "context.fileSelections", "context.selectedDocs", "context.terminalFiles")
CONTENT = re.compile(r"composer\.content\.[A-Za-z0-9._:-]{1,180}")


def _bytes(value):
    return value.encode("utf8") if isinstance(value, str) else value


def _reference(entry):
    if isinstance(entry, dict):
        for key in ("path", "fsPath", "filePath", "relativePath"):
            if isinstance(entry.get(key), str) and entry[key]:
                return entry[key]
        uri = entry.get("uri")
        if isinstance(uri, dict):
            return uri.get("fsPath") or uri.get("path")
        return uri
    return entry


def _rows(spec, name, keys):
    rows = spec.get(name, [])
    require(type(rows) is list and len(rows) <= 64, "invalid asset list")
    result = {}
    for row in rows:
        other = {"sha256"} if name == "contents" else {"file", "sha256"}
        require(type(row) is dict and set(row) == set(keys) | other
                and all(type(row[k]) is str and row[k] for k in row if k != "index")
                and re.fullmatch(r"[a-f0-9]{64}", row["sha256"]), "asset binding")
        if name == "attachments":
            require(type(row["index"]) is int and 0 <= row["index"] < 4096 and
                    row["field"] in FIELDS, "asset position")
        key = tuple(row[k] for k in keys)
        require(key not in result, "duplicate asset")
        result[key] = row
    return result


class Assets:
    def __init__(self, sid, spec=None, root=None, dbpath=None):
        spec = {} if spec is None else spec
        require(type(spec) is dict and set(spec) <= {"plans","contents","attachments"},
                "unexpected Cursor assets")
        self.sid, self.root, self.dbpath = sid, root, dbpath
        self.plans = _rows(spec, "plans", ("id",))
        self.contents = _rows(spec, "contents", ("key",))
        self.files = _rows(spec, "attachments", ("bubbleId","field","index"))
        self.package = dict(schema=1, sessionId=sid, contents=[], plans=[], attachments=[])
        self.size = self.unbound_files = self.plan_calls = 0
        self.keys, self.pinned_after, self.saw_edits = set(), {}, {}
        self.binary, self.binary_writes = set(), set()
        self.plan_ids = set()
        self.plan_body = None

    def _bound(self, row, limit):
        ref = dict(file=row["file"], sha256=row["sha256"])
        require(self.root is not None and self.root / arc._path(row["file"],True) != self.dbpath,
                "separate attachment required")
        return media.read_attachment(self.root, ref, limit)

    def _value(self, row, raw):
        self.size += len(raw)
        require(self.size <= 16 << 20 and hashlib.sha256(raw).hexdigest() == row["sha256"],
                "Cursor asset changed or too large")
        return dict(sha256=row["sha256"], value=base64.b64encode(raw).decode("ascii"))

    def bind_plans(self, db, memory, reader, composer):
        ids = composer.get("referencedPlans") or []
        if type(ids) is list:
            self.plan_ids.update(x for x in ids if type(x) is str)
        if not self.plans:
            return
        require(any(row[:3] == ("main","ItemTable","table")
                    for row in db.execute("PRAGMA main.table_list")), "missing registry")
        records = db.execute("SELECT key,value FROM main.ItemTable WHERE key=? LIMIT 2",
                             ("composer.planRegistry",)).fetchall()
        require(len(records) == 1 and records[0][0] == "composer.planRegistry", "invalid registry")
        registry = arc._json(_bytes(records[0][1]))
        virtual, chosen = {}, {}
        for (pid,), row in self.plans.items():
            entry = registry[pid]
            linked = entry.get("referencedBy", [])
            uri = entry["uri"]
            stamp = entry.get("lastUpdatedAt", 0)
            require(entry.get("id",pid) == pid and type(linked) is list and
                    (entry.get("createdBy") == self.sid or self.sid in linked)
                    and type(stamp) is int and type(uri.get("fsPath")) is str and uri["fsPath"]
                    and uri.get("scheme","file") == "file", "unrelated plan")
            raw = self._bound(row, 2 << 20)
            text = raw.decode("utf-8-sig")
            token = "selected-" + str(len(virtual))
            virtual[token] = text
            chosen[pid] = dict(createdBy=self.sid, lastUpdatedAt=stamp, uri=dict(fsPath=token))
            self.package["plans"].append(dict(id=pid, entry=entry, **self._value(row,raw)))
        # The adapter's Path is deliberately a closed in-memory view. Never
        # hand the original adapter an actual registry path or filesystem API.
        def virtual_path(token):
            return SimpleNamespace(exists=lambda:token in virtual,
                                   read_text=lambda encoding:virtual[token])
        reader["Path"] = virtual_path
        latest = max(chosen.values(), key=lambda item:item["lastUpdatedAt"])
        self.plan_body = reader["_strip_cursor_plan_frontmatter"](virtual[latest["uri"]["fsPath"]])
        require(self.plan_body, "empty selected plan")
        memory.execute("INSERT INTO ItemTable VALUES(?,?)",
                       ("composer.planRegistry", json.dumps(chosen)))

    def edit(self, db, memory, bid, tool):
        if tool["name"] != "edit_file_v2":
            return
        result = tool["result"]
        detail = arc._json(result.encode()) if result.lstrip().startswith("{") else {}
        self.saw_edits[bid] = result
        for field in ("beforeContentId", "afterContentId"):
            key = detail.get(field)
            if not key:
                continue
            require(type(key) is str, "invalid content key")
            self.keys.add(key)
            ref = self.contents.get((key,))
            if ref is None:
                continue
            require(CONTENT.fullmatch(key), "not a Cursor content record")
            if "_bound" not in ref:
                rows = db.execute("SELECT key,value FROM main.cursorDiskKV WHERE key=? LIMIT 2",
                                  (key,)).fetchall()
                require(len(rows) == 1 and rows[0][0] == key, "missing or ambiguous content")
                value = rows[0][1]
                raw = _bytes(value)
                require(type(raw) is bytes and len(raw) <= 8 << 20, "invalid content")
                self.package["contents"].append(dict(key=key,
                    type="text" if isinstance(value,str) else "blob", **self._value(ref,raw)))
                try:
                    text = raw.decode("utf8")
                except UnicodeDecodeError:
                    text = None
                if text is None or "\x00" in text:
                    self.binary.add(key)
                else:
                    memory.execute("INSERT INTO cursorDiskKV VALUES(?,?)", (key,text))
                self.contents[(key,)] = dict(ref,_bound=text)
            if field == "afterContentId":
                if key in self.binary:
                    self.binary_writes.add(bid)
                else:
                    self.pinned_after[bid] = self.contents[(key,)]["_bound"]

    def attachments(self, bid, bubble):
        images = []
        context = bubble.get("context") or {}
        for field in FIELDS:
            seq = context.get(field.split(".")[1]) if "." in field and isinstance(context,dict) else bubble.get(field)
            if not seq:
                continue
            if type(seq) is not list:
                self.unbound_files += 1
                continue
            for index, entry in enumerate(seq):
                row = self.files.pop((bid,field,index), None)
                if row is None:
                    self.unbound_files += 1
                    continue
                link = _reference(entry)
                require(type(link) is str and link.strip() and len(link) <= 4096,
                        "unrecognized attachment reference")
                image = field in ("images","context.selectedImages")
                raw = self._bound(row, 5 << 20)
                saved = self._value(row,raw)
                if image:
                    mime = media._MIME[row["file"].rsplit(".",1)[-1].lower()]
                    require({"image/png":raw.startswith(b"\x89PNG\r\n\x1a\n"),
                             "image/jpeg":raw.startswith(b"\xff\xd8\xff"),
                             "image/gif":raw.startswith((b"GIF87a",b"GIF89a")),
                             "image/webp":raw[:4]==b"RIFF" and raw[8:12]==b"WEBP"}[mime],
                            "invalid bound image")
                    images.append(dict(kind="image",data=dict(source=dict(
                        type="base64", media_type=mime, data=saved["value"]))))
                self.package["attachments"].append(dict(bubbleId=bid, field=field,index=index,
                    reference=link, kind="image" if image else "file", **saved))
        return images

    def summary(self):
        require(not self.files and all("_bound" in v for v in self.contents.values()),
                "unreferenced Cursor asset")
        return dict(contentRecords=len(self.package["contents"]), binaryContents=len(self.binary),
                    missingContentRefs=len(self.keys)-len(self.contents),
                    plans=len(self.plans), missingPlans=len(self.plan_ids-{k[0] for k in self.plans}),
                    unboundPlanCall=bool(self.plan_calls and not self.plans),
                    attachments=len(self.package["attachments"]), unboundAttachments=self.unbound_files,
                    assetBytes=self.size)
