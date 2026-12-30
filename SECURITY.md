# Security reporting

[Deutsch](#deutsch) · [Ordinary bugs](CONTRIBUTING.md)

## Send sensitive details privately

Report unexpected access to another workspace, disclosure of a session, writes outside the chosen destination, or a restore that overwrites newer work. Include the affected release candidate or commit. No response time or maintenance schedule for earlier builds is guaranteed.

1. Open the [Security page](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/security). If you see **Report a vulnerability**, use that private form. [GitHub's reporting instructions](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability) explain who can see your report.
2. If the form is missing, use [Issues](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/issues) only to request a confidential channel. For example, “How can I contact the maintainer privately?” If Issues is unavailable, keep the report offline until you have a verified confidential route. Confirm the recipient before sharing any details.

GitHub offers private vulnerability reporting for public repositories that have enabled it. Publishing this file does not activate the form. The release maintainer should enable the feature immediately after the repository becomes public and verify that an external reporter can see the button.

Keep sensitive details out of issues, pull requests, public forks and CI output. Never send live credentials, recovery keys, real conversations, full journals, profile databases or archives, even in a private report.

## What helps reproduce a problem

- MegaHub version or commit, operating system, Python version and relevant client versions.
- The operation and stage where the problem appeared, such as planning, copying, verification, installation or rollback.
- Expected boundaries and observed impact. State whether the operation read, wrote, replaced or exposed any data.
- Minimal steps using invented content in a temporary directory. Replace account names, session identifiers and local paths with placeholders. Include a short, redacted error only when necessary.

## If an operation looks unsafe

Stop further writes. Keep the original, the affected destination and the operation journal separate and access-controlled. Preserve the last known good backup. If credentials may have been disclosed, revoke or rotate them through the issuing service. Avoid another install, sync or rollback over changed data until you have checked what would be replaced.

Before retrying, compare the SHA-256 digest of the ZIP with the checksum for the same version on the [official Releases page](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases). This detects a mismatch with that file. Someone able to replace both files could change both values. If you suspect compromise, use a previously verified digest or independent trusted source. The bundled manifest checks file consistency and does not authenticate the publisher. Reproduce the behavior on a disposable copy and review the [installation and recovery instructions](INSTALL.md) before touching the original.

## Deutsch

Bei unerwarteten Zugriffen, offengelegten Sitzungen, Schreibvorgängen außerhalb des Ziels oder überschriebenen Änderungen stoppe weitere Schreibvorgänge. Sichere Quelle, Ziel und Journal getrennt mit privaten Zugriffsrechten. Lasse möglicherweise offengelegte Zugangsdaten beim jeweiligen Anbieter sperren oder austauschen.

1. Nutze auf der [Sicherheitsseite](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/security) die private Funktion **Report a vulnerability**, falls sie verfügbar ist. Ohne diese Funktion frage über [Issues](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/issues) ausschließlich nach einem vertraulichen Kontaktweg. Halte den Befund offline, bis du den Empfänger und den privaten Kanal geprüft hast. Es gibt keine zugesicherte Antwortfrist.
2. Nenne Version oder Commit, Plattform, betroffenen Schritt und Auswirkung. Zeige das Verhalten mit künstlichen Dateien und erfundenen Nachrichten. Ersetze Kontonamen, Pfade und Sitzungskennungen. Kopiere auch in private Meldungen keine echten Zugangsdaten, Schlüssel, Journale, Profile, Datenbanken, Archive oder Gesprächsverläufe.
3. Bewahre den letzten geprüften Sicherungsstand auf. Vergleiche das ZIP mit einer unabhängig bestätigten SHA-256-Prüfsumme. Wiederhole die Prüfung an einer entbehrlichen Testkopie. Lies vor einem neuen Versuch die [Wiederherstellungsanleitung](INSTALL.de.md).
