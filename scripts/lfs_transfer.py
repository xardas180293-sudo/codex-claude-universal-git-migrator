"""Reconcile LFS files without running a repository's filters or fetching objects."""
import os


def indexed_assets(root, entries, pointers, git):
    """Match stage-zero pointers with the live attributes for the same path."""
    candidates = {}
    if not pointers:
        return candidates
    for row in entries:
        if not row:
            continue
        meta, path = row.split(b"\t", 1)
        mode, oid, stage = meta.split()
        if stage == b"0" and mode in (b"100644", b"100755") and oid in pointers:
            candidates[path] = (oid, *pointers[oid])
    if not candidates:
        return candidates
    attrs = git(root, "check-attr", "-z", "--stdin", "filter",
                data=b"\0".join(candidates) + b"\0").split(b"\0")
    if len(attrs) != 3 * len(candidates) + 1 or attrs[-1]:
        raise ValueError("incomplete Git LFS attributes")
    result = {}
    for i, path in enumerate(candidates):
        name, attr, value = attrs[3*i:3*i+3]
        if (name, attr) != (path, b"filter"):
            raise ValueError("unexpected Git LFS attribute")
        if value == b"lfs":
            result[path] = candidates[path]
    return result


def lfs_status(status, indexed, entries, tree, prefix):
    """Ignore only filter-free Y=M for a byte-verified, mode-identical LFS original.

    Git may trust the source index stat cache but re-examine a fresh copy. With
    external filters disabled its bytes differ from the index's pointer. Preserve
    staged changes, rename pairs, conflicts and any actual worktree modification.
    """
    if not indexed:
        return status
    records = iter(status.split(b"\0"))
    output = []
    for row in records:
        rename = row.startswith(b"2 ")
        if rename or row.startswith(b"1 "):
            parts = row.split(b" ", 9 if rename else 8)
            path = parts[-1]
            asset = indexed.get(path)
            if (asset and parts[1][1:] == b"M" and parts[4] == parts[5]
                    and parts[7] == asset[0]):
                item = entries.get((tree, (prefix / os.fsdecode(path)).as_posix()))
                if item and (item[2], item[0]) == asset[1:]:
                    if parts[1] == b".M" and not rename:
                        continue
                    parts[1] = parts[1][:1] + b"."
                    row = b" ".join(parts)
        output.append(row)
        if rename:
            output.append(next(records))
    return b"\0".join(output)
