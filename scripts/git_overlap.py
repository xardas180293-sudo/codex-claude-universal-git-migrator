"""Count path overlaps between the two sides of a Git pull request, without filenames."""
import unicodedata

# Trie key marking the end of a base path; path components are always str.
_END = None


def _components(path):
    """Return the folded slash components of a path, or None if it is not UTF-8."""
    try:
        text = path.decode("utf-8")
    except UnicodeDecodeError:
        return None
    folded = unicodedata.normalize("NFC", text).casefold()
    # Case folding can leave decomposed sequences, so normalize once more.
    return unicodedata.normalize("NFC", folded).split("/")


def summarize(base_paths, pr_paths):
    """Summarize how the changed paths of a PR overlap those of its base.

    Both arguments are sets of bytes holding relative paths. Each PR path lands in
    at most one of ``exact``, ``folded`` and ``prefix``, in that order.
    ``undecodable`` is counted independently: a PR path that is not UTF-8 is
    compared by exact bytes only and may therefore also count as ``exact``.
    """
    # A component trie keeps the work linear in the total length of all paths,
    # even for very deep paths.
    trie = {}
    for path in base_paths:
        parts = _components(path)
        if parts is None:
            continue
        node = trie
        for part in parts:
            node = node.setdefault(part, {})
        node[_END] = True

    result = dict(exact=0, folded=0, prefix=0, undecodable=0)
    for path in pr_paths:
        parts = _components(path)
        if parts is None:
            result["undecodable"] += 1
        if path in base_paths:
            result["exact"] += 1
            continue
        if parts is None:
            continue
        node = trie
        base_is_prefix = False
        for part in parts:
            base_is_prefix = base_is_prefix or _END in node
            node = node.get(part)
            if node is None:
                break
        if node is not None and _END in node:
            result["folded"] += 1
        # A surviving node that is not a base path end has base paths below it.
        elif base_is_prefix or node is not None:
            result["prefix"] += 1
    return result
