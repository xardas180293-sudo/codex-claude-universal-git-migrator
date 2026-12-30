"""Internal, closed Codex export through pinned agent-capsule functions.

The original profile opener and image filesystem lookup are deliberately absent.
Only the reviewed session and selected image bytes reach the offline Go process.
Generated instructions in the private ZIP are data and are never executed.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import capsule
from bridge_review import _GO, _TOOLS
from continuity import _detached_folder
from native import windows_root, clean, identity, require, sha
from original_matrix import _catalogue, _verify
from original_read import _input, _unique
from resources import _direct, _owned, _path
from transfer import _git, _ordinary

REPO = "z2z23n0/agent-capsule"
REV = "f506789509c3082318af4a3965347e4028925ab7"
PINS = {
    "capsule/import": "beaaddec71f0934362b2532c1974b1bbd21eb82672e2835d72a482e65cef6cf0",
    "capsule/capsule": "62938c5383f56aa0e766549b1d96da2f5097c28fecd164feeb259e3115e9e2c3",
    "capsule/images": "1417132142de1e906c10dc2a9d5b6a528c8210af75dd895edece4b2bf5cf6b58",
    "codex/home": "e238a095df3f5ad86f28b62e0c2f4bcb4407f7ae456dcc8cb7bbc22bb7688e8b",
    "neutral/transcript": "06fe97147c067b0b0ffe82d6937473ca4e9f938161d18b9cf93d1fb8869866fd",
}
NAME = "export.capsule.zip"

# Only detached input replaces the profile/database discovery in exportCodex.
# Assembly is the original block including checksums, scan and writeZip.
_ENTRY = r"""
var provided map[string][]byte
func selectedImage(ref string) ([]byte,error) {
    b, ok := provided[ref]
    if !ok { return nil, os.ErrNotExist }
    return b, nil
}
func Detached() error {
    var req struct { Session []byte; Images map[string][]byte }
    if err := json.NewDecoder(os.Stdin).Decode(&req); err != nil {return err}
    provided = req.Images
    summary := codex.SummarizeSession(req.Session)
    data := &codex.ExportData{ThreadID:summary.ID, Title:summary.ID, SourceCWD:summary.CWD,
        SourceSessionRelativePath:"session.jsonl", SessionBytes:req.Session, Summary:summary,
        ThreadRow:map[string]any{"id":summary.ID,"cwd":summary.CWD},
        IndexEntry:map[string]any{"id":summary.ID,"thread_name":summary.ID}}
    scan := ScanSecrets(data.SessionBytes)
    if len(scan.Findings) != 0 || scan.Status != "ok" {return fmt.Errorf("scan")}
    out := "result.zip"
    ORIGINAL_EXPORT_BODY
    report, err := Inspect(out)
    if err != nil {return err}
    if report.Manifest.ThreadID != summary.ID || report.Checksums != "sha256" ||
        report.Images.Copied != len(provided) || report.Images.Missing != 0 ||
        report.Images.Unsupported != 0 {return fmt.Errorf("incomplete export")}
    return nil
}
"""


def _sources(parent):
    row = _catalogue()["sources"][REPO]
    require(row["revision"] == REV, "agent-capsule source change")
    _verify(parent, REPO, row, False)
    repo = parent / REPO.replace("/", "--")
    require(hashlib.sha256(_git(repo, "cat-file", "blob", REV+":LICENSE")).hexdigest()
            == "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
            "agent-capsule license drift")
    for path, digest in _TOOLS.items():
        require(sha(_direct(_GO / path)) == digest, "Go toolchain drift")
    originals = {}
    for key, pin in PINS.items():
        raw = _git(repo, "cat-file", "blob", REV+":internal/"+key+".go")
        require(hashlib.sha256(raw).hexdigest() == pin, "agent-capsule blob drift")
        originals[key] = raw.decode("utf8").replace("\r\n", "\n")
    return originals


def _between(text, start, end):
    return text[text.index(start):text.index(end, text.index(start))]


def _compile(work, src):
    system_root = windows_root("Capsule export with the pinned Go compiler")
    # Compile only the original library functions required for local Codex data.
    # No SQLite profile, CLI, installer, remote importer or module downloads.
    c, d = src["capsule/capsule"], src["codex/home"]
    codex = ('package codex\nimport ("bufio";"encoding/json";"fmt";"strings")\n'
             + _between(d, "type ExportData ", "type RestoreInput ")
             + _between(d, "type RestoreImageAsset ", "type ExportThreadOptions ")
             + _between(d, "func SummarizeSession(", "func RewriteSessionForImport(")
             + d[d.index("func stringValue("):])
    body = _between(c, "package capsule", "func Export(").replace(
        '"github.com/z2z23n0/agent-capsule/internal/claude"', '')
    body += (_between(c, "func Inspect(", "func Restore(")
             + _between(c, "func ScanSecrets(", "func buildClaudeManifest(")
             + _between(c, "func buildCodexFiles(", "func buildClaudeFiles(")
             + _between(c, "func buildChecksums(", "func claudeGitMetadata(")
             + c[c.index("func jsonBytes("):])
    agent = src["capsule/import"].split("func normalizeAgent(", 1)[1].split("\n}", 1)[0]
    body += "\nfunc normalizeAgent(" + agent + "\n}\n"
    assembly = _between(c, "imageBundle := buildImageBundle(data)", "info, _ := os.Stat(out)")
    body += _ENTRY.replace("ORIGINAL_EXPORT_BODY", assembly.replace("return nil, err", "return err"))
    # Adapt the one filesystem read in packageImageAsset. The original source
    # path remains a metadata key, even when it names an absolute host path.
    images = src["capsule/images"].replace('"os"', '').replace("os.ReadFile(resolved)", "selectedImage(sourcePath)")
    module = "github.com/" + REPO
    for name, code in {"internal/capsule/images.go": images, "internal/capsule/capsule.go": body,
                       "internal/neutral/transcript.go": src["neutral/transcript"],
                       "internal/codex/home.go": codex, "go.mod": f"module {module}\n\ngo 1.26.2\n",
                       "main.go": 'package main\nimport ("os";"'+module+'/internal/capsule")\n'
                                  'func main(){if capsule.Detached()!=nil {os.Exit(1)}}\n',
                       "go/telemetry/mode": "off"}.items():
        target = work/name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(code.encode())
    env = {k: str(work) for k in ("TMP","TEMP","HOME","USERPROFILE","APPDATA","LOCALAPPDATA")}
    (work/"tmp").mkdir(exist_ok=True)
    env.update(TEMP=str(work/"tmp"), TMP=str(work/"tmp"), SystemRoot=system_root, GOROOT=str(_GO), GOENV="off", GOWORK="off",
               GOTELEMETRY="off", GOPROXY="off", GOSUMDB="off", GOVCS="*:off", CGO_ENABLED="0",
               GOTOOLCHAIN="local", GOCACHE=str(work/"cache"), GOPATH=str(work/"gopath"), GOMAXPROCS="3")
    exe = work/"export.exe"
    build = subprocess.run([_GO/"bin/go.exe","build","-mod=readonly","-buildvcs=false","-trimpath",
                            "-o",exe,"."], cwd=work, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=900)
    require(build.returncode == 0, "offline capsule compilation failed")
    return _direct(exe), env



def _selected(spec, owner, root):
    import base64

    _owned(root, owner)
    entry, images = spec["session"], spec["images"]
    require(type(entry) is dict and set(entry) == {"path","sha256"} and
            type(images) is list and 0 < len(images) <= 128, "explicit session and images required")
    raw = _input(root/_path(entry["path"], True), entry["sha256"], 16 << 20)
    lines = raw.decode("utf8").removesuffix("\n").split("\n")
    require(0 < len(lines) <= 100000, "invalid session length")
    header = json.loads(lines[0], object_pairs_hook=_unique)
    require(header["type"] == "session_meta", "Codex header required")
    sid, cwd = header["payload"]["id"], header["payload"]["cwd"]
    require(identity(sid) == sid, "canonical session ID required")
    require(type(cwd) is str and cwd.strip() and len(cwd) <= 4096, "session cwd required")
    for line in lines[1:]:
        data = json.loads(line, object_pairs_hook=_unique)
        require(type(data) is dict and data.get("type") != "session_meta", "mixed sessions")
    total, refs = 0, {}
    for image in images:
        require(type(image) is dict and set(image) == {"path","sha256","reference"}, "image selection")
        ref = image["reference"]
        require(type(ref) is str and 0 < len(ref) <= 4096 and ref not in refs and ref.strip()==ref,
                "invalid or duplicate image reference")
        blob = _input(root/_path(image["path"], True), image["sha256"], 16 << 20)
        total += len(blob)
        require(total <= 32 << 20, "image selection too large")
        refs[ref] = base64.b64encode(blob).decode()
    capsule._rebind(raw, {ref:ref for ref in refs})
    return sid, cwd, raw, dict(Session=base64.b64encode(raw).decode(), Images=refs)


def run(plan, action):
    require(action in ("capsule-export-review", "capsule-export-stage") and
            set(plan) == {"schema","owner","journal","capsuleExport"} and plan["schema"]==1,
            "separate capsule export plan required")
    spec = plan["capsuleExport"]
    require(type(spec) is dict and set(spec)=={"originalRoot","root","closed","session","images"}
            and spec["closed"] is True, "select closed inputs")
    if action == "capsule-export-stage":
        windows_root("Capsule export with the pinned Go compiler")
    root, journal = map(_detached_folder, (spec["root"],plan["journal"]))
    parent = clean(_path(spec["originalRoot"]))
    for a,b in ((root,journal),(parent,journal),(root,parent)):
        require(not a.is_relative_to(b) and not b.is_relative_to(a), "overlapping capsule roots")
    output = journal/NAME
    require(not os.path.lexists(output), "use a fresh export journal")
    sid, cwd, raw, payload = _selected(spec, plan["owner"], root)
    sources = _sources(parent)
    report = dict(revision=REV, images=len(payload["Images"]), sessionBytes=len(raw),
                  encrypted=False, privateOnly=True, originalScanPending=True)
    if action == "capsule-export-review":
        return dict(report, writes=False)
    require(shutil.disk_usage(journal).free > (2 << 30), "insufficient space for offline Go build")
    # A Windows compiler child can keep its private build directory open
    # briefly after a timeout. Preserve the actual error, including on cleanup.
    with tempfile.TemporaryDirectory(dir=journal, ignore_cleanup_errors=True) as temp:
        work = Path(temp)
        try:
            exe, env = _compile(work, sources)
        except subprocess.TimeoutExpired:
            raise ValueError("agent-capsule offline build timeout") from None
        try:
            proc = subprocess.run([exe], cwd=work, env=env, input=json.dumps(payload).encode(),
                                  capture_output=True, timeout=90)
        except subprocess.TimeoutExpired:
            raise ValueError("agent-capsule export timeout") from None
        require(proc.returncode == 0, "agent-capsule refused the session, images or original readback")
        path = work/"result.zip"
        require(0 < _ordinary(path).st_size <= capsule.MAX, "capsule size limit")
        data = path.read_bytes()
        restored, assets, _ = capsule.media(data, sid, cwd)
        require(restored==raw and {hashlib.sha256(v).hexdigest() for v in assets.values()} ==
                {image["sha256"] for image in spec["images"]}, "archive verification failed")
        digest = hashlib.sha256(data).hexdigest()
        require(sha(path)==digest, "changed staged archive")
        os.link(path, output)
        path.unlink()
        require(sha(_direct(output))==digest, "changed published archive")
        return dict(report, originalScanPending=False, originalInspect=True, file=NAME,
                    sha256=digest, bytes=len(data), verifiedImages=len(assets))
