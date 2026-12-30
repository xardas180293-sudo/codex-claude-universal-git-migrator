"""Run the same no-plan Git flow a user sees in an extracted release."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_git_recovery import fixture
entry=Path(__file__).resolve().parents[1]/'scripts/migrate.py'

class ProjectCLI(unittest.TestCase):
    def test_project(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            src=root/'März & April'
            dest=root/'my copy'
            journal=root/'private'
            journal.mkdir(mode=0o700)
            fixture(src)
            def run(action,pin=None,deny=False):
                cmd=[sys.executable,'-I','-B',str(entry),'project',action,str(src),str(dest),'--journal',str(journal)]
                if pin:cmd+=['--confirm',pin]
                r=subprocess.run(cmd,capture_output=True,timeout=90)
                self.assertEqual(r.returncode,2 if deny else 0,r.stderr[:450])
                if not deny:return json.loads(r.stdout)
            first=run('copy')['confirm']
            self.assertFalse(dest.exists())
            self.assertFalse(list(journal.iterdir()))
            (src/'notes').write_bytes(b'local')
            run('copy',first,True)
            self.assertFalse(dest.exists())
            copy=run('copy')['confirm']
            run('copy',copy)
            self.assertEqual((dest/'notes').read_bytes(),b'local')
            run('verify',run('verify')['confirm'])
            run('rollback',copy,True)
            run('rollback',run('rollback')['confirm'])
            self.assertFalse(dest.exists())
            self.assertEqual((src/'notes').read_bytes(),b'local')


    @unittest.skipUnless(sys.platform == "win32", "Windows quick start")
    def test_windows_quick_start(self):
        import os
        import secure_io
        root = entry.parents[1]
        # Never execute arbitrary Markdown. Check both translations against
        # fixed commands and run those commands on a synthetic checkout.
        init = r'''$j = New-Item -ItemType Directory -Path (Join-Path $env:LOCALAPPDATA ("MegaHub-" + [guid]::NewGuid())) -ErrorAction Stop
icacls.exe $j.FullName /inheritance:r /grant:r ("*" + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value + ":(OI)(CI)F")
if ($LASTEXITCODE) { throw "Cannot secure journal" }
$j.FullName'''
        cmd = r'& $python -I -B scripts/migrate.py project {} "D:\Work\source" "D:\Work\copy" --journal $j.FullName'
        for lang in ("", ".de"):
            readme = (root / ("README" + lang + ".md")).read_text(encoding="utf-8")
            self.assertIn(init, readme)
            for op in ("copy", "verify", "rollback"):
                self.assertIn(cmd.format(op), readme)
            install = (root / ("INSTALL" + lang + ".md")).read_text(encoding="utf-8")
            self.assertIn(init, install)
            self.assertIn(init.replace("$j", "$parent").replace("secure journal", "secure installation parent"), install)
            self.assertIn("install --target $target --journal $j.FullName", install)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            subprocess.run(["icacls.exe", str(base), "/grant", "*S-1-5-11:(OI)(CI)(M)"],
                           check=True, capture_output=True)
            work = base / "Work"
            work.mkdir()
            fixture(work / "source")
            with self.assertRaises(ValueError):
                secure_io.private_directory(work)
            env = dict(os.environ, LOCALAPPDATA=str(work), HUB_PY=sys.executable)
            script = "$ErrorActionPreference='Stop'\n$python=$env:HUB_PY\n" + init + "\n"
            for op in ("copy", "verify", "rollback"):
                call = cmd.format(op).replace(r"D:\Work", "$env:LOCALAPPDATA")
                script += "$preview = " + call + "\nif ($LASTEXITCODE) { throw 'preview failed' }\n"
                script += "$pin = ($preview | ConvertFrom-Json).confirm\n"
                script += call + " --confirm $pin\nif ($LASTEXITCODE) { throw 'confirmation failed' }\n"
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                           cwd=root, env=env, check=True, timeout=160, stdout=subprocess.DEVNULL)
            self.assertFalse((work / "copy").exists())
            self.assertTrue((work / "source/tracked").exists())
            secure_io.private_directory(next(work.glob("MegaHub-*")))

if __name__=='__main__':unittest.main()
