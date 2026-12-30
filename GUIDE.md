# Universal Migration MegaHub operator guide · 3.4.0-rc.6

[Deutsch](#deutsch) · [Quick start](README.md#quick-start) · [Install and update](INSTALL.md) · [Client matrix](CLIENT_MATRIX.md) · [Optional components](OPTIONAL.md) · [Troubleshooting](#troubleshooting)

Start in a verified checkout or extracted package. In these examples, replace `python` with your trusted Python 3.12 or 3.13 interpreter, such as `py -3.12` on Windows or `python3.12` on Linux. Keep temporary files outside the program directory.

## Choose a migration

| Source | Destination and result | Requirements and limits |
| --- | --- | --- |
| Local Git repository and linked worktrees | New local checkout and mapped worktrees, including eligible edits and untracked files | Git. Check the revision and the working files separately. No push. |
| Selected project skills | Reviewed archive and a recipient project. The example moves Codex to Claude Code. | Git revision, file and archive hashes, owner marker. Inspect imported code before trusting it. |
| Codex or Claude Code JSONL | Exact source archive, optionally a projection into the other format | Built-in stream reader. Inspect `archiveOnly` before relying on converted history. |
| Codex, Claude, Gemini or IR export | `native-archive` preserves the original bytes with format checks | Archival support only for this route. No client import. |
| Selected Cursor SQLite data and assets | Selected records or a separately staged project database | Requires the pinned agent-migrator source. Interactive continuation is unverified. |
| Closed session and selected attachments | Encrypted local package and isolated restore | Separate `cryptography` dependency and private key. Test with the source offline. |
| Claude dialogue and index, selected MCP configuration or skill trees | Chain, configuration or file comparison | Read-only review. A report grants no permission to update a profile or start a server. |

### Find the available commands

```sh
python -I -B scripts/migrate.py catalog
python -I -B scripts/migrate.py availability
```

`catalog` separates read and write commands. `availability` describes the implementation and prerequisites for each function group. `status` checks local conditions and may reveal installation paths. Keep the output private. An executable found on PATH may still fail a version or digest check. Run the relevant review before copying data.

The base package includes the Python coordinator, local reviews, session indexing, stream archives, installation checks and synthetic examples. Git, encryption, additional readers and database utilities have separate prerequisites. [Optional components](OPTIONAL.md) explains what to install for each route. A partial route covers only the stated effect. Treat blocked or excluded routes as unavailable. See the [function matrix](FUNCTIONS.json) for the scope of each group.

### Verify your platform

The [release notes](RELEASE_NOTES.md) and [workflow runs](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/actions) identify the tested builds. Match the complete commit ID to the release before applying a result to your installation. Check the Windows and Linux jobs separately, including optional skips.

| Environment | Check before a real migration |
| --- | --- |
| Windows x64, Python 3.12 / 3.13 | Use a private local temporary directory. Rehearse with your usual Git line-ending settings. Check the original LFS bytes on both sides. |
| Linux x86-64, Python 3.12 / 3.13 | Use a private local filesystem with owner-only journals and no-replace renames. Check permissions and any internal links in the copy. |
| Ubuntu under WSL2 | Run the Linux exercise in a private Linux directory. Results apply to that filesystem and interpreter. Test Windows separately. |
| Other operating systems and network filesystems | Compatibility is unverified. Keep the original and perform an isolated recovery exercise first. |

## Practice without a client

These commands use synthetic data in temporary directories. Run them from the extracted package. Keep the test data separate from real profiles.

```sh
python -I -B tests/test_portable_consumer.py Consumer.test_git
python -I -B -m unittest discover -s tests -p test_transcript_stream.py
```

- **Git.** The [project exercise](tests/test_portable_consumer.py) creates a commit, edits `story.txt` and adds an untracked `new.txt`. It reads all three results at the destination, checks the transfer and rolls it back. The source copy of `new.txt` must survive.
- **Chat recovery.** The [stream exercises](tests/test_transcript_stream.py) reconstruct the exact bytes from segments, reject reordered segments and check that Claude records belong to the same conversation. A successful run ends in `OK`. Historical tool calls stay inert.
- **Optional encrypted restore.** With `cryptography` installed, run `python -I -B tests/test_portable_consumer.py Consumer.test_exchange`. This packages a synthetic conversation and attachment, moves the source out of reach, restores both, compares the bytes and reverses the import.

## Before using your files

1. Close the writer and obtain an authorized, consistent export. Choose a separate, unused destination. Check for ignored files, secrets and local edits before selecting a project. A Git history can contain secrets that no longer appear in the checkout.
2. Use absolute, direct paths. Keep each plan and its private journal outside the source, target and active profiles. Begin each new operation with its own empty journal. On Linux create it with mode `0700`. Keep keys, tokens and login files out of plans, logs and support requests.
3. Review the intended source, destination, selected files and operation. Read any loss report. If the review supplies missing file or archive hashes, bind those values and review the completed plan again. After approving the exact request, pass the final `plan` value with `--confirm`. A file hash alone cannot approve a write.
4. Save the original plan, receipt and journal. Inspect the result independently. Compare the revision and files, session identities, attachment bytes or skill contents before handing over the new copy.
5. For a supported retry, use the same plan, confirmation and journal. If any input changed, stop. Preserve the existing journal and destination, reconcile edits and start a fresh review in a separate location. Rollback is specific to the operation. An archive alone does not provide a universal undo command.


## Install, update, repair and withdraw with a plan

The extracted folder works in place. To stage a verified second copy, choose an unused destination with an existing parent, outside client profiles. Make a separate empty journal with access limited to your user. On Linux use mode 0700. Use absolute paths throughout. Keep the journal separate from installation sources and targets. Save the following UTF-8 plan as `plan.json` in a private directory outside the package. Replace the example paths and use the absolute path to the plan in each command.

```json
{"schema":1,"owner":"operator","journal":"/work/journal","installation":{"target":"/work/hub"}}
```

1. Run `python -I -B scripts/migrate.py review plan.json`. Copy the returned `digest` into `installation.digest`.
2. Run the review again. Review the destination, operation and manifest identity. Use the resulting `plan` hash with `python -I -B scripts/migrate.py install-stage plan.json --confirm PLAN_HASH`. Running the approved command again checks the existing receipt or resumes a partial switch.
3. Run `portable` from the installed copy. Use the original source for `install-rollback plan.json --confirm PLAN_HASH`. The withdrawn copy is retained. An update restores the previous tree.
4. To update, start the new version from a different directory and create a fresh journal. Add `installation.previous` with the old `journal` and approved `digest`, retain the same owner and target, then repeat the two reviews. For missing program files the previous review returns `repair-required` with the prior binding. Use a fresh journal and the same release to repair. Only missing files qualify. Local edits, unexpected files or changed folder identities require manual review.

## Install as a skill

Start from an extracted, verified copy outside every client profile. Use the Python interpreter you verified in the [quick start](README.md#quick-start). Save `plan.json` outside the package and pass its absolute path below. Pick a separate private journal on the same local filesystem as the user home. Keep the journal and the original source for updates or withdrawal.

```json
{"schema":1,"owner":"operator","journal":"/work/skill-journal","installation":{"client":"codex"}}
```

| Client value | User skill root |
| --- | --- |
| `codex` | `~/.agents/skills` |
| `codex-legacy` | `~/.codex/skills` |
| `claude-code` | `~/.claude/skills` |

1. Run `python -I -B scripts/migrate.py review plan.json`. Check the proposed target. Copy both `clientPin` and `digest` into `installation`. Omit `target`. The client and home are bound to this review.
2. Run the review again. Use its new `plan` value for `python -I -B scripts/migrate.py install-stage plan.json --confirm PLAN_HASH`. A repeat with the same plan and journal finishes an interrupted installation or checks the existing receipt.
3. From the installed `codex-project-migration-and-recovery` directory run `python -I -B scripts/migrate.py portable`. A successful file check confirms the local program. Check skill discovery in the intended client separately. There is no login, automatic trust, hook or client launch.
4. To update or repair, keep the same client and owner. Supply `previous` as for program updates. Repeat the two reviews with a fresh journal. Withdraw from the original separate copy with `install-rollback` and the approved plan. Keep edited files intact and reconcile them separately if the program refuses replacement.

Use one Codex location. An existing installation at the other location blocks a second copy. Custom profile roots are outside the automated installation scope. A regular program installation can be used outside profiles instead. Never move an installed skill directory between homes to reuse an approval.

## Inspect data before migration

For an export review, replace `installation` with the operation object and retain `schema`, `owner` and `journal`. Keep your journal outside all profiles, workspaces, source and destination trees. Operate on closed exports you own. A normal command for an input file named `scan.json` is `python -I -B scripts/migrate.py review scan.json`.

```json
{
  "schema": 1,
  "owner": "operator",
  "journal": "/work/checks",
  "workspaceProbe": {
    "closed": true,
    "roots": [{"root":"/work/export","files":[{"path":"dialogue.jsonl","sha256":"REPLACE_WITH_FILE_SHA256"}]}]
  }
}
```

The check uses the selected files only. It reports client and format clues, index conflicts, configuration and skill issues, and database consistency concerns. Supply all related SQLite journal and WAL files when available. A WAL header check cannot certify a clean checkpoint. If the check requests a consistent snapshot, close the writer and obtain a fresh export with the source application's backup facility.

For a Claude dialogue, replace the operation object with `exportReview` containing `kind` set to `claude`, `root`, the absolute original `project`, and `rows` and `index`, each with `file` and `sha256`. This checks parent chains, branch ambiguity and the visible pair count. The proposal does not write an index. The MCP variant accepts only the server section of a JSON or TOML export and a list of previously approved program names. It never starts servers. Skill comparisons report missing files, collisions and possible rollback operations. See [the complete examples](tests/test_export_review.py).

## Move and verify

For shell-specific commands see [Copy your own Git project](README.md#copy-your-own-git-project). Work offline until you have checked both the destination and the account that will use it.

### Copy one Git project without writing a plan

Before the copy, check the project while its original tools and environment are available.

- **Git state.** Keep the same line-ending policy throughout the transfer. Identify staged changes, unstaged changes and untracked files. Preserve any stashes and list linked worktrees.
- **Large files.** Use a trusted Git LFS installation to make required objects available locally before disconnecting. A pointer alone cannot recover the original. The copy runs offline. If an object is missing, recover it from an authorized source and repeat the preview.
- **Git configuration and dependencies.** Check [settings and Python environments](#git-settings-and-python-environments) before choosing the shortcut. For an environment you plan to rebuild, use the JSON plan below.

Close editors and Git processes first. Use a new target and an existing empty journal outside both trees, owned by you and private (mode 0700 on Linux). Use absolute paths throughout. On Windows substitute local drive paths. For a rehearsal use the synthetic example above.

```sh
python -I -B scripts/migrate.py project copy "/work/source" "/work/copy" --journal "/work/private"
```

Check the inventory, source and destination. Each external linked worktree needs its own `--worktree FROM TO`. Repeat the same command with `--confirm DIGEST` using the value in `confirm`. The source stays in place. Keep the same arguments and replace `copy` with `verify` to check the destination, or `rollback` to withdraw the copy. Preview and confirm each action separately. Keep the journal. If the copy stops, leave the original intact and inspect the journal and target. For a partial copy recorded in the journal, preview rollback, check the paths and confirm to isolate the partial copy. After checking the isolated data, preview a new copy. Never clear a destination to force a retry. The full plan interface below supports more complex moves.

Before withdrawing a completed copy, compare the commit and branches, the index, changed files, untracked data and LFS content against your inventory. An ordinary `git status` may refresh index metadata. A new edit, file, commit, branch or stash is work to preserve. If verification reports a difference, stop and back up the entire destination, including its Git metadata and linked trees, to an independent location. Verify that backup before reconciling changes. Never reset or clean the copy to make rollback pass.

### Git settings and Python environments

**Read the preview first.** In `inventory.gitConfig` compare `activeKeys` and `inactiveKeys`. Check `warnings`, `credentialsDetected` and `recovery`. A warning means you should inspect the source privately before copying. The absence of a warning cannot certify a secret-free project. Keep the destination private, including ignored files and recovery copies.

| What to inspect | How to continue in the copy |
| --- | --- |
| Identity and branch | Review `user.name`, `user.email`, upstream, pull strategy and push default. A missing local identity may select the destination user's global identity. Check the effective values privately before your first commit. |
| Fetch, push and submodule addresses | Eligible addresses include HTTPS, SSH, absolute local paths and local `file:///` URLs. Relative paths could point elsewhere after a move. A rejected push address can leave the entire remote inactive to prevent fallback to its fetch address. No network test runs during the copy. |
| Recovery files | Look beside `config` and `config.worktree` for `.megahub-inactive` copies. Existing copies stay separate, with numeric suffixes for additional generations. Some include credentials in plaintext. Never share them or replace the active file wholesale. |

**Before the first fetch or push**, inspect inherited Git configuration and SSH policy. In a private terminal run `git remote` to list names. For each expected name, check `git remote get-url --all origin` and `git remote get-url --push --all origin`, replacing `origin` as needed. These commands can display sensitive values. Verify the destination host or absolute path and intended account independently. If an address is missing, restore only the reviewed URL with `git remote add` for a missing remote or `git remote set-url` for an existing one. Set a distinct push destination with `git remote set-url --push` if required. Check both addresses again. Obtain separate authorization before network access. Verify submodule URLs before initialization. Avoid automatic recursive updates.

**Review hooks separately.** The copy keeps ordinary hooks in `.git/hooks.megahub-inactive` and leaves `core.hooksPath` inactive, including paths to Husky. A copied `.husky` directory alone does not enable Git hooks. Inspect the destination account's global and system Git settings before the first Git command. Review includes, filters, filesystem monitors, credential helpers, SSH commands and URL rewrites individually. Only enable a specific trusted setting after approval. Keep network access off until you have checked remote addresses and Git LFS access and locking settings.

**Copy again after development.** Treat B as the source for B → C. Use the current repository and every current linked worktree, a new target for each and a new private journal. Keep the A → B journal with A. Review changes introduced by `git init`, Git LFS or new hooks at each step. For C → D repeat the same process. To return to the original location while preserving newer work, first migrate to another unused directory and compare it with A. Never overwrite A or use the A → B rollback to merge later work.

**Worktrees and submodules.** Start from the main repository and map each external linked worktree. Registered nested worktrees keep their relative path and are included once. Check stale registrations with `git worktree list --porcelain` and locate the missing checkout before retrying. Do not remove a registration on the basis of an error alone. Check which submodules are initialized. Missing local data requires a separately approved recovery. An uninitialized submodule has no working files to copy. Client source exceptions cover actual Git worktrees under `~/.codex/worktrees`, `~/.claude/worktrees` or `~/.gemini/antigravity/scratch`. Select only the authorized checkout as a read source. Keep destinations and journals outside client profiles.

**Check links.** Ordinary hardlinked files consume space independently at the destination. Do not rely on link sharing after migration. Keep journals, keys and program files free of hardlinks. On POSIX, relative file and directory links must resolve inside the same checkout. Check `node_modules` as well. Absolute, external, broken, excessively deep and circular links, links in Git administration data and Windows reparse points including junctions are refused. Keep the original intact if a separate supported source is needed.

**Rebuild a local Python environment.** A Linux `.venv/bin/python` can point to `/usr/bin/python3`. Even a copied interpreter can leave scripts referring to the old checkout. The default `venvPolicy` is `"reject"`. To leave a regenerable environment at the source, first check that you have the project’s required interpreter and a trusted dependency specification. Use a private plan such as `project.json` with your own absolute paths and an existing empty private journal. Add each external linked worktree as a source-to-destination pair in `worktrees`.

```json
{"schema":1,"owner":"local-project","repository":"/work/source","target":"/work/copy","worktrees":{},"journal":"/work/private","venvPolicy":"regenerate"}
```

```sh
python -I -B scripts/migrate.py review project.json
```

Use `"venvPolicy":"regenerate"` only if all detected environments are disposable, even those named differently from `.venv`. To request an additional exclusion, supply `"excludeRegenerable":["node_modules"]` alongside that policy in the plan. For the `project` shortcut, append `--venv-policy regenerate --exclude-regenerable node_modules`. Repeat `--exclude-regenerable` for another eligible directory and keep all options unchanged for verification and rollback. Supply unique paths relative to the main checkout, with forward slashes. Eligible caches include untracked `__pycache__` containing only bytecode and managed `node_modules` with a marker such as `.modules.yaml`, `.package-lock.json` or `.yarn-integrity`. Inspect for local edits before excluding any directory. Keep the package lockfile and any locally authored code. A refused exclusion needs inspection, never a broader skip. Review every proposed omission before confirming.

Check each `venvRegeneration` entry by zero-based `worktree` and `path`. Only use this option for disposable local environments with `pyvenv.cfg` and `bin/python` or `Scripts/python.exe`. Tracked files must stay in the transfer. If the inventory differs from your expectations, stop. The option omits the environment without running its interpreter. Replace `DIGEST` with the reviewed `plan` value and check each result before continuing.

```sh
python -I -B scripts/migrate.py files project.json --confirm DIGEST
python -I -B scripts/migrate.py check-files project.json --confirm DIGEST
```

After verification, open the destination directory containing the project’s dependency specification. Use the trusted local interpreter required by that project to run `python -I -m venv .venv`. Restore dependencies from reviewed packages using the project's instructions and test the result. Treat this rebuild and any reactivated settings as new destination changes. Preserve them independently before attempting rollback.

### Other migration plans

For a specific optional capability, use the exact source and group from `availability` as shown in [Optional tools](OPTIONAL.md). For installing the program itself see [Install and recover](INSTALL.md).


- **Git projects.** The top-level `repository`, `target` and `worktrees` map the source and the external linked worktrees to new destinations. Use `review`, then `files`, `check-files` and, if needed, `rollback-files` with the original approval hash. Keep the source unchanged. The example in [the consumer tests](tests/test_portable_consumer.py) reads the target Git revision, an edited file and an untracked file.
- **Skills.** The bundle commands use a selected Git revision and an archive hash. A project that receives skills needs a regular `.megahub-owner` file containing the plan owner. Use [the word-counter example](tests/move_skill.py) as a complete plan template. Never run unknown imported code.
- **Sessions.** Use `sessionIndex` with `closed` true, `operation` set to `list`, a detached `root` with the owner marker and `sources` entries containing `format`, `sessionId`, `path` and `sha256`. Add `presentation` set to `html` for a script-free summary. Encrypted `exchange` uses a separate 32-byte key file, store, package journal and restore journal. Preserve the key separately. The test restores a Codex export and attachment with the source offline, compares bytes and reverses the import. Never put keys in a plan or repository.
- **Recovery.** Review the scope before using snapshot, drill, resource, backup or image checks. Keep the old copy, its receipts, key and required sidecars. Do not retry with a different plan in a used journal. If the target has changed, preserve it and create a new destination. Diagnosis never licenses an account, service or permission change.

### External recovery programs

A path and digest in `repair.executables` can select a program outside the built-in set. Inspect `executableBindings` from `repair-review` and compare the program's path, origin and SHA-256 with independently trusted evidence. A plan author can supply both a program and a matching hash. If trust is unresolved, stop. For a reviewed exception, supply `--trust-executables DIGEST` to `repair-stage` using the separate `trustExecutables` value from the review, alongside `--confirm PLAN`. A changed binary or binding needs fresh review.

## Journal privacy and database recovery

Use a separate journal owned by your account. Store keys separately from the package in a private directory. On Windows check effective permissions and inherited ACL entries for the file and parent directory. On Linux use mode `0600` for keys and `0700` for private directories. On POSIX systems give it mode 0700 before writing. If a mounted drive cannot enforce those permissions, create the journal in your private Linux home. You can still review a plan without committing changes.

For an optional Windows database drill, use a separately installed matching PostgreSQL 17.12 tool set and point MEGAHUB_POSTGRES to its local bin directory. The review checks the executable hashes. Create an empty journal first and use a plan like this with your own absolute path.

```json
{"schema":1,"owner":"lab","journal":"D:/lab/private-journal","postgres":{"synthetic":true,"rows":[{"key":"sample","value":41},{"key":"delta","value":-3}]}}
```

Run `python -I -B scripts/migrate.py postgres-review plan.json`. To authorize the drill, run `python -I -B scripts/migrate.py postgres-drill plan.json --confirm PLAN_HASH` with the returned plan hash. The drill briefly starts two separate local clusters in sequence, exports a custom archive and verifies the restored sum of 38, foreign keys and transaction rollback. It accepts no SQL, external archive or server address. The journal retains the dump and its verification. PostgreSQL executables are not included.

### Check an index or select a Cursor branch

For a detached Claude v1 project index add `claudeIndex` with `path` and `sha256` under `sessionIndex`. The separate `index` field identifies a Codex JSONL index. Review stale paths, duplicate entries and missing sessions before rebuilding. For a closed Cursor selection, `transcriptArchive.cursorLeaf` selects the last bubble of the branch to project. Bind the workspace with `cursorWorkspaceSha256`, the SHA-256 of the canonical workspace identifier. The archive retains the selected session including other branches. A successful copy cannot confirm that a client will display the history or accept the next turn.

## Restore large closed transcripts

Use a private source directory (`transcriptArchive.root`, mode `0700` on Linux) with a regular `.megahub-owner` file containing your chosen owner name. Create a separate empty private journal. Use absolute local paths and replace the digest with the SHA-256 of your closed export.

```json
{"schema":1,"owner":"operator","journal":"/work/journal","transcriptArchive":{"root":"/work/closed","closed":true,"file":"conversation.jsonl","source":"codex","target":"stream","sha256":"REPLACE_WITH_64_LOWERCASE_HEX_DIGITS"}}
```

Run `python -I -B scripts/migrate.py transcript-archive-review plan.json` and inspect the result. For an approved transfer run `python -I -B scripts/migrate.py transcript-archive-stage plan.json --confirm PLAN_HASH`. Keep the original plan, journal and segments together. Repeating the approved command can reconstruct a missing `transcript/source.jsonl` from the intact segments. A changed input is refused. The archive accepts one Codex or Claude JSONL session up to 256 MiB, 100,000 records and 32 MiB per line. It preserves the original byte stream. With `target` set to `stream` alone, this is a byte archive. For a segmented conversion set `target` to the other client (`claude` or `codex`), or add `convertTo` to the stream request. Review `archiveOnly` for entries retained only in the source. Inspect `transcript/target.jsonl` after staging. Keep the approved journal to resume an interrupted write. Changed checkpoints are rejected. The same size limits apply to the converted file. Historical commands remain inert and no client starts.

## Optional tools and advanced routes

| Task | Components and boundary |
| --- | --- |
| Search, inspect, compare | Start with `session-index`, `workspace-review`, `skill-compare` or `backup-inspect` on authorized copies. An index is independent of a provider account. |
| Projects and recovery | Git is required for worktrees. Native backup tools and PostgreSQL utilities are separate installations. Use `MEGAHUB_BACKUP` and `MEGAHUB_POSTGRES` to select the relevant tool directories before starting Python. |
| Optional source readers | Under an approved `originalRoot` put self-contained, pinned Git clones in folders named `owner--repository`. Use the exact revision in `original-matrix`. Select repositories explicitly with `originalRepositories` for `original-check`. Indirect object stores and changed source trees are refused. Keep originals outside active profiles. |
| Optional runtimes | `MEGAHUB_RUNTIME` selects the local runtime tree. The session-migrate reader expects `session-migrate`, repair uses `recovery28`, configuration uses `config28`, transcript readers use `transcript28`. Install only approved versions. A version label alone does not establish a matching tree. |
| Optional codecs | For optional offline MCP ranking, opt in with `mcpTxcript` on a search and use a pinned Node executable on PATH and the pinned txcript runtime. Only visible dialogue is ranked. For `continuity-review` and `convert` set `MEGAHUB_NODE` to an approved Node.js executable and `MEGAHUB_NODE_SHA256` to its independently verified lowercase hash. Check `scripts/providers.py` for the exact `node_modules/txcript` and `pass-the-thread` file bindings. Use offline plans, a separate private store and a dedicated key. Selected readers additionally pin the exact Node build. |
| Windows archive reader | Set `MEGAHUB_DEPENDENCIES` to a directory containing only the approved `hub-transcript-320.exe`. The matching reader handles tool recovery and image projection. No executable is shipped. |

### Offline renderer selection

Use `transcript-review` before `transcript-convert` with a `continuity` plan. Provide `offline` and `approved` set to true, a detached `root`, existing `cwd`, separate `store`, protected `keyFile`, `project`, `partition` and `sessions`. Each selected session uses separate UUIDs for `logical` and `id`, a relative `path`, `sha256`, `historyOnly` set to true, and false values for `deleted` and `archived`. From `codex` to `claude_code` the `renderer` can be `threadpass`, `teleporter` or `session-bridge`. The reverse direction uses `teleporter`. Use the literal keys `from` and `to`. Each transfer verifies the corresponding original code and the independent source and target readers listed in `scripts/transcript_tools.py`. A separate `teleportDryRun` flag on a single Codex export invokes only the pinned local agentswap preview in a disposable home. Its original workspace must match `cwd`.

Use `original-matrix` on a plan with a private empty journal, owner and schema 1 to obtain public source pins. Add an explicit `originalRuntimeRoot` set to the configured runtime and a list of `originalRepositories` to verify selected installed trees. Mixed operating systems, privately built binaries and pinned transitive trees may require an exact installation unavailable on another machine. Leave an unavailable option disabled. Do not copy a live profile to satisfy a prerequisite.

### Selected Cursor data

**Conditional integration.** The external reader executes third-party code. Keep this route on hold until you have reviewed and approved the exact checkout, execution environment and [terms for your use](THIRD_PARTY.md#user-supplied-agent-migrator-and-generated-files). A matching revision alone grants no permission. Use synthetic data for initial testing.

Use `transcriptArchive` with `source` set to `cursor`, `target` set to `cursor-selected`, a closed copy of the SQLite database, `sessionId`, `root`, `file`, `sha256`, `closed` set to true and `originalRoot` containing the pinned agent-migrator repository. Bind selected `cursorAssets` explicitly. The source copy stays unchanged. Use `transcript-archive-review` and `transcript-archive-stage`. For an executable example see `tests/test_portable_cursor.py`. Its optional test input is selected with `HUB_TRANSCRIPT_ORIGINALS`.

For an isolated restore, copy the approved selections and optional asset files into an owned input directory. Use a new journal. Provide `cursorRestore` with `root`, `originalRoot`, `closed` set to true, a simple project name in `project`, and one to eight `sessions` with `sessionId`, `file`, `sha256` and optional `assets` containing `file` and `sha256`. Bind the digest from `cursor-restore-review`, review the updated plan and use `cursor-restore-stage` with its confirmation hash. The reader reopens the project databases. Interactive continuation in the Cursor application is unverified. Historical tool calls are never replayed.

For Codex, Claude, Gemini and IR, `native-archive` retains source bytes with format-specific checks. This target does not import a session into another client.

### Optional offline reader build

`scripts/build_reader.py` is an optional build recipe. Obtain the exact transession and agentswap revisions listed in the script and the locked crates separately. Use the reviewed Rust 1.98.1 Windows GNU toolchain and matching MinGW tools. Set `MEGAHUB_RUST_BIN`, `MEGAHUB_MINGW_BIN` and `MEGAHUB_CARGO_REGISTRY` to the verified local tool and registry directories. Run `python -I -B scripts/build_reader.py ORIGINAL_ROOT NEW_OUTPUT_DIRECTORY/hub-transcript-320.exe` using absolute paths and an existing empty destination directory. The frozen build has no network fallback. A different toolchain layout may fail the output digest. Keep the protection in place and use the built-in archival route if the required build is unavailable. The base installation needs neither Rust nor this build.

## Troubleshooting

| Symptom | Safe next step |
| --- | --- |
| Release check fails, or the version differs | Stop. Check the original ZIP against a trusted digest and extract a fresh copy. Do not edit the manifest. |
| `indirect or missing path` | Check for missing directories, unsupported links or junctions, invalid access rights or ambiguous paths. Use a trusted local parent. Keep temporary data outside the program and profiles. |
| Git setting blocks an operation | Read the operation, redacted key and reason. Inspect the setting privately and keep the original configuration. Resolve the specific conflict on a separate authorized copy and preview again. Never publish configuration values. |
| Missing field, wrong type or conflicting plan options | Check the named field against the example for your operation. Use absolute paths and a JSON object for `worktrees`. Review the corrected plan afresh before confirming. |
| Journal rejected or an operation appears busy | Check directory ownership, permissions and whether another writer is active. Wait for that writer to finish. Keep locks, receipts and partial files intact. |
| Confirmation or checkpoint mismatch | Compare the plan and source against the approved copies. Do not reuse the journal for a different request. Preserve both versions if the destination has local edits. |
| Optional reader missing or incompatible | Check `availability`, the required revision and the dependency guide. Use the source archive route if it meets your needs. Never substitute an unchecked executable. |
| A session appears incomplete | Confirm that the writer was closed, sidecars and attachments were included, and session IDs match. Check `archiveOnly` and retain the original export. |

For a long-running Git transfer, `MEGAHUB_GIT_TIMEOUT` sets a whole-second timeout for transfer Git subprocesses (1 to 2147483, default `1800`). Set it in the current terminal before starting a large operation. If interrupted, preserve the journal, check for active writers and inspect the last completed step before retrying. Never remove a lock while another operation may still own it.

## Verification and licensing

Run `python -I -B -m unittest discover -s tests` for the packaged suite. Git and the optional encryption library are needed for the corresponding exercises. Some tests require specific original sources. A skipped check leaves that route unverified. Run the word counter separately. To check a local repack, start at the verified package root and choose an unused **absolute** ZIP path in an existing private directory outside the program and client profiles. Replace the sample path with your own. The tool rejects paths containing `..`.

Windows PowerShell

```powershell
py -3.12 -I -B scripts/package_release.py "D:\Work\repacked.zip"
```

Linux

```sh
python3.12 -I -B scripts/package_release.py /work/repacked.zip
```

The tool checks the packaged files and reads the ZIP back. Exact ZIP reproduction also depends on the Python and zlib builds.

MegaHub is available under the [MIT license](LICENSE). The adapted identity reader is covered by the [included MIT notice](LICENSE-xlogix). See [third-party components](THIRD_PARTY.md) for attribution and external dependencies. References to upstream tools do not grant rights to redistribute them.

## Deutsch

[Eigenes Projekt kopieren](README.de.md#dein-eigenes-git-projekt-kopieren) · [Installation](INSTALL.de.md) · [Clients](CLIENT_MATRIX.md#deutsch) · [Zusatzprogramme](OPTIONAL.md#deutsch)

### Vorbereiten und prüfen

1. Sichere den Ausgangsstand unabhängig und beende schreibende Anwendungen. Prüfe Hauptrepository, `git worktree list --porcelain`, Submodule und lokale Git-LFS-Objekte. Eine Zeigerdatei enthält die Nutzdaten nicht. Kläre fehlende oder verwaiste Arbeitsbäume, bevor du fortfährst. Ordne jeden externen verknüpften Worktree über `--worktree VON NACH` zu. Registrierte verschachtelte Worktrees bleiben am relativen Pfad und werden einmal erfasst.
2. Wähle unter `~/.codex/worktrees`, `~/.claude/worktrees` oder `~/.gemini/antigravity/scratch` nur einen tatsächlich vorhandenen und freigegebenen Git-Arbeitsbaum als Lesequelle. Ziel und Journal gehören außerhalb der Profile. Gewöhnliche Hardlinks benötigen am Ziel Platz für unabhängige Dateien.
3. Verwende private Ordner. Das gilt auch für `transcriptArchive.root` und das leere Journal, unter Linux jeweils mit `0700`. Verwahre Schlüssel getrennt vom Paket, unter Linux mit `0600`. Prüfe unter Windows auch die vererbten Zugriffsrechte der Datei und des Elternordners.
4. Nutze den [Schnellstart](README.de.md#dein-eigenes-git-projekt-kopieren). Jeder `project`-Schritt hat eine eigene Vorschau und einen eigenen Wert für `--confirm`. Für lange Git-Aufrufe kannst du `MEGAHUB_GIT_TIMEOUT` in der aktuellen Konsole auf eine ganze Sekundenzahl zwischen 1 und 2147483 setzen. Vorgabe sind 1800 Sekunden.

### Identität, Remotes und Hooks

Prüfe in `inventory.gitConfig` die Listen `activeKeys` und `inactiveKeys` sowie `credentialsDetected`, `warnings` und `recovery`. Sicherungen können Klartext-Zugangsdaten enthalten. Halte auch Kopien ohne Warnung privat. Kontrolliere die globalen und systemweiten Git-Einstellungen des Zielkontos, bevor du Git verwendest.

- Vergleiche vor dem ersten Commit `user.name`, `user.email` und die Branch-Einstellungen. Fehlt die Projektidentität, kann Git die des Zielkontos benutzen.
- Prüfe in einem privaten Terminal mit `git remote` die Namen. Vergleiche zu jedem Namen `git remote get-url --all origin` und `git remote get-url --push --all origin`. Passe `origin` an. Die Ausgabe kann Geheimnisse enthalten. Prüfe auch die Submodulziele.
- Geeignet sind geprüfte HTTPS- und SSH-Adressen, absolute lokale Pfade und lokale `file:///`-Adressen. Relative Pfade können nach einem Umzug ein anderes Ziel bezeichnen. Eine gesperrte Push-Adresse kann das gesamte Remote deaktivieren. So verhindert MegaHub einen versehentlichen Push an das Abrufziel.
- Ergänze nach Prüfung fehlende Remotes mit `git remote add`, korrigiere vorhandene mit `git remote set-url` und setze bei Bedarf die gesonderte Push-Adresse mit `git remote set-url --push`. Prüfe beide Richtungen erneut. Die Kopie testet keine Netzverbindung. Hole für Netzwerkzugriffe eine gesonderte Freigabe ein.
- Die Sicherungen neben `config` und `config.worktree` tragen die Endung `.megahub-inactive`. Lokale Hooks stehen in `hooks.megahub-inactive`. Weitere Generationen erhalten bei Bedarf Nummern. Übernimm einzelne geprüfte Einstellungen. Prüfe Husky, Includes, Filter, URL-Umschreibungen und Hilfsprogramme separat, bevor du sie aktivierst.

### Abhängigkeiten und erneute Umzüge

Das [JSON-Beispiel](#git-settings-and-python-environments) zeigt `venvPolicy`. Verwende `"regenerate"` nur bei vollständig ersetzbaren Umgebungen. Prüfe alle Einträge unter `venvRegeneration`, auch bei anderen Ordnernamen als `.venv`. Zusätzlich kannst du im Plan `"excludeRegenerable":["node_modules"]` für erkannte, unversionierte Abhängigkeiten anfordern. Beim Kurzbefehl `project` ergänze dazu `--venv-policy regenerate --exclude-regenerable node_modules`. Wiederhole `--exclude-regenerable` bei Bedarf und behalte die Optionen für die Prüfung und Rücknahme bei. Verwende eindeutige relative Pfade im Hauptarbeitsbaum mit `/` als Trenner. Prüfe bei `node_modules` die Paketmanager-Markierung, etwa `.modules.yaml` oder `.package-lock.json`. Auch `__pycache__` mit reinem Bytecode kommt infrage. Kontrolliere vor der Bestätigung alle Auslassungen auf eigene Änderungen. Stelle Abhängigkeiten erst nach erfolgreicher Prüfung aus vertrauenswürdigen Quellen wieder her.

Für B → C nach der Weiterarbeit an B wählst du B als Quelle, neue Ziele für alle aktiven Worktrees und ein neues Journal. Behalte das Journal von A → B bei A. Auch für die Rückkehr zu A zuerst eine freie Stelle wählen und beide Stände vergleichen. Eine Rücknahme führt Änderungen nicht zusammen.

Bei einem Abbruch das Journal und Teilkopien sichern, aktive Schreiber prüfen und keine Sperrdatei entfernen. Wenn `verify` abweicht, sichere den gesamten Zielstand samt Git-Daten und Worktrees getrennt. Prüfe auch geänderte Ordnerrechte. Nutze `project rollback` nur mit eigener Vorschau und unverändertem Ziel. Verzichte auf Bereinigungs- oder Reset-Befehle, um eine Prüfung zu erzwingen.

### Externe Programme

Prüfe bei `repair-review` für jedes eigene Programm in `repair.executables` den Pfad, die Herkunft und die SHA-256-Prüfsumme unter `executableBindings` unabhängig vom Plan. Ein passender Hash allein reicht nicht. Bestätige eine geprüfte Ausnahme bei `repair-stage` zusätzlich zu `--confirm PLAN` mit `--trust-executables DIGEST` aus dem separaten Feld `trustExecutables`. Ohne geklärtes Vertrauen abbrechen.

### Windows path limits

MegaHub checks Windows short names against the same directory and uses a shorter alias for Git metadata when available. External Git operations such as creating a worktree or fetching loose objects can still reach a tool-specific path limit. Use a shorter project root and check the repository's local `core.longpaths` setting before retrying. Never move a registered worktree by hand.

Bei sehr tiefen Verzeichnissen können Git-Befehle schon beim Anlegen eines Worktrees oder beim Abruf scheitern. Prüfe `core.longpaths` im betroffenen Repository und verwende bei Bedarf eine kürzere Projektwurzel. Verschiebe registrierte Worktrees nur mit Git.
