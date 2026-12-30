"""Produce a local, opt-in performance patch for exactly one Cozempic revision.

Returns bytes. Never imports the input, changes a file, or searches a profile.
"""
from hashlib import sha256
from inspect import getsource

REVISION = "fd41e95b85f283286eaca9419c19825abb6d053b"
SOURCE = "aa4b26dcabb6323d5737d2e34dc9c72fc9c982af132f87ce192900b935afba42"
PATH = "src/cozempic/recap.py"
TAGS = ("system-reminder", "local-command-caveat", "command-name",
        "command-message", "command-args", "local-command-stdout")


def _without_tag_pairs(text: str, tag: str) -> str:
    """Match the first opening tag through the first following closing tag."""
    left, right = "<" + tag + ">", "</" + tag + ">"
    pos = 0
    pieces = []
    while (start := text.find(left, pos)) >= 0:
        end = text.find(right, start + len(left))
        if end < 0:
            break
        pieces.append(text[pos:start])
        pos = end + len(right)
    pieces.append(text[pos:])
    return "".join(pieces)


def patched(source: bytes) -> bytes:
    """Replace each literal non-greedy DOTALL pass with a disjoint scan."""
    if sha256(source).hexdigest() != SOURCE:
        raise ValueError("unrecognized Cozempic recap source")
    helper = getsource(_without_tag_pairs).encode("ascii") + b"\n\n"
    anchor = b"def _clean_user_text("
    if source.count(anchor) != 1:
        raise ValueError("missing recap anchor")
    result = source.replace(anchor, helper + anchor)
    for tag in TAGS:
        old = f'text = re.sub(r"<{tag}>.*?</{tag}>", "", text, flags=re.DOTALL)'.encode()
        if result.count(old) != 1:
            raise ValueError("missing tag replacement")
        result = result.replace(old, f'text = _without_tag_pairs(text, "{tag}")'.encode())
    return result
