"""Read-only comparison of explicitly selected, owner-bound skill snapshots."""
from collections import defaultdict, deque
import json
import re
import subprocess
from pathlib import PurePosixPath
from configuration import (_document, _project_checks, _markdown, _safe_text, _safe_prose, _digest,
                           _sensitive_member, _LIMIT, _NAME)
from native import windows_root
from resources import _path, _direct, _owned, _check

_VERSION = re.compile(r"[0-9]{1,10}(?:\.[0-9]{1,10}){0,3}(?:[-+][a-zA-Z0-9.-]{1,40})?")


def _health(row, meta, body):
    issues = row["issues"]
    if not meta or meta.get("name") != row["name"] or not meta.get("description", "").strip():
        issues.append("invalid-metadata")
        return
    description = meta["description"]
    if re.match(r"(?i)^TODO\b", description.strip()):
        issues.append("placeholder-description")
    if len(description) > 1024:
        issues.append("long-description")
    if len(body.encode("utf-8")) > 20000:
        issues.append("long-body-review")
    if "version" in meta:
        if _VERSION.fullmatch(meta["version"]) and _safe_text(meta["version"]):
            row["version"] = meta["version"]
        else:
            issues.append("invalid-version")
    if "dependencies" in meta:
        # A local flat list of names, optionally pinned with @version. Never resolve paths.
        dependencies = {}
        for item in meta["dependencies"].split(",", 64):
            name, sep, version = item.strip().partition("@")
            key = name.casefold()
            if (not _NAME.fullmatch(name) or not _safe_text(item) or key in dependencies
                    or len(dependencies) >= 64 or sep and not _VERSION.fullmatch(version)):
                issues.append("invalid-dependencies")
                return
            dependencies[key] = version or None
        row["_requested"] = dependencies


def _dependencies(rows):
    for key, row in rows.items():
        requested = row.pop("_requested", {})
        states = row["dependencies"] = {}
        for name, version in requested.items():
            peer = rows.get(name)
            if not peer:
                # Do not expose names outside the selected inventory.
                row["unselectedDependencies"] += 1
                continue
            state = ("self" if name == key else
                     "unverified" if not peer["metadataValid"] else
                     "present" if not version else
                     "unknown-version" if not peer["version"] else
                     "matched" if version == peer["version"] else "version-mismatch")
            states[name] = state
            if state not in {"present", "matched"}:
                row["issues"].append("dependency-" + state + ":" + name)
        if row["unselectedDependencies"]:
            row["issues"].append("dependency-not-selected")


def _version_diff(src, dst):
    a, b = ((row or {}).get("version") for row in (src, dst))
    if not a or not b:
        return "unknown"
    if a == b:
        return "equal"
    if not all(re.fullmatch(r"[0-9.]+", v) for v in (a, b)):
        return "different"
    x, y = (tuple(map(int, v.split("."))) for v in (a, b))
    if len(x) != len(y):
        return "different"
    return "different" if x == y else "source-newer" if x > y else "peer-newer"

def _config(spec):
    """Fixed project filename only. Keep settings, commands and paths inside this process."""
    if "projectConfigSha256" not in spec:
        return None
    path = _direct(_path(spec["root"]) / "skills.config.json")
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    _check(len(raw) <= _LIMIT and _digest(raw) == spec["projectConfigSha256"],
           "project configuration changed or too large")
    checks = _project_checks(raw)
    text = raw.decode("utf-8-sig")
    obj = _document(text, False)
    project, docs = obj.get("project", {}), obj.get("docs", {})
    _check(isinstance(project, dict) and project.keys() <= {"name"} and
           ("name" not in project or isinstance(project["name"], str) and project["name"].strip()),
           "invalid project")
    _check(isinstance(docs, dict) and docs.keys() <= {"entry", "conventions", "layout", "grammar"},
           "invalid docs")
    for field in ("entry", "conventions"):
        if field in docs:
            value = docs[field]
            _check(isinstance(value, str) and value.endswith(".md") and
                   not value.startswith(("/", "-")) and "\\" not in value and ":" not in value
                   and not set(value.split("/")) & {"", ".", ".."} and "\0" not in value,
                   "invalid documentation path")
    checked = {k: obj[k] for k in ("commands", "workspace", "coverage", "project") if k in obj}
    if "docs" in obj:
        checked["docs"] = {k: docs[k] for k in ("entry", "conventions") if k in docs}
    checks["uncheckedFields"] -= len(obj.keys() & {"project", "docs"})
    checks["uncheckedFields"] += len(docs.keys() & {"layout", "grammar"})
    return text, checks, checked


def _impact(left, right):
    """Shortest reverse dependency distance from a changed or one-sided selection."""
    keys = left.keys() | right.keys()
    distance = {k: 0 for k in keys if k not in left or k not in right
                or left[k]["members"] != right[k]["members"]}
    queue = deque(distance)
    consumers = defaultdict(set)
    for rows in (left, right):
        for key, row in rows.items():
            for dependency in row["dependencies"]:
                consumers[dependency].add(key)
    while queue:
        key = queue.popleft()
        for consumer in consumers[key]:
            if consumer not in distance:
                distance[consumer] = distance[key] + 1
                queue.append(consumer)
    return distance


def _cycles(rows):
    # Iterative SCC pass, including inventories deeper than Python's call stack.
    parents = defaultdict(list)
    for key, row in rows.items():
        for dep in row["dependencies"]:
            parents[dep].append(key)
    seen, order = set(), []
    for key in rows:
        stack = [(key, False)]
        while stack:
            name, done = stack.pop()
            if done:
                order.append(name)
            elif name not in seen:
                seen.add(name)
                stack.append((name, True))
                stack.extend((dep, False) for dep in rows[name]["dependencies"])
    while order:
        stack, group = [order.pop()], []
        while stack:
            name = stack.pop()
            if name in seen:
                seen.remove(name)
                group.append(name)
                stack.extend(parents[name])
        if len(group) > 1:
            for name in group:
                rows[name]["issues"].append("dependency-cycle")


def _originals(root, rows, documents, configs, compare):
    """Execute pinned pure functions only. Plan data travels over stdin, never as code."""
    from google_packages import NODE, NODE_PIN
    from native import sha
    from original_matrix import _catalogue, _verify
    from transfer import _git

    _check(isinstance(root, str), "explicit Git mirror root required")
    system_root = windows_root("The pinned Node.js runtime for skill-compare")
    _check(sha(NODE) == NODE_PIN, "Node runtime drift")
    parent = _direct(_path(root), True)
    catalogue = _catalogue()["sources"]
    revisions = {}

    def blob(repo, path, pin):
        row = catalogue[repo]
        if repo not in revisions:
            _check(row["license"] == "MIT", "unexpected original license")
            _verify(parent, repo, row, False)
            revisions[repo] = row["revision"]
        data = _git(parent / repo.replace("/", "--"), "cat-file", "blob", revisions[repo] + ":" + path)
        _check(_digest(data) == pin, "original function changed")
        return data.decode()

    sync = "ryanreh99/skills-sync"
    health = blob(sync, "src/domain/doctor/skill-health.js",
                  "9dcda536f240b0e0a12eee1cb2102622ad7f7e569154e9b27c2ffb1bc7e928b8")
    code = [health]
    if compare:
        drift = blob(sync, "src/infra/internal/agent-drift.js",
                     "adb767fc41a4ef132a17597b4d8d1200a4e1130064974b1d3aafb6743eb3cd76").splitlines()
        shared = blob(sync, "src/shared/text.js",
                      "669a2c1269afab85be83f74357ef8dca18b7ffd959aa21e1ecd9119d5f74a357").splitlines()
        # sortStrings, hasSameHash, severities, compareEntity and the skill issue constructors.
        code.extend([*shared[10:13], drift[25], drift[200], *drift[285:313], *drift[446:],
                     "const skillIssues = {", *drift[48:72], "};"])
    if configs:
        parser = blob("supermodo/skills", "skills/config/scripts/jsonc.ts",
                      "34989919b999623e6c1d5e15502e988ee5362bcc1196977c1c43864495bf6e67")
        code.append("import {stripTypeScriptTypes} from 'node:module';"
                    "const {parseJsonc}=await import('data:text/javascript;base64,'+"
                    "Buffer.from(stripTypeScriptTypes(" + json.dumps(parser) + ")).toString('base64'));")
    code.append("""
import { readFileSync } from 'node:fs';
const input = JSON.parse(readFileSync(0, 'utf8'));
const out = {health: [], drift: [], configs: []};
for (const doc of input.documents) {
  const h = checkSkill({...doc, isManualOnly: false, agentsWithoutManualOnly: []});
  out.health.push({bodyTokens: h.bodyTokens, listingTokens: h.listingTokens,
                   issues: h.issues.map(({code, severity}) => ({code, severity}))});
}
if (input.compare) {
  const [expected, installed] = input.sides.map(items => new Map(items));
  const result = await compareEntity({name:'skills', expected:()=>expected, installed:()=>installed,
      isSame:hasSameHash, ...skillIssues}, {agent:{tool:'peer',paths:{}},isKeptOwn:()=>false});
  out.drift = result.issues.map(({skillPath,code,severity})=>[skillPath,code,severity]);
  out.error = hasErrorDrift({parseErrors:[],classes:result.issues});
}
for (const text of input.configs) {
  const obj = parseJsonc(text);
  out.configs.push([obj.configVersion, Object.keys(obj.commands ?? {}).length]);
}
process.stdout.write(JSON.stringify(out));
""")
    sides = [[[key, dict(name=key, hash=_digest(json.dumps(row["members"], sort_keys=True).encode()))]
              for key, row in side.items()] for side in rows]
    payload = dict(documents=[doc for row, doc in documents], compare=compare, sides=sides,
                   configs=[value[0] for value in configs.values()])
    try:
        proc = subprocess.run([NODE, "--permission", "--no-warnings", "--input-type=module",
                               "-e", "\n".join(code)], input=json.dumps(payload, ensure_ascii=False).encode(),
                              capture_output=True, timeout=30, cwd=NODE.parent,
                              env={"SystemRoot": system_root})
    except subprocess.TimeoutExpired:
        raise ValueError("original comparison timed out") from None
    _check(proc.returncode == 0, "original comparison failed")
    out = json.loads(proc.stdout)
    for (row, _), health in zip(documents, out["health"], strict=True):
        row["originalHealth"] = health
    for (_, checks, _), parsed in zip(configs.values(), out["configs"], strict=True):
        _check(parsed == [checks["configVersion"], checks["commandCount"]], "JSONC disagreement")
        checks["originalParsed"] = True
    drift = {key: dict(code=code, severity=severity) for key, code, severity in out["drift"]}
    return dict(revisions=revisions, checkedDocuments=len(documents),
                driftError=out.get("error")), drift


def inventory(spec, owner, query, documents=None):
    _check(isinstance(spec, dict) and {"root", "files"} <= set(spec) <= {"root", "files", "projectConfigSha256"} and isinstance(spec["files"], dict)
           and 0 < len(spec["files"]) <= 4096, "explicit skill files required")
    root = _direct(_path(spec["root"]), True)
    _owned(root, owner)
    total, rows, seen = 0, {}, set()
    for rel, pin in sorted(spec["files"].items()):
        path = _path(rel, True)
        parts = PurePosixPath(rel).parts
        _check(path.as_posix() == rel and "\\" not in rel and len(parts) >= 4
               and parts[:2] in ((".agents","skills"),(".codex","skills"),(".claude","skills"))
               and _NAME.fullmatch(parts[2]) and not _sensitive_member(rel, document=True)
               and all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", s) for s in parts[3:])
               and rel.casefold() not in seen, "unsafe or ambiguous skill path")
        seen.add(rel.casefold())
        file = _direct(root / path)
        size = file.stat().st_size
        total += size
        _check(size <= _LIMIT and total <= _LIMIT * 16, "skill input too large")
        with file.open("rb") as stream:
            raw = stream.read(size + 1)
        _check(len(raw) == size and _digest(raw) == pin, "skill input changed")
        name, member = parts[2], "/".join(parts[3:])
        row = rows.setdefault(name.casefold(), dict(name=name, prefix="/".join(parts[:3]),
            members={}, issues=[], version=None, matches=[], metadataValid=False,
            unselectedDependencies=0))
        _check(row["prefix"] == "/".join(parts[:3]), "duplicate skill binding")
        row["members"][member] = pin
        if path.suffix.lower() not in {".md", ".txt"}:
            row["issues"].append("non-document:" + member)
            continue
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            row["issues"].append("invalid-encoding:" + member)
            continue
        if not _safe_prose(text):
            row["issues"].append("sensitive-or-host-local:" + member)
            continue
        if query and query in (name + "\n" + text).casefold():
            row["matches"].append(member)
        if member == "SKILL.md":
            if documents is not None:
                agent = "claude" if parts[0] == ".claude" else "codex"
                documents.append((row, dict(name=name, markdown=text, agents=[agent])))
            meta, body = _markdown(text)
            _health(row, meta, body)
            row["metadataValid"] = not {"invalid-metadata", "invalid-version",
                                        "invalid-dependencies"}.intersection(row["issues"])
        if re.search(r"(?m)^\s*!|!\x60|^\s*hooks\s*:", text):
            row["issues"].append("execution-review:" + member)
    for row in rows.values():
        if "SKILL.md" not in row["members"]:
            row["issues"].append("missing-SKILL.md")
    _dependencies(rows)
    _cycles(rows)
    return rows

def run(plan, action):
    spec = plan["skillCompare"]
    _check(isinstance(spec, dict) and set(spec) <= {"source", "peer", "query", "originalRoot"}
           and "source" in spec, "skill scope")
    query = spec.get("query", "")
    _check(isinstance(query,str) and len(query) <= 256, "query")
    documents = [] if "originalRoot" in spec else None
    left = inventory(spec["source"], plan["owner"], query.casefold(), documents)
    right = inventory(spec["peer"], plan["owner"], query.casefold(), documents) if "peer" in spec else {}
    distance = _impact(left, right) if right else {}
    configs = {side: _config(spec[side]) for side in ("source", "peer")
               if side in spec and "projectConfigSha256" in spec[side]}
    extra, drift = {}, {}
    if documents is not None:
        extra["originals"], drift = _originals(spec["originalRoot"], (left, right),
                                              documents, configs, bool(right))
    if configs:
        summary = extra["configuration"] = {side: data[1] for side, data in configs.items()}
        if len(configs) == 2:
            a, b = configs["source"][2], configs["peer"][2]
            summary["changedCheckedSections"] = sorted(k for k in a.keys() | b.keys()
                                                       if a.get(k) != b.get(k))
    result = []
    for key in sorted(left.keys() | right.keys()):
        src, dst = left.get(key), right.get(key)
        if query and not any(r and r["matches"] for r in (src,dst)):
            continue
        a, b = ((r or {}).get("members", {}) for r in (src,dst))
        diff = dict(sourceOnly=sorted(a.keys()-b.keys()), peerOnly=sorted(b.keys()-a.keys()),
                    changed=sorted(k for k in a.keys() & b.keys() if a[k]!=b[k]))
        state = ("inventory" if "peer" not in spec else "peer-only" if not src else
                 "source-only" if not dst else "changed" if a!=b else "identical")
        diff["version"] = _version_diff(src, dst)
        if key in distance:
            diff["driftDistance"] = distance[key]
        if key in drift:
            diff["originalDrift"] = drift[key]
        result.append(dict(skill=key, state=state, source=src, peer=dst, diff=diff))
    counts = {}
    for item in result:
        state = item["state"]
        counts[state] = counts.get(state, 0) + 1
    return dict(skills=result, count=len(result), selectedFilesOnly=True, activated=False,
                stateCounts=counts, issues=sum(len(row["issues"]) for item in result
                                              for row in (item["source"], item["peer"]) if row), **extra)
