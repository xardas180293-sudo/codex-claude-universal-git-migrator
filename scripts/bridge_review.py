"""Round-trip pinned closed exports through ahmojo's byte readers and serializers.

bridgeReview = {originalRoot, exports:[{root,file,sha256,closed:true,source}]}.
Only the aggregate observations leave the Go process. The comparison baseline is
the original reader's selected conversation, not an assertion of complete import.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from native import windows_root, require, sha
from original_matrix import _catalogue, _verify
from original_read import _input, _unique
from resources import _direct, _owned, _path
from transfer import _git

_REPO = "ahmojo/codex-claude-transfer"
_REV = "86a035b07db319c7385e49dd1940bdd9f5571c24"
_PINS = {
    "ir": "fd44c5643768eccbb3198044d6e4568b3b8feacaedd68f23eccb31bc150c21e7",
    "from_codex": "4aebe8c80d5ceedebdd0e96e3b4fa236e5a28bfc37ebfcbad214fa312058ae15",
    "from_claude": "33d955ee16064e55ada58636302df835b613f0470dc8525dd8bb4ed9744c7993",
    "to_codex": "5d431d91c14491e37c08f15564c3a31c7d8de87ce9a3845c46fc3f6214a12cc4",
    "to_claude": "d0e41dc09a304a69305cf6948ec8f2e355a496dd172052e1a2c701cfc290a2af",
    "preamble": "ef58babb93f9a6dfedaee76e8598a58e7e7f331d1a92c87cd21b0c1c74188604",
}
_GO = Path.home() / ".local/opt/go-1.27.5/go"
_TOOLS = {
    "bin/go.exe": "cd2b16395b939317e74e2237612ebd7a95cca6d423427f71905fb26341cdb109",
    "pkg/tool/windows_amd64/compile.exe": "30eb97681b42730d83e4534fe18ac6d14b28fea37f7896c02661b344a1bc3fc9",
    "pkg/tool/windows_amd64/link.exe": "4ee60544c21046da5e7b643c931f932d03a3ef78c94484a32b4db2a7c6fbfac3",
    "pkg/tool/windows_amd64/asm.exe": "972b74f50a1cfc9f663c6feac722c58cd9e71342a3f74893e39074536641866d",
}
_LIMIT = 1048576

_MAIN = r"""
package main

import (
    "bytes"
    "encoding/json"
    "os"
    "strings"
    h "review/handoff"
)

type Request struct { Source string; Text string }
type Counts struct {
    Calls int
    Results int
    Attachments int
    // User-message events can mirror durable input_image blocks. These references
    // are a separate observation, never summed with the content-block count.
    EventImageReferences int `json:"EventImageReferences,omitempty"`
}

func (c *Counts) blocks(value any) {
    list, _ := value.([]any)
    for _, v := range list {
        b, _ := v.(map[string]any)
        switch b["type"] {
        case "tool_use", "server_tool_use": c.Calls++
        case "tool_result", "tool_search_tool_result", "web_search_tool_result",
             "web_fetch_tool_result", "code_execution_tool_result":
            c.Results++
            c.blocks(b["content"])
        case "image", "document", "input_image", "output_image", "input_file", "file", "attachment":
            c.Attachments++
        }
    }
}

func inventory(data []byte) Counts {
    c := Counts{}
    for _, line := range bytes.Split(data, []byte{'\n'}) {
        if len(bytes.TrimSpace(line)) == 0 { continue }
        var row map[string]any
        if json.Unmarshal(line,&row) != nil { os.Exit(2) }
        switch row["type"] {
        case "attachment": c.Attachments++
        case "user", "assistant":
            m,_ := row["message"].(map[string]any)
            c.blocks(m["content"])
        case "event_msg":
            p,_ := row["payload"].(map[string]any)
            if p["type"] == "user_message" {
                for _, key := range []string{"images","local_images"} {
                    refs,_ := p[key].([]any)
                    for _, ref := range refs {
                        switch v := ref.(type) {
                        case string:
                            if strings.TrimSpace(v) != "" { c.EventImageReferences++ }
                        case map[string]any:
                            if len(v) > 0 { c.EventImageReferences++ }
                        }
                    }
                }
            }
        case "response_item":
            p,_ := row["payload"].(map[string]any)
            switch p["type"] {
            case "function_call", "custom_tool_call", "web_search_call": c.Calls++
            case "function_call_output", "custom_tool_call_output": c.Results++; c.blocks(p["output"])
            case "message": c.blocks(p["content"])
            }
        }
    }
    return c
}

func check(err error) { if err != nil { os.Exit(3) } }
func main() {
    var request Request
    check(json.NewDecoder(os.Stdin).Decode(&request))
    read, write := h.FromCodexBytes, h.ToClaude
    readPeer, writeBack := h.FromClaudeBytes, h.ToCodex
    if request.Source == "claude" {
        read, readPeer = readPeer, read
        write, writeBack = writeBack, write
    }
    raw := []byte(request.Text)
    first, err := read(raw); check(err)
    if len(first.Conversation) == 0 { os.Exit(4) }
    peer, peerID, err := write(first); check(err)
    again, _, err := write(first); check(err)
    middle, err := readPeer(peer); check(err)
    back, backID, err := writeBack(middle); check(err)
    last, err := read(back); check(err)
    inserted := 0
    if len(last.Conversation)>0 && last.Conversation[0].Text == h.Preamble(middle) { inserted++ }
    if len(last.Conversation)>1 && last.Conversation[1].Text == h.Preamble(first) { inserted++ }
    dialogue, exact, tools, notes, clipped := 0,0,0,0,0
    // Compare the ordered dialogue independently of positions shifted by lost notes.
    matched, cursor := 0,2
    for _, t := range first.Conversation {
        if t.Role == h.RoleTool { continue }
        for cursor < len(last.Conversation) {
            recovered := last.Conversation[cursor]
            cursor++
            if t == recovered { matched++; break }
        }
    }
    for i, t := range first.Conversation {
        if strings.HasSuffix(t.Text," …[truncated]") { clipped++ }
        if t.Role == h.RoleTool { tools++ } else { dialogue++ }
        if i+2 >= len(last.Conversation) { continue }
        recovered := last.Conversation[i+2]
        if t.Role == h.RoleTool {
            if recovered.Role == h.RoleAssistant && recovered.Text == "🔧 " + t.Text { notes++ }
        } else if t == recovered { exact++ }
    }
    check(json.NewEncoder(os.Stdout).Encode(map[string]any{
        "sourceStructures":inventory(raw),"peerStructures":inventory(peer),"returnedStructures":inventory(back),
        "selectedDialogue":dialogue,"sameDialogueAtExpectedPosition":exact,"dialoguePrefixInOrder":matched,
        "selectedTools":tools,"notesAtExpectedPosition":notes,"truncationMarkers":clipped,
        "returnedTurns":len(last.Conversation),"verifiedPreambles":inserted,
        "deterministicPeer":bytes.Equal(peer,again),
        "identityChanged":first.ThreadID != backID,"peerIdReadBack":peerID == middle.ThreadID,
        "returnedIdReadBack":backID == last.ThreadID,
    }))
}
"""


def _compile(parent, work, repo, revision, license_name, directory, pins, main):
    system_root = windows_root("The pinned Go compiler")
    for path, digest in _TOOLS.items():
        require(sha(_direct(_GO / path)) == digest, "Go toolchain drift")
    row = _catalogue()["sources"][repo]
    require(row["revision"] == revision and row["license"] == license_name, "unexpected bridge original")
    _verify(parent, repo, row, False)
    pkg = work / directory
    pkg.mkdir()
    for name, pin in pins.items():
        data = _git(parent / repo.replace("/", "--"), "cat-file", "blob",
                    revision + f":internal/{directory}/" + name + ".go")
        require(hashlib.sha256(data).hexdigest() == pin, "bridge source drift")
        (pkg / (name + ".go")).write_bytes(data)
    (work / "go.mod").write_text("module review\ngo 1.23.0\n", encoding="utf8")
    (work / "main.go").write_text(main, encoding="utf8")
    # Keep compiler state out of the installation, global Go cache and user profile.
    telemetry = work / "go/telemetry"
    telemetry.mkdir(parents=True)
    (telemetry / "mode").write_text("off", encoding="ascii")
    env = {k: str(work) for k in ("TMP", "TEMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")}
    (work / "tmp").mkdir()
    env.update(TMP=str(work / "tmp"), TEMP=str(work / "tmp"), SystemRoot=system_root, GOROOT=str(_GO), GOENV="off", GOWORK="off",
               GOTELEMETRY="off", GOPROXY="off", GOSUMDB="off", GOVCS="*:off", CGO_ENABLED="0",
               GOTOOLCHAIN="local", GOCACHE=str(work / "cache"), GOPATH=str(work / "gopath"),
               GOMAXPROCS="4")
    exe = work / "bridge.exe"
    build = subprocess.run([_GO / "bin/go.exe", "build", "-mod=readonly", "-buildvcs=false",
                            "-trimpath", "-o", exe, "."], cwd=work, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=150)
    require(build.returncode == 0, "offline bridge compilation failed")
    return _direct(exe), env


def _build(parent, work):
    return _compile(parent, work, _REPO, _REV, "MIT", "handoff", _PINS, _MAIN)


def _export(cfg, owner, *, review_history=False):
    require(isinstance(cfg, dict) and set(cfg) == {"root", "file", "sha256", "closed", "source"}
            and cfg["closed"] is True and cfg["source"] in ("claude", "codex")
            and all(isinstance(cfg[k], str) for k in ("root", "file", "sha256"))
            and re.fullmatch("[0-9a-f]{64}", cfg["sha256"])
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,112}\.jsonl", cfg["file"]),
            "explicit closed export required")
    root = _path(cfg["root"])
    require(not {p.casefold() for p in root.parts} & {".codex", ".claude", ".gemini", ".git",
            ".agents", ".antigravity", ".config", "windowsapps"}
            and not any(root.is_relative_to(Path(os.environ[k]).resolve()) for k in
                        ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME") if os.environ.get(k)),
            "offline export only")
    _owned(_direct(root, True), owner)
    path = root / _path(cfg["file"], True)
    raw = _input(path, cfg["sha256"], _LIMIT)
    try:
        text = raw.decode("utf8")
        rows = [json.loads(line, object_pairs_hook=_unique, parse_constant=lambda _: require(False, "number"))
                for line in text.split("\n") if line.strip()]
        require(0 < len(rows) <= 4096 and all(isinstance(r, dict) and isinstance(r.get("type"), str)
                                             for r in rows), "records")
        if cfg["source"] == "codex":
            header = rows[0].get("payload")
            require(rows[0]["type"] == "session_meta" and isinstance(header, dict)
                    and isinstance(header.get("id"), str) and header["id"].strip()
                    and (review_history or header.get("history_base") is None)
                    and not any(r["type"] in ("session_meta", "user", "assistant") for r in rows[1:]),
                    "one self-contained Codex export required")
        else:
            ids, seen = set(), set()
            for row in rows:
                require(row["type"] not in ("session_meta", "response_item", "event_msg"), "mixed export")
                if "sessionId" in row:
                    require(isinstance(row["sessionId"], str) and row["sessionId"].strip(), "session")
                    ids.add(row["sessionId"])
                if row.get("isSidechain") is True:
                    continue
                if row["type"] in ("user", "assistant"):
                    require(row.get("sessionId") and isinstance(row.get("message"), dict)
                            and row.get("uuid"), "message")
                if "uuid" in row:
                    require(isinstance(row["uuid"], str) and row["uuid"] and row["uuid"] not in seen
                            and (row.get("parentUuid") is None or row["parentUuid"] in seen), "chain")
                    seen.add(row["uuid"])
            require(len(ids) == 1, "single session required")
    except (ValueError, RecursionError, TypeError):
        raise ValueError("invalid, mixed or incomplete bridge export") from None
    return path, raw


def run(plan, action):
    require(action == "bridge-review", "read-only review required")
    cfg = plan.get("bridgeReview")
    require(isinstance(cfg, dict) and set(cfg) == {"originalRoot", "exports"}
            and isinstance(cfg["originalRoot"], str) and isinstance(cfg["exports"], list)
            and 1 <= len(cfg["exports"]) <= 8, "one to eight closed exports required")
    windows_root("Bridge review with the pinned Go compiler")
    inputs = [_export(spec, plan["owner"]) for spec in cfg["exports"]]
    parent = _direct(_path(cfg["originalRoot"]), True)
    reports = []
    try:
        with tempfile.TemporaryDirectory(prefix="megahub-bridge-") as tmp:
            work = _direct(Path(tmp).resolve(), True)
            exe, env = _build(parent, work)
            for spec, (_, raw) in zip(cfg["exports"], inputs, strict=True):
                payload = json.dumps(dict(Source=spec["source"], Text=raw.decode("utf8")),
                                     ensure_ascii=False).encode()
                proc = subprocess.run([exe], cwd=work, env=env, input=payload, capture_output=True, timeout=15)
                require(proc.returncode == 0, "bridge conversion empty or unsupported")
                reports.append(dict(json.loads(proc.stdout), source=spec["source"], sourceSha256=spec["sha256"]))
    except subprocess.TimeoutExpired:
        raise ValueError("offline bridge deadline reached") from None
    for spec, (path, raw) in zip(cfg["exports"], inputs, strict=True):
        require(_input(path, spec["sha256"], _LIMIT) == raw, "export changed")
    return dict(revision=_REV, reports=reports, transferred=False)
