"""Internal txcript RC. Never publish, initialize profiles or run package hooks.

txcriptPack = {originalRoot, version:"0.14.4", sha256?:<reviewed zip>}.
The receiver is always new and local to the private journal. The selected
module is the pinned npm distribution, not a reconstruction of another build.
"""
import hashlib
import bounded_zip
import json
import os
from pathlib import Path
import re
import tempfile
import tomllib

import codec_family
from continuity import _detached_folder
import hub_install as installer
from native import clean, require, sha
import original_read
import package_release
import repair
from resources import _path
import runtime_backup
import transfer
import txcript_release as release


VERSION = "0.14.4"
NAME = "txcript-" + VERSION + "-private.zip"
TREE = "db0db1603fea5db36250ba0e63c8cfa194e87ba68db65a615ee5b2d6d601e683"
PREFIX = "node_modules/txcript/"
PINS = {name.removeprefix(PREFIX): pin for name,pin in runtime_backup.PINS.items()
        if name.startswith(PREFIX)}
PINS.update({
    "README.md": "67cf29a1abf1fa452cf1bc9d99914add4f43a2e02dfea906b65c592a2624c877",
    "pkg/txcript.d.ts": "2665f77e387871ee25cf2a685b91b4205b4f041ffe4075722579b2675f356d81",
    "pkg/txcript_bg.wasm.d.ts": "b2bd7c9c40c3bad31fb52b9efc24fcf2d26f9aace52ddc94d33c7100e4baba37",
})


def _sources(repo):
    """Ship the matching crate workspace as data, excluding Git hooks and CI."""
    matrix = release.matrix
    listing = matrix._git(repo, "ls-tree", "-rz", "--full-tree", release.BUNDLE)
    require(release.digest(listing) == TREE, "unexpected upstream tree")
    entries = []
    for line in listing.split(b"\0")[:-1]:
        info, path = line.split(b"\t", 1)
        name = path.decode()
        if name in ("Cargo.toml", "Cargo.lock", "LICENSE", "README.md", "cli/Cargo.toml",
                    "CHANGELOG.md", "package.json") or name.startswith(
                        ("src/", "cli/src/", "examples/", "tests/", "benches/")):
            mode, kind, oid = info.split()
            require((mode, kind) == (b"100644", b"blob"), "ordinary source required")
            entries.append((name, oid))
    source = {}
    for (name, body), (_, oid) in zip(matrix._objects(repo, entries), entries, strict=True):
        header = b"blob " + str(len(body)).encode() + b"\0"
        require(hashlib.sha1(header + body, usedforsecurity=False).hexdigest().encode() == oid,
                "Git source drift")
        source[name] = body
    require({"src/lib.rs", "cli/src/main.rs"} <= source.keys(), "missing crate entry")
    return source


def _lock(data):
    entries = tomllib.loads(data.decode())["package"]
    crates = {}
    for row in entries:
        if "source" in row:
            require(row["source"] == "registry+https://github.com/rust-lang/crates.io-index"
                    and re.fullmatch("[a-f0-9]{64}", row["checksum"]), "unbound crate")
            crates[(row["name"], row["version"])] = row["checksum"]
        else:
            require(row["name"] in ("txcript", "txcript-cli") and row["version"] == VERSION,
                    "unexpected local dependency")
    return crates


def _hashes(files):
    return {name: release.digest(body) for name, body in files.items()}


def _assemble(cfg):
    evidence = {}
    proof = release.verify(cfg, VERSION, evidence=evidence)
    repo = clean(Path(cfg["originalRoot"]) / release.PACKAGE.replace("/", "--"))
    source = _sources(repo)
    current = proof["sourceRevision"]
    git = release.matrix._git
    published = _lock(source["Cargo.lock"])
    compared = _lock(git(repo, "show", current+":Cargo.lock"))
    require(all(published[k] == compared[k] for k in published.keys() & compared.keys()),
            "dependency checksum conflict")
    differences = [n for n in ("Cargo.toml","cli/Cargo.toml","Cargo.lock","README.md",
                                "package.json","CHANGELOG.md","LICENSE")
                   if source[n] != git(repo, "show", current+":"+n)]
    root = runtime_backup.ROOT / "node_modules/txcript"
    require(installer._tree(root) == PINS, "installed module drift or extra member")
    npm = {n: transfer.read_bound(root/n, pin, 4 << 20) for n,pin in PINS.items()}
    require(all(npm[n] == source[n] for n in ("README.md","LICENSE","package.json")),
            "original package mismatch")
    pkg = json.loads(npm["package.json"])
    require(pkg["types"] in npm and pkg["files"] == ["pkg"] and not any(
        pkg.get(k) for k in ("dependencies","optionalDependencies","peerDependencies",
                             "bundleDependencies","bundledDependencies")), "external npm dependencies")
    comparison = dict(sameVersion=True, comparedRevision=current, differentFiles=differences,
                      lockedRegistryPackages=len(published), added=len(compared.keys()-published.keys()),
                      removed=len(published.keys()-compared.keys()))
    dependencies = dict(runtime="Node.js with WebAssembly", npmDependencies=[],
                        embeddedWasm=PINS["pkg/txcript_bg.wasm"], rustBuildOnly=True,
                        rustVersion=tomllib.loads(source["Cargo.toml"].decode())["package"]["rust-version"],
                        lockSha256=release.digest(source["Cargo.lock"]))
    files = {"txcript/"+k:v for k,v in npm.items()}
    files.update({"rust-source/"+k:v for k,v in source.items()})
    files["RELEASE-NOTES.md"] = evidence["notes"]
    metadata = dict(name="txcript", version=VERSION, private=True, license="Apache-2.0",
                    origin=release.PACKAGE, revision=release.BUNDLE, comparison=comparison,
                    dependencies=dependencies, files=_hashes(files))
    files["RELEASE.json"] = json.dumps(metadata, sort_keys=True, indent=2).encode()+b"\n"
    installer._names(_hashes(files))
    raw = package_release.archive(files)
    report = dict(sha256=release.digest(raw), version=VERSION, bytes=len(raw), members=len(files),
                  npmFiles=len(npm), sourceFiles=len(source), comparison=comparison,
                  dependencies=dependencies, verification=proof, published=False, privateOnly=True)
    return raw, files, report


def _unpack(raw, folder, expected, pin):
    """Only materialize members from the exact reviewed in-memory package."""
    require(release.digest(raw) == pin, "archive digest")
    installer._names(expected)
    with bounded_zip.open_zip(raw, 128 << 20, len(expected)) as archive:
        require(archive.namelist() == sorted(expected), "archive entries changed")
        # Validate before materializing any member. The pinned bytes are immutable.
        for name, digest in expected.items():
            checksum = hashlib.sha256()
            for block in bounded_zip.chunks(raw, archive, archive.getinfo(name)):
                checksum.update(block)
            require(checksum.hexdigest() == digest, "member changed")
        folder.mkdir(mode=0o700)
        for name in expected:
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                for block in bounded_zip.chunks(raw, archive, archive.getinfo(name)):
                    f.write(block)
    require(installer._tree(folder) == expected, "incomplete restoration")


def _consume(receiver, expected):
    require(installer._tree(receiver) == expected, "receiver changed")
    module = receiver/"txcript"
    require(installer._tree(module) == PINS, "foreign receiver module")
    node = repair._launcher("node", {})
    require(sha(node) == repair.BINARIES["node"], "Node drift")
    result = codec_family.invoke(original_read._worker, node, module,
                                 dict(operation="txcript-release"), [])
    require(result["version"] == VERSION and result["orderedTextEqual"]
            and result["search"]["remaining"] == 0 and installer._tree(receiver) == expected,
            "receiver check")
    return dict(version=result["version"], registry=result["registry"],
                orderedTextEqual=True, indexed=result["search"]["indexed"],
                hits=result["search"]["matches"][0]["hits"], nodeSha256=sha(node))


def _exercise(tmp, raw, files, pin):
    # Rehearse a package-layout update, never claim a second upstream version.
    # No existing receiver is eligible. All renames stay in this temporary lab.
    live, backup, update = tmp/"receiver", tmp/"previous", tmp/"candidate"
    expected = _hashes(files)
    prior = {n:b for n,b in files.items() if n.startswith("txcript/")}
    bare = package_release.archive(prior)
    _unpack(bare, live, _hashes(prior), release.digest(bare))
    observed = _consume(live, _hashes(prior))
    _unpack(raw, update, expected, pin)
    installer._move(live, backup)
    installer._move(update, live)
    require(_consume(live, expected) == observed, "update regression")
    installer._move(live, update)
    installer._move(backup, live)
    require(_consume(live, _hashes(prior)) == observed, "rollback regression")
    # Independent clean receiver, restored solely from the private ZIP bytes.
    restored = tmp/"restored"
    _unpack(raw, restored, expected, pin)
    require(_consume(restored, expected) == observed, "restored consumer mismatch")
    return dict(update="npm-to-private-package", versionUpgrade=False, rollback=True,
                cleanRestore=True, consumer=observed)


def run(plan, action):
    require(action in ("txcript-pack-review", "txcript-pack-stage")
            and set(plan) == {"owner","journal","schema","txcriptPack"} and plan["schema"] == 1
            and type(plan["owner"]) is str and plan["owner"].strip(), "single private package plan")
    cfg = plan["txcriptPack"]
    require(type(cfg) is dict and cfg.keys()-{"sha256"} == {"originalRoot","version"}
            and cfg["version"] == VERSION and type(cfg["originalRoot"]) is str, "txcript version")
    journal = _detached_folder(plan["journal"])
    require(not {p.casefold() for p in journal.parts} &
            {".codex", ".claude", ".agents", ".gemini", ".config", ".git"}, "private detached journal")
    parent = clean(_path(cfg["originalRoot"]))
    for root in (parent, runtime_backup.ROOT, installer.ROOT):
        require(not root.is_relative_to(journal) and not journal.is_relative_to(root),
                "journal overlaps sources")
    target = journal/NAME
    require(not os.path.lexists(target), "use a fresh journal")
    raw, files, report = _assemble(cfg)
    if action.endswith("-stage") or "sha256" in cfg:
        require(cfg.get("sha256") == report["sha256"], "review and bind exact release bytes")
    if action.endswith("-review"):
        return dict(report, writes=False, receiverPending=True)
    with tempfile.TemporaryDirectory(dir=journal) as directory:
        tmp = Path(directory)
        staged = tmp/NAME
        with staged.open("xb") as fp:
            fp.write(raw)
        trial = transfer.read_bound(staged, report["sha256"], len(raw))
        result = _exercise(tmp, trial, files, report["sha256"])
        installer._move(staged, target)
        require(transfer.read_bound(target, report["sha256"], len(raw)) == raw,
                "private package readback")
    return dict(report, writes=True, file=NAME, receiver=result)
