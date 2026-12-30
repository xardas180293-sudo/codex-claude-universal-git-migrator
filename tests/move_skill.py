"""Move a local skill in both directions between Codex and Claude projects. Run with Python 3.12 and Git:
python -I -B move_skill.py /path/to/megahub
Only the example's own temporary projects are edited. No client or network needed.
"""
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def exercise(hub, lab, sender="codex", receiver="claude"):
    folders = {"codex": ".agents/skills", "claude": ".claude/skills"}
    entry = hub / "scripts/migrate.py"
    git = shutil.which("git")
    check(entry.is_file() and git, "Pass the installed MegaHub directory and install Git.")
    src, dst, home = (lab / name for name in ("source", "recipient", "home"))
    for folder in (src, dst, home):
        folder.mkdir(mode=0o700)
    owner = "example"
    (dst / ".megahub-owner").write_text(owner, encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("GIT_", "MEGAHUB_", "CODEX_", "CLAUDE_", "GEMINI_", "AGY_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "roaming"),
               LOCALAPPDATA=str(home / "local"), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    python = [sys.executable, "-I", "-B", "-X", "utf8"]

    def commit(*args):
        return subprocess.check_output(
            [git, "-c", "core.hooksPath=" + os.devnull, "-c", "user.name=Example",
             "-c", "user.email=example@example.invalid", "-c", "commit.gpgsign=false",
             "-c", "core.autocrlf=false", *args], cwd=src, env=env, timeout=30
        ).decode().strip()

    def request(action, plan, approval=None, drift=False):
        file = lab / "plan.json"
        file.write_text(json.dumps(plan), encoding="utf-8")
        command = [*python, entry, action, file]
        if approval:
            command.extend(["--confirm", approval])
        r = subprocess.run(command, cwd=lab, env=env, capture_output=True, timeout=60)
        if drift:
            check(r.returncode == 2 and "differs from the approved version" in
                  json.loads(r.stderr)["reason"], "Expected refusal of a locally edited skill")
            return
        check(r.returncode == 0, r.stderr.decode("utf-8", "replace"))
        return json.loads(r.stdout)

    def plan(label, **bundle):
        journal = lab / label
        journal.mkdir(mode=0o700)
        return dict(schema=1, owner=owner, journal=str(journal), bundle=bundle)

    commit("init", "--template=", "-q")
    name = "count-words"
    skill = src / folders[sender] / name
    skill.mkdir(parents=True)
    description = (b"---\nname: count-words\ndescription: Count words in plain text.\n---\n"
                   b"Run python count.py and send the text on standard input.\n")
    code = b"import sys\nprint(len(sys.stdin.read().split()))\n"
    (skill / "SKILL.md").write_bytes(description)
    (skill / "count.py").write_bytes(code)
    commit("add", folders[sender] + "/" + name)
    commit("commit", "-qm", "Local word counter")
    send = plan("export", source=str(src), client=sender, commit=commit("rev-parse", "HEAD"),
                archive=str(lab / "counter.zip"), skills=[dict(name=name)])
    pins = request("review", send)
    send["bundle"].update(skills=pins["skills"], sha256=pins["sha256"])
    approved = request("review", send)["plan"]
    request("bundle-export", send, approved)
    archive = Path(send["bundle"]["archive"])
    check(hashlib.sha256(archive.read_bytes()).hexdigest() == pins["sha256"], "Archive changed")
    receive = plan("import", recipient=str(dst), client=receiver, archive=str(archive),
                   commit=pins["commit"], skills=pins["skills"], sha256=pins["sha256"])
    approval = request("review", receive)["plan"]
    result = request("bundle-import", receive, approval)
    target = dst / folders[receiver] / name
    script = target / "count.py"
    check(result["verified"] == 1 and (target / "SKILL.md").read_bytes() == description
          and script.read_bytes() == code, "Unexpected recipient bytes")
    # Execute only our own known example after the byte comparison.
    count = subprocess.check_output([*python, script], cwd=dst, input="Café by the sea".encode(),
                                    env=env, timeout=10).strip()
    check(count == b"4", "Incorrect word count")
    edited = code + b"# local note\n"
    script.write_bytes(edited)
    request("bundle-rollback", receive, approval, drift=True)
    check(script.read_bytes() == edited, "Local edit lost")
    script.write_bytes(code)  # Undo only the intentional edit in this temporary example.
    undo = request("bundle-rollback", receive, approval)
    check(undo["reverted"] and not target.exists() and (skill / "count.py").read_bytes() == code,
          "Rollback incomplete")
    print(f"{sender.title()} to {receiver.title()} project: 4 words, local edit protected, import rolled back.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -I -B move_skill.py /path/to/megahub")
    for sender, receiver in [("codex", "claude"), ("claude", "codex")]:
        with tempfile.TemporaryDirectory() as tmp:
            exercise(Path(sys.argv[1]).resolve(strict=True), Path(tmp).resolve(), sender, receiver)
