# Contributing to Universal Migration MegaHub

[Deutsch](#deutsch) · [CI runs](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/actions/workflows/ci.yml)

A useful migration report explains what changed, what survived the move and how to verify the result. A small, synthetic example is often enough.

## Report a problem

Use [GitHub Issues](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/issues) for ordinary bugs and feature requests. For suspected exposure of data, unsafe writes or failures of access controls, follow [Security reporting](SECURITY.md) first.

Include the MegaHub version or commit, operating system, Python and Git versions, the operation and the expected and observed behavior. For a transfer, name both client formats and say whether you checked the exported bytes, reopened the result or resumed a conversation. These checks answer different questions.

Use invented files, names and messages. Omit real sessions, credentials, personal paths, database files, screenshots of live profiles and unfiltered logs.

## Work on a change

1. Start from a clean checkout in a disposable directory. Keep test data outside your real projects and client profiles.
2. Reproduce the problem with a minimal test under `tests/`. Include a successful case and a refusal or recovery case. For a write operation, check what happens if the destination has changed since review.
3. Make a focused change and update the affected instructions. Document optional dependencies, versions and limitations. Keep third-party source, binaries and private fixtures out of the patch unless the maintainers have reviewed their provenance and terms.
4. Open a pull request with the reproduction, changed behavior, commands run, platforms checked and remaining gaps. Explain how a user can recover if the operation stops halfway.

## Run the checks

Use 64-bit Python 3.12 or 3.13 with SQLite and Git. Run commands from the standalone source root. On systems where Python 3.12 is named `python3`, substitute that executable.

For a focused test while editing, replace the filename with the relevant test module.

```sh
python -I -S -B -m unittest discover -v -s tests -p test_stream_codec.py
```

For a clean, fully assembled release candidate, provide Git LFS and the approved `cryptography` dependency as well. Run the distribution check on Windows and Linux x86-64.

```sh
python -I -S -B tests/test_portable_ci.py --release-ci
```

The distribution check rebuilds and extracts the ZIP, verifies its contents and exercises the extracted copy. A local edit can invalidate the file hashes in `RELEASE.json`. Report this separately from test failures. Do not remove integrity checks or substitute arbitrary hashes to make a run pass. Record skipped optional checks explicitly.

For a normal pull request, leave `RELEASE.json` unchanged. Report the affected files and focused test results. A maintainer refreshes the release manifest from the reviewed inventory before the final distribution checks. The [CI workflow](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/actions/workflows/ci.yml) runs for pull requests, pushes to `main` and manual requests. Inspect the run for your exact revision.

## Rights

Submit work you have permission to contribute under the project's [MIT License](LICENSE). Preserve existing attribution and consult the [third-party notices](THIRD_PARTY.md) before proposing a new dependency.

## Deutsch

Melde gewöhnliche Fehler über [Issues](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/issues). Bei Datenverlust, unzulässigen Zugriffen oder offengelegten Informationen folge zuerst den [Sicherheitshinweisen](SECURITY.md#deutsch). Gib Version, Betriebssystem, Python, Git, betroffenen Schritt sowie erwartetes und tatsächliches Ergebnis an. Verwende ausschließlich erfundene Daten. Lasse echte Pfade, Profile, Protokolle und Zugangsdaten weg.

Arbeite in einer getrennten Testkopie. Ergänze einen erfolgreichen Fall und eine Gegenprobe unter `tests/`. Prüfe bei Schreibzugriffen auch geänderte Ziele und den Rückweg. Nutze die [Testbefehle](#run-the-checks) mit Python 3.12 oder 3.13 x64, SQLite und Git. Für die vollständige Paketprüfung sind außerdem Git LFS und die geprüfte `cryptography`-Abhängigkeit erforderlich.

Beschreibe im Pull Request die Änderung, ausgeführte Befehle, Plattformen, offene Prüfungen und Wiederherstellung. Lass `RELEASE.json` bei gewöhnlichen Beiträgen unverändert. Die Release-Verantwortlichen erneuern das Manifest vor der Paketabnahme. Reiche nur Beiträge ein, für die du die nötigen Rechte unter der [MIT-Lizenz](LICENSE) hast. Erhalte bestehende Namensnennungen und prüfe die [Drittanbieterhinweise](THIRD_PARTY.md).
