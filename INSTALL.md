# Install Universal Migration MegaHub

[Product overview](README.md) · [Deutsch](INSTALL.de.md) · [Optional components](OPTIONAL.md) · [Recovery guide](GUIDE.md)

**3.4.0-rc.6 · Windows and Linux x64.** You can run the verified folder in place. Choose a managed copy if you want to update, repair or withdraw the program with a journal. For discovery inside Codex or Claude Code, use the separate [skill installation](GUIDE.md#install-as-a-skill).

## 1. Check prerequisites

Use trusted Python 3.12 or 3.13 x64 with SQLite and a private local directory outside client profiles. Git on PATH is required for a checkout and for the first transfer exercise. No account, optional package or administrator access is required for the local exercise.

**Windows PowerShell** · Check the displayed path before running Python. If `python.exe` is missing from PATH or the selection is wrong, set `$python` to the full path of your trusted 64-bit Python 3.12 or 3.13. Stay in the same PowerShell window.

```powershell
$python = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$python
& $python -I -B -c "import sqlite3,struct,sys; print(sys.version, 8*struct.calcsize('P'), sqlite3.sqlite_version)"
git --version
```

**Linux**

```sh
python3.12 -I -B -c "import sqlite3,struct,sys; print(sys.version, 8*struct.calcsize('P'), sqlite3.sqlite_version)"
git --version
```

On Linux, use `python3.13` throughout if you chose Python 3.13. Look for your selected version, `64` and a SQLite version. Keep temporary files outside the program tree.

## 2. Get and verify the release

**Recommended ZIP.** A draft is visible only to authorized users. Open [GitHub Releases](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases). Check the repository owner and project name in your browser. Select the **v3.4.0-rc.6** pre-release and download **MegaHub-3.4.0-rc.6.zip** and **MegaHub-3.4.0-rc.6.zip.sha256** into an empty working directory. GitHub's automatic source archives have different digests. Stop if this version or its checksum is missing.

Open a terminal in the download directory. Compare all 64 hexadecimal digits against the entry for that exact filename. A matching digest confirms the bytes relative to the checksum. Publisher identity depends on your trust in the release source. Anyone able to replace both files could supply a matching pair. For stronger assurance, verify the expected digest independently.

Windows PowerShell

```powershell
Get-FileHash -Algorithm SHA256 .\MegaHub-3.4.0-rc.6.zip
```

Linux

```sh
sha256sum ./MegaHub-3.4.0-rc.6.zip
```

If the digest is unavailable or differs, stop. After a match, extract to a new private folder, then open the directory containing `RELEASE.json`, `scripts` and `tests`. For example, run `& $python -I -B -m zipfile -e MegaHub-3.4.0-rc.6.zip megahub` on Windows or `python3.12 -I -B -m zipfile -e MegaHub-3.4.0-rc.6.zip megahub` on Linux, then `cd megahub`.

**Git alternative.** Start in an empty working directory. In the switch command, replace `COMMIT` with the full verified revision listed in the [release notes](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases) for **v3.4.0-rc.6**. Check that `git rev-parse HEAD` returns the exact same ID. The final command should print nothing. Stop on any mismatch. After this clone, continue with step 3.

```sh
git clone --no-checkout https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator.git megahub
cd megahub
git switch --detach COMMIT
git rev-parse HEAD
git status --porcelain
```

## 3. Check the program and try a transfer

Run one line at a time. Check that `portable` identifies Universal Migration MegaHub **3.4.0-rc.6**. It checks the package inventory. It cannot authenticate the publisher or prove that external tools work.

Windows PowerShell

```powershell
& $python -I -B scripts/migrate.py portable
& $python -I -B scripts/migrate.py status
& $python -I -B tests/move_skill.py .
```

Linux

```sh
python3.12 -I -B scripts/migrate.py portable
python3.12 -I -B scripts/migrate.py status
python3.12 -I -B tests/move_skill.py .
```

The exercise transfers a word counter between temporary Codex and Claude Code projects, checks the imported files and tests rollback after a local edit. Expect this line.

```text
Codex to Claude project: 4 words, local edit protected, import rolled back.
```

You can now [copy a Git project](README.md#copy-your-own-git-project). For a specific extra capability, consult [OPTIONAL.md](OPTIONAL.md) first.

Before the first project copy, read the [Git and Python checklist](GUIDE.md#git-settings-and-python-environments). The copy keeps unknown settings and Husky hooks inactive. For a local `.venv`, review the regeneration plan before confirming a transfer.

## 4. Optional managed installation

Keep this verified source separate from the destination. Run every installer command from a verified source folder outside the managed copy. Choose an existing private parent and a **new** target. Create an empty journal owned by your account. Keep the source, target and journal outside one another and outside active profiles. Replace all example paths with absolute local paths. On Linux use mode `0700` for every new journal.

Windows PowerShell · Create a fresh private installation parent and a separate private journal in a trusted location. Stop on any error. Never change permissions on existing directories. Save both paths.

```powershell
$parent = New-Item -ItemType Directory -Path (Join-Path $env:LOCALAPPDATA ("MegaHub-" + [guid]::NewGuid())) -ErrorAction Stop
icacls.exe $parent.FullName /inheritance:r /grant:r ("*" + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value + ":(OI)(CI)F")
if ($LASTEXITCODE) { throw "Cannot secure installation parent" }
$parent.FullName
$target = Join-Path $parent.FullName 'hub'
$j = New-Item -ItemType Directory -Path (Join-Path $env:LOCALAPPDATA ("MegaHub-" + [guid]::NewGuid())) -ErrorAction Stop
icacls.exe $j.FullName /inheritance:r /grant:r ("*" + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value + ":(OI)(CI)F")
if ($LASTEXITCODE) { throw "Cannot secure journal" }
$j.FullName
& $python -I -B scripts/hub_install.py install --target $target --journal $j.FullName
```

Linux, assuming a private `/work`

```sh
mkdir -m 700 /work/install-1
python3.12 -I -B scripts/hub_install.py install --target /work/hub --journal /work/install-1
```

**Review before writing.** The installer preview reports `writes: false`. Check the action, version, destination and journal. Repeat your exact installer command with `--confirm PLAN`, replacing `PLAN` with the value of `plan` from this preview. The `project` commands use a separate field called `confirm`. Never reuse an approval from another operation.

On Windows, repeat only the reviewed installer command with `--confirm PLAN`. Then run `& $python -I -B (Join-Path $target 'scripts/migrate.py') portable`. The remaining examples use `python` for the verified interpreter. On Windows use `& $python`, `--target $target` and `--journal $j.FullName`. Before an update or repair, save the current journal path with `$previous = $j.FullName`, repeat only the journal setup starting at `$j = New-Item` with the same permissions check, and add `--previous $previous`.

```sh
python -I -B scripts/hub_install.py install --target /work/hub --journal /work/install-1 --confirm PLAN
python -I -B /work/hub/scripts/migrate.py portable
```

Keep the source, journal and receipts. The installer leaves PATH and client profiles unchanged. Store your work outside the managed program folder.

## 5. Update or repair

For each change, prepare a **fresh** journal. Pass the current installation journal as `--previous`. These examples are alternatives starting from `install-1`.

- **Update** from a separately verified newer release. Create `/work/install-2` and preview the switch.
- **Repair** from a separate copy of the exact installed release. Create `/work/repair`. Only missing program files qualify.

```sh
python -I -B scripts/hub_install.py update --target /work/hub --journal /work/install-2 --previous /work/install-1
python -I -B scripts/hub_install.py repair --target /work/hub --journal /work/repair --previous /work/install-1
```

Run only the applicable line. Review the paths and any missing files, then repeat with `--confirm PLAN` from that preview. Check `portable` in the destination. The new journal is now current. Keep the prior copy and journal for recovery.

**Earlier JSON installations.** The shortcut uses owner `local-operator`. Retain the original owner, plans, packages and receipts. For another owner or an installation made through a JSON plan, follow the [plan workflow](GUIDE.md#install-update-repair-and-withdraw-with-a-plan). Never edit a receipt to change the owner.

## 6. Roll back or uninstall

From the verified source matching the current installation, preview **one** action with its current journal. Here `install-2` belongs to a completed update. For a first installation use `install-1` and choose `uninstall`.

```sh
python -I -B scripts/hub_install.py rollback --target /work/hub --journal /work/install-2
python -I -B scripts/hub_install.py uninstall --target /work/hub --journal /work/install-2
```

Inspect the proposed recovery paths, then repeat the chosen command with its own `--confirm PLAN`.

- **Rollback** restores the verified predecessor of an update. Check it with `portable` and use its original source and journal for subsequent operations. The incomplete predecessor of a repair cannot be activated this way.
- **Uninstall** withdraws the managed folder without activating an older version. The receipt identifies the retained copy. Keep the journals until recovery is complete.

## If an operation stops

- **Interrupted installation.** Keep the files and journal intact. Preview the same operation from the same package with the same arguments. Check the reported state before confirming a resume.
- **Confirmation rejected.** Inspect the current paths and file list. Preview again after reconciling changes. A changed operation needs a new approval.
- **Modified or extra files.** Preserve your edits separately. Unexpected files, links or empty directories may block replacement. Never clear a destination to force an update. Use a fresh target if necessary.
- **Package mismatch.** Stop and obtain a fresh trusted copy. For a private report, follow [SECURITY.md](SECURITY.md).

## Retained files

Check the installer receipt and journal before touching a sibling of the installation. Names such as `.hub-stage-*` and `.hub-before-*` can identify unfinished work. A `*.previous-*` folder can hold a predecessor, and `*.withdrawn-*` can contain the uninstalled copy. Match each path to its operation. Keep anything needed for recovery, anything changed and anything you cannot identify. Retire a confirmed obsolete copy only after verifying an independent backup and checking that no running job, journal, client or rollback still needs it. Never use wildcard deletion.
