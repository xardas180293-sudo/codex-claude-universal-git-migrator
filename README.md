# Universal Migration MegaHub

[![A gold winged serpent dragon connects blue data boxes during workspace migration.](assets/hero.png)](https://thomas-duringer.com/)

**3.4.0-rc.6** · Windows / Linux x64 · CPython 3.12 / 3.13 · [MIT](LICENSE) · [CI](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/actions/workflows/ci.yml)

**[Download](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases)** · [Quick start](#quick-start) · [Demo](#demo) · [Clients](#clients) · [Limits](#limits) · [Deutsch](README.de.md)

Your branch is still local. You have two staged files, a stash and a half-finished fix. **MegaHub copies that working state into a new folder** and checks it against the original. You decide whether to keep the copy. The source stays in place.

## What comes with you

Compare a fresh `git clone` from the remote with a copy of your local workspace.

| Data | Clone | MegaHub |
| --- | --- | --- |
| Pushed commits | Yes | Local copy |
| Edits, staged or not | No | Yes |
| New and ignored files | No | Unless explicitly excluded |
| Stashes and local branches | No | Yes |
| Extra worktrees | No | Map each path |
| Local Git LFS content | May fetch | Local objects |

**Check the destination before you copy.** Ignored files may contain secrets. Use private storage for the copy, exports and journal. Close active writers and keep an independent backup.

## Demo

<details open>
<summary>Windows · RC6 · collapse to hide the animation</summary>

![MegaHub copies and verifies a Git project. An edit at the destination blocks rollback.](assets/demo.gif)

</details>

This recording shows selected output from **3.4.0-rc.6** on a synthetic project. The copy includes a changed `plan.txt` and a new `todo.txt`. After verification, `todo.txt` changes again in the destination. Rollback stops to protect the edit. [View full size](assets/demo.gif).

## Quick start

Use **64-bit Python 3.12 or 3.13 with SQLite** and Git on Windows or Linux. Get `MegaHub-3.4.0-rc.6.zip` and the checksum file `MegaHub-3.4.0-rc.6.zip.sha256` from [official releases](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases) once listed. Access to a private draft requires authorization. Stop if either file is missing. Read the [installation guide](INSTALL.md) before updating. GitHub’s automatic source archives have a different layout and checksum.

In the download folder, **run only the first command**. Compare the entire hash against the trusted release checksum. Stop on any mismatch. This checks file integrity. Anyone able to replace both files could supply a matching hash. Verify the repository and release identity first.

Continue one line at a time into a new `megahub` folder. Before the final exercise, check that `portable` reports **3.4.0-rc.6**.

On Linux, use `python3.13` throughout if you chose Python 3.13.

**Windows PowerShell** · Check the displayed path before running Python. If `python.exe` is missing from PATH or the selection is wrong, set `$python` to the full path of your trusted 64-bit Python 3.12 or 3.13. Stay in the same PowerShell window.

```powershell
Get-FileHash -Algorithm SHA256 .\MegaHub-3.4.0-rc.6.zip
$python = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$python
& $python -I -B -c "import sqlite3,struct,sys; print(sys.version, 8*struct.calcsize('P'), sqlite3.sqlite_version)"
& $python -I -B -m zipfile -e MegaHub-3.4.0-rc.6.zip megahub
Set-Location megahub
& $python -I -B scripts/migrate.py portable
& $python -I -B tests/move_skill.py .
```

**Linux**

```sh
sha256sum MegaHub-3.4.0-rc.6.zip
python3.12 -I -B -m zipfile -e MegaHub-3.4.0-rc.6.zip megahub
cd megahub
python3.12 -I -B scripts/migrate.py portable
python3.12 -I -B tests/move_skill.py .
```

The [exercise](tests/move_skill.py) uses temporary projects. It transfers a word counter, protects a local edit, restores its own test file and rolls back the import. Look for this final line.

```text
Codex to Claude project: 4 words, local edit protected, import rolled back.
```

## Copy your own Git project

Close applications that write to the project. Stay in the verified MegaHub folder. Replace the example paths with your project (`source`), a **new** destination (`copy`) and a fresh private journal (`$j` on Windows, `move-1` on Linux) outside both trees. Use an existing private parent directory. For each linked worktree outside the project append `--worktree FROM TO`. Stop on any error.

**Windows PowerShell** · Create the journal once in a trusted directory. Stop on any error. Never change permissions on an existing journal. Save the displayed path and use the same journal for copy, verification and rollback.

```powershell
$j = New-Item -ItemType Directory -Path (Join-Path $env:LOCALAPPDATA ("MegaHub-" + [guid]::NewGuid())) -ErrorAction Stop
icacls.exe $j.FullName /inheritance:r /grant:r ("*" + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value + ":(OI)(CI)F")
if ($LASTEXITCODE) { throw "Cannot secure journal" }
$j.FullName
& $python -I -B scripts/migrate.py project copy "D:\Work\source" "D:\Work\copy" --journal $j.FullName
```

**Linux**

```sh
mkdir -m 700 /work/move-1
python3.12 -I -B scripts/migrate.py project copy /work/source /work/copy --journal /work/move-1
```

![Review the plan, approve the copy, verify it and choose whether to roll back.](assets/steps.png)

1. **Preview.** Check files, destinations, linked worktrees, `gitConfig.inactiveKeys` and warnings. Recovery files can contain credentials.
2. **Copy.** Repeat only the Python command with `--confirm DIGEST`. Replace `DIGEST` with the value of `confirm` from this exact preview.
3. **Verify.** Replace `project copy` with `project verify`. First run without `--confirm`, then confirm with the new value. Keep the source and journal intact.
4. **Withdraw if needed.** Use `project rollback` with the same paths and its own preview and confirmation. Preserve new work independently first. Keep partial copies and the journal if interrupted.

**Windows PowerShell** · After confirming the copy, run only the preview you need. Include the same worktree mappings if applicable. Review each preview before confirming that operation.

```powershell
& $python -I -B scripts/migrate.py project verify "D:\Work\source" "D:\Work\copy" --journal $j.FullName
& $python -I -B scripts/migrate.py project rollback "D:\Work\source" "D:\Work\copy" --journal $j.FullName
```

### Work in the copy

Review the destination account's Git settings first. In the copy, compare `git status --short --branch`, `git stash list` and `git worktree list` with your starting state. Privately check your identity and both fetch and push addresses before committing or connecting. Local hooks and unapproved settings stay inactive. A missing URL can prevent a push. Without a local identity, Git may use the destination account's defaults.

Keep the original until your tools work in the destination. For a second move, use `copy` as your source, choose an unused destination and start a fresh journal. Previous configuration and hook backups remain separate. [Git, Python environments and recovery](GUIDE.md#git-settings-and-python-environments) · [Install or update](INSTALL.md)

## Tools and clients

The diagram shows how the MegaHub tools work together.

[![MegaHub connects five clients to 64 standalone and 175 optional catalog mappings. Open full-size diagram.](assets/architecture.png)](assets/architecture.png)

[GitHub · codex-claude-universal-git-migrator](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator)

- **Projects.** Copy, verify and roll back. Add backups with restic or Kopia.
- **Skills.** Transfer between Codex and Claude Code and check for local edits.
- **Conversations.** Archive supported transcripts. Optional readers cover more formats.
- **Exchange.** Make checksummed bundles. Add encryption with the optional package.

The [catalogue](FUNCTIONS.json) maps **64 base groups to 11 actions** and **175 optional groups to 29 actions**. Several use cases share one action. Use the `availability` command in place of `portable` above to check local prerequisites. [Optional components](OPTIONAL.md)

## Clients

| Client | Evidence and scope |
| --- | --- |
| Codex | Project skill transfer tested. Inspect the selected JSONL conversation branch. |
| Claude Code | Project skill transfer tested. Check the dialogue archive and index. |
| Gemini CLI | Indexing checked. Review exported messages and tool results. |
| Google Antigravity | File-level checks. Selected conversions need additional tools. |
| Cursor | File-level checks. The external SQLite reader needs separate rights and runtime review. |

[Client matrix](CLIENT_MATRIX.md) · [Guide](GUIDE.md) · [Release notes](RELEASE_NOTES.md)

## Limits

- A transcript may lose records during conversion. Keep the export and check the report. Interactive continuation across clients or computers is unverified.
- MegaHub does not sign you in or migrate a live login. Review project files for credentials before transfer.
- Ordinary hardlinked project files become independent copies. Allow space for each copy. Protected program files, journals and keys have stricter checks.
- Unsupported links, partial clones, independent nested repositories and missing LFS objects can stop a copy. Resolve the reported issue at the source before retrying.
- macOS is untested. See the [optional tool limits](OPTIONAL.md) for Hopsesh, Foundation/LLVM 21 and containers.

## Project

[Contribute](CONTRIBUTING.md) · [Report a security issue](SECURITY.md) · [Changes](CHANGELOG.md) · [MIT license](LICENSE) · [Third-party terms](THIRD_PARTY.md)

### Author

**[Thomas Duringer](https://thomas-duringer.com/)** · Senior IAM Engineer

Creator of Universal Migration MegaHub · **[Draconis Labs](https://thomas-duringer.com/)**

[Website](https://thomas-duringer.com/)

Universal Migration MegaHub is an independent Draconis Labs project. It is not affiliated with or endorsed by Anthropic, OpenAI, Google or Cursor.
