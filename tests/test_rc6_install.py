"""Independent, local fixtures for installer, repair trust and inert configuration."""
import hashlib
import json
import os
from pathlib import Path
import py_compile
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import configuration
import hub_install as hub
import repair
import skill_compare
import vault


class InstallBoundaries(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_manager_files_not_live_locks(self):
        names = {"Cargo.lock", "uv.lock", "poetry.lock", "yarn.lock",
                 "Gemfile.lock", "composer.lock", "flake.lock"}
        for name in names:
            (self.root / name).write_bytes(b"fixture")
        self.assertEqual(set(vault.scan(self.root)), names)
        for name in ("writer.lock", "active.pid", "db.lck", ".git/index.lock", ".git/Cargo.lock"):
            with self.subTest(name=name):
                f = self.root / name
                f.parent.mkdir(exist_ok=True)
                f.write_bytes(b"active")
                with self.assertRaisesRegex(ValueError, "lock"):
                    vault.scan(self.root)
                f.unlink()

    def test_configuration_proposals_review_and_withdraw(self):
        src, dest, journal = (self.root / n for n in ("input", "offline", "journal"))
        src.mkdir()
        journal.mkdir(mode=0o700)
        for folder in (src, self.root):
            (folder / ".megahub-owner").write_text("demo", encoding="utf-8")
        words = ("Design tokens and token budget. Read ~/.config, $PATH, C:\\Projects\\demo.\n"
                 "[Help](https://example.invalid/a#toc)\nSHA-256: " + "af" * 32 + "\n")
        for client, other, name in (("codex","claude","AGENTS.md"),("claude","codex","CLAUDE.md")):
            data = words.encode()
            (src / name).write_bytes(data)
            cfg = {"source":str(src), "target":str(dest), "from":client, "to":other,
                   "scope":"project", "files":{name:hashlib.sha256(data).hexdigest()}}
            plan = dict(schema=1, owner="demo", journal=str(journal), configuration=cfg)
            report = configuration.run(plan, "config-review")
            self.assertEqual(report["proposals"], 1)
            self.assertFalse(dest.exists())
        with patch.object(configuration.layout, "RUNTIME", self.root / "offline-tools"):
            result = configuration.run(plan, "config-stage")
        self.assertTrue(result["verified"])
        self.assertFalse(result["activated"])
        proposal = dest / "quarantine/AGENTS.md.proposal"
        self.assertEqual(proposal.read_bytes(), data)
        self.assertTrue(configuration.run(plan, "config-check")["verified"])
        rolled = configuration.run(plan, "config-rollback")
        self.assertTrue(rolled["rolledBack"])
        self.assertFalse(dest.exists())
        self.assertTrue((Path(rolled["preservedAt"]) / proposal.relative_to(dest)).exists())

    def test_secret_values_and_executable_options(self):
        def translate(text):
            return configuration._translate(configuration._layout("codex", "project"),
                configuration._layout("claude", "project"), "AGENTS.md", text.encode(), "codex")
        for item in ("access_token=abc", "PASSWORD: demo", "Bearer demo", "token="+"a"*64,
                     '"apiKey":"test"', "https://example.invalid/#access_token=demo",
                     "://".join(("https", "user:pass@example.invalid")), "ghp_"+"x"*35,
                     "-----BEGIN "+"PRIVATE KEY-----", "client_secret = abc", "@../private.md"):
            with self.subTest(item=item):
                self.assertIsNone(translate(item)[2])
        for arg in ("$PATH", "~/bin", "C:\\Projects\\demo", "--token=abc", "/root/path"):
            with self.subTest(arg=arg):
                self.assertEqual(configuration._mcp({"test":{"command":"node","args":[arg]}},
                                                    "claude"), (None,1))
        self.assertEqual(configuration._hooks({"Stop":[{"hooks":[
            {"type":"command","command":"echo $PATH"}]}]}), {})

    def test_skill_readonly_prose(self):
        (self.root / ".megahub-owner").write_text("demo", encoding="utf-8")
        name = ".agents/skills/design-tokens/SKILL.md"
        src = self.root / name
        src.parent.mkdir(parents=True)
        data = b"---\nname: design-tokens\ndescription: Design tokens\n---\n$PATH and ~/.config\n"
        src.write_bytes(data)
        spec = {"root":str(self.root),"files":{name:hashlib.sha256(data).hexdigest()}}
        row = skill_compare.inventory(spec, "demo", "design")["design-tokens"]
        self.assertTrue(row["metadataValid"])
        self.assertEqual(row["matches"], ["SKILL.md"])

    def test_repair_custom_executable_requires_out_of_plan_digest(self):
        exe = self.root / ("codex.exe" if os.name == "nt" else "codex")
        exe.write_bytes(b"synthetic executable, never run")
        pin = hashlib.sha256(exe.read_bytes()).hexdigest()
        cfg = {"offline":True,"executables":{"codex":{"path":str(exe),"sha256":pin}}}
        plan = {"journal":str(self.root),"repair":cfg,"owner":"demo","schema":1}
        with patch.object(repair,"_processes",return_value={}), \
                patch.object(repair.shutil,"which",return_value=None), \
                patch.object(repair,"_startup", return_value={"isolated":True}) as startup:
            review = repair.run(plan,"repair-review")
            self.assertIn("executableBindings",review)
            info = review["executableBindings"]["codex"]
            self.assertEqual((info["path"],info["sha256"],info["builtIn"]), (str(exe),pin,False))
            self.assertIn("not in",info["warning"])
            for trust in (None, "0"*64):
                with self.assertRaisesRegex(ValueError,"trust-executables"):
                    repair.run(plan,"repair-stage",trust_executables=trust)
            self.assertFalse((self.root / "repair").exists())
            startup.assert_not_called()
            digest = review["trustExecutables"]
            exe.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError,"changed"):
                repair.run(plan,"repair-stage",trust_executables=digest)
            cfg["executables"]["codex"]["sha256"] = hashlib.sha256(exe.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError,"trust-executables"):
                repair.run(plan,"repair-stage",trust_executables=digest)
            startup.assert_not_called()
            refreshed = repair.run(plan,"repair-review")
            with patch.object(repair, "_originals", return_value={}):
                result = repair.run(plan,"repair-stage",trust_executables=refreshed["trustExecutables"])
            startup.assert_called_once()
            self.assertTrue(result["writes"])

    def test_verified_bytecode_does_not_block_installation(self):
        folder = self.root / "installed"
        scripts = folder / "scripts"
        scripts.mkdir(parents=True)
        source = scripts / "demo.py"
        source.write_bytes(b"value = 7\n")
        manifest = hub._tree(folder)
        cache = Path(py_compile.compile(str(source), doraise=True))
        self.assertEqual(hub._partial(folder, manifest)[0], manifest)
        self.assertEqual(hub._tree(folder, program_at=folder), manifest)
        retained = folder.rename(self.root / ".hub-before-test")
        self.assertEqual(hub._tree(retained, program_at=folder), manifest)
        retained.rename(folder)
        original = cache.read_bytes()
        cache.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with self.assertRaisesRegex(ValueError,"bytecode"):
            hub._tree(folder, program_at=folder)
        cache.write_bytes(original)
        (cache.parent / "notes.txt").write_bytes(b"later edit")
        with self.assertRaisesRegex(ValueError,"notes.txt"):
            hub._partial(folder, manifest)


if __name__ == "__main__":
    unittest.main()
