"""Offline upstream manifest and release-note gates. No builds, tags or publication."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib

from native import clean, require, sha
import original_matrix as matrix

PACKAGE = "skillsynchq/txcript"
BUNDLE = "c545075461a45edf609a252b8be932ad3a6c5052"
SCRIPT = "099b40fa12602a5859122ab4ff5877b9ec1d59cbaa097d1276fde7f9f2038a3e"
# Only these Git for Windows tools implement the reviewed upstream procedure.
TOOLS = {
    "sh": "5490d0da5e7cf9d92068cc48fcc590f2bcf8564add8ff91c3b5fe541eb2d72e3",
    "awk": "f123d2c120b2ad2158aa8c69d8eeedf14c0d681e68ee76ff103e06ac49986200",
    "sed": "8d54e322dfc3faa60f0464691aba8634197406e53367aa8942409181c0808be8",
    "cat": "f1b37048ee5c70fdc31dde509e562261c9b2d102d94c903393f55b45e883ef90",
}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def notes(script, changelog, version):
    """Run the unchanged script on an isolated copy of the pinned changelog."""
    require(digest(script) == SCRIPT and version == "0.14.4", "release script binding")
    tools = clean(Path(os.environ["ProgramFiles"]) / "Git/usr/bin")
    binaries = {name: clean(tools / (name + ".exe")) for name in TOOLS}
    require(all(sha(path) == TOOLS[k] for k, path in binaries.items()), "release tool drift")
    with tempfile.TemporaryDirectory(prefix="txcript-notes-") as tmp:
        folder = clean(Path(tmp))
        file = folder / "CHANGELOG.md"
        with file.open("xb") as fp:
            fp.write(changelog)
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        env.update(PATH=str(tools), HOME=tmp, USERPROFILE=tmp, TEMP=tmp, TMP=tmp, LC_ALL="C")
        child = subprocess.run([binaries["sh"], "--noprofile", "--norc", "-s", "--", version],
                               input=script, cwd=folder, env=env, timeout=15, capture_output=True)
        require(not child.returncode and not child.stderr and 0 < len(child.stdout) <= 65536
                and file.read_bytes() == changelog, "release notes refused")
        return child.stdout


def verify(cfg, version, *, evidence=None):
    require(cfg.get("version", version) == version == "0.14.4", "version mismatch")
    row = matrix._catalogue()["sources"][PACKAGE]
    parent = clean(cfg["originalRoot"])
    require(parent.is_dir() and parent.parent != parent, "invalid original store")
    proof = matrix._verify(parent, PACKAGE, row, False)
    root = clean(parent / PACKAGE.replace("/", "--"))
    require(row["reads"]["searchTranscript"]["packageRevision"] == BUNDLE, "bundle revision")
    sections = []
    for rev in (BUNDLE, proof["revision"]):
        def read(name):
            return matrix._git(root, "show", rev + ":" + name)
        npm = json.loads(read("package.json"))
        for path, name in (("Cargo.toml", "txcript"), ("cli/Cargo.toml", "txcript-cli")):
            package = tomllib.loads(read(path).decode())["package"]
            require((package["name"], package["version"], package["license"]) ==
                    (name, version, "Apache-2.0"), "crate mismatch")
        require((npm["name"], npm["version"], npm["license"], npm["main"]) ==
                ("txcript", version, "Apache-2.0", "pkg/txcript.js"), "npm mismatch")
        changelog = read("CHANGELOG.md")
        require(changelog.count(b"\n## [" + version.encode() + b"]") == 1, "changelog mismatch")
        sections.append(notes(read(".github/scripts/release-notes.sh"), changelog, version))
    require(sections[0] == sections[1] and digest(sections[0]) ==
            "2c85d7c768e733ab88f080a1b7441e0ed3848fd8502df5b7b43ada13d28dd6e8", "notes changed")
    if evidence is not None:
        evidence["notes"] = sections[0]
    return dict(bundleRevision=BUNDLE, sourceRevision=proof["revision"], treeSha256=proof["treeSha256"],
                manifestChecks=6, scriptSha256=SCRIPT, notesSha256=digest(sections[0]),
                notesBytes=len(sections[0]), matchingNotes=True, published=False, tagCreated=False)
