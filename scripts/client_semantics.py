"""Offline projections of historical events. Never dispatch a tool or read its arguments as paths."""
from collections import Counter, defaultdict
from dataclasses import replace
import json

import tool_map
from native import require


def review(conf):
    for option in ("mapTools", "requireContinuity"):
        require(type(conf.get(option, False)) is bool, "boolean matrix policy required")
    if not conf.get("mapTools"):
        require("toolMapRuntime" not in conf, "mapping runtime without mapping")
        return None
    require(all(fmt in tool_map.HOSTS for fmt in conf["route"]), "unsupported tool mapper client")
    # Validate the executable at review as well as in the worker. Use a constant
    # shape so no transcript or argument is sent to the executable at review.
    result = _schemas(conf, "claude", "codex", [dict(name="Bash", fields=["command"])])
    require(result["items"][0]["reversible"], "mapping probe failed")
    return dict(revision=result["revision"], runtimeSha256=result["runtimeSha256"],
                targetSupportVerified=False, executedCalls=0)


def _schemas(conf, source, target, calls):
    cfg = {"from": source, "to": target, "calls": calls}
    if "toolMapRuntime" in conf:
        cfg["runtime"] = conf["toolMapRuntime"]
    return tool_map.run({"toolMap": cfg}, "tool-map")


def translate(conf, ledger, session, target):
    """Translate from each event's actual authoring client, never from a lossy hop."""
    require(not _pairing(session)[3], "unpaired source calls or ambiguous arguments")
    events = list(session.events)
    pending = defaultdict(lambda: defaultdict(list))
    names = {}
    start = 0
    for item in ledger["inputs"]:
        end = item.get("eventEnd")
        require(type(end) is int and start <= end <= len(events), "unbound event generation")
        source = item["client"]
        require(source in tool_map.HOSTS, "unsupported historical tool schema")
        for index in range(start, end):
            call = events[index]
            if call.kind.value != "tool_call":
                continue
            args = call.payload.get("input")
            require(type(args) is dict and call.tool_call_id and call.tool_call_id not in names,
                    "ambiguous tool arguments or identity")
            names[call.tool_call_id] = call.tool_name
            if source != target:
                pending[source][call.tool_name, tuple(sorted(args))].append(index)
        start = end
    require(start == len(events), "missing generation")
    changed = translated = 0
    for source, grouped in pending.items():
        shapes = list(grouped)
        for offset in range(0, len(shapes), 256):
            batch = shapes[offset:offset+256]
            response = _schemas(conf, source, target, [dict(name=k, fields=list(fields)) for k, fields in batch])
            for shape, item in zip(batch, response["items"], strict=True):
                require(item["reversible"], "nonreversible tool mapping")
                for index in grouped[shape]:
                    event = events[index]
                    args = {item["renamed"].get(k, k): v for k, v in event.payload["input"].items()}
                    require(len(args) == len(shape[1]) and set(args) == set(item["fields"]),
                            "ambiguous parameter mapping")
                    events[index] = replace(event, tool_name=item["name"], payload=dict(event.payload, input=args))
                    names[event.tool_call_id] = item["name"]
                    changed += int(item["changed"])
                    translated += 1
    for index, event in enumerate(events):
        if event.kind.value == "tool_result" and event.tool_name:
            require(event.tool_call_id in names, "unbound tool response")
            events[index] = replace(event, tool_name=names[event.tool_call_id])
    return replace(session, events=tuple(events)), dict(translated=translated, changed=changed,
             executedCalls=0, targetSupportVerified=False, revision=tool_map.REV, runtimeSha256=tool_map.PIN)


def _pairing(session, *, wrap=False):
    """Compare call identity, fields, response, order and errors without publishing payloads."""
    calls, results, order, errors = {}, {}, [], Counter()
    for index, event in enumerate(session.events):
        kind, key = event.kind.value, event.tool_call_id
        if kind not in ("tool_call", "tool_result"):
            continue
        if not key:
            errors["missing-id"] += 1
            continue
        order.append((index, kind, key))
        if kind == "tool_call":
            if key in calls:
                errors["duplicate-call"] += 1
            if not event.tool_name or type(event.payload.get("input")) is not dict:
                errors["unparsed-schema"] += 1
            calls[key] = (event.tool_name, json.dumps(event.payload.get("input"), sort_keys=True, allow_nan=False))
        else:
            if key in results:
                errors["duplicate-result"] += 1
            if key not in calls:
                errors["orphan-result"] += 1
            elif event.tool_name and event.tool_name != calls[key][0]:
                errors["mismatched-name"] += 1
            text = event.text
            if wrap:
                text = json.dumps([{"output": text}], sort_keys=True, ensure_ascii=False, allow_nan=False)
            results[key] = (text, event.payload.get("is_error") is True)
    if calls.keys() - results.keys():
        errors["unfinished"] += len(calls.keys() - results.keys())
    return calls, results, order, dict(errors)


def assess(expected, actual, hop, inputs):
    """Bounded evidence of transcript continuity, never an assertion of client activation."""
    before = _pairing(expected, wrap=hop["target"] == "gemini" and hop["mode"] == "format-projection")
    after = _pairing(actual) if actual else ({}, {}, [], {})
    issues = []
    if not hop["dialogueEqual"]:
        issues.append("dialogue")
    if before[3] or after[3]:
        issues.append("incomplete-tools")
    for pos, key in enumerate(("tool-arguments", "tool-results", "tool-order")):
        if before[pos] != after[pos]:
            issues.append(key)
    images = hop["images"]
    if images and (images["verified"] is False or images["verified"] is None and
                   (any(images["counts"].values()) or any(images["sourceCounts"].values()))):
        issues.append("media")
    if hop["mode"] != "byte-identical-snapshot":
        if any(any(item["omissions"].values()) for item in inputs):
            issues.append("reader-omissions")
        if hop["dropped"]:
            issues.append("converter-omissions")
        if hop.get("warnings"):
            issues.append("converter-warnings")
        for key in ("compaction", "opaque", "boundaries"):
            if hop["fidelity"] and hop["fidelity"][key] is False:
                issues.append(key)
    return dict(state="review" if issues else "checked", reasons=issues, calls=len(before[0]),
                results=len(before[1]), sourceIssues=before[3], targetIssues=after[3],
                comparedPairs=len(before[0].keys() & before[1].keys()),
                runtimeResumed=False, targetSupportVerified=False)
