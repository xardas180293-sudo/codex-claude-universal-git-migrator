# claude_chain.py
"""Schreibfreier Abgleich eines JSONL-Session-Exports mit dem Sessions-Index."""
import ntpath
import posixpath
import re
from collections import defaultdict

_TAG = re.compile(
    r"<(/?)(system-reminder|command-name|command-message|command-args|"
    r"local-command-stdout|local-command-stderr|local-command-caveat|"
    r"bash-input|bash-stdout|bash-stderr|task-notification|ide_opened_file|"
    r"ide_selection|user-prompt-submit-hook|thinking)(?![\w-])([^<>]*)(>?)", re.I)
_UUID = re.compile(
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|"
    r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])", re.I)
_PATHMARK = re.compile(r"[/\\]|\b[A-Za-z]:(?=\S)")


def _path_key(path):
    if not isinstance(path, str) or not path or "\0" in path:
        return None
    if re.match(r"[A-Za-z]:[\\/]|\\\\|//", path):
        if ".." in re.split(r"[\\/]", path):
            return None
        return "windows", ntpath.normcase(ntpath.normpath(path))
    if path.startswith("/") and ".." not in path.split("/"):
        return "posix", posixpath.normpath(path)
    return None


def _strip_system(text):
    """Entfernt Systemblöcke; bei unklarer Struktur wird alles verworfen."""
    out, stack, pos = [], [], 0
    for match in _TAG.finditer(text):
        closing, tag, attrs, end = match.groups()
        if not end:
            return ""
        if not stack:
            out.append(text[pos:match.start()])
        if closing:
            if not stack or stack.pop() != tag.lower():
                return ""
        elif not attrs.endswith("/"):
            stack.append(tag.lower())
        pos = match.end()
    if stack:
        return ""
    out.append(text[pos:])
    return "".join(out).strip()


def _redact(text):
    lines = []
    for line in _UUID.sub("[ID]", text).split("\n"):
        match = _PATHMARK.search(line)
        if match:
            # Pfade können Leerzeichen enthalten: Rest der Zeile entfernen.
            cut = match.start()
            while cut and not line[cut - 1].isspace():
                cut -= 1
            line = line[:cut] + "[Pfad entfernt]"
        lines.append(line)
    return "\n".join(lines).strip()


def _visible(row):
    """Liefert (sichtbarer Text, trennt die Paarbildung)."""
    kind = row["type"]
    if kind not in ("user", "assistant") or row.get("isSidechain") or row.get("isMeta"):
        return "", False
    content = row["message"]["content"]
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
    if any(b.get("type") == "tool_result" for b in blocks):
        return "", False
    is_user = kind == "user"
    if (row.get("isCompactSummary") or row.get("isVisibleInTranscriptOnly")
            or row.get("isApiErrorMessage")
            or row["message"].get("model") == "<synthetic>"):
        return "", is_user
    parts = (_strip_system(b["text"]) for b in blocks if b.get("type") == "text")
    text = "\n".join(p for p in parts if p)
    if is_user and text.startswith("[Request interrupted by user"):
        text = ""
    text = _redact(text)
    return text, is_user and not text


def _valid(row):
    if not isinstance(row, dict) or "parentUuid" not in row:
        return False
    if not all(isinstance(row.get(k), str) and row[k]
               for k in ("uuid", "sessionId", "type", "cwd")):
        return False
    parent = row["parentUuid"]
    if parent is not None and not (isinstance(parent, str) and parent):
        return False
    if not isinstance(row.get("isSidechain", False), bool):
        return False
    if row["type"] not in ("user", "assistant"):
        return True
    message = row.get("message")
    if not isinstance(message, dict) or message.get("role") != row["type"]:
        return False
    content = message.get("content")
    return isinstance(content, str) or (
        isinstance(content, list) and all(
            isinstance(b, dict)
            and (b.get("type") != "text" or isinstance(b.get("text"), str))
            for b in content))


def _blocked(code):
    return {"status": "blocked", "pairs": [], "diagnostics": [code],
            "index_proposal": None}


def reconcile(rows, index, project):
    target = _path_key(project)
    if target is None:
        return _blocked("invalid_project")
    if not isinstance(rows, list) or not rows:
        return _blocked("invalid_rows")
    entries = index.get("entries") if isinstance(index, dict) else None
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        return _blocked("invalid_index")

    nodes, notes, session = {}, set(), None
    for row in rows:
        if not _valid(row):
            return _blocked("invalid_rows")
        session = session or row["sessionId"]
        if row["sessionId"] != session:
            return _blocked("foreign_session")
        if _path_key(row["cwd"]) != target:
            return _blocked("foreign_project")
        old = nodes.get(row["uuid"])
        if old is None:
            nodes[row["uuid"]] = row
        elif old == row:
            notes.add("exact_duplicate_removed")
        else:
            return _blocked("conflicting_duplicate")

    children, roots = defaultdict(list), []
    for uid, row in nodes.items():
        parent = row["parentUuid"]
        if parent is None:
            roots.append(uid)
        elif parent not in nodes:
            return _blocked("missing_parent")
        elif nodes[parent].get("isSidechain") and not row.get("isSidechain"):
            return _blocked("sidechain_parent")
        else:
            children[parent].append(uid)
    order = list(roots)
    for uid in order:  # iterativ, keine Rekursionsgrenze
        order.extend(children.get(uid, ()))
    if len(order) != len(nodes):
        return _blocked("parent_cycle")
    if sum(not nodes[u].get("isSidechain") for u in roots) != 1:
        return _blocked("main_root_count")

    shown = {u: _visible(nodes[u]) for u in order}
    live = set()  # Knoten mit sichtbarem Inhalt in sich oder darunter
    for uid in reversed(order):
        if nodes[uid].get("isSidechain"):
            continue
        main = [c for c in children.get(uid, ()) if not nodes[c].get("isSidechain")]
        alive = sum(c in live for c in main)
        if alive > 1:
            return _blocked("multiple_branches")
        if len(main) > 1:
            notes.add("technical_branch_ignored")
        if alive or shown[uid][0]:
            live.add(uid)

    pairs, users, answers = [], [], []
    count, last_id = 0, None

    def flush():
        if users and answers:
            pairs.append({"user": "\n\n".join(users),
                          "assistant": "\n\n".join(answers)})
        elif users:
            notes.add("unanswered_user")
        users.clear()
        answers.clear()

    for uid in order:
        if uid not in live:
            continue
        text, barrier = shown[uid]
        if barrier:
            flush()
            last_id = None
        if not text:
            continue
        if nodes[uid]["type"] == "user":
            if answers:
                flush()
            users.append(text)
            count, last_id = count + 1, None
        else:
            message_id = nodes[uid]["message"].get("id")
            if message_id is None or message_id != last_id:
                count += 1
            last_id = message_id
            if users:
                answers.append(text)
            else:
                notes.add("orphan_assistant")
    flush()

    matches = [(i, e) for i, e in enumerate(entries) if e.get("sessionId") == session]
    if len(matches) > 1:
        return _blocked("duplicate_index_entry")
    proposal = None
    if not matches:
        notes.add("index_entry_missing")
        if count:
            proposal = {"action": "add_entry", "messageCount": count,
                        "projectPath": "use_project_argument"}
    else:
        position, entry = matches[0]
        changes = {}
        path = entry.get("projectPath")
        if path is None or path == "":
            changes["projectPath"] = "use_project_argument"
        elif _path_key(path) != target:
            return _blocked("foreign_index_project")
        old_count = entry.get("messageCount")
        if count and (type(old_count) is not int or old_count != count):
            changes["messageCount"] = count
        if changes:
            notes.add("index_mismatch")
            proposal = {"action": "update_entry", "entry_position": position, **changes}
    if not count:
        notes.add("no_visible_messages")
    return {"status": "ok", "pairs": pairs, "diagnostics": sorted(notes),
            "index_proposal": proposal}
