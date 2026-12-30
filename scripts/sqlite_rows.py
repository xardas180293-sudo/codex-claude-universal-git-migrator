"""Order-independent fingerprint of one SQLite record. Pure: no I/O."""
from collections.abc import Sequence
import hashlib
import math
import struct

# Changing the framing changes every digest, so it needs a new version here.
_DOMAIN = b"sqlite-row-fingerprint\x00v1\x00"


def _length(size):
    return size.to_bytes(8, "big")


def _utf8(text):
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        pass
    # Raised outside the handler so the original text is not kept in __context__.
    raise ValueError("invalid string")


def _encode(value):
    """Return (type tag, payload) for one native SQLite value."""
    # Exact types only: bool and other subclasses are rejected.
    kind = type(value)
    if value is None:
        return b"N", b""
    if kind is bytes:
        return b"B", value
    if kind is str:
        return b"S", _utf8(value)
    if kind is int and -(1 << 63) <= value < (1 << 63):
        return b"I", value.to_bytes(8, "big", signed=True)
    if kind is float and math.isfinite(value):
        return b"F", struct.pack(">d", value)
    raise ValueError("unsupported value")


def fingerprint(columns, row):
    """Return the 32-byte SHA-256 digest of the name/value pairs of a row.

    columns is a sequence of unique nonempty str names. row is a tuple or list
    of the same length holding None, bytes, signed 64-bit int, finite float or
    str. Pairs are hashed in code point order of the names, without Unicode
    normalization. Invalid input raises ValueError without any input content.
    """
    if not isinstance(columns, Sequence) or isinstance(
            columns, (str, bytes, bytearray, memoryview)):
        raise ValueError("invalid schema")
    if type(row) not in (tuple, list):
        raise ValueError("invalid row")
    names = tuple(columns)
    if not all(type(name) is str and name for name in names):
        raise ValueError("invalid schema")
    if len(set(names)) != len(names):
        raise ValueError("invalid schema")
    if len(row) != len(names):
        raise ValueError("invalid row")

    digest = hashlib.sha256(_DOMAIN)
    digest.update(_length(len(names)))
    for name, value in sorted(zip(names, row), key=lambda pair: pair[0]):
        encoded = _utf8(name)
        tag, payload = _encode(value)
        digest.update(_length(len(encoded)))
        digest.update(encoded)
        digest.update(tag)
        digest.update(_length(len(payload)))
        digest.update(payload)
    return digest.digest()
