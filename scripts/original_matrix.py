"""Read the function contract and verify explicitly selected original Git objects."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

import cozempic_compat
from native import clean, require, sha
from transfer import _git, _ordinary

ROOT = Path(__file__).resolve().parents[1]
ROOTS = ("originalRoot", "originalAdditionalRoot", "originalResearchRoot")
DECLARATION = re.compile(
    r'''^\s*(?:(?:pub(?:\(crate\))?\s+)(?:async )?fn\s+|func\s+(?:\([^)]{1,100}\)\s*)?|'''
    r'''export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const)\s+|'''
    r'''(?:async\s+)?def\s+)([A-Za-z][A-Za-z0-9_]*)\b''')
COMMAND = re.compile(
    r'''(?:\.command\(\s*|(?:add_parser|subcommand)\(\s*|^\s*Use:\s*)['"\x60]'''
    r'''([A-Za-z0-9][A-Za-z0-9_:./-]*)''')
TEST = re.compile(r"(?:^|/)(?:tests?|specs?|fixtures?|__tests__)(?:/|$)|[._-](?:test|spec)\.|(?:^|/)test[_-]", re.I)
CODE = re.compile(r"\.(?:js|ts|mts|mjs|cjs|rs|go|py|pyi)$", re.I)


def _catalogue():
    catalogue = json.loads((ROOT / "FUNCTIONS.json").read_bytes())
    original = json.loads((ROOT / "ORIGINALS.json").read_bytes())
    require(catalogue["schema"] == original["schema"] == 1, "original schema")
    upstream = {record["repository"]: (record["revision"], record["integration22"],
                f"ORIGINALS.json#/sources/{i}/integration22")
                for i, record in enumerate(original["sources"])}
    require(len(upstream) == len(original["sources"]), "duplicate original source")
    for name, detail in original["additional22"].items():
        pointer = name.replace("~", "~0").replace("/", "~1")
        upstream[name] = (detail.get("revision") or detail.get("version"), detail,
                          "ORIGINALS.json#/additional22/" + pointer)
    sources = catalogue["sources"]
    require(upstream.keys() <= sources.keys(), "missing original source")
    for name, row in sources.items():
        revision, detail, ref = upstream.get(name, (row.get("revision"), row, "FUNCTIONS.json"))
        if row.get("root"):
            require(row["root"] in ROOTS and re.fullmatch(r"[\w.-]+/[\w.-]+", name)
                    and re.fullmatch("[0-9a-f]{40}", revision)
                    and re.fullmatch("[0-9a-f]{64}", row["tree"]), "source binding")
        row.update(revision=revision, license=detail["license"], record=ref,
                   nativeConsumer=bool(detail.get("nativeConsumer")),
                   originalEvidence=detail.get("tests") or detail.get("result")
                   or detail.get("evidence") or detail.get("decision"),
                   limit=detail.get("limits") or detail.get("limit")
                   or detail.get("licenseReview") or detail.get("decision"),
                   installation=row.get("runtime") or detail.get("status"))
        if detail.get("decision") == "reference-only" and isinstance(detail.get("review"), list):
            row["scopeReview"] = detail["review"]
        if row.get("root") == ROOTS[0]:
            require(("p" in row["groups"]) == row["nativeConsumer"], "native scope drift")
    return catalogue


def _installed(parent, selected):
    """Verify just the registered native consumers. No import of external packages."""
    import configuration
    import formats
    import repair
    import rulesync_preview
    import runtime_backup
    import transcript_tools

    require(parent == runtime_backup.ROOT, "not the bound converter installation")
    verified = {}
    for name, row in selected.items():
        spec = row.get("runtime")
        if not spec:
            continue
        kind = spec["kind"]
        if kind == "transcript":
            _, receipt = transcript_tools._installed(spec["adapter"], parent / "transcript28")
            require((receipt["repository"], receipt["revision"]) == (name, row["revision"]),
                    "transcript revision mismatch")
            pin = receipt["tree"]
        elif kind == "repair":
            require(spec["adapter"] == name.replace("/", "--"), "repair identity")
            repair._tree(spec["adapter"])
            pin = repair.TREES[spec["adapter"]]
        elif kind == "rulesync":
            pin = configuration._plan_digest(rulesync_preview._tree(clean(parent / "config28/4/runtime")))
        elif kind == "binary":
            target = clean(parent / spec["file"])
            require(target.is_relative_to(parent), "external executable")
            _ordinary(target)
            pin = sha(target)
        else:
            require(kind == "package", "unknown runtime")
            prefix = spec["folder"] + "/"
            files = {}
            for path in runtime_backup.PINS:
                if path.startswith(prefix):
                    _ordinary(clean(parent / path))
                    files[path] = sha(parent / path)
            if name == "xhluca/session-migrate":
                modules = {}
                for path in runtime_backup.PYTHON:
                    _ordinary(clean(parent / path))
                    modules[path.removeprefix(prefix)] = sha(parent / path)
                files["modules"] = formats._digest(modules)
            pin = formats._digest(files)
        require(pin == spec["sha256"], "installed consumer drift: " + name)
        verified[name] = pin
    require(verified, "no bound original consumer in selection")
    return verified


def _selection(plan, sources, check):
    selected = plan.get("originalRepositories")
    if selected is None:
        selected = [k for k, row in sources.items() if not check or
                    (row.get("root") and row["root"] in plan)]
    require(type(selected) is list and selected and
            all(type(k) is str and k in sources for k in selected)
            and len(set(selected)) == len(selected), "unknown or duplicate original")
    if check:
        require(all(sources[k].get("root") in plan for k in selected),
                "explicit root required for each Git source")
    return {k: sources[k] for k in selected}


def _matrix(catalogue, selected):
    functions = []
    statuses = catalogue["statuses"]
    for source, row in selected.items():
        profile = catalogue["profiles"].get(row["profile"])
        names = set()
        for code, features in row["groups"].items():
            active = code in ("p", "a")
            require(not active or profile, "missing hub binding")
            for feature in features:
                require(feature and feature not in names, "duplicate original function")
                names.add(feature)
                function = dict(
                    source=source, revision=row["revision"], license=row["license"],
                    entry=row["entry"], function=feature, status=statuses[code],
                    nativeInstallation=row["installation"], adapter=row.get("adapter") if code == "p" else None,
                    hub=profile["action"] if active else None, clients=row["clients"],
                    verifiedOS=row.get("verifiedOS", []) if active else [],
                    positive=row.get("positive", profile["positive"]) if active else None,
                    negative=row.get("negative", profile["negative"]) if active else None,
                    effect=profile["effect"] if active else None,
                    rollback=profile["rollback"] if active else None,
                    evidence=row["record"] if active else None, limits=row["limit"])
                if feature in row.get("labOnly", []):
                    function.update(labOnly=True, labEvidence=None)
                route = row.get("routes", {}).get(feature)
                if code not in ("l","s"):
                    bucket, scope = row.get("assessment", {}).get(feature,
                        ("existing", catalogue["coverage"]["default"][code]))
                    function.update(cohort=bucket, coverage=scope,
                                    previousCoverage=row.get("previousCoverage", {}).get(feature,scope))
                require(bool(route) == (code in ("n","c","u")), "scoped route mismatch")
                if route:
                    binding = catalogue["scoped"][route]
                    ref = source.replace("~","~0").replace("/","~1")
                    function.update(hub=binding["action"], adapter=route,
                        effect=binding["effect"], rollback=binding["rollback"],
                        limits=binding["limit"], originalLimits=row["limit"],
                        verifiedOS=["Windows"], positive=binding["positive"], negative=binding["negative"],
                        evidence=f"FUNCTIONS.json#/sources/{ref}/routes/{feature}")
                reader = row.get("reads", {}).get(feature)
                if reader:
                    require(code == "p" and row.get("runtime"), "unbound original reader")
                    ref = source.replace("/", "~1")
                    function.update(entry=reader["entry"], adapter=reader["operation"],
                        hub="original-read", effect=reader["effect"], rollback="no writes",
                        verifiedOS=["Windows"], positive=reader["positive"], negative=reader["negative"],
                        clients=[c for c in row["clients"] if c != "format-codecs"],
                        packageRevision=reader.get("packageRevision", row["revision"]),
                        evidence=f"FUNCTIONS.json#/sources/{ref}/reads/{feature}", limits=reader["limit"])
                override = row.get("operations", {}).get(feature)
                if override:
                    require(code in ("a","p"), "unexpected operation scope")
                    binding = catalogue["scoped"][override]
                    function.update(hub=binding["action"], adapter=override, effect=binding["effect"],
                                    positive=binding["positive"], negative=binding["negative"],
                                    limits=binding["limit"], rollback=binding["rollback"],
                                    evidence="FUNCTIONS.json#/scoped/"+override)
                additional = row.get("additionalChecks", {}).get(feature)
                if additional:
                    require(code in "apncu", "protected group")
                    function["additionalCheck"] = catalogue["scoped"][additional]
                comparison = row.get("nativeComparisons", {}).get(feature)
                if comparison:
                    require(code == "a", "unexpected comparison scope")
                    function["nativeComparison"] = catalogue["scoped"][comparison]
                    function["limits"] = function["nativeComparison"]["limit"]
                if row.get("scopeReview") and function.get("coverage", "partial") == "partial":
                    function["referenceReview"] = row["scopeReview"]
                if feature in row.get("prerequisites", {}):
                    function["limits"] = row["prerequisites"][feature]
                if "coverage" in function:
                    if row.get("enhancement"):
                        function["effect"] = row["enhancement"]
                    if function["limits"] in (None, "reference-only") and function["coverage"] == "partial":
                        function["limits"] = ("Reference only. Native execution and client readback for "
                                              + source + "/" + feature + " are not verified.")
                implementation = row.get("operational", {}).get(feature)
                if implementation:
                    require(code in "apncu" and "coverage" in function, "protected group")
                    run = catalogue["scoped"][implementation]
                    function.update(hub=run["action"], adapter=run["adapter"], effect=run["effect"],
                                    positive=run["positive"], negative=run["negative"],
                                    limits=run["limit"], rollback=run["rollback"],
                                    evidence="FUNCTIONS.json#/scoped/"+implementation)
                functions.append(function)
    coverage = dict(Counter(f["coverage"] for f in functions if "coverage" in f))
    if selected.keys() == catalogue["sources"].keys():
        require(coverage == catalogue["coverage"]["counts"], "coverage drift")
    previous = Counter(f["previousCoverage"] for f in functions if "coverage" in f)
    return dict(schema=1, sources=selected, functions=functions, coverage=coverage,
                version=catalogue["coverage"]["version"], baseline=catalogue["coverage"]["baseline"],
                previousCoverage=dict(previous),
                counts=dict(Counter(f["status"] for f in functions)), completeNativeSources=0)


def _symbols(path, data):
    """Declaration candidates only. Never infer an installed CLI or invoke a reader."""
    if path.endswith(("SKILL.md", "/plugin.json")):
        yield ("descriptor", 1, Path(path).name)
    if not CODE.search(path) or TEST.search(path) or len(data) > 900000 or b"\0" in data[:2000]:
        return
    for line_no, line in enumerate(data.decode("utf8", "replace").splitlines(), 1):
        if len(line) > 1800:
            continue
        decl = DECLARATION.match(line)
        if decl:
            yield ("api", line_no, decl[1])
        for cmd in COMMAND.finditer(line):
            yield ("command", line_no, cmd[1])


def _objects(root, entries):
    # The tree hash was checked before using any object IDs. No paths in revspecs.
    for offset in range(0, len(entries), 256):
        group = entries[offset:offset+256]
        raw = _git(root, "cat-file", "--batch", data=b"".join(oid + b"\n" for _, oid in group))
        pos = 0
        for path, oid in group:
            end = raw.index(b"\n", pos)
            name, kind, size = raw[pos:end].split()
            pos = end + 1
            content = raw[pos:pos + int(size)]
            pos += len(content)
            require(name == oid and kind == b"blob" and len(content) == int(size)
                    and raw[pos:pos+1] == b"\n", "incomplete Git object")
            pos += 1
            yield path, content
        require(pos == len(raw), "extra Git data")


def _verify(parent, name, row, reveal):
    root = clean(parent / name.replace("/", "--"))
    research = row["root"] == ROOTS[2]
    gitdir = root if research else clean(root / ".git")
    require(gitdir.is_dir() and clean(gitdir / "objects").is_dir(), "standalone Git store required")
    require(not any((gitdir / p).exists() for p in ("commondir", "objects/info/alternates",
                                                     "objects/info/http-alternates")), "indirect object store")
    revision = row["revision"]
    require(_git(root, "rev-parse", "--verify", "HEAD").decode().strip() == revision,
            "original HEAD differs")
    listing = _git(root, "ls-tree", "-rz", "--full-tree", revision)
    require(hashlib.sha256(listing).hexdigest() == row["tree"], "original Git tree differs")
    result = dict(revision=revision, treeSha256=row["tree"], scope="tree-and-license" if research else "blobs")
    if research:
        require(hashlib.sha256(_git(root, "show", revision + ":LICENSE")).hexdigest()
                == row["licenseSha256"], "license changed")
        return result
    entries = []
    for item in listing.split(b"\0")[:-1]:
        info, path = item.split(b"\t", 1)
        _, kind, oid = info.split()
        if kind == b"blob":
            entries.append((path, oid))
    require(len(entries) == row["blobs"] and row["entry"].encode() in dict(entries),
            "missing original entry or file")
    digest = hashlib.sha256()
    size = 0
    counts = Counter()
    if reveal:
        result["declarations"] = []
    for path, content in _objects(root, entries):
        size += len(content)
        digest.update(path + b"\0" + hashlib.sha256(content).digest())
        filename = path.decode("utf8")
        if name == "Ruya-AI/cozempic" and filename == cozempic_compat.PATH:
            candidate = cozempic_compat.patched(content)
            patch = hashlib.sha256(candidate).hexdigest()
            require(patch == row["retest"]["compatibilitySha256"], "recap patch changed")
            result["recapPatchPreview"] = patch
        for kind, line, symbol in _symbols(filename, content):
            counts[kind] += 1
            if reveal:
                result["declarations"].append([filename, line, kind, symbol])
    require(size == row["bytes"] and digest.hexdigest() == row["snapshot"], "original byte drift")
    result.update(bytes=size, blobs=len(entries), snapshot=digest.hexdigest(),
                  declarationCandidates=dict(counts))
    return result


def run(plan, action):
    require(action in ("original-matrix", "original-check"), "original action")
    catalogue = _catalogue()
    checked = action == "original-check"
    sources = _selection(plan, catalogue["sources"], checked)
    if not checked:
        result = _matrix(catalogue, sources)
        if "originalRuntimeRoot" in plan:
            result["verifiedInstallations"] = _installed(clean(plan["originalRuntimeRoot"]), sources)
        return result
    reveal = plan.get("originalSurface", False)
    require(type(reveal) is bool, "originalSurface must be boolean")
    checks = {}
    for name, row in sources.items():
        parent = clean(plan[row["root"]])
        require(parent.is_dir() and parent != Path(parent.anchor), "invalid original root")
        checks[name] = _verify(parent, name, row, reveal)
    result = dict(schema=1, verified=len(checks), sources=checks, executedOriginals=0,
                blobs=sum(x.get("blobs", 0) for x in checks.values()),
                bytes=sum(x.get("bytes", 0) for x in checks.values()))
    if "originalRuntimeRoot" in plan:
        result["verifiedInstallations"] = _installed(clean(plan["originalRuntimeRoot"]), sources)
    return result


import unicodedata


def validate_portable_routes(rows, catalog):
    def require(condition):
        if not condition:
            raise ValueError("Invalid portable route inventory")

    def is_text(value):
        return type(value) is str and not any(
            unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"}
            for char in value
        )

    def is_nonempty(value):
        return is_text(value) and bool(value)

    counts = dict.fromkeys(
        ("standalone", "optional", "partial", "blocked", "excluded"), 0
    )
    require(type(rows) is list)
    require(type(catalog) in (set, frozenset))
    require(all(is_nonempty(command) for command in catalog))
    seen = set()

    for row in rows:
        require(type(row) is dict)
        require({"source", "group", "state", "action", "needs"} <= row.keys())

        source, group = row["source"], row["group"]
        require(is_nonempty(source) and is_nonempty(group))
        require((source, group) not in seen)
        seen.add((source, group))

        state, action, needs = row["state"], row["action"], row["needs"]
        require(type(state) is str and state in counts)
        require(action is None or (is_nonempty(action) and action in catalog))
        require(type(needs) is list and all(is_nonempty(need) for need in needs))
        require(len(needs) == len(set(needs)))

        limit = row.get("limit")
        require(limit is None or is_text(limit))

        if state in ("standalone", "optional"):
            require(action is not None)
            require(bool(needs) == (state == "optional"))
        else:
            require(limit is not None and bool(limit.strip()))
            if state in ("blocked", "excluded"):
                require(action is None)

        counts[state] += 1

    return counts


def _portable_route(item):
    """Describe the delivered scope. A dependency declaration never authorizes a launch."""
    action, group, repo = item["hub"], item["function"], item["source"]
    project = repo.split("/")[-1]
    result = dict(source=repo, group=group, action=action, needs=[], state="standalone")
    if item["coverage"] in ("blocked", "no-additional-value"):
        return dict(result, state="blocked" if item["coverage"]=="blocked" else "excluded",
                    action=None, limit=item["limits"])
    if item.get("effect"):
        result["scope"] = item["effect"]
    def need(*tools):
        return dict(result, state="optional", needs=list(tools))
    def part(reason, *tools):
        return dict(result, state="partial", limit=reason, needs=list(tools))
    if action=="skill-compare" and item.get("adapter")=="skill-health":
        return need("Git", "pinned Node.js", "pinned skills-sync checkout")
    if action=="session-index":
        if group=="mcp":
            return need("Node.js", "txcript with pinned WASM")
        return result
    if action=="exchange":
        if item.get("adapter")=="conversion":
            return need("cryptography", "Node.js", "pinned txcript and pass-the-thread")
        return need("cryptography")
    if action=="transcript-archive-stage":
        if group=="transcript-stream":
            return result
        if project=="agent-migrator":
            return part("Selected rows, plans and attachments reopen in an isolated database. Interactive continuation is unverified.",
                        "Git", "pinned agent-migrator checkout")
        return need("Windows x64", "pinned offline archive reader", "Git and verified checkouts for patches, rewinds or Claude output")
    if action=="transcript-convert":
        needs=["Node.js", "pinned txcript and pass-the-thread", "cryptography",
               "pinned transcript28 renderer, audit and target readers"]
        if item["adapter"]=="codex-branch":
            needs.append("pinned agentswap")
        return need(*needs)
    if action in ("convert","continuity-review"):
        return need("cryptography", "Node.js", "pinned txcript and pass-the-thread")
    if action=="original-read":
        if project=="rulesync":
            return need("Node.js", "pinned Rulesync tree")
        if project=="session-migrate" or project=="cozempic":
            return need("pinned "+project+" Python tree")
        return need("Node.js", "pinned txcript")
    if action=="config-stage":
        if group=="audit-all-json":
            return need("pinned skillshare and agentsync binaries", "selected skills")
        if project in ("AgentSync","skillshare"):
            return need("matching "+project+" binary")
        return result
    if action=="repair-stage":
        if item["coverage"]=="shared-scoped":
            return need("matching Codex CLI")
        if project=="codex-thread-recovery":
            return need("Codex CLI", "Node.js", "SQLite CLI", "pinned codex-thread-recovery")
        if project=="codex-resume":
            return need("Codex CLI", "pinned codex-resume tree")
        return need("pinned "+project+" recovery files", "matching interpreter or binary")
    if action=="drill-restore":
        if project=="chezmoi":
            return need("Git", "chezmoi")
        return need("Git")
    if action in ("recovery-snapshot","recovery-verify","recovery-extract"):
        return need("Restic or Kopia" if project=="repo-backup" else project)
    if action=="backup-inspect":
        if item.get("adapter")=="versions":
            return result
        if item.get("adapter")=="lfs":
            return need("pinned Git for Windows", "pinned Git LFS")
        return need(project)
    if action in ("check-files","bundle-check","drill-backup"):
        return need("Git")
    if action in ("rulesync-preview","reference-preview"):
        return need("Linux x86_64 or WSL Ubuntu 24.04", "pinned Node.js and Rulesync tree")
    if action=="handoff-save":
        return need("Node.js", "pinned pass-the-thread")
    if action=="postgres-drill":
        return need("matching PostgreSQL utilities")
    if action=="cozempic-preview":
        return need("pinned cozempic tree")
    if action=="formats-stage":
        return need("pinned session-migrate tree")
    if action=="modes-stage":
        return need("pinned Skein reader")
    if action=="claude-index-stage":
        return need("pinned Node.js", "pinned transcript28 reader")
    if action=="patch-review":
        return need("Git", "pinned Node.js", "pinned codex-recover checkout")
    if action=="txcript-pack-stage":
        return need("Node.js", "pinned txcript package")
    if action=="rewrite-stage":
        return need("Git", "pinned original checkout")
    if action in ("session-register","image-review","capsule-inspect","skill-compare","config-review",
                  "delivery-stage","environment-stage"):
        return result
    raise ValueError("unclassified portable operation")


def availability(catalog):
    source = _catalogue()
    reference = _matrix(source,source["sources"])
    rows = [_portable_route(f) for f in reference["functions"] if "coverage" in f]
    counts = validate_portable_routes(rows, catalog)
    require(len(rows)==sum(reference["coverage"].values()), "incomplete portable scope")
    return dict(schema=1, counts=counts, groups=rows, writes=False,
                scope="Packaged routes, not a local installation or execution receipt. Only the stated effect is covered.")


def dependencies(catalog, source, group, original_root=None):
    """Inspect one packaged route. Names never become paths or commands."""
    import doctor
    import host_discovery
    import portable_layout as layout

    data = _catalogue()
    matrix = _matrix(data, data["sources"])
    matches = [f for f in matrix["functions"] if "coverage" in f
               and (f["source"], f["function"]) == (source, group)]
    require(len(matches) == 1, "choose one exact source and group from availability")
    feature = matches[0]
    route = _portable_route(feature)
    validate_portable_routes([route], catalog)
    row = data["sources"][source]
    original = dict(revision=row["revision"], license=row["license"], stage="not-requested")
    if original_root is not None:
        require(route["action"] and row.get("root") and host_discovery._absolute(str(original_root)),
                "select a supported Git source and an absolute offline root")
        parent = clean(original_root)
        require(parent.is_dir() and parent != Path(parent.anchor), "invalid original root")
        layout.separate(parent)
        original["folder"] = source.replace("/", "--")
        if not (parent / original["folder"]).exists():
            original["stage"] = "missing"
        else:
            try:
                proof = _verify(parent, source, row, False)
                original.update(stage="verified", scope=proof["scope"], treeSha256=proof["treeSha256"])
            except (OSError, ValueError, RuntimeError):
                original["stage"] = "unverified"
    checks = doctor.dependencies(route, feature, data["sources"], original)
    return dict(schema=1, route=route, original=original, adapter=feature.get("adapter"),
                coverage=feature["coverage"], limits=feature.get("limits"), labOnly=feature.get("labOnly", False),
                clients=feature["clients"], rollback=feature["rollback"], **checks,
                writes=False, executedOriginals=0, installationAuthorized=False,
                guide="OPTIONAL.md")
