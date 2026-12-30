# Changelog

[Deutsch](#deutsch) · [Release notes](RELEASE_NOTES.md)

## 3.4.0-rc.6 · Release candidate

- For RC5 copies, run verify and rollback with RC5. Keep that version and its original journal.

- Repeat a project move after further development. Keep earlier inactive Git configuration and hook backups, including RC5 copies, separate from new generations.
- Review active and inactive Git keys, credential warnings and the effects on identity and remote access before copying.
- Copy ordinary hardlinked project files independently, map linked worktrees and review generated-directory exclusions. Check directory modes during verification and recovery.
- Review external recovery executables separately. Keep journal, key and configuration access private.
- Expand the [project walkthrough](GUIDE.md#move-and-verify) and [installation recovery instructions](INSTALL.md#retained-files). Add a synthetic bug report form and CI checks for Windows and Linux with Python 3.12 and 3.13.

## 3.4.0-rc.5 · Release candidate

- Preserve unfamiliar Git settings for recovery while keeping hooks, including Husky, inactive in a new copy.
- Explain configuration conflicts and invalid migration plans before transfer.
- Allow an explicit plan to omit regenerable local Python environments for a separate rebuild.
- Update the bilingual installation instructions and the [project copy checklist](GUIDE.md#git-settings-and-python-environments).

## 3.4.0-rc.4 · Release candidate

- Preserve Git checkout settings and compare local LFS content against its recorded size and digest offline.
- Keep copied Git hooks inactive and reject unsupported executable configuration before creating a copy.
- Support internal relative symbolic links in POSIX projects. Reject external, broken and cyclic links.
- Verify rollback after Git refreshes index timestamps while protecting changed files, branches, stashes and staged work.
- Separate technical actions from catalogue mappings and identify tests included with this distribution.
- Provide bilingual setup instructions, a recorded RC3 demonstration and a release checksum.

## 3.4.0-rc.3 · Release candidate

- Licensed the original MegaHub code under [MIT](LICENSE). The [separate attribution](LICENSE-xlogix) stays with the adapted identity code.
- Added a German introduction and installation guide, a client matrix, a recorded terminal example and contributor and security guidance.
- Hardened recovery after a paused rollback. A change to a remaining worktree stops the next move. A second migration now recognizes verified Git packs created during recovery.
- Tightened installation checks for ambiguous paths and changes after confirmation. Retain the old program and its journal when testing an update.
- Made distribution bytes independent of the platform compression library. Build from the verified checkout and compare the complete ZIP digest.

See the [pre-release notes](RELEASE_NOTES.md) for what to verify before switching workspaces.

## 3.4.0-rc.2 · Previous candidate

- Added separate Windows and Linux first-run instructions and a compatibility matrix for projects, skills, transcript formats and selected database records.
- Added reproducible examples for checking a transferred Git revision alongside local edits, recovering transcript bytes and restoring an encrypted conversation with an attachment.
- Documented when a review can lead to a write, how to preserve evidence after an interruption, and when rollback must stop to protect local edits.
- Separated [installation and maintenance](INSTALL.md) from [optional tools and original sources](OPTIONAL.md). Check the required versions and local availability for each operation.

- Fixed skill import on Linux with umask 0022. Git copying creates private files before writing and checks LFS pointers in older stashes.
- Added the `project` command with separate previews for copying, verification and rollback, and targeted dependency checks with `availability`.
- Added offline Cursor branch selection, Claude index checks, structured tool-result and document round trips, and recovery of interrupted vault moves.
- Added exclusive directory handovers and validation for the supported container image attestation format. Structural checks do not establish signer trust.

### Upgrading from 3.4.0-rc.1

Keep the previous program, its installation journal and the original plans. Verify the new package in a separate directory. Run the [installation exercise](INSTALL.md) before selecting an update. Use the documented update path and a new journal. A prior confirmation does not approve the new installation. Preserve any modified installation for manual comparison.

The earlier Linux skill exercise could fail with the default `0022` umask. Repeat it with the normal umask. Do not weaken the journal privacy check. If it fails, keep the error and platform details private and stop before using real projects.

This candidate makes no claim of signed-in session continuation, universal platform support or public release approval. See [third-party notices](THIRD_PARTY.md) for distribution limits.

## 3.4.0-rc.1 · Previous candidate

The standalone package provided an inventory check, local capability reports, project and skill transfers, closed transcript archives and isolated recovery exercises. Its function inventory describes available routes and prerequisites. A route listing alone does not demonstrate a completed migration.

## Deutsch

### 3.4.0-rc.6 · Vorabversion

- Erneuter Umzug nach der Weiterarbeit an einer Kopie. Frühere gesicherte Git-Einstellungen und Hooks bleiben getrennt erhalten, auch aus RC5.
- Vorschau mit aktiven und inaktiven Git-Schlüsseln sowie Hinweisen auf Zugangsdaten, Identität und Remotes.
- Eigenständige Kopien gewöhnlicher Hardlinks, Zuordnung verknüpfter Worktrees und Prüfung von Ausnahmen für neu erzeugbare Verzeichnisse. Die Prüfung und Rücknahme berücksichtigen Verzeichnisrechte.
- Gesonderte Bestätigung externer Wiederherstellungsprogramme und Schutz privater Journale, Schlüssel und Konfigurationen.
- [Praxisanleitung](GUIDE.md#deutsch), [Ordner nach der Deinstallation](INSTALL.de.md#zurückbehaltene-ordner), Fehlervorlage mit Testdaten und CI-Prüfungen für Windows und Linux mit Python 3.12 und 3.13.

Die vorherigen Versionen sind im englischen Verlauf dokumentiert.
