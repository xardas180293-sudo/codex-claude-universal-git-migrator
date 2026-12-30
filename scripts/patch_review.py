"""Native patch preview and selected offline recovery. Never modify a source tree.

recover binds each output index, exact portable target name and independently
approved after-SHA256. Only these files can enter the new journal/patch-stage.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from configuration import _safe_text, _sensitive_member
from google_packages import NODE, NODE_PIN
from native import windows_root, require, sha
from original_matrix import _catalogue, _verify
from resources import _direct, _owned, _path
import transfer
from transfer import _git

_REPO = "agustif/codex-recover"
_REV = "7fe5e66fe7d07f427adf83a08ad6508704a1337e"
_PIN = "c5b5dd70e8e7397607aafe71e04078cd7d8607e556448fa18cd3dc6548c59c52"
_LIMIT = 1024 * 1024

# The only code loaded here is the verified Git blob. Source material is JSON on stdin.
_RUNNER = r"""
import {readFileSync} from "node:fs";
import {createHash} from "node:crypto";
import {stripTypeScriptTypes} from "node:module";
// Expose the original internal helpers in memory to reject non-unique
// update contexts. The verified source and its matching rules are unchanged.
const ts = stripTypeScriptTypes(ORIGINAL + "\nexport {parseUpdateHunks,indexOfSubsequence};");
const {parseApplyPatch,applyUpdatePatch,parseUpdateHunks,indexOfSubsequence} =
  await import("data:text/javascript;base64," + Buffer.from(ts).toString("base64"));
const {patch,before,patchName,recover} = JSON.parse(readFileSync(0,"utf8"));
const requested = new Map(recover.map(row => [row.index,row]));
const recovered = [];
const digest = text => createHash("sha256").update(text,"utf8").digest("hex");
const check = ok => { if (!ok) throw Error("invalid patch"); };
const parsed = parseApplyPatch(patch);
check(parsed.ok);
const ops = parsed.document.operations;
check(ops.length > 0 && ops.length <= 128);
const pending = new Map(Object.entries(before));
const observed = new Set([patchName.toLowerCase()]);
function bind(name) {
  check(name.length <= 240 && !observed.has(name.toLowerCase()));
  for (const part of name.split("/")) {
    check(/^[A-Za-z0-9_][A-Za-z0-9._-]*$/.test(part) && !part.endsWith(".") &&
          !/^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)/i.test(part));
  }
  observed.add(name.toLowerCase());
}
const counts = {add:0,update:0,delete:0,move:0,matched:0,failed:0};
const hashes = [];
for (const [index,op] of ops.entries()) {
  bind(op.path);
  counts[op.kind]++;
  let prior = null, after = null, output = null;
  if (op.kind === "add") {
    output = op.content; after = digest(output);
  } else {
    check(pending.has(op.path));
    const content = pending.get(op.path);
    pending.delete(op.path);
    prior = digest(content);
    if (op.kind === "update") {
      // The original ignores unrecognised lines and accepts multiple move directives.
      // Refuse ambiguous envelopes before interpreting its rehearsal result.
      const lines = op.patchText.split("\n").slice(1,-1);
      check(lines.every((line,i) => /^[ +\-]/.test(line) || line.startsWith("@@") ||
            (i === 0 && line.startsWith("*** Move to: ")) ||
            (i === lines.length-1 && line === "*** End of File")));
      if (op.moveTo !== undefined) { bind(op.moveTo); counts.move++; }
      const result = applyUpdatePatch(content,op.patchText);
      if (result.ok) {
        counts.matched++; output = result.content; after = digest(output);
        if (requested.has(index)) {
          const priorLines = (content.endsWith("\n") ? content.slice(0,-1) : content).split("\n");
          let cursor = 0;
          for (const {oldLines} of parseUpdateHunks(op.patchText)) {
            const start = indexOfSubsequence(priorLines, oldLines, cursor);
            check(start >= 0 && indexOfSubsequence(priorLines, oldLines, start+1) < 0);
            cursor = start + oldLines.length;
          }
        }
      }
      else counts.failed++;
    }
  }
  if (requested.has(index)) {
    const row = requested.get(index);
    check(output !== null && after === row.sha256 && (op.moveTo ?? op.path) === row.path);
    recovered.push({index,output});
  }
  hashes.push({index,kind:op.kind,beforeSha256:prior,afterSha256:after});
}
check(pending.size === 0 && recovered.length === recover.length);
process.stdout.write(JSON.stringify({counts,hashes,recovered}));
"""


def _input(root, name, pin, remaining):
    require(isinstance(name, str) and len(name) <= 240 and not _sensitive_member(name)
            and all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", part)
                    for part in name.split("/")), "invalid patch input name")
    require(isinstance(pin, str) and re.fullmatch("[0-9a-f]{64}", pin), "missing input pin")
    path = _direct(root / _path(name, True))
    limit = min(_LIMIT, remaining)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit and hashlib.sha256(raw).hexdigest() == pin, "patch input changed or too large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("patch input must be UTF-8") from None
    require(_safe_text(text), "sensitive or host-specific patch input")
    return text, len(raw)


def _source(parent):
    require(sha(NODE) == NODE_PIN, "Node runtime drift")
    row = _catalogue()["sources"][_REPO]
    require(row["revision"] == _REV and row["license"] == "MIT", "unexpected patch original")
    _verify(parent, _REPO, row, False)
    data = _git(parent / _REPO.replace("/", "--"), "cat-file", "blob", _REV + ":src/patch.ts")
    require(hashlib.sha256(data).hexdigest() == _PIN, "patch source drift")
    return data.decode("utf-8")


def _selection(rows):
    require(type(rows) is list and 0 < len(rows) <= 128, "explicit recovery selection required")
    files, dirs, by_index = set(), {}, {}
    for row in rows:
        require(type(row) is dict and set(row) == {"index", "path", "sha256"} and
                type(row["index"]) is int and 0 <= row["index"] < 128 and row["index"] not in by_index
                and type(row["sha256"]) is str and re.fullmatch("[0-9a-f]{64}", row["sha256"]),
                "invalid recovery pin or duplicate operation")
        name = row["path"]
        require(type(name) is str and 0 < len(name) <= 240 and not _sensitive_member(name),
                "unsafe recovery member")
        require(not name.casefold().endswith((".lnk", ".url", ".scf", ".pif", ".exe", ".dll", ".com")),
                "unsafe recovery member")
        parts = name.split("/")
        for i, part in enumerate(parts):
            require(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", part) and not part.endswith(".")
                    and not re.match(r"(?i)(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\\.|$)", part)
                    and part.lower() not in ("autorun.inf", "desktop.ini", "auth.json", "agents.md",
                                             "claude.md", "skill.md", "sessions", "session_index.jsonl"),
                    "unsafe recovery member")
            prefix = "/".join(parts[:i+1])
            key = prefix.lower()
            require(key not in files and dirs.get(key, prefix) == prefix, "overlapping recovery members")
            if i < len(parts)-1:
                dirs[key] = prefix
        require(name.lower() not in dirs and _path(name, True).as_posix() == name,
                "overlapping recovery members")
        files.add(name.lower())
        by_index[row["index"]] = row
    return by_index


def _check_tree(folder, selected):
    """Inspect only selected regular files. Reject unexpected siblings without opening them."""
    transfer._directory(folder)
    members = {row["path"]: row["sha256"] for row in selected.values()}
    dirs = {p.as_posix() for name in members for p in Path(name).parents if p != Path(".")}
    pending = [folder]
    while pending:
        for path in pending.pop().iterdir():
            rel = path.relative_to(folder).as_posix()
            if rel in dirs:
                transfer._ordinary(path, directory=True)
                dirs.remove(rel)
                pending.append(path)
            else:
                require(rel in members and transfer._ordinary(path).st_size <= 2 * _LIMIT and
                        sha(path) == members.pop(rel), "unexpected or changed patch output")
    require(not dirs and not members, "incomplete patch recovery")


def recovery_scope(plan):
    from continuity import _detached_folder
    cfg = plan["patchReview"]
    journal = _detached_folder(plan["journal"])
    root = _detached_folder(cfg["root"])
    original = _direct(_path(cfg["originalRoot"]), True)
    transfer._directory(original)
    for left, right in ((journal, root), (journal, original), (root, original)):
        require(not left.is_relative_to(right) and not right.is_relative_to(left),
                "patch inputs and journal must be disjoint")
    require(not any(os.path.lexists(p / ".git") for p in [journal, *journal.parents]),
            "use an isolated journal outside a checkout")
    return journal


def _existing(plan, action, journal, selected):
    stage, retained = journal / "patch-stage", journal / "patch-retained"
    record = journal / "patch-proof.json"
    if not any(os.path.lexists(p) for p in (stage, retained, record)):
        require(action != "patch-rollback", "no verified patch stage")
        return None
    require(action != "patch-stage", "occupied patch destination")
    require(transfer._ordinary(record).st_size <= 4096 and transfer._owned(record), "invalid patch receipt")
    receipt = json.loads(record.read_bytes())
    require(type(receipt) is dict and receipt.get("plan") == hashlib.sha256(transfer._json(plan)).hexdigest(),
            "foreign patch receipt")
    if os.path.lexists(retained):
        transfer._directory(retained)
        require(not any(p.name != "files" for p in retained.iterdir()), "occupied retention folder")
    target = retained / "files"
    active = os.path.lexists(stage)
    require(active != os.path.lexists(target), "ambiguous patch stage")
    folder = stage if active else target
    require(transfer._identity(folder) == receipt["identity"], "different patch stage")
    _check_tree(folder, selected)
    changed = active and action == "patch-rollback"
    if changed:
        retained.mkdir(mode=0o700, exist_ok=True)
        transfer._directory(retained)
        require(not os.path.lexists(target), "occupied retention folder")
        stage.rename(target)
        require(transfer._identity(target) == receipt["identity"], "different retained patch")
        _check_tree(target, selected)
        active = False
    return dict(applied=False, selected=len(selected), staged=active, retained=not active,
                verified=True, writes=changed)


def run(plan, action):
    require(action in ("patch-review", "patch-stage", "patch-rollback"), "unknown patch action")
    cfg = plan.get("patchReview")
    required = {"originalRoot", "root", "patch", "sha256", "before"}
    require(isinstance(cfg, dict) and required <= cfg.keys() <= required | {"recover"}
            and all(isinstance(cfg[k], str) for k in ("originalRoot", "root", "patch"))
            and cfg["patch"].endswith(".patch") and isinstance(cfg["before"], dict)
            and len(cfg["before"]) <= 128, "explicit patch and before selection required")
    require(action == "patch-review" or "recover" in cfg, "select patch operations explicitly")
    selected = _selection(cfg["recover"]) if "recover" in cfg else {}
    if selected:
        journal = recovery_scope(plan)
        existing = _existing(plan, action, journal, selected)
        if existing is not None:
            return existing
    system_root = windows_root("The pinned Node.js runtime for patch-review")
    root = _direct(_path(cfg["root"]), True)
    require(not any(root.is_relative_to(Path.home() / profile) for profile in (".codex", ".claude", ".agents")),
            "offline patch fixture required")
    _owned(root, plan["owner"])
    patch, _ = _input(root, cfg["patch"], cfg["sha256"], _LIMIT)
    lines = patch.replace("\r\n", "\n").removesuffix("\n").split("\n")
    require(lines[-1] == "*** End Patch" and lines.count("*** End Patch") == 1
            and len(lines) <= 20000 and all("\r" not in line for line in lines), "invalid patch envelope")
    before, remaining = {}, 4 * _LIMIT
    for name, pin in cfg["before"].items():
        text, size = _input(root, name, pin, remaining)
        before[name] = text
        remaining -= size
    source = _source(_direct(_path(cfg["originalRoot"]), True))
    program = "const ORIGINAL=" + json.dumps(source) + ";\n" + _RUNNER
    payload = json.dumps(dict(patch=patch, patchName=cfg["patch"], before=before, recover=list(selected.values())),
                         ensure_ascii=False).encode()
    try:
        proc = subprocess.run([NODE, "--permission", "--no-warnings", "--input-type=module", "-e", program],
                              cwd=NODE.parent, input=payload, capture_output=True, timeout=15,
                              env={"SystemRoot": system_root})
    except subprocess.TimeoutExpired:
        raise ValueError("patch rehearsal timed out") from None
    require(proc.returncode == 0, "patch parsing, binding or rehearsal failed")
    report = json.loads(proc.stdout)
    recovered = report.pop("recovered")
    report.update(revision=_REV, patchSha256=cfg["sha256"], applied=False)
    if not selected:
        return report
    outputs = {}
    for item in recovered:
        row = selected[item["index"]]
        text = item["output"]
        require(_safe_text(text), "sensitive recovered output")
        raw = text.encode("utf-8")
        require(len(raw) <= 2 * _LIMIT and hashlib.sha256(raw).hexdigest() == row["sha256"],
                "recovery output differs")
        outputs[row["path"]] = raw
    require(len(outputs) == len(selected), "incomplete patch selection")
    report.update(selected=len(selected), staged=False, writes=False)
    if action == "patch-review":
        return report
    stage = journal / "patch-stage"
    stage.mkdir(mode=0o700)
    identity = transfer._identity(stage)
    for name, data in outputs.items():
        path = stage / name
        parent = stage
        for part in Path(name).parts[:-1]:
            parent = parent / part
            parent.mkdir(mode=0o700, exist_ok=True)
            transfer._directory(parent)
        with path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    _check_tree(stage, selected)
    require(transfer._identity(stage) == identity, "patch stage identity changed")
    from sessions import create
    create(journal / "patch-proof.json",
           dict(identity=identity, plan=hashlib.sha256(transfer._json(plan)).hexdigest()))
    return dict(report, staged=True, verified=True, writes=True)
