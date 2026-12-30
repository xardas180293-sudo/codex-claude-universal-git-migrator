"""Rehearse agent-handoff's two Codex transforms on one closed JSONL export.

rewriteReview = {originalRoot, root, file, sha256, closed:true}. Both passes start
from the same bytes. Compare ordered nonblank objects, retaining JSON number
spellings to expose precision loss. No materialization of referenced history.
"""
import json
from pathlib import Path
import subprocess
import tempfile

import bridge_review
from native import require
from original_read import _input
from resources import _direct, _path

_REPO = "DavidDingXu/agent-handoff"
_REV = "4c33bb052eadae61f21615029e573acba5ad1d60"
_PINS = {
    "iterate": "60c0b47de49fc45a5ba87e1212bcb3f71e9b37b6b2df2fcca82a6f8f7c9a0f1d",
    "rewrite": "b566bd9e638946c1de82bb866dca97b61146dddfc54f1128d579ef3df95ecc8d",
}

_MAIN = r"""
package main

import (
    "bytes"
    "encoding/json"
    "io"
    "os"
    "reflect"
    "time"
    s "review/session"
)

const target = "00000000-0000-4000-8000-000000000615"
const cwd = "/synthetic/receiver"
const stamp = "2001-02-03T04:05:06.789Z"

type object = map[string]any

func check(ok bool) { if !ok { os.Exit(2) } }

func parse(raw []byte) ([]object, int) {
    var rows []object
    blanks := 0
    for _, line := range bytes.Split(bytes.TrimSuffix(raw, []byte{'\n'}), []byte{'\n'}) {
        if len(bytes.TrimSpace(line)) == 0 { blanks++; continue }
        dec := json.NewDecoder(bytes.NewReader(line))
        dec.UseNumber()
        var row object
        check(dec.Decode(&row) == nil && row != nil && dec.Decode(new(any)) == io.EOF)
        rows = append(rows, row)
    }
    return rows, blanks
}

type counters struct {
    Records, InputBlankLines, OutputBlankLines int
    HistoryFields, HistoryRemoved int
    SourceIdentities, IdentitiesRewritten, IdentitiesAdded int
    ForeignIdentities, ForeignPreserved int
    TimestampTargets, TimestampsSet, CwdTargets, CwdSet int
    DialogueRecords, DialogueDrift, OtherRecordDrift int
}

func compare(raw, output []byte, rewrite bool) counters {
    before, initial := parse(raw)
    after, final := parse(output)
    check(len(before) == len(after) && len(before)>0)
    c := counters{Records:len(before), InputBlankLines:initial, OutputBlankLines:final}
    ids := map[string]bool{}
    for _, key := range []string{"id","session_id"} {
        if id, ok := s.Payload(before[0])[key].(string); ok && id != "" { ids[id] = true }
    }
    for i, row := range before {
        got := after[i]
        p, q := s.Payload(row), s.Payload(got)
        header := s.Type(row) == "session_meta"
        if header {
            for _, k := range []string{"history_mode","history_base","context_window"} {
                if _, ok := p[k]; ok {
                    c.HistoryFields++
                    if _, remains := q[k]; !remains { c.HistoryRemoved++ }
                    delete(p,k)
                }
            }
        }
        // Model only the documented changes. Check foreign top-level payload
        // references separately, leaving nested identifiers in the drift check.
        for _, k := range []string{"id","session_id","thread_id"} {
            if k == "id" && !header { continue }
            id, _ := p[k].(string)
            check(id != target)
            if ids[id] {
                c.SourceIdentities++
                if rewrite {
                    if q[k] == target { c.IdentitiesRewritten++ }
                    p[k] = target
                }
            } else if header && k == "session_id" && rewrite {
                // A malformed alias is not a missing identity. Do not mask it as an addition.
                check(p[k] == nil || p[k] == "")
                if q[k] == target { c.IdentitiesAdded++ }
                p[k] = target
            } else if id != "" {
                c.ForeignIdentities++
                if q[k] == id { c.ForeignPreserved++ }
            }
        }
        if rewrite && p != nil && (header || s.Type(row) == "turn_context") {
            c.CwdTargets++
            if q["cwd"] == cwd { c.CwdSet++ }
            p["cwd"] = cwd
            if header {
                c.TimestampTargets++
                if q["timestamp"] == stamp { c.TimestampsSet++ }
                p["timestamp"] = stamp
                if row["timestamp"] != nil {
                    c.TimestampTargets++
                    if got["timestamp"] == stamp { c.TimestampsSet++ }
                    row["timestamp"] = stamp
                }
            }
        }
        // Count durable and event representations individually, without
        // interpreting dialogue, image references, or tool payloads.
        kind := s.PayloadType(row)
        if (s.Type(row) == "response_item" && kind == "message") ||
           (s.Type(row) == "event_msg" && (kind == "user_message" || kind == "agent_message")) {
            c.DialogueRecords++
            drift := false
            for _, k := range []string{"role","content","message"} {
                a, hasA := p[k]
                b, hasB := q[k]
                if hasA != hasB || !reflect.DeepEqual(a,b) { drift = true }
                delete(p,k)
                delete(q,k)
            }
            if drift { c.DialogueDrift++ }
        }
        if !reflect.DeepEqual(row,got) { c.OtherRecordDrift++ }
    }
    return c
}

func main() {
    raw, err := io.ReadAll(os.Stdin)
    check(err == nil)
    now, err := time.Parse(time.RFC3339Nano, stamp)
    check(err == nil)
    rewritten := s.RewriteForImport(raw, s.ImportRewrite{TargetCWD:cwd, TargetID:target, Now:now})
    detached := s.DetachCodexHistory(raw)
    check(json.NewEncoder(os.Stdout).Encode(object{
        "rewrite":compare(raw, rewritten, true), "detach":compare(raw, detached, false),
    }) == nil)
}
"""


def scope(plan, action):
    if action == "rewrite-stage" or "target" in plan["rewriteReview"]:
        import rewrite_stage
        return rewrite_stage.scope(plan, action)


def run(plan, action):
    if action == "rewrite-stage" or "target" in plan.get("rewriteReview", {}):
        import rewrite_stage
        return rewrite_stage.run(plan, action)
    require(action == "rewrite-review", "read-only review required")
    cfg = plan.get("rewriteReview")
    require(type(cfg) is dict and set(cfg) == {"originalRoot", "root", "file", "sha256", "closed"}
            and isinstance(cfg["originalRoot"], str), "one closed Codex export required")
    spec = {k: cfg[k] for k in ("root", "file", "sha256", "closed")}
    try:
        path, raw = bridge_review._export(dict(spec, source="codex"), plan["owner"], review_history=True)
        parent = _direct(_path(cfg["originalRoot"]), True)
        with tempfile.TemporaryDirectory(prefix="megahub-rewrite-") as tmp:
            work = _direct(Path(tmp).resolve(), True)
            exe, env = bridge_review._compile(parent, work, _REPO, _REV, "Apache-2.0", "session", _PINS, _MAIN)
            proc = subprocess.run([exe], cwd=work, env=env, input=raw, capture_output=True, timeout=15)
            require(proc.returncode == 0, "unsupported rewrite input")
            counts = json.loads(proc.stdout)
        require(_input(path, spec["sha256"], bridge_review._LIMIT) == raw, "export changed")
    except (OSError, ValueError, subprocess.TimeoutExpired, RuntimeError):
        raise ValueError("offline rewrite review failed") from None
    return dict(revision=_REV, transferred=False, historyResolved=False, **counts)
