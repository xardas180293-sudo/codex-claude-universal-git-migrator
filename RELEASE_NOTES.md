# Universal Migration MegaHub 3.4.0-rc.6

**Release candidate · Windows and Linux x64 · CPython 3.12 or 3.13 with SQLite**

[Install](INSTALL.md) · [Copy your project](README.md#copy-your-own-git-project) · [Changes](CHANGELOG.md) · [Deutsch](#deutsch)

## Keep working after a move

Copy a Git workspace with local branches, stashes, staged changes and untracked files. Check the result before opening your development tools. When you need another move, point MegaHub at the current copy, choose an unused destination and start a fresh private journal. Previous inactive configuration and hook backups stay separate. The original workspace remains available.

- Inspect the preview for inactive keys and credential warnings. Check the destination identity, fetch URL and push URL privately. A rejected address may leave a remote inactive. No network test runs during migration.
- Plan room for independent copies of hardlinked files. Map external linked worktrees and review nested ones. Check submodules, local LFS objects, directory permissions and any [regenerable environments](GUIDE.md#git-settings-and-python-environments).
- Verify before making changes. Save later edits independently before rollback. Retain the source and journal, including after an interruption. A rollback cannot combine diverging work.

## Get and verify this build

Use the [release listing](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases) with the appropriate access. Select `MegaHub-3.4.0-rc.6.zip` and `MegaHub-3.4.0-rc.6.zip.sha256` from the same release. If either is missing, stop. Check the entire SHA-256 against a trusted value. Extract into a fresh private folder. GitHub's automatic source archives have different contents. Run `portable` and the [temporary transfer exercise](INSTALL.md#3-check-the-program-and-try-a-transfer). Keep earlier candidates and their journals. For managed installations follow the [update instructions](INSTALL.md#5-update-or-repair).

Check [CI runs](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/actions/workflows/ci.yml) against the exact release commit. The workflow targets Ubuntu 24.04 and Windows Server 2022 on x64. Inspect skipped tests. Passing file checks cannot establish live client continuation, a second-machine recovery or compatibility with every filesystem. See the [client matrix](CLIENT_MATRIX.md). Optional third-party programs require separate approval.

[MIT license](LICENSE) · [Third-party notices](THIRD_PARTY.md) · [Report a bug](CONTRIBUTING.md) · [Security](SECURITY.md)

## Deutsch

**Vorabversion · Windows und Linux x64 · CPython 3.12 oder 3.13 mit SQLite**

Wähle mit den erforderlichen Zugriffsrechten im [Release-Verzeichnis](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases) das Paket `MegaHub-3.4.0-rc.6.zip` und die zugehörige Datei `MegaHub-3.4.0-rc.6.zip.sha256`. Fehlt eine Datei, brich ab. Prüfe die vollständige SHA-256-Prüfsumme gegen eine vertrauenswürdige Angabe. Entpacke die Ausgabe separat und folge der [Installationsanleitung](INSTALL.de.md). Behalte bei einem Update die bisherige Version samt Journal.

- [Kopiere dein Git-Projekt](README.de.md#dein-eigenes-git-projekt-kopieren) mit lokalen Änderungen, Branches und Stashes. Plane Platz für eigenständige Kopien von Hardlinks ein. Prüfe Worktrees, Submodule, lokale LFS-Objekte, Ordnerrechte und Ausnahmen für neu erzeugbare Umgebungen.
- Prüfe inaktive Schlüssel und Hinweise auf Zugangsdaten. Vergleiche Identität, Abruf- und Push-Adresse privat. Ein gesperrtes Ziel kann das ganze Remote deaktivieren. Die Migration prüft keine Netzverbindung.
- Prüfe die Kopie vor der Weiterarbeit. Verwende sie beim [nächsten Umzug](GUIDE.md#deutsch) als Quelle mit einem neuen Ziel und Journal. Ältere Sicherungen bleiben getrennt. Sichere spätere Änderungen vor der Rücknahme unabhängig.

Vergleiche die [CI-Läufe](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/actions/workflows/ci.yml) mit dem genauen Release-Commit und prüfe ausgelassene Tests. Eine Dateiprüfung belegt keine aktive Client-Sitzung und keine Wiederherstellung auf einem zweiten Rechner. Beachte die [Clientmatrix](CLIENT_MATRIX.md#deutsch) und kläre externe Komponenten gesondert.

[Änderungen](CHANGELOG.md#deutsch) · [Fehler melden](CONTRIBUTING.md#deutsch) · [Sicherheit](SECURITY.md#deutsch)
