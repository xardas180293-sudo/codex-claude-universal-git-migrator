"""Count Windows checkout hazards in Git relative paths, without filesystem access."""
import string
import unicodedata

_UPPER = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)
_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [device + digit for device in ("COM", "LPT") for digit in "123456789\u00b9\u00b2\u00b3"]
)
_FORBIDDEN = frozenset('<>:"\\|?*').union(map(chr, range(32)))
_PROTECTED = frozenset([".GIT", "GIT~1"])


def _hazards(part):
    """Return the per-component categories that apply to one path component."""
    found = set()
    dots = part in (".", "..")
    if not part or dots or not _FORBIDDEN.isdisjoint(part):
        found.add("invalid")
    if not dots and part.endswith((" ", ".")):
        found.add("trailing")
    if part.partition(".")[0].rstrip(" ").translate(_UPPER) in _RESERVED:
        found.add("reserved")
    if len(part.encode("utf-16-le")) > 2 * 255:
        found.add("tooLong")
    if part.translate(_UPPER) in _PROTECTED:
        found.add("protected")
    return found


def _key(part):
    """Comparison key of a component; names that trim to nothing stay distinct."""
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFC", part).casefold())
    return folded.rstrip(" .") or part


def _node():
    return {"children": {}, "files": [], "spelling": None, "mixed": False}


def _collision_members(entries):
    """Return indices of colliding paths, given each distinct path as a component list."""
    root = _node()
    for index, parts in enumerate(entries):
        node = root
        for depth, part in enumerate(parts):
            key = _key(part)
            child = node["children"].get(key)
            if child is None:
                child = node["children"][key] = _node()
            node = child
            if depth == len(parts) - 1:
                node["files"].append(index)
            elif node["spelling"] is None:
                node["spelling"] = part
            elif node["spelling"] != part:
                node["mixed"] = True

    members = set()
    pending = [(root, False)]
    while pending:
        node, inherited = pending.pop()
        # A file that is also a directory affects itself and everything below it.
        affected = inherited or node["mixed"] or bool(node["files"] and node["children"])
        if affected or len(node["files"]) > 1:
            members.update(node["files"])
        pending.extend((child, affected) for child in node["children"].values())
    return members


def summarize(paths):
    """Summarize hazards for a set of bytes paths; the result holds counts only.

    Each path counts at most once per category, and "unsafe" is their union.
    Undecodable paths are counted only as undecodable (and unsafe).
    """
    counts = dict.fromkeys(
        ("unsafe", "undecodable", "reserved", "invalid", "trailing",
         "tooLong", "protected", "collisions"), 0)
    entries = []
    flagged = []
    for path in paths:
        if not isinstance(path, bytes):
            raise TypeError("paths must be bytes")
        try:
            parts = path.decode("utf-8").split("/")
        except UnicodeDecodeError:
            counts["undecodable"] += 1
            counts["unsafe"] += 1
            continue
        found = set()
        for part in parts:
            found |= _hazards(part)
        for category in found:
            counts[category] += 1
        entries.append(parts)
        flagged.append(bool(found))

    colliding = _collision_members(entries)
    counts["collisions"] = len(colliding)
    counts["unsafe"] += sum(bad or index in colliding for index, bad in enumerate(flagged))
    return counts
