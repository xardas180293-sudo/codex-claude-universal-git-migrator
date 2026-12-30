"""Stage selected closed histories locally. No client, transport or remote identity.

A first review supplies destinationPin; include it in the reviewed write plan.
A private transfer directory and the coordinator's journal are never overwritten.
"""
import hashlib
import os
from pathlib import Path
import re

import bridge_review
import continuity as ct
import handoff
import session_index
import transfer
import secure_io
from native import identity, require
from resources import _owned


def _pin(path):
    transfer._directory(path)
    st = path.stat()
    require(st.st_ino != 0, "stable directory identity required")
    return ct.digest(ct.encode([os.path.normcase(str(path)), st.st_dev, st.st_ino]))


def _receipt(path):
    return ct.unpack(secure_io.read_bytes(path, 16384, private=True, journal=True))


def scope(plan, action):
    import migrate
    require(action in ("delivery-review", "delivery-stage") and
            set(plan) == {"owner", "schema", "journal", "delivery"}, "delivery scope")
    cfg = plan["delivery"]
    require(type(cfg) is dict and cfg.get("closed") is True and
            type(cfg.get("portable",False)) is bool and set(cfg) - {"destinationPin","portable"} == {"root", "destination", "transfer", "files", "closed"},
            "closed offline exports required")
    identity(cfg["transfer"])
    roots = [ct._detached_folder(v) for v in (cfg["root"], cfg["destination"], plan["journal"])]
    for i, root in enumerate(roots):
        require(not {p.casefold() for p in root.parts} &
                {".git", ".codex", ".claude", ".gemini", ".agents", ".config", ".antigravity"},
                "detached delivery area required")
        require(all(not root.is_relative_to(other) and not other.is_relative_to(root)
                    for other in roots[:i]), "overlapping delivery paths")
    src, dest, journal = roots
    for root in (src, dest):
        _owned(root, plan["owner"])
    actual = _pin(dest)
    if action == "delivery-stage" or "destinationPin" in cfg:
        require(cfg.get("destinationPin") == actual, "destination binding changed")
    approval = journal / "approved-plan.json"
    if os.path.lexists(approval):
        require(_receipt(approval) == dict(plan=migrate.digest(plan), owner=plan["owner"]),
                "foreign delivery journal")
    else:
        require(not any(journal.iterdir()), "fresh delivery journal required")
    return src, dest, journal, actual



def _record(path, raw, source, pin):
    scan = session_index._transcript(raw, path, {"format": source})
    require(scan.messages and not scan.codes, "incomplete handoff")
    projects = set()
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = ct.unpack(line)
        if source == "codex" and row.get("type") == "session_meta":
            row = row["payload"]
        if row.get("cwd") is not None:
            projects.add(row["cwd"])
    require(len(projects)==1, "one recorded workspace per session required")
    project = projects.pop()
    return dict(file=path.name, source=source, id=scan.key, project=project,
                bytes=len(raw), sha256=pin)


def _receive(plan):
    """Check a moved delivery without consulting sender paths or activating a client."""
    from delivery_manifest import validate_manifest
    cfg=plan["deliveryReceipt"]
    require(set(plan)=={"schema","owner","journal","deliveryReceipt"} and
            set(cfg)=={"root","sha256","closed"} and cfg["closed"] is True,
            "select a closed handoff")
    folder=ct._detached_folder(cfg["root"])
    j=ct._detached_folder(plan["journal"])
    require(not j.is_relative_to(folder) and not folder.is_relative_to(j),"overlap")
    handoff._private(folder)
    path=folder/"handoff.json"
    handoff._private(path)
    blob=transfer.read_bound(path,cfg["sha256"],256<<10)
    data=ct.unpack(blob)
    sessions=data["sessions"]
    require(type(sessions) is list and 1<=len(sessions)<=32,"invalid selection")
    records=[]
    expected={"handoff.json"}
    for spec in sessions:
        name=spec["file"]
        require(type(name) is str and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,112}\.jsonl",name)
                and not Path(name).is_reserved() and name not in expected and spec["source"] in ("claude","codex"),
                "unsafe or duplicate entry")
        expected.add(name)
        entry=folder/name
        handoff._private(entry)
        raw=transfer.read_bound(entry,spec["sha256"],bridge_review._LIMIT)
        records.append(_record(entry,raw,spec["source"],spec["sha256"]))
    require({p.name for p in folder.iterdir()}==expected,"unexpected entry")
    validate_manifest(data,records)
    return dict(verified=True,receivedFiles=len(records),projects=len(data["projects"]),
                writes=False,clientStarted=False,remoteTransfer=False,resumed=False)


def _source(plan, manifest=None):
    cfg = plan["delivery"]
    rows = cfg["files"]
    require(type(rows) is list and 1 <= len(rows) <= 32, "closed file selection required")
    records = []
    expected, keys, names = {}, set(), set()
    for row in rows:
        require(type(row) is dict and set(row) == {"path", "bytes", "sha256", "source"} and
                type(row["bytes"]) is int and 0 < row["bytes"] <= bridge_review._LIMIT,
                "invalid delivery file")
        name = row["path"]
        # Flat ASCII export names only. Case aliases and device names are forbidden.
        require(type(name) is str and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,112}\.jsonl", name)
                and name.casefold() not in names and not Path(name).is_reserved(), "duplicate or unsafe file")
        names.add(name.casefold())
        spec = dict(root=cfg["root"], file=name, source=row["source"], closed=True, sha256=row["sha256"])
        path, raw = bridge_review._export(spec, plan["owner"])
        require(len(raw) == row["bytes"] and transfer._owned(path), "source mismatch")
        scan = session_index._transcript(raw, path, {"format": row["source"]})
        key = (row["source"], scan.key)
        require(key not in keys and scan.messages and not scan.codes, "ambiguous or damaged session")
        keys.add(key)
        expected[name] = (row["sha256"], len(raw))
        if cfg.get("portable"):
            records.append(_record(path,raw,row["source"],row["sha256"]))
    if records:
        from delivery_manifest import portable_manifest
        data=ct.encode(portable_manifest(records))
        require(len(data)<=256<<10, "handoff metadata too large")
        expected["handoff.json"]=(ct.digest(data),len(data))
        if manifest is not None:
            manifest["handoff.json"]=data
    return expected


def _compare(expected, actual):
    """Match independently opened files by name, count, byte length and digest."""
    shared = expected.keys() & actual.keys()
    changed = sum(expected[name] != actual[name] for name in shared)
    return dict(expectedFiles=len(expected), receivedFiles=len(actual),
                matchedFiles=len(shared) - changed, changedFiles=changed,
                missingFiles=len(expected.keys() - actual.keys()),
                extraFiles=len(actual.keys() - expected.keys()), verified=expected == actual)


def _readback(folder, expected):
    transfer._directory(folder)
    handoff._private(folder)
    actual = {}
    for path in folder.iterdir():
        require(path.name in expected, "unexpected delivery member")
        size = transfer._ordinary(path).st_size
        require(0 < size <= bridge_review._LIMIT, "invalid target size")
        handoff._private(path)
        with path.open("rb") as stream:
            actual[path.name] = (hashlib.file_digest(stream, "sha256").hexdigest(), size)
    return actual


def _copy(path, raw):
    with path.open("xb") as stream:
        if os.name != "nt":
            os.chmod(path, 0o600)
        handoff._private(path, create=True)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _deliver(plan, action):
    import migrate
    src, dest, journal, target_pin = scope(plan, action)
    cfg = plan["delivery"]
    staging = action == "delivery-stage"
    if staging:
        require(os.path.lexists(journal / "approved-plan.json"), "coordinator approval required")
    manifest={}
    expected = _source(plan,manifest)
    folder = dest / cfg["transfer"]
    start, done = journal / "delivery-start.json", journal / "delivery-receipt.json"
    begun, finished = os.path.lexists(start), os.path.lexists(done)
    require(begun == os.path.lexists(folder) and (begun or not finished),
            "unrelated or missing destination")
    actual = {}
    if begun or staging:
        if not begun:
            folder.mkdir(mode=0o700)
            handoff._private(folder, create=True)
        binding = dict(plan=migrate.digest(plan), destination=target_pin, target=_pin(folder),
                       transfer=identity(folder.name), source=_pin(src), manifest=ct.digest(ct.encode(expected)))
        if begun:
            require(_receipt(start) == binding, "foreign or relocated delivery")
        else:
            ct.newfile(start, ct.encode(binding))
        actual = _readback(folder, expected)
        require(all(actual[k] == expected[k] for k in actual), "destination drift")
        if staging and not finished:
            for name in sorted(expected.keys() - actual.keys()):
                raw = manifest[name] if name in manifest else transfer.read_bound(src / name, expected[name][0], bridge_review._LIMIT)
                require(_pin(folder) == binding["target"], "destination replaced")
                _copy(folder / name, raw)
            actual = _readback(folder, expected)
        require(_source(plan) == expected and _pin(folder) == binding["target"] and
                _pin(src) == binding["source"] and _pin(dest) == target_pin, "delivery changed")
        if finished or staging:
            require(actual == expected, "missing or changed destination")
            receipt = dict(binding, readback=ct.digest(ct.encode(actual)))
            if not finished:
                ct.newfile(done, ct.encode(receipt))
            require(_receipt(done) == receipt, "delivery receipt changed")
    summary = _compare(expected, actual)
    if manifest:
        pin=expected["handoff.json"][0]
        summary.update(manifestSha256=pin,portable=True)
        if finished or staging:
            info=_receive(dict(owner=plan["owner"],journal=plan["journal"],schema=1,
                               deliveryReceipt=dict(root=str(folder),sha256=pin,closed=True)))
            summary.update(projects=info["projects"],reopened=info["receivedFiles"])
    return dict(summary, destinationPin=target_pin, bytes=sum(size for _, size in expected.values()),
                ready=cfg.get("destinationPin") == target_pin, receiptChecked=finished or staging,
                localOnly=True, clientStarted=False, remoteTransfer=False, resumed=False)


def run(plan, action):
    try:
        if action=="delivery-receive":
            return _receive(plan)
        return _deliver(plan, action)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, RecursionError):
        raise ValueError("unverified local delivery, session or destination") from None
