import hashlib
import json
import math


class TurnAudit:
    """Incremental fidelity digest of historical tool call/result events.

    Raw names, arguments and results are never stored on the instance. Call IDs
    are kept only as SHA-256 digests. A rejected event leaves the state unchanged.
    All failures raise ValueError with a fixed message that contains no input.
    Each value may nest at most 256 containers and hold at most 1,000,000 nodes.
    These limits also stop cyclic structures.
    A successful finish() seals the session against further events.
    """

    __slots__ = (
        "_hash",
        "_pending",
        "_completed",
        "_events",
        "_calls",
        "_errors",
        "_finished",
    )

    _MAX_ID = 512
    _MAX_EVENTS = 100_000
    _MAX_PENDING = 4096
    _MAX_DEPTH = 256
    _MAX_NODES = 1_000_000

    def __init__(self):
        self._hash = hashlib.sha256(b"TurnAudit:1\x00")
        self._pending = set()
        self._completed = set()
        self._events = 0
        self._calls = 0
        self._errors = 0
        self._finished = False

    def add(self, kind, call_id, name=None, value=None, error=None):
        if self._finished:
            raise ValueError("session finished")
        if self._events >= self._MAX_EVENTS:
            raise ValueError("event limit exceeded")
        if type(kind) is not str or kind not in ("call", "result"):
            raise ValueError("invalid kind")
        if type(call_id) is not str or not 0 < len(call_id) <= self._MAX_ID:
            raise ValueError("invalid call_id")
        if kind == "call":
            if type(name) is not str or not name:
                raise ValueError("invalid name")
            if error is not None:
                raise ValueError("invalid error flag")
        else:
            if name is not None:
                raise ValueError("invalid name")
            if type(error) is not bool:
                raise ValueError("invalid error flag")

        self._validate(value)
        payload = self._encode([kind, call_id, name, value, error])
        key = hashlib.sha256(self._encode(call_id)).digest()

        if kind == "call":
            if key in self._pending or key in self._completed:
                raise ValueError("duplicate call")
            if len(self._pending) >= self._MAX_PENDING:
                raise ValueError("pending limit exceeded")
            self._pending.add(key)
            self._calls += 1
        else:
            if key in self._completed:
                raise ValueError("duplicate completion")
            if key not in self._pending:
                raise ValueError("unbound result")
            self._pending.remove(key)
            self._completed.add(key)
            self._errors += int(error)

        self._hash.update(len(payload).to_bytes(8, "big"))
        self._hash.update(payload)
        self._events += 1

    def finish(self):
        if self._pending:
            raise ValueError("unclosed calls")
        self._finished = True
        return {
            "calls": self._calls,
            "errors": self._errors,
            "sha256": self._hash.hexdigest(),
        }

    def _validate(self, value):
        stack = [(value, 0)]
        nodes = 1
        while stack:
            item, depth = stack.pop()
            item_type = type(item)
            if item is None or item_type in (str, bool, int):
                continue
            if item_type is float:
                if not math.isfinite(item):
                    raise ValueError("invalid number")
                continue
            if item_type is not list and item_type is not dict:
                raise ValueError("invalid value type")
            if depth >= self._MAX_DEPTH:
                raise ValueError("value too deep")
            nodes += len(item)
            if nodes > self._MAX_NODES:
                raise ValueError("value too large")
            if item_type is dict:
                for key in item:
                    if type(key) is not str:
                        raise ValueError("invalid object key")
                children = item.values()
            else:
                children = item
            stack.extend((child, depth + 1) for child in children)

    @staticmethod
    def _encode(value):
        try:
            return json.dumps(
                value,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        except (ValueError, RecursionError):
            pass
        # Raised outside the handler so no input is attached as exception context.
        raise ValueError("unencodable value")


def _audit(events):
    audit = TurnAudit()
    for e in events:
        if type(e) is not dict:
            raise ValueError("invalid tool record")
        if e.keys() == {"kind", "call_id", "name", "arguments"} and e["kind"] == "tool_call":
            audit.add("call", e["call_id"], e["name"], e["arguments"])
        elif e.keys() == {"kind", "call_id", "output", "is_error"} and e["kind"] == "tool_result":
            audit.add("result", e["call_id"], value=e["output"], error=e["is_error"])
        else:
            raise ValueError("unexpected tool record")
    return audit.finish()


def check(source_events, target_events):
    """Consume both iterators once. Compare order, exact JSON types and pairing."""
    expected = _audit(source_events)
    if _audit(target_events) != expected:
        raise ValueError("historical tool events changed")
    return expected
