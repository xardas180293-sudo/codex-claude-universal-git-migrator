"""Exercise user installation exclusively in a disposable, isolated home."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
import hub_install as hub
import migrate


class ClientInstall(unittest.TestCase):
    def setUp(self):
        lab=tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET"))
        self.addCleanup(lab.cleanup)
        self.base=Path(lab.name).resolve()
        self.home=self.base/"clean home"
        self.home.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ,dict(HOME=str(self.home),USERPROFILE=str(self.home),
                                                   CODEX_HOME="",CLAUDE_CONFIG_DIR="")))
        self.assertEqual(Path.home(),self.home)
        # Bind the real entry and its portable self-check dependencies, with
        # only standalone scope. Never invoke either vendor CLI or a shell.
        self.source=self.base/"package"
        (self.source/"scripts").mkdir(parents=True)
        for module in ("migrate","hub_install","host_discovery","desktop","native","sessions",
                       "thread_identity","resources","transfer","secure_io","portable_layout","git_config","git_policy","lfs_transfer"):
            rel="scripts/"+module+".py"
            (self.source/rel).write_bytes((ROOT/rel).read_bytes())
        if hub.layout.STANDALONE:
            scope=(ROOT/"scripts/release_scope.py").read_bytes()
            skill=ROOT/"SKILL.md"
            if "LICENSE" in getattr(hub.layout.release_scope,"RELEASE_PATHS",()):
                (self.source/"LICENSE").write_bytes((ROOT/"LICENSE").read_bytes())
        (self.source/"scripts/release_scope.py").write_bytes(scope)
        (self.source/"SKILL.md").write_bytes(skill.read_bytes())
        self.enterContext(patch.object(hub.layout,"STANDALONE",True))
        self.enterContext(patch.object(hub,"ROOT",self.source))
        self.seal()

    def seal(self):
        files=hub._tree(self.source)
        files.pop("RELEASE.json",None)
        (self.source/"RELEASE.json").write_text(json.dumps(dict(name=hub.NAME,files=files,license="MIT",
                                                 version=migrate.VERSION)),encoding="utf-8")

    def plan(self,client,**options):
        journal=Path(tempfile.mkdtemp(dir=self.base))
        return dict(schema=1,owner="local",journal=str(journal),installation=dict(client=client,**options))

    def review(self,plan):
        result=migrate.request("review",plan)
        self.assertFalse(result["writes"])
        plan["installation"].update({field:result[field] for field in ("clientPin","digest")})
        return result

    def write(self,plan,action="install-stage"):
        return migrate.request(action,plan,confirm=migrate.digest(plan))

    def test_independent_clients_no_shadow_and_offline_readback(self):
        plans=[self.plan("codex"),self.plan("claude-code")]
        for plan,profile in zip(plans,(".agents",".claude")):
            dest=self.home/profile/"skills"/hub.NAME
            report=self.review(plan)
            self.assertEqual(report["target"],str(dest))
            self.assertFalse(dest.parent.exists())
            with self.assertRaisesRegex(ValueError,"confirm"):
                migrate.request("install-stage",plan,confirm=report["plan"])
            self.assertFalse(dest.parent.exists())
            verified=migrate.request("install-review",plan)
            first=migrate.request("install-stage",plan,confirm=verified["plan"])
            self.assertEqual(first,self.write(plan))
            entry=dest/"scripts/migrate.py"
            data=subprocess.check_output([sys.executable,"-I","-B",str(entry),"portable"],
                                         cwd=self.base,timeout=30)
            self.assertEqual(json.loads(data)["digest"],report["digest"])
            self.assertEqual(list(dest.parent.iterdir()),[dest])
        with self.assertRaisesRegex(ValueError,"other Codex"):
            self.review(self.plan("codex-legacy"))
        withdrawn=self.write(plans[0],"install-rollback")
        self.assertTrue(Path(withdrawn["retained"]).is_relative_to(plans[0]["journal"]))
        self.assertFalse(any((self.home/".agents/skills").iterdir()))
        self.assertEqual(self.review(plans[1])["operation"],"installed")
        legacy=self.plan("codex-legacy")
        self.review(legacy)
        self.write(legacy)
        with self.assertRaisesRegex(ValueError,"other Codex"):
            self.review(self.plan("codex"))

    def test_prior_update_missing_member_repair_and_return(self):
        first=self.plan("claude-code")
        dest=Path(self.review(first)["target"])
        before=self.write(first)
        self.assertEqual(before["identity"],hub.t._identity(dest))
        second=self.plan("claude-code",previous=dict(journal=first["journal"],digest=before["digest"]))
        (self.source/"README.md").write_bytes(b"new")
        self.seal()
        self.assertEqual(self.review(second)["operation"],"update")
        original=hub._move
        def stop(source,target):
            if target==dest and source.name=="program":
                raise InterruptedError("interrupted publication")
            original(source,target)
        with patch.object(hub,"_move",side_effect=stop),self.assertRaises(InterruptedError):
            self.write(second)
        self.assertEqual(hub.t._identity(dest),before["identity"])
        self.assertEqual(self.review(second)["operation"],"resume")
        after=self.write(second)
        self.assertEqual((dest/"README.md").read_bytes(),b"new")
        self.assertEqual(list(dest.parent.iterdir()),[dest])
        (dest/"README.md").rename(self.base/"kept")
        diagnosis=self.review(second)
        repair=self.plan("claude-code",previous=diagnosis["previous"])
        self.assertEqual(self.review(repair)["operation"],"repair")
        self.write(repair)
        self.assertEqual(hub._tree(dest),hub._tree(self.source))
        self.write(repair,"install-rollback")
        self.assertEqual(hub.t._identity(dest),after["identity"])
        (self.base/"kept").rename(dest/"README.md")
        self.write(second,"install-rollback")
        self.assertEqual(hub.t._identity(dest),before["identity"])
        self.assertFalse((dest/"README.md").exists())

    def test_reject_foreign_targets_and_rebound_home(self):
        with patch.object(hub.layout,"STANDALONE",False),self.assertRaises(ValueError):
            self.review(self.plan("codex"))
        for plan in (self.plan("codex",target=str(self.base/"other")),self.plan("../skills"),
                     self.plan("codex",component="runtime"),self.plan("claude-code",clientPin="bad")):
            with self.assertRaises(ValueError):
                self.review(plan)
        with patch.dict(os.environ,{"CODEX_HOME":str(self.base)}),self.assertRaises(ValueError):
            self.review(self.plan("codex"))
        plan=self.plan("codex")
        dest=Path(self.review(plan)["target"])
        with patch.object(Path,"home",return_value=self.base),self.assertRaises(ValueError):
            self.write(plan)
        self.assertFalse(dest.parent.exists())
        with patch.dict(os.environ,{"CLAUDE_CONFIG_DIR":str(self.home/".agents")}),self.assertRaises(ValueError):
            self.review(plan)
        dest.mkdir(parents=True)
        (dest/"SKILL.md").write_bytes(b"other")
        self.assertEqual(self.review(plan)["operation"],"occupied")
        with self.assertRaises(ValueError):
            self.write(plan)
        self.assertEqual((dest/"SKILL.md").read_bytes(),b"other")

    def test_later_work_and_wrong_client_receipt(self):
        plan=self.plan("codex")
        dest=Path(self.review(plan)["target"])
        self.write(plan)
        other=self.plan("claude-code")
        self.review(other)
        self.write(other)
        wrong=self.plan("codex",previous=dict(journal=other["journal"],digest=other["installation"]["digest"]))
        with self.assertRaisesRegex(ValueError,"unrelated"):
            self.review(wrong)
        (dest/"notes").write_bytes(b"retain")
        with self.assertRaises(ValueError):
            self.write(plan,"install-rollback")
        self.assertEqual((dest/"notes").read_bytes(),b"retain")
        (dest/"notes").rename(self.base/"saved-note")
        os.link(dest/"SKILL.md",self.base/"second-link")
        with self.assertRaisesRegex(ValueError,"linked"):
            self.write(plan,"install-rollback")


if __name__=="__main__":
    unittest.main()
