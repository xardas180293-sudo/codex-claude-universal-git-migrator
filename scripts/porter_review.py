"""Read-only pairing review for one closed, owner-marked Codex or Claude export.

porterReview = {originalRoot, root, file, sha256, closed:true, source:"codex"|"claude"}.
No adapter or writer is loaded. Results describe the parser and in-memory cleanup
only. A positive pairing review says nothing about client import or resumption.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from google_packages import NODE, NODE_PIN
from native import windows_root, require, sha
from original_matrix import _catalogue, _verify
from original_read import _input, _unique
from resources import _direct, _owned, _path
from transfer import _git

_REPO = "liwala/session-porter"
_REV = "c973b70d3384e7676375f1186187c4549f172279"
_PINS = {
    "transcript": "cc21243a5daaa81514c4d3169c22c72762e03252915feab9a7a1495ae456f2fc",
    "transfer": "827c0fe5ad98b6a8d8b0e3c03f386ae27fbc7934b9c0764fcd78c5328406c90e",
}
_LIMIT = 1048576


def _original(parent):
    row = _catalogue()["sources"][_REPO]
    require(row["revision"] == _REV and row["license"] == "MIT", "unexpected porter binding")
    _verify(parent, _REPO, row, False)
    parts = []
    for name, pin in _PINS.items():
        raw = _git(parent / _REPO.replace("/", "--"), "cat-file", "blob", _REV + ":src/" + name + ".ts")
        require(hashlib.sha256(raw).hexdigest() == pin, "porter source drift")
        code = raw.decode("utf8")
        if name == "transfer":
            # Exclude profile imports, adapters, handoff construction and session lookup.
            code = code[code.index("export function cleanForTransfer"):code.index("/**\n * Find a session")]
        parts.append(code)
    return "\n".join(parts)


# Observe surviving entries by ordinal. Do not infer native pairings from equal output
# strings: several parallel calls can return the same text or an empty result.
_WORKER = r"""
import {readFileSync} from "node:fs";
import {stripTypeScriptTypes} from "node:module";
const js = stripTypeScriptTypes(ORIGINAL);
const {parseTranscript,cleanForTransfer} =
  await import("data:text/javascript;base64," + Buffer.from(js).toString("base64"));
const {text,source,target} = JSON.parse(readFileSync(0,"utf8"));
const entries = parseTranscript(text,source);
const tagged = entries.map((entry,index) => ({...entry,index}));
const cleaned = cleanForTransfer({agent:source,entries:tagged},target);
if (cleaned.agent !== target || !entries.length) throw Error();
const kept = new Set(cleaned.entries.map(e => e.index));
const isResult = e => e?.type === "tool" && e.tool?.originalName === "__result__";
const isCall = e => e?.type === "tool" && !isResult(e);
const counts = {
  parsedEntries:entries.length, cleanedEntries:cleaned.entries.length,
  parsedDialogue:entries.filter(e => ["user","assistant"].includes(e.type)).length,
  parsedCalls:entries.filter(isCall).length, parsedResults:entries.filter(isResult).length,
  consumedResults:0, sameIdPairs:0, mismatchedPairs:0, unverifiedPairs:0,
  standaloneResults:0, syntheticOutputs:0, emptyResultsReplaced:0, removedCalls:0,
  reorderedEntries:0, changedDialogue:0
};
let previous = -1;
for (const e of cleaned.entries) {
  if (e.index <= previous) counts.reorderedEntries++;
  previous = e.index;
  if (isResult(e)) { counts.standaloneResults++; continue; }
  if (!isCall(e)) {
    if (e.content !== entries[e.index].content || e.type !== entries[e.index].type) counts.changedDialogue++;
    continue;
  }
  const next = entries[e.index+1];
  if (isResult(next) && !kept.has(e.index+1)) {
    counts.consumedResults++;
    if (!e.uuid || !next.uuid) counts.unverifiedPairs++;
    else if (e.uuid === next.uuid) counts.sameIdPairs++;
    else counts.mismatchedPairs++;
    if (!next.tool.output && e.toolOutput === "[No output captured]") counts.emptyResultsReplaced++;
  } else if (e.toolOutput === "[No output captured]") counts.syntheticOutputs++;
}
for (const [i,e] of entries.entries()) {
  if (!kept.has(i) && isCall(e)) counts.removedCalls++;
  if (!kept.has(i) && e.type !== "tool") counts.changedDialogue++;
}
process.stdout.write(JSON.stringify(counts));
"""


def _audit(text, source):
    """Independent source accounting before the original parser can discard blocks."""
    lines = text.split("\n")
    require(len(lines) <= 4097, "too many records")
    rows = [json.loads(line, object_pairs_hook=_unique, parse_constant=lambda _: require(False, "number"))
            for line in lines if line.strip()]
    require(0 < len(rows) <= 4096 and all(isinstance(r, dict) and isinstance(r.get("type"), str)
                                         for r in rows), "invalid records")
    calls, results, sessions = {}, {}, set()
    counts = dict(sourceCalls=0, sourceResults=0, duplicateCallIds=0, duplicateResultIds=0,
                  missingIds=0, unsupportedToolRows=0, sourceDialogue=0, textAfterTool=0)
    position = 0
    from collections import Counter
    events, messages = Counter(), Counter()

    def observe(call, key):
        nonlocal position
        position += 1
        counts["sourceCalls" if call else "sourceResults"] += 1
        if not isinstance(key, str) or not key.strip():
            counts["missingIds"] += 1
            return
        table = calls if call else results
        if key in table:
            counts["duplicateCallIds" if call else "duplicateResultIds"] += 1
        else:
            table[key] = position

    for idx, row in enumerate(rows):
        kind = row["type"]
        if source == "codex":
            if idx == 0:
                require(kind == "session_meta" and isinstance(row.get("payload"), dict)
                        and isinstance(row["payload"].get("id"), str) and row["payload"]["id"].strip(),
                        "Codex header required")
                continue
            require(kind not in ("session_meta", "assistant", "user") and "role" not in row,
                    "unexpected Codex row")
            if kind == "event_msg" and isinstance(row.get("payload"), dict):
                role = {"user_message":"user", "agent_message":"assistant"}.get(row["payload"].get("type"))
                if role:
                    body = row["payload"].get("message")
                    require(isinstance(body, str), "Codex event text")
                    events[role, body] += 1
            if kind != "response_item":
                continue
            payload = row.get("payload")
            require(isinstance(payload, dict) and isinstance(payload.get("type"), str), "Codex item")
            tag = payload["type"]
            if tag == "message" and payload.get("role") in ("user", "assistant"):
                content = payload.get("content")
                if isinstance(content, list) and any(isinstance(c, dict) and c.get("text") and
                        c.get("type") in ("input_text", "output_text", "text") for c in content):
                    body = "\n".join(c["text"] for c in content if isinstance(c, dict) and
                                     c.get("type") in ("input_text", "output_text", "text") and
                                     isinstance(c.get("text"), str))
                    messages[payload["role"], body] += 1
            if tag in ("function_call", "function_call_output"):
                observe(tag == "function_call", payload.get("call_id"))
            elif "call" in tag or "tool" in tag:
                counts["unsupportedToolRows"] += 1
        else:
            require(kind not in ("session_meta", "response_item", "event_msg") and "role" not in row,
                    "unexpected Claude row")
            if "sessionId" in row:
                require(isinstance(row["sessionId"], str) and row["sessionId"].strip(), "Claude session")
                sessions.add(row["sessionId"])
            if kind not in ("user", "assistant"):
                continue
            require(row.get("sessionId") and isinstance(row.get("message"), dict), "Claude message")
            content = row["message"].get("content")
            require(isinstance(content, (str, list)), "Claude content")
            if isinstance(content, str):
                counts["sourceDialogue"] += 1
            else:
                has_text = seen_tool = False
                for block in content:
                    require(isinstance(block, dict) and isinstance(block.get("type"), str), "Claude block")
                    if block["type"] == "text" and block.get("text"):
                        has_text = True
                        counts["textAfterTool"] += int(seen_tool)
                    if block["type"] in ("tool_use", "tool_result"):
                        seen_tool = True
                    if block["type"] == "tool_use":
                        observe(True, block.get("id"))
                    elif block["type"] == "tool_result":
                        observe(False, block.get("tool_use_id"))
                    elif "tool" in block["type"]:
                        counts["unsupportedToolRows"] += 1
                counts["sourceDialogue"] += int(has_text)
    if source == "codex":
        counts["sourceDialogue"] = sum((events | messages).values())
        counts["unparsedAgentEvents"] = sum(n for (role, _), n in (events - messages).items()
                                           if role == "assistant")
    require(source == "codex" or len(sessions) == 1, "single session required")
    counts.update(callsWithoutResult=len(calls.keys()-results.keys()),
                  orphanResults=len(results.keys()-calls.keys()),
                  resultsBeforeCall=sum(results[k] < calls[k] for k in calls.keys() & results.keys()))
    return counts


def run(plan, action):
    require(action == "porter-review", "read-only review required")
    cfg = plan.get("porterReview")
    require(isinstance(cfg, dict) and set(cfg) == {"originalRoot", "root", "file", "sha256", "closed", "source"}
            and cfg["closed"] is True and cfg["source"] in ("claude", "codex")
            and all(isinstance(cfg[k], str) for k in ("originalRoot", "root", "file", "sha256"))
            and re.fullmatch("[0-9a-f]{64}", cfg["sha256"])
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,112}\.jsonl", cfg["file"]),
            "explicit closed export required")
    system_root = windows_root("The pinned Node.js runtime for porter-review")
    root = _path(cfg["root"])
    require(not {p.casefold() for p in root.parts} & {".codex", ".claude", ".gemini", ".git",
            ".agents", ".antigravity", ".config", "windowsapps"}
            and not any(root.is_relative_to(Path(os.environ[k]).resolve()) for k in
                        ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME") if os.environ.get(k)),
            "offline export only")
    _owned(_direct(root, True), plan["owner"])
    path = root / _path(cfg["file"], True)
    raw = _input(path, cfg["sha256"], _LIMIT)
    source = cfg["source"]
    target = "claude" if source == "codex" else "codex"
    try:
        text = raw.decode("utf8")
        counts = _audit(text, source)
    except (ValueError, RecursionError, TypeError):
        raise ValueError("invalid or mixed porter export") from None
    require(sha(NODE) == NODE_PIN, "Node runtime drift")
    code = _original(_direct(_path(cfg["originalRoot"]), True))
    program = "const ORIGINAL=" + json.dumps(code, ensure_ascii=False) + ";\n" + _WORKER
    payload = json.dumps(dict(text=text, source=source, target=target), ensure_ascii=False).encode()
    try:
        proc = subprocess.run([NODE, "--permission", "--no-warnings", "--input-type=module", "-e", program],
                              cwd=NODE.parent, input=payload, capture_output=True, timeout=15,
                              env={"SystemRoot": system_root})
    except subprocess.TimeoutExpired:
        raise ValueError("porter review timed out") from None
    require(proc.returncode == 0, "porter rejected an empty or unsupported transcript")
    counts.update(json.loads(proc.stdout))
    counts["dialogueCountDifference"] = abs(counts["sourceDialogue"] - counts["parsedDialogue"])
    counts["lostCalls"] = counts["sourceCalls"] - counts["parsedCalls"]
    counts["lostResults"] = counts["sourceResults"] - counts["parsedResults"]
    require(min(counts.values()) >= 0, "unexpected tool classification")
    concerns = [k for k in ("missingIds", "duplicateCallIds", "duplicateResultIds", "unsupportedToolRows",
                "textAfterTool", "dialogueCountDifference",
                "orphanResults", "callsWithoutResult", "resultsBeforeCall", "lostCalls", "lostResults",
                "removedCalls", "reorderedEntries", "changedDialogue", "standaloneResults", "syntheticOutputs",
                "emptyResultsReplaced", "unverifiedPairs", "mismatchedPairs") if counts[k]]
    if counts.get("unparsedAgentEvents"):
        concerns.append("unparsedAgentEvents")
    require(_input(path, cfg["sha256"], _LIMIT) == raw, "export changed")
    return dict(counts=counts, concerns=concerns, revision=_REV, source=source, target=target,
                sourceSha256=cfg["sha256"], transferred=False)
