"""Check a pinned, ordered chain of ordinary local Git bundles.

No repository, checkout or network transport is a source. The migration
coordinator owns the private journal, plan approval and write lock.
"""
from pathlib import Path
import re
import tempfile

import client_matrix
import doctor
import drill
import git_overlap
import git_raw
import git_windows
from native import require
import resources
import transfer


def _expected_refs(items, count):
    """Treat separately approved observations as data, never as Git arguments."""
    require(type(items) is list and len(items) <= 4096, "invalid reference selection")
    levels = {}
    for item in items:
        require(type(item) is dict and set(item) == {"level", "ref", "oid"}, "reference binding")
        number, name, oid = item["level"], item["ref"], item["oid"]
        require(type(number) is int and 1 <= number <= count and type(name) is str
                and re.fullmatch(r"refs/(?:heads|tags)/[A-Za-z0-9._/-]{1,512}", name)
                and ".." not in name and not name.endswith(".")
                and all(part and not part.startswith(".") and not part.endswith(".lock")
                        for part in name.split("/"))
                and type(oid) is str and re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", oid),
                "invalid reference receipt")
        binding = levels.setdefault(number, {})
        label = name.encode("ascii")
        require(label not in binding, "duplicate reference receipt")
        binding[label] = oid.encode("ascii")
    return levels


def _check_ref(expected, matched, label, oid):
    if label in expected:
        require(label not in matched and expected[label] == oid, "bundle reference mismatch")
        matched.add(label)


def _header(path, expected=None):
    """Bound the preliminary inspection. Only Git can validate the actual pack."""
    expected = expected or {}
    matched = set()
    with path.open("rb") as stream:
        version = stream.readline(32)
        require(version in (b"# v2 git bundle\n", b"# v3 git bundle\n"), "invalid bundle version")
        fmt, refs, prerequisites = "sha1", [], 0
        capability = False
        while True:
            line = stream.readline(65537)
            require(line.endswith(b"\n") and len(line) <= 65536 and stream.tell() <= 4 * 1024**2,
                    "invalid or oversized bundle header")
            if line == b"\n":
                break
            if line.startswith(b"@"):
                require(version.startswith(b"# v3") and not (capability or refs or prerequisites)
                        and line in (b"@object-format=sha1\n", b"@object-format=sha256\n"),
                        "unsupported bundle capability")
                fmt, capability = line[15:-1].decode("ascii"), True
                continue
            oid, _, label = line.rstrip(b"\n").partition(b" ")
            prereq = oid.startswith(b"-")
            oid = oid.removeprefix(b"-")
            require(re.fullmatch(b"[0-9a-f]{40}" if fmt == "sha1" else b"[0-9a-f]{64}", oid),
                    "invalid advertised object ID")
            if prereq:
                prerequisites += 1
            else:
                require(label and b"\x00" not in label, "missing bundle ref")
                _check_ref(expected, matched, label, oid)
                refs.append(oid.decode("ascii"))
        require(refs and stream.read(4) == b"PACK", "no advertised refs or pack")
    require(matched == expected.keys(), "missing bundle reference")
    return fmt, set(refs), prerequisites


def _inspect(plan):
    options = plan.get("bundleCheck")
    require(plan.get("schema") == 1 and type(options) is dict
            and set(options) - {"patches", "pullRequests", "expectedRefs"} == {"root", "closed", "bundles", "expectedTip"}
            and options["closed"] is True, "explicit closed bundle set required")
    homes = client_matrix._profiles()
    root = client_matrix._detached(options["root"], homes)
    journal = client_matrix._detached(plan.get("journal"), homes)
    require(not journal.is_relative_to(root) and not root.is_relative_to(journal), "journal overlap")
    transfer._directory(journal)
    transfer._directory(root)
    marker = doctor._ordinary(root / ".megahub-owner")
    require(isinstance(plan.get("owner"), str) and plan["owner"].strip()
            and marker.stat().st_size <= 4096 and marker.read_text("utf8").strip() == plan["owner"],
            "offline owner mismatch")
    entries, tip = options["bundles"], options["expectedTip"]
    require(type(entries) is list and 1 <= len(entries) <= 256 and type(tip) is str,
            "ordered bundles and final tip required")
    levels, seen, format_name = [], set(), None
    receipts = _expected_refs(options.get("expectedRefs", []), len(entries))
    for number, entry in enumerate(entries, 1):
        require(type(entry) is dict and set(entry) == {"path", "sha256"}
                and type(entry["sha256"]) is str and re.fullmatch("[0-9a-f]{64}", entry["sha256"])
                and entry["sha256"] not in seen, "missing or duplicate bundle pin")
        seen.add(entry["sha256"])
        path = root / doctor._relative(entry["path"])
        require(path.suffix.lower() == ".bundle" and not {p.casefold() for p in path.parts}
                & {".git", ".codex", ".agents", ".claude", ".gemini", ".antigravity"},
                "detached bundle exports required")
        doctor._ordinary(path)
        with doctor._hold(path):
            before = doctor._stats(path)
            require(resources._sha(path) == entry["sha256"], "bundle digest mismatch")
            fmt, tips, prerequisites = _header(path, receipts.get(number))
            require(doctor._stats(path) == before, "bundle changed")
        require(format_name in (None, fmt), "mixed object formats")
        format_name = fmt
        levels.append((path, entry["sha256"], tips, prerequisites))
    require(tip in levels[-1][2], "expected tip not advertised by final bundle")
    patches = options.get("patches", [])
    requests = options.get("pullRequests", [])
    require(type(patches) is list and len(patches) <= 64 and
            type(requests) is list and len(requests) <= 32, "invalid review selection")
    series = []
    for spec in patches:
        require(type(spec) is dict and set(spec) == {"path", "sha256"}, "patch binding")
        path = doctor._ordinary(root / doctor._relative(spec["path"]))
        require(path.suffix in (".diff", ".patch") and path.stat().st_size <= 4 << 20,
                "expected bounded patch")
        with doctor._hold(path), path.open("rb") as f:
            data = f.read((4 << 20) + 1)
        import hashlib
        require(len(data) <= 4 << 20 and hashlib.sha256(data).hexdigest() == spec["sha256"]
                and b"GIT binary patch" not in data and b"\0" not in data, "invalid text patch")
        series.append(data)
    seen = set()
    for pr in requests:
        require(type(pr) is dict and set(pr) == {"number","tip"} and type(pr["number"]) is int
                and 0 < pr["number"] < 2**31 and pr["number"] not in seen
                and isinstance(pr["tip"],str) and any(pr["tip"] in x[2] for x in levels),
                "duplicate or unbound PR")
        seen.add(pr["number"])
    return journal, levels, fmt, tip, series, requests, receipts


def _paths(root, *args):
    """Bound allocation of path sets and component tries before splitting."""
    data = transfer._git_readback(root, *args)
    count = data.count(b"\0")
    require(not data or data.endswith(b"\0"), "incomplete Git path list")
    require(count <= 200_000 and count + data.count(b"/") <= 500_000, "Git path list limit")
    return set(data.split(b"\0")) - {b""}


def _review_git(bare, tip, series, requests, refs):
    """Only use the new bare receiver. Never check out a file from the input."""
    reviews = []
    def changed(base, head):
        return _paths(bare, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                      "--name-only", "-z", base, head)
    for pr in requests:
        number, commit = pr["number"], pr["tip"]
        label = f"refs/pull/{number}/head".encode()
        require(refs.get(label) == commit.encode(), "PR head mismatch")
        path = bare.parent / f"pr-{number}"
        drill.git(bare, "worktree", "add", "--no-checkout", "--detach", str(path), commit)
        require(drill.git(path, "rev-parse", "HEAD").strip() == commit.encode(), "wrong PR checkout")
        drill.git(path, "read-tree", commit)
        base = drill.git(bare, "merge-base", tip, commit).decode().strip()
        tree = drill.git(path, "write-tree").decode().strip()
        require(tree == drill.git(bare, "rev-parse", commit + "^{tree}").decode().strip(),
                "PR index does not match advertised tree")
        windows = git_windows.summarize(_paths(path, "ls-files", "-z"))
        files = changed(base, commit)
        modes = git_raw.summarize(transfer._git_readback(bare, "diff", "--no-ext-diff", "--no-textconv",
                                  "--no-renames", "--raw", "--no-abbrev", "-z", base, commit))
        require(sum(modes[k] for k in ("added", "deleted", "modified", "typeChanged")) == len(files),
                "inconsistent changed path count")
        overlap = git_overlap.summarize(changed(base, tip), files)
        ahead, behind = map(int, transfer._git_readback(bare, "rev-list", "--left-right", "--count",
                                           commit + "..." + tip).split())
        reviews.append(dict(number=number, tip=commit, mergeBase=base, files=len(files),
                            ahead=ahead, behind=behind, indexTree=tree,
                            overlappingPaths=overlap["exact"], overlap=overlap, modes=modes, windows=windows,
                            detached=True, indexVerified=True))
    result = dict(pullRequests=reviews, patchesChecked=0)
    if series:
        drill.git(bare, "read-tree", tip)
        start = drill.git(bare, "write-tree")
        steps = []
        previous = start.decode().strip()
        for i, patch in enumerate(series, 1):
            try:
                drill.git(bare, "apply", "--cached", "--check", "-", data=patch)
                drill.git(bare, "apply", "--cached", "-", data=patch)
            except RuntimeError:
                raise ValueError(f"patch {i} incompatible with selected base or preceding patches") from None
            tree = drill.git(bare, "write-tree").decode().strip()
            steps.append(dict(position=i, before=previous, after=tree, files=len(changed(previous, tree))))
            previous = tree
        result.update(patchesChecked=len(series), patchedTree=previous, patchSteps=steps)
        drill.git(bare, "read-tree", tip)
        require(drill.git(bare, "write-tree") == start, "index restoration failed")
        result["indexRestored"] = True
    return result


def run(plan, action):
    require(action in ("bundle-check-review", "bundle-check") and type(plan) is dict, "bundle check action")
    try:
        journal, levels, fmt, tip, series, requests, receipts = _inspect(plan)
        report = dict(action=action, objectFormat=fmt, expectedTip=tip, verified=False,
                      writes=action == "bundle-check", levels=[
                          dict(sha256=pin, advertisedObjects=len(tips), prerequisites=count)
                          for _, pin, tips, count in levels])
        report.update(patchesPlanned=len(series), pullRequestsPlanned=len(requests))
        if receipts:
            report["refsPlanned"] = sum(map(len, receipts.values()))
        if action == "bundle-check-review":
            return report
        with tempfile.TemporaryDirectory(dir=journal, prefix="bundle-check-") as tmp:
            bare = Path(tmp) / "receiver.git"
            bare.mkdir()
            drill.git(bare, "init", "-q", "--bare", "--template=", "--object-format=" + fmt)
            refs = {}
            for number, (path, pin, tips, _) in enumerate(levels, 1):
                copy = Path(tmp) / f"{number}.bundle"
                with doctor._hold(doctor._ordinary(path)):
                    resources._copy(path, copy)
                require(resources._sha(copy) == pin, "bundle changed since review")
                try:
                    drill.git(bare, "bundle", "verify", str(copy))
                    expected = receipts.get(number, {})
                    if requests or expected:
                        matched = set()
                        for line in drill.git(bare, "bundle", "list-heads", str(copy)).split(b"\n"):
                            oid, _, ref = line.partition(b" ")
                            _check_ref(expected, matched, ref, oid)
                            if requests and ref.startswith(b"refs/pull/"):
                                refs[ref] = oid
                        require(matched == expected.keys(), "missing Git reference readback")
                    drill.git(bare, "bundle", "unbundle", str(copy))
                    actual = drill.git(bare, "cat-file", "--batch-check=%(objectname)",
                                       data=drill._lines(tips))
                    require(actual == drill._lines(tips), "advertised object missing")
                except RuntimeError:
                    raise ValueError(f"bundle {number} failed verification or import, check base and order") from None
            drill.git(bare, "cat-file", "-e", tip + "^{commit}")
            drill.git(bare, "fsck", "--full", "--strict", "--no-dangling", "--no-reflogs", tip)
            report.update(_review_git(bare, tip, series, requests, refs))
        if receipts:
            report["refsVerified"] = report["refsPlanned"]
        return dict(report, verified=True, imported=len(levels), checkout=False)
    except (OSError, UnicodeError, RuntimeError):
        raise ValueError("unable to read bundles, verify Git objects or clean up scratch") from None
