"""Rehearse the pinned Claude normalizer on an in-memory copy. No session output.

normalizeReview = {originalRoot, root, file, sha256, closed:true}. Only a single,
explicitly closed export under an owner-marked offline root is accepted.
"""
import argparse
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
from types import SimpleNamespace
import uuid

from native import require
from original_matrix import _catalogue, _verify
from original_read import _input, _unique
from resources import _direct, _owned, _path
from transfer import _git

_REPO = "MisterBrookT/codex2claude"
_REV = "5fef0ef2115652b7c43b7b692d3e678b0b9f9202"
_PIN = "51b949b3c6dd6ecb84d79d96511bf90daf799ea91eaf9986c6b3f2d97d20ba0b"
_MAX = 1048576
_VIRTUAL = "closed.jsonl"


def _source(parent):
    row = _catalogue()["sources"][_REPO]
    require(row["revision"] == _REV and row["license"] == "MIT", "unexpected normalizer")
    _verify(parent, _REPO, row, False)
    code = _git(parent / _REPO.replace("/", "--"), "cat-file", "blob",
                _REV + ":bin/normalize-claude.py")
    require(hashlib.sha256(code).hexdigest() == _PIN, "normalizer drift")
    return code


def _validate_tree(obj, depth=0):
    require(depth <= 48, "export nesting")
    if isinstance(obj, dict):
        for value in obj.values():
            _validate_tree(value, depth + 1)
    elif isinstance(obj, list):
        for value in obj:
            _validate_tree(value, depth + 1)
    elif isinstance(obj, float):
        require(math.isfinite(obj), "invalid number")


def _rows(text):
    lines = text.split("\n")
    require(len(lines) <= 4097, "too many records")
    rows = [json.loads(line, object_pairs_hook=_unique) for line in lines if line.strip()]
    require(0 < len(rows) <= 4096, "invalid record count")
    _validate_tree(rows)
    sessions, messages = set(), 0
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("type"), str), "record expected")
        if "sessionId" in row:
            require(isinstance(row["sessionId"], str) and row["sessionId"].strip(), "session ID")
            sessions.add(row["sessionId"])
        if row["type"] in ("user", "assistant"):
            require(isinstance(row.get("message"), dict) and row.get("sessionId")
                    and isinstance(row["message"].get("content"), (str, list)), "Claude message")
            messages += 1
        if row.get("uuid") is not None:
            require(isinstance(row["uuid"], str), "invalid identifier")
    require(messages and len(sessions) == 1, "single Claude export required")
    return rows


class _Parser(argparse.ArgumentParser):
    def __init__(self):
        super().__init__(prog="normalize-claude.py")

    def parse_args(self):
        return super().parse_args([_VIRTUAL])


def _rehearse(code, text):
    # The unmodified, digest-bound program expects argv and rewrites its argument.
    # Supply both streams in memory. Never change process argv, builtins or sys.modules.
    result = io.StringIO()

    class Output(io.StringIO):
        def __exit__(self, *exc):
            result.write(self.getvalue())
            return super().__exit__(*exc)

    def opened(name, mode="r"):
        require(name == _VIRTUAL and mode in ("r", "w"), "unexpected virtual operation")
        return io.StringIO(text) if mode == "r" else Output()

    modules = dict(json=json, uuid=uuid, argparse=SimpleNamespace(ArgumentParser=_Parser))
    allowed = dict(__import__=lambda name, *args: modules[name], open=opened, print=lambda *_: None,
                   str=str, list=list, dict=dict, isinstance=isinstance, len=len, any=any)
    exec(compile(code, "normalize-claude.py", "exec"), {"__builtins__": allowed})
    return _rows(result.getvalue())


def _changes(before, after, counts):
    if isinstance(before, list) and isinstance(after, list):
        for a, b in zip(before, after, strict=True):
            _changes(a, b, counts)
    elif isinstance(before, dict) and isinstance(after, dict):
        if before.get("type") in ("input_image", "output_image"):
            counts["omittedImages" if after.get("type") == "text" else "mappedImages"] += 1
        if after.get("type") == "text" and before.get("type") in (
                "text", "input_text", "output_text", "summary_text"):
            counts["retaggedText"] += int(before["type"] != "text")
            counts["discardedTextFields"] += len(before.keys() - after.keys())
        for key in before.keys() & after.keys():
            _changes(before[key], after[key], counts)


def _compare(rows, output):
    nodes = [r for r in rows if r["type"] in ("user", "assistant", "system")]
    require(0 < len(output) <= len(nodes), "unexpected normalized shape")
    counts = dict(inputRows=len(rows), outputRows=len(output), removedNonNodes=len(rows)-len(nodes),
                  removedLeading=len(nodes)-len(output), generatedUuids=0, changedParents=0,
                  generatedRequests=0, generatedPrompts=0, generatedMessageIds=0,
                  insertedModels=0, insertedUsage=0, changedVersions=0, duplicateUuids=0,
                  omittedImages=0, mappedImages=0, retaggedText=0, discardedTextFields=0,
                  replacedParentLinks=0)
    seen, previous = set(), None
    for old, new in zip(nodes[-len(output):], output, strict=True):
        require(old["type"] == new["type"] and new["parentUuid"] == previous
                and (not old.get("uuid") or old["uuid"] == new["uuid"]), "unexpected relinking")
        counts["duplicateUuids"] += int(new["uuid"] in seen)
        seen.add(new["uuid"])
        counts["generatedUuids"] += int(not old.get("uuid"))
        counts["changedParents"] += int("parentUuid" not in old or old["parentUuid"] != previous)
        counts["replacedParentLinks"] += int(bool(old.get("parentUuid")) and old["parentUuid"] != previous)
        counts["changedVersions"] += int(old.get("version") != new["version"])
        previous = new["uuid"]
        if old["type"] == "assistant":
            counts["generatedRequests"] += int("requestId" not in old)
            counts["generatedMessageIds"] += int("id" not in old["message"])
            counts["insertedModels"] += int("model" not in old["message"])
            counts["insertedUsage"] += int("usage" not in old["message"])
        if old["type"] == "user":
            counts["generatedPrompts"] += int("promptId" not in old)
        _changes(old, new, counts)
    return counts


def run(plan, action):
    require(action == "normalize-review", "read-only normalization required")
    cfg = plan.get("normalizeReview")
    require(isinstance(cfg, dict) and set(cfg) == {"originalRoot", "root", "file", "sha256", "closed"}
            and cfg["closed"] is True and all(isinstance(cfg[k], str)
            for k in ("originalRoot", "root", "file", "sha256"))
            and re.fullmatch("[0-9a-f]{64}", cfg["sha256"])
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,112}\.jsonl", cfg["file"]),
            "explicit closed export required")
    root = _path(cfg["root"])
    require(not {p.casefold() for p in root.parts} & {".codex", ".claude", ".gemini", ".git",
            ".agents", ".antigravity", ".config", "windowsapps"}
            and not any(root.is_relative_to(Path(os.environ[k]).resolve()) for k in
                        ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME") if os.environ.get(k)),
            "offline export only")
    _owned(_direct(root, True), plan["owner"])
    path = root / _path(cfg["file"], True)
    raw = _input(path, cfg["sha256"], _MAX)
    try:
        text = raw.decode("utf8")
        rows = _rows(text)
    except (ValueError, RecursionError, TypeError):
        raise ValueError("invalid or mixed Claude export") from None
    code = _source(_direct(_path(cfg["originalRoot"]), True))
    try:
        counts = _compare(rows, _rehearse(code, text))
    except (ValueError, TypeError, RecursionError, KeyError, AttributeError):
        raise ValueError("normalization rehearsal failed") from None
    require(_input(path, cfg["sha256"], _MAX) == raw, "export changed")
    return dict(counts=counts, revision=_REV, sourceSha256=cfg["sha256"],
                applied=False, generatedFieldsAdopted=False)
