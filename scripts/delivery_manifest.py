import re
import unicodedata

_ERROR = "invalid manifest"
_KEYS = ("file", "source", "id", "project", "bytes", "sha256")
_DEVICES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"]
    + [prefix + digit for prefix in ("COM", "LPT") for digit in "0123456789¹²³"]
)


def _require(condition):
    if not condition:
        raise ValueError(_ERROR)


def _text(value, limit):
    _require(type(value) is str and 0 < len(value) <= limit)
    return value


def _is_device(name):
    return name.split(".", 1)[0].rstrip(" ").upper() in _DEVICES


def _project_key(path):
    _text(path, 4096)
    _require(
        all(
            unicodedata.category(char)[0] != "C"
            and unicodedata.category(char) not in ("Zl", "Zp")
            for char in path
        )
    )
    windows = re.match(r"[A-Za-z]:\\", path) is not None
    if windows:
        _require("/" not in path)
        tail = path[3:]
        separator = "\\"
    else:
        _require(path.startswith("/") and "\\" not in path)
        tail = path[1:]
        separator = "/"
    if tail:
        for part in tail.split(separator):
            _require(part not in ("", ".", "..") and len(part) <= 255)
            if windows:
                _require(not any(char in '<>:"|?*' for char in part))
                _require(not part.endswith((" ", ".")))
                _require(not _is_device(part))
                _require(
                    re.fullmatch(r"[^. ]{1,6}~[0-9]+(\.[^. ]{0,3})?", part)
                    is None
                )
    normalized = unicodedata.normalize("NFC", path)
    return ("windows", normalized.lower()) if windows else ("posix", normalized)


def portable_manifest(records):
    _require(type(records) is list and 1 <= len(records) <= 32)
    snapshot = records.copy()
    _require(1 <= len(snapshot) <= 32)
    projects = []
    sessions = []
    project_indexes = {}
    seen_files = set()
    seen_sessions = set()
    for original in snapshot:
        _require(type(original) is dict and len(original) == len(_KEYS))
        record = original.copy()
        _require(all(type(key) is str for key in record))
        _require(set(record) == set(_KEYS))

        filename = _text(record["file"], 255)
        _require(
            re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*\.jsonl", filename)
            is not None
        )
        _require(not _is_device(filename))
        file_key = filename.lower()
        _require(file_key not in seen_files)
        seen_files.add(file_key)

        source = _text(record["source"], 6)
        _require(source in ("codex", "claude"))
        identifier = _text(record["id"], 128)
        _require(re.fullmatch(r"[A-Za-z0-9._-]+", identifier) is not None)
        _require(identifier not in (".", ".."))
        session_key = (source, identifier.lower())
        _require(session_key not in seen_sessions)
        seen_sessions.add(session_key)

        size = record["bytes"]
        _require(type(size) is int and 0 < size <= 2**53 - 1)
        digest = _text(record["sha256"], 64)
        _require(re.fullmatch(r"[0-9a-f]{64}", digest) is not None)

        project = record["project"]
        key = _project_key(project)
        if key not in project_indexes:
            project_indexes[key] = len(projects)
            projects.append(project)
        index = project_indexes[key]
        _require(projects[index] == project)

        sessions.append(
            {
                "file": filename,
                "source": source,
                "id": identifier,
                "project": index,
                "bytes": size,
                "sha256": digest,
            }
        )
    return {"schema": 1, "projects": projects, "sessions": sessions}


def _same(actual, expected):
    if type(actual) is not type(expected):
        return False
    if type(expected) is dict:
        if len(actual) != len(expected):
            return False
        if not all(type(key) is str for key in actual):
            return False
        return set(actual) == set(expected) and all(
            _same(actual[key], value) for key, value in expected.items()
        )
    if type(expected) is list:
        return len(actual) == len(expected) and all(
            _same(left, right) for left, right in zip(actual, expected)
        )
    return actual == expected


def validate_manifest(data, records):
    expected = portable_manifest(records)
    _require(_same(data, expected))
    return expected
