"""Count index entries and conflict kinds from `git ls-files --stage -z` output.

Pure and content-free: neither results nor errors carry paths or object ids.
"""
import re

# Full object ids only; one header is "<mode> <id> <stage>".
HEADER = re.compile(rb"(?:100644|100755|120000|160000) ([0-9a-f]{40}|[0-9a-f]{64}) ([0-3])")
# Conflict kind by stage bitmask: stage 1 (base) = 1, stage 2 (ours) = 2, stage 3 (theirs) = 4.
CONFLICTS = {
    1: "bothDeleted",
    2: "addedByUs",
    3: "deletedByThem",
    4: "addedByThem",
    5: "deletedByUs",
    6: "bothAdded",
    7: "bothModified",
}


def summarize(raw):
    """Return integer path counts; raise ValueError on any unsupported input.

    All ids in one input must have the same length (one repository object format).
    Record order is not significant. Empty input yields all zeros.
    """
    if not isinstance(raw, bytes):
        raise ValueError("bytes required")
    if raw and not raw.endswith(b"\0"):
        raise ValueError("unterminated record")
    records = raw.split(b"\0")
    records.pop()  # Empty remainder after the final NUL, or the empty input.

    masks = {}  # path -> stage bitmask; stage 0 is bit 8
    id_length = None
    for record in records:
        header, separator, path = record.partition(b"\t")
        match = HEADER.fullmatch(header)
        if not separator or not path or not match:
            raise ValueError("malformed or unsupported record")
        object_id, stage = match.groups()
        if object_id.count(b"0") == len(object_id):
            raise ValueError("zero object id")
        if id_length is None:
            id_length = len(object_id)
        elif len(object_id) != id_length:
            raise ValueError("mixed object formats")
        bit = 8 if stage == b"0" else 1 << (int(stage) - 1)
        mask = masks.get(path, 0)
        if mask & bit:
            raise ValueError("duplicate stage")
        if mask and (bit == 8 or mask & 8):
            raise ValueError("stage 0 mixed with conflict stages")
        masks[path] = mask | bit

    result = dict.fromkeys(("paths", "unmerged", *CONFLICTS.values(), "normal"), 0)
    result["paths"] = len(masks)
    for mask in masks.values():
        if mask == 8:
            result["normal"] += 1
        else:
            result["unmerged"] += 1
            result[CONFLICTS[mask]] += 1
    return result
