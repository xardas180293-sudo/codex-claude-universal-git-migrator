# skill_reconcile.py
"""Plant sichere Skill-Updates; liest und verändert kein Dateisystem."""
import re
import unicodedata
from collections.abc import Mapping

_BAD = re.compile(r'[<>:"\\|?*\x00-\x1f\x7f]')
_HEX = re.compile(r"[0-9a-fA-F]{64}")
_DEVICES = {"CON", "PRN", "AUX", "NUL", "CLOCK$", "CONIN$", "CONOUT$"} | {
    f"{p}{n}" for p in ("COM", "LPT") for n in "0123456789¹²³"
}


_PRIVATE = re.compile(r'(?i)(?:auth\.json|\.claude\.json|\.npmrc|\.netrc|\.ssh|\.aws|\.gnupg|Cookies|Login Data|Local State|.*(?:api[_-]?key|token|creds|credentials|secrets)(?:\..*)?|credentials?\.json|\.credentials.*|host-creds-.*|ccd-session-secrets|\.env(?:\..*)?|\.git|id_rsa|.*\.(?:pem|pfx|key))')

def _skill_path(path):
    parts=path.casefold().split("/")
    for i,part in enumerate(parts):
        if _PRIVATE.fullmatch(part) or "~" in part or any(unicodedata.category(c)=="Cf" for c in part):
            return False
        if part in {".claude",".agents",".codex",".gemini"} and parts[i+1:i+2]!=["skills"]:
            return False
    return True


def _valid_part(part):
    if part in ("", ".", "..") or part[-1] in ". " or _BAD.search(part):
        return False
    if part.split(".")[0].rstrip(" ").upper() in _DEVICES:
        return False
    if not unicodedata.is_normalized("NFC", part):
        return False
    try:
        return len(part.encode("utf-8")) <= 255
    except UnicodeEncodeError:
        return False


def _manifest(name, data):
    if not isinstance(data, Mapping):
        raise TypeError(f"{name}: Mapping erwartet")
    result = {}
    for index, (path, digest) in enumerate(data.items()):
        # Fehlertexte geben bewusst weder Pfad noch Wert wieder.
        if not isinstance(path, str) or len(path)>4096 or not _skill_path(path) or path.count('/')>128 or not all(map(_valid_part, path.split("/"))):
            raise ValueError(f"{name}[{index}]: unzulässiger Pfad")
        if not isinstance(digest, str) or not _HEX.fullmatch(digest):
            raise ValueError(f"{name}[{index}]: kein SHA-256-hex")
        result[path] = digest.lower()
    return result


def _collisions(paths, case_sensitive):
    seen, found = {}, set()
    for path in sorted(paths):
        parts = path.split("/")
        for end in range(1, len(parts) + 1):
            spelling = "/".join(parts[:end])
            key = spelling if case_sensitive else unicodedata.normalize(
                "NFC", spelling.casefold())
            is_file = end == len(parts)
            other, other_is_file, owner = seen.setdefault(key, (spelling, is_file, path))
            if other != spelling:
                found |= {(path, "case_collision"), (owner, "case_collision")}
            if other_is_file != is_file:
                found |= {(path, "file_directory"), (owner, "file_directory")}
    return found


def reconcile_skills(before, desired, actual, *, case_sensitive=False):
    """Liefert Befund, Kopierplan und inversen Plan.

    Operation: path, source ("desired"/"before"), expect (Hash oder None
    für "darf nicht existieren"), sha256 (Hash der Quelle und des Ergebnisses).
    Ungültige Eingaben lösen TypeError/ValueError aus.
    """
    if not isinstance(case_sensitive, bool):
        raise TypeError("case_sensitive: bool erwartet")
    before = _manifest("before", before)
    desired = _manifest("desired", desired)
    actual = _manifest("actual", actual)

    names = ("unchanged", "already_applied", "locally_modified", "missing",
             "unexpected", "obsolete", "retained_after_restore")
    report = {name: [] for name in names}
    conflicts = _collisions(desired.keys() | actual.keys(), case_sensitive)
    copy, restore = [], []

    def op(path, source, expect, digest):
        return {"path": path, "source": source, "expect": expect, "sha256": digest}

    for path in sorted(before.keys() | desired.keys() | actual.keys()):
        b, d, a = before.get(path), desired.get(path), actual.get(path)
        if d is None:
            report["unexpected" if b is None else "obsolete"].append(path)
            if b is not None and a is not None and a != b:
                report["locally_modified"].append(path)
            continue
        if a is None:
            if b is not None:
                report["missing"].append(path)
            copy.append(op(path, "desired", None, d))
        elif a == d:
            report["unchanged" if b == d else "already_applied"].append(path)
        elif a == b:
            copy.append(op(path, "desired", a, d))
        else:
            if b is not None:
                report["locally_modified"].append(path)
            if b != d:  # Sonst bleibt die lokale Anpassung einfach erhalten.
                reason = "target_collision" if b is None else "local_modification"
                conflicts.add((path, reason))
                continue
        if b != d:
            if b is None:
                report["retained_after_restore"].append(path)
            else:
                restore.append(op(path, "before", d, b))

    applied = report["already_applied"]
    incomplete = bool(applied and (copy or conflicts))
    expected = dict(actual)
    if conflicts:
        state, copy, restore = "blocked", [], []
        report["retained_after_restore"] = []
    else:
        state = "resume" if incomplete else "pending" if copy else "complete"
        expected.update((item["path"], item["sha256"]) for item in copy)

    return report | {
        "state": state,
        "incomplete": incomplete,
        "rollback_required": bool(conflicts and applied),
        "rollback_candidates": list(applied) if conflicts else [],
        "conflicts": [{"path": p, "reason": r} for p, r in sorted(conflicts)],
        "copy_plan": copy,
        "restore_plan": restore,
        "expected_after_copy": expected,
    }
