"""Read-only Claude active-branch loss estimate, using the original generic estimator.

resumeLoss = {originalRoot, root, file, sha256, closed:true, windowTokens,
              budgetShare, pinnedRecentTurns}. No GPT tokenizer, client or writer.
Budget results concern the original rule plan before target serialization.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from google_packages import NODE, NODE_PIN
from native import windows_root, require, sha
from normalize_review import _rows
from original_matrix import _catalogue, _verify
from original_read import _input
from resources import _direct, _owned, _path
from transfer import _git

_REPO = "alexei-led/resume-from"
_REV = "93c4fd87f540d136b77e9dc460e094204fe25480"
_LIMIT = 1048576
_PINS = {
    "adapters/json": "7ffd07e8def6ddccda7ddb52d374d5a4cb38c42853252ca744607aeb247b76c3",
    "adapters/redaction": "da6097a25d71c1a88312d186769f363d7b8b1ece3b91bbb4bcb85871c7ab2940",
    "adapters/text": "1b8d3a511c087515f99fd84fda4b18b723be9c42e44ff77957b28e609c182cd7",
    "adapters/claude-code/entries": "4adc829706dbb547dcc97943b486fb63c4866d4b152dcedc3e92d3c8a3f99105",
    "adapters/claude-code/reader": "e818279f6dc32718fec7d6967134f7c39e307c95ebe7c3a38e514f6e99970976",
    "platform/tokens/estimator": "1fd5b8f0f89a5aa4af9467a56b51d18239f620fa36ae58fcfcc87af0de0c1db6",
    "import/transfer/rules": "6ec64bf2170c8ee89b8eee6277b0c63692943ca2bf87630aa7eea8b293bf323a",
}


def _original(parent):
    row = _catalogue()["sources"][_REPO]
    require(row["revision"] == _REV and row["license"] == "MIT", "unexpected loss reader")
    _verify(parent, _REPO, row, False)
    parts = ['import {isAbsolute} from "node:path";']
    for name, pin in _PINS.items():
        raw = _git(parent / _REPO.replace("/", "--"), "cat-file", "blob", _REV + ":src/" + name + ".ts")
        require(hashlib.sha256(raw).hexdigest() == pin, "loss reader source drift")
        code = raw.decode("utf8")
        if name.endswith("/entries"):
            code = "const asObject = asRecord;\n" + code[code.index("export const ENTRY_TYPE_USER"):]
        elif name.endswith("/reader"):
            # Omit profile discovery, filesystem imports and file-based session operations.
            code = code[code.index("export const DROPPED_MARKER"):code.index("/** One row from one session")]
        elif name.endswith("/estimator"):
            # The generic family needs no external tokenizer or encoder fallback.
            code = code[code.index("const BYTES_PER_TOKEN"):code.index("/**\n * Where the segment")]
            code += "\nexport {heuristicCount};"
        parts.append(code)
    return "\n".join(parts)


# Trusted modules are sent separately from the JSONL value. No transcript byte enters
# the TypeScript compiler. Only the aggregate projection crosses the worker boundary.
_WORKER = r"""
import {readFileSync} from "node:fs";
import {stripTypeScriptTypes} from "node:module";
const {code,text,config,windowTokens} = JSON.parse(readFileSync(0,"utf8"));
const lib = await import("data:text/javascript;base64," +
    Buffer.from(stripTypeScriptTypes(code)).toString("base64"));
const read = lib.readSessionText(text);
if (read.unreadable !== null) throw Error("unreadable chain");
const session = {turns:read.turns,provenance:{
  ref:{agent:"claude-code",home:"",id:""},title:"",startedAt:"",updatedAt:"",
  repo:{commit:null,branch:null,changedPaths:read.changedPaths}
}};
const plan = lib.createTransferRules().apply(session,{agent:"codex",home:"",windowTokens},
                                             config,{estimate:lib.heuristicCount});
const pins = new Set(plan.pins.map(p => p.index));
const kept = new Set(plan.turns.map(t => t.index));
const drops = reason => plan.drops.filter(d => d.reason === reason).length;
const pinCount = reason => plan.pins.filter(p => p.reason === reason).length;
const retainedBodies = plan.turns.filter(t => t.toolCall?.bodyDropped).length;
if (plan.keptTurnCount + plan.droppedTurnCount !== read.turns.length ||
    [...pins].some(i => !kept.has(i)) ||
    plan.turns.some(t => t.toolCall?.bodyDropped && !t.toolCall.outcomeLine.endsWith(lib.DROPPED_MARKER)))
  throw Error("unexpected plan");
const blocked = plan.blockedReason !== null;
const counts = {
  sourceTurns:read.turns.length, skipped:read.skipped, keptTurns:plan.keptTurnCount,
  budgetDrops:drops("budget"), brokenTailDrops:drops("broken-tail"),
  omittedBodies:plan.bodiesDropped, keptBodyMarkers:retainedBodies,
  unansweredKept:plan.turns.filter(t => t.toolCall?.resultRecorded === false).length,
  changedPaths:plan.provenance.repo.changedPaths.length, pinnedTurns:pins.size,
  firstRequestPins:pinCount("first-request"), recentPins:pinCount("recent-turn"),
  summaryPins:pinCount("summary"), mutatingPins:pinCount("changed-files"),
  estimatedTokens:plan.estimatedTokens,budgetTokens:plan.budgetTokens
};
const blockReason = !blocked ? null : plan.keptTurnCount ? "pinned-over-budget" :
                    counts.budgetDrops ? "budget-empty" : "no-importable-turns";
process.stdout.write(JSON.stringify({counts,blocked,blockReason}));
"""


def run(plan, action):
    require(action == "loss-review", "read-only loss review required")
    cfg = plan.get("resumeLoss")
    require(isinstance(cfg, dict) and set(cfg) == {"originalRoot", "root", "file", "sha256", "closed",
            "windowTokens", "budgetShare", "pinnedRecentTurns"} and cfg["closed"] is True
            and all(isinstance(cfg[k], str) for k in ("originalRoot", "root", "file", "sha256"))
            and re.fullmatch("[0-9a-f]{64}", cfg["sha256"])
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,112}\.jsonl", cfg["file"]),
            "explicit closed export required")
    require(type(cfg["windowTokens"]) is int and 1 <= cfg["windowTokens"] <= 2**31-1
            and type(cfg["budgetShare"]) in (int, float) and 0 < cfg["budgetShare"] <= 1
            and type(cfg["pinnedRecentTurns"]) is int and 0 <= cfg["pinnedRecentTurns"] <= 2**31-1,
            "invalid budget")
    system_root = windows_root("The pinned Node.js runtime for loss-review")
    root = _path(cfg["root"])
    require(not {p.casefold() for p in root.parts} & {".codex", ".claude", ".gemini", ".git",
            ".agents", ".antigravity", ".config", "windowsapps"}
            and not any(root.is_relative_to(Path(os.environ[k]).resolve()) for k in
                        ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME") if os.environ.get(k)),
            "offline export only")
    _owned(_direct(root, True), plan["owner"])
    path = root / _path(cfg["file"], True)
    raw = _input(path, cfg["sha256"], _LIMIT)
    try:
        text = raw.decode("utf8")
        rows = _rows(text)
        require(not any(row["type"] in ("response_item", "session_meta", "event_msg") for row in rows),
                "mixed export")
    except (ValueError, RecursionError, TypeError):
        raise ValueError("invalid or mixed Claude export") from None
    require(sha(NODE) == NODE_PIN, "Node runtime drift")
    code = _original(_direct(_path(cfg["originalRoot"]), True))
    config = {k: cfg[k] for k in ("budgetShare", "pinnedRecentTurns")}
    payload = json.dumps(dict(code=code, text=text, config=config, windowTokens=cfg["windowTokens"]),
                         ensure_ascii=False).encode()
    try:
        proc = subprocess.run([NODE, "--permission", "--no-warnings", "--input-type=module", "-e", _WORKER],
                              cwd=NODE.parent, input=payload, capture_output=True, timeout=15,
                              env={"SystemRoot": system_root})
    except subprocess.TimeoutExpired:
        raise ValueError("loss review timed out") from None
    require(proc.returncode == 0, "unreadable active chain or loss review failed")
    require(_input(path, cfg["sha256"], _LIMIT) == raw, "export changed")
    return dict(json.loads(proc.stdout), revision=_REV, sourceSha256=cfg["sha256"],
                estimator="generic-heuristic", target="codex", transferred=False)
