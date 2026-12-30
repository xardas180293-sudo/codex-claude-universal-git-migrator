"""Content-free counts for `git diff --raw -z --no-abbrev --no-renames <base> <commit>`."""
import re

ABSENT = b"000000"
REGULAR = (b"100644", b"100755")
SYMLINK = b"120000"
GITLINK = b"160000"

_MODE = rb"(000000|100644|100755|120000|160000)"
_ID = rb"([0-9a-f]{40}|[0-9a-f]{64})"
_HEADER = re.compile(rb":" + _MODE + rb" " + _MODE + rb" " + _ID + rb" " + _ID + rb" ([ADMT])")


def _require(condition, message):
    # Messages are fixed text, so no path or object id can reach an error.
    if not condition:
        raise ValueError(message)


def _kind(mode):
    return b"regular" if mode in REGULAR else mode


def summarize(raw):
    """Return change counts; raise ValueError for malformed or unsupported input.

    executableChanged counts modifications that switch between 100644 and 100755.
    symlinksAfter and gitlinksAfter count changed entries only, not the whole tree.
    """
    _require(isinstance(raw, bytes), "input must be bytes")
    counts = dict.fromkeys(("added", "deleted", "modified", "typeChanged",
                            "executableChanged", "symlinksAfter", "gitlinksAfter"), 0)
    if not raw:
        return counts

    fields = raw.split(b"\0")
    _require(fields.pop() == b"", "missing final NUL")
    _require(len(fields) % 2 == 0, "incomplete record")

    paths = set()
    width = None
    for index in range(0, len(fields), 2):
        header = _HEADER.fullmatch(fields[index])
        _require(header, "malformed or unsupported header")
        old_mode, new_mode, old_id, new_id, status = header.groups()

        path = fields[index + 1]
        _require(path, "empty path")
        _require(path not in paths, "duplicate path")
        paths.add(path)

        width = width or len(old_id)
        _require(len(old_id) == width and len(new_id) == width, "mixed object id formats")
        zero = b"0" * width
        _require((old_mode == ABSENT) == (old_id == zero), "old mode and id disagree")
        _require((new_mode == ABSENT) == (new_id == zero), "new mode and id disagree")

        before = old_mode != ABSENT
        after = new_mode != ABSENT
        if status == b"A":
            _require(not before and after, "inconsistent addition")
            counts["added"] += 1
        elif status == b"D":
            _require(before and not after, "inconsistent deletion")
            counts["deleted"] += 1
        elif status == b"M":
            _require(before and after and _kind(old_mode) == _kind(new_mode),
                     "inconsistent modification")
            _require(old_mode != new_mode or old_id != new_id, "unchanged modification")
            counts["modified"] += 1
            counts["executableChanged"] += old_mode != new_mode
        else:
            _require(before and after and _kind(old_mode) != _kind(new_mode),
                     "inconsistent type change")
            counts["typeChanged"] += 1

        counts["symlinksAfter"] += new_mode == SYMLINK
        counts["gitlinksAfter"] += new_mode == GITLINK
    return counts
