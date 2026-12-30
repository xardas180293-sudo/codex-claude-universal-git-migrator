"""Opt-in dissociation of one explicitly authorized local Git object store."""
import os
from pathlib import Path
import re
import uuid

import transfer as t

POINTER = ".git/objects/info/alternates"
# No nested borrowing, lazy downloads, arbitrary sidecars or executable helpers.
OBJECT = re.compile(r"(?:[a-f0-9]{2}/(?:[a-f0-9]{38}|[a-f0-9]{62})|"
                    r"pack/pack-(?:[a-f0-9]{40}|[a-f0-9]{64})\.(?:pack|idx|rev|bitmap|keep)|"
                    r"pack/pack-umh-[a-f0-9]{32}-(?:[a-f0-9]{40}|[a-f0-9]{64})\.(?:pack|idx|rev)|"
                    r"info/(?:packs|commit-graph))")


def snapshot(root, alternate):
    """Check the entire authorized store before any repository Git command."""
    store = t._path(alternate)
    t._require(store.name == "objects", "object directory required")
    pointer = root / POINTER
    t._require(t._ordinary(pointer).st_size <= 32768, "oversized alternate pointer")
    raw = pointer.read_bytes().removesuffix(b"\n")
    t._require(raw and not any(c < 32 for c in raw) and not raw.startswith((b"#", b'"')),
               "one unquoted alternate required")
    actual = Path(raw.decode("utf8"))
    # Git resolves relative alternates from the object database, not the info directory.
    if not actual.is_absolute():
        t._require(not actual.drive and not actual.root, "drive-relative alternate")
        actual = pointer.parent.parent / actual
    t._require(Path(os.path.abspath(actual)) == store, "unapproved alternate")
    t._directory(store)
    t._require(actual.resolve(strict=True) == store, "redirected alternate")

    def only_objects(file):
        name = file.relative_to(store).as_posix()
        if file.is_dir():
            t._require(re.fullmatch(r"[a-f0-9]{2}|pack|info", name), "unexpected object directory")
        else:
            t._require(OBJECT.fullmatch(name), "unsupported alternate, lock or sidecar")

    entries = t._scan([store], before_read=only_objects)
    return dict(identity=t._identity(store), digest=t._hash(entries),
                bytes=sum(v[0] for v in entries.values() if v))


def materialize(root, target, original):
    """Pack only reachable objects, including staged and reflog-only objects."""
    folder = target / ".git/objects/pack"
    t._directory(folder)
    prefix = "pack-umh-" + uuid.uuid4().hex
    t._git(root, "pack-objects", "--revs", "--all", "--reflog", "--indexed-objects",
           "--non-empty", str(folder / prefix))
    copied = t._scan([target], allow_links=True)
    added = set(copied) - set(original)
    pattern = r"\.git/objects/pack/" + prefix + r"-(?:[0-9a-f]{40}|[0-9a-f]{64})\.(?:idx|pack|rev)"
    t._require(all(i == 0 and re.fullmatch(pattern, name) for i, name in added)
               and t._hash(copied, added) == t._hash(original), "unexpected object pack changes")
    return copied

