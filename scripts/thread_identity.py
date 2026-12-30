# Adapted from xlogix/thread-project-linker-skill 3d8c8ef, scripts/reassign_thread.py. See LICENSE-xlogix.
import json
from pathlib import Path
THREAD_PREFIX = 'codex://threads/'


def _unique(items):
    seen = {}
    for key, value in items:
        if key in seen:
            raise ValueError('ambiguous session metadata')
        seen[key] = value
    return seen


def parse_thread_id(value: str) -> str:
    candidate = value.strip()
    if candidate.startswith(THREAD_PREFIX):
        candidate = candidate[len(THREAD_PREFIX) :]
    if not candidate:
        raise ValueError('Thread ID is empty.')
    return candidate


def load_first_session_meta(path: Path) -> dict:
    with path.open('r', encoding='utf-8') as src:
        first_line = src.readline()
    if not first_line:
        raise RuntimeError(f'Rollout file is empty: {path}')
    try:
        first_obj = json.loads(first_line, object_pairs_hook=_unique)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f'Failed to parse first JSONL line in {path}: {exc}') from exc

    if not isinstance(first_obj, dict) or first_obj.get('type') != 'session_meta':
        raise RuntimeError(f'First JSONL entry is not session_meta in {path}')
    return first_obj


def effective_workspace(path: Path, key: str):
    """The original header survives relocation. Inspect later native settings for this exact ID."""
    header = load_first_session_meta(path)['payload']
    if header['id'] != key:
        raise ValueError('session identity')
    cwd = header['cwd']
    roots = header.get('runtime_workspace_roots', header.get('runtimeWorkspaceRoots'))
    applied = 0
    with path.open('rb') as src:
        next(src)
        for raw in src:
            obj = json.loads(raw, object_pairs_hook=_unique)
            if obj.get('type') == 'session_meta':
                raise ValueError('mixed session metadata')
            if obj.get('type') != 'event_msg':
                continue
            payload = obj.get('payload', {})
            if payload.get('type') != 'thread_settings_applied':
                continue
            if payload.get('thread_id') != key:
                raise ValueError('foreign thread settings')
            assignment = payload['thread_settings']
            cwd = assignment['cwd']
            roots = assignment.get('runtime_workspace_roots', assignment.get('runtimeWorkspaceRoots'))
            if not isinstance(roots, list) or not roots:
                raise ValueError('stale workspace roots')
            applied += 1
    return cwd, roots, applied
