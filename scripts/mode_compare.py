"""Compare two closed model-routing snapshots without exposing raw values."""

_APPS = ("codex", "claude", "claude-desktop")
_TIERS = ("haiku", "sonnet", "opus")
_FIELDS = frozenset(
    {"id", "app_type", "name", "is_current", "is_official", "tier_models"}
)


def _index(snapshot):
    """Validate a snapshot and index it without mutating or retaining it.

    Error messages are fixed text, so rejected values are never echoed.
    """
    if type(snapshot) is not list:
        raise ValueError("snapshot must be a list")

    records = {app: {} for app in _APPS}
    current = {}

    for item in snapshot:
        if type(item) is not dict or set(item) != _FIELDS:
            raise ValueError("record must be a dict with exactly the required fields")

        app = item["app_type"]
        if type(app) is not str or app not in _APPS:
            raise ValueError("invalid app_type")

        record_id = item["id"]
        if type(record_id) is not str or not record_id:
            raise ValueError("id must be a nonempty string")
        if record_id in records[app]:
            raise ValueError("duplicate id within an app")

        if type(item["name"]) is not str or not item["name"]:
            raise ValueError("name must be a string")
        if type(item["is_current"]) is not bool or type(item["is_official"]) is not bool:
            raise ValueError("flags must be booleans")

        tiers = item["tier_models"]
        if type(tiers) is not dict or any(
            type(tier) is not str
            or tier not in _TIERS
            or type(model) is not str
            or not model
            for tier, model in tiers.items()
        ):
            raise ValueError("invalid tier_models")

        if item["is_current"]:
            if app in current:
                raise ValueError("multiple current records within an app")
            current[app] = record_id

        records[app][record_id] = {
            "name": item["name"],
            "is_official": item["is_official"],
            "tier_models": dict(tiers),
        }

    return records, current


def compare_modes(before, after):
    """Return a per-app summary made only of fixed labels, counts and nulls.

    Records are matched by (app_type, id).

    tier_mappings_changed counts (matched record, tier) pairs that were
    added, removed or substituted. Added and removed records are not included.

    current is one of: absent (none on either side), gained, lost,
    switched (different id), or unchanged (same id, though its contents
    may differ).

    current_tiers_changed lists every effective tier that was added, removed
    or substituted. current_tiers_removed is the removed subset. Both are
    None when either side has no current record, which differs from []
    (compared, with no difference).
    """
    old, old_current = _index(before)
    new, new_current = _index(after)
    result = {}

    for app in _APPS:
        old_records, new_records = old[app], new[app]
        matched = old_records.keys() & new_records.keys()
        pairs = [(old_records[key], new_records[key]) for key in matched]

        old_id = old_current.get(app)
        new_id = new_current.get(app)
        removed_tiers = changed_tiers = None

        if old_id is None:
            state = "absent" if new_id is None else "gained"
        elif new_id is None:
            state = "lost"
        else:
            state = "unchanged" if old_id == new_id else "switched"
            old_tiers = old_records[old_id]["tier_models"]
            new_tiers = new_records[new_id]["tier_models"]
            removed_tiers = [
                tier for tier in _TIERS
                if tier in old_tiers and tier not in new_tiers
            ]
            changed_tiers = [
                tier for tier in _TIERS
                if old_tiers.get(tier) != new_tiers.get(tier)
            ]

        result[app] = {
            "added": len(new_records.keys() - old_records.keys()),
            "removed": len(old_records.keys() - new_records.keys()),
            "renamed": sum(a["name"] != b["name"] for a, b in pairs),
            "official_changed": sum(
                a["is_official"] != b["is_official"] for a, b in pairs
            ),
            "tier_mappings_changed": sum(
                a["tier_models"].get(tier) != b["tier_models"].get(tier)
                for a, b in pairs
                for tier in _TIERS
            ),
            "current": state,
            "current_tiers_removed": removed_tiers,
            "current_tiers_changed": changed_tiers,
        }

    return result
