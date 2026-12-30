# Check an optional component

[Deutsch](#deutsch) · [Installation](INSTALL.md) · [Third-party terms](THIRD_PARTY.md)

Start in the unpacked release with Python 3.12 or 3.13. For a Git source check, also use a trusted Git executable. These queries read local data. They do not download packages, execute project code, edit profiles or start a migration.

```text
python -I -B scripts/migrate.py availability
python -I -B scripts/migrate.py availability restic/restic init
python -I -B scripts/migrate.py availability kopia/kopia filesystem-create
python -I -B scripts/migrate.py availability runkids/skillshare project-init
```

The first command lists routes. Several use cases can share the same technical action. Check the selected action and its prerequisites separately. Copy the exact `source` and `group` for the one you need. A source name identifies the project behind the use case. Read `route.action` and `route.scope` to see which part MegaHub handles.

## Read the result

- **Route.** `standalone` uses the shipped implementation. `optional` requires extra components. For `partial`, read the limit before choosing the operation. Leave `blocked` and `excluded` routes closed.
- **Host.** Check `host.support` separately. An unconfirmed host needs a local trial. Stop on `unsupported`. A program found on PATH can still require review.
- **Evidence.** For `needs-review`, inspect each component and the original source. `components-verified` covers the checked dependencies only. `no-optional-components` means the query reported no extra component checks. Neither result authorizes a write.

## Conditional Cursor test

**Hold pending review.** This external reader executes code in the local process. Do not supply it until the exact license, use, source and execution environment are independently cleared. Start with disposable synthetic data only. Ordinary project copies do not require this component.

Use an approved offline Git copy of [agent-migrator](https://github.com/builderpepc/agent-migrator/tree/b7ff78e607fcc66a4c4da2c404c1f617f673e649) under a parent directory as `builderpepc--agent-migrator`. Keep this CC BY-SA 4.0 project external. Replace the last argument below with the absolute path of the **parent**. For the other original checkouts use the same `owner--project` naming convention.

```text
python -I -B scripts/migrate.py availability builderpepc/agent-migrator transcript-conversion "/absolute/path/to/originals"
```

Look for `original.stage` equal to `verified` and check the revision. The local Git check disables hooks and network access. Omitting the path skips this check. A verified checkout and a working runtime are separate requirements.

For a synthetic trial, set `HUB_TRANSCRIPT_ORIGINALS` to the same parent in this terminal. Run both commands and check the output for skips. Without that setting the tests requiring the original are skipped.

```text
python -I -B tests/test_portable_cursor.py -v
python -I -B tests/test_cursor_branch.py -v
```

The tests cover selected rows, branch selection, bound assets and reopening an isolated database. Keep live profiles separate. Cursor desktop startup and interactive continuation remain unverified.

## Choose a supported operation

| Goal | Available locally | Boundary |
| --- | --- | --- |
| Move a closed session | Use `delivery-review`, then an approved `delivery-stage`. Check the moved copy with `delivery-receive` and a separately retained manifest digest. | Hopsesh `machine-resume` remains blocked. A second authorized machine, transport and a client identity are required for an actual remote resume. |
| Convert Codex or Claude JSONL | Use `transcript-archive-review` and `transcript-archive-stage` with `target` set to `stream`. Set `convertTo` to the other client (`claude` or `codex`) for conversion. Omitting it creates a byte archive. Keep the source. Check the conversion report and any `archiveOnly` result. | The Python reader accepts up to 100,000 records, 32 MiB per line and 256 MiB total. The legacy `Fount-runtime` entry for the external converter requires `foundationc` and LLVM 21 and remains blocked. |
| Inspect an image | Use `image-review` on a closed Docker or OCI archive. Request layer verification when needed. | No daemon is needed. The standalone package does not start Docker or Podman containers. |
| Check a Git recovery chain | Use `bundle-check-review` and an approved `bundle-check` with Git. Compare independent reference tips and verify restored files and LFS objects. | The external `bundle-drill` program is restricted. Do not copy, install or run it through MegaHub. See [third-party terms](THIRD_PARTY.md). |

## Resolve a missing dependency

Review the license, revision, expected digests, inputs, side effects and rollback first. Prefer a verified local copy. Set only the variables required for this operation in the current terminal. Use absolute paths to the actual files or directories.

| Variable | Target |
| --- | --- |
| `MEGAHUB_RUNTIME` | Root containing the reported relative component files |
| `MEGAHUB_BACKUP` | Directory with the named executable and license, such as `restic.exe` and `restic.LICENSE` |
| `MEGAHUB_POSTGRES` | PostgreSQL binary directory |
| `MEGAHUB_DEPENDENCIES` | Directory containing the pinned offline archive reader, when requested |
| `MEGAHUB_NODE`, `MEGAHUB_NODE_SHA256` | Node executable for codecs and its independently reviewed SHA-256 |

If an approved build is missing, obtain only that component from its approved upstream release or authorized build with permission. Preserve the layout and existing files. Never trust a new digest solely because it matches a local file. If you cannot verify the build, leave the operation on hold. Repeat the query, review the plan separately and confirm writes only after checking the destination. Clear temporary settings afterwards.

## Deutsch

[Installation](INSTALL.de.md) · [Hinweise zu Drittanbietern](THIRD_PARTY.md)

Öffne ein Terminal im entpackten Paket. Du brauchst Python 3.12 oder 3.13 und für die Prüfung eines Git-Bestands ein vertrauenswürdiges Git. Diese Abfragen lesen lokale Daten. Die Abfragen laden keine Pakete herunter, führen keinen Projektcode aus, ändern keine Profile und starten keine Migration.

```text
python -I -B scripts/migrate.py availability
python -I -B scripts/migrate.py availability restic/restic init
python -I -B scripts/migrate.py availability kopia/kopia filesystem-create
python -I -B scripts/migrate.py availability runkids/skillshare project-init
```

Mehrere Anwendungsfälle können dieselbe technische Aktion verwenden. Prüfe deren Voraussetzungen einzeln. Der erste Befehl listet die verfügbaren Wege. Übernimm `source` und `group` für die gewünschte Aufgabe exakt. Der Quellenname bezeichnet das Projekt, auf dem der Anwendungsfall beruht. Unter `route.action` und `route.scope` steht, welchen Teil MegaHub übernimmt.

### Ergebnis lesen

- **Funktion.** Bei `standalone` liegt die Umsetzung im Paket. Für `optional` sind Zusatzkomponenten nötig. Bei `partial` prüfe vorab die Einschränkung. Lass `blocked` und `excluded` gesperrt.
- **Rechner.** Prüfe `host.support` gesondert. Bei unbestätigter Unterstützung ist ein lokaler Versuch nötig. Brich bei `unsupported` ab. Auch ein über PATH gefundenes Programm kann noch eine Prüfung erfordern.
- **Belege.** Bei `needs-review` prüfe jede Komponente und die Originalquelle. `components-verified` gilt nur für die geprüften Abhängigkeiten. Bei `no-optional-components` meldet die Abfrage keine weiteren Komponentenprüfungen. Beide Ergebnisse erteilen keine Schreibfreigabe.

### Cursor-Test nach gesonderter Prüfung

**Bis zur Klärung zurückstellen.** Der externe Leser führt Code im lokalen Prozess aus. Prüfe vorab die konkrete Lizenz, den Einsatzzweck, die Quelle und die Ausführungsumgebung. Verwende den Leser erst nach gesonderter Freigabe und zunächst nur mit künstlichen Testdaten. Für gewöhnliche Projektkopien brauchst du diese Komponente nicht.

Verwende eine autorisierte Offline-Git-Kopie von [agent-migrator](https://github.com/builderpepc/agent-migrator/tree/b7ff78e607fcc66a4c4da2c404c1f617f673e649) im Unterverzeichnis `builderpepc--agent-migrator`. Halte das Projekt mit der Lizenz CC BY-SA 4.0 außerhalb des Pakets. Ersetze das letzte Argument durch den absoluten Pfad zum **übergeordneten Verzeichnis**. Auch für andere Originale gilt das Schema `owner--project`.

```text
python -I -B scripts/migrate.py availability builderpepc/agent-migrator transcript-conversion "/absoluter/pfad/zu/originalen"
```

Prüfe, ob unter `original.stage` der Wert `verified` steht und die Revision stimmt. Die lokale Git-Prüfung deaktiviert Hooks und Netzzugriffe. Ohne den Pfad entfällt die Prüfung des Originals. Quellstand und Laufzeit müssen unabhängig voneinander passen.

Setze für den Versuch mit Testdaten `HUB_TRANSCRIPT_ORIGINALS` im aktuellen Terminal auf dasselbe übergeordnete Verzeichnis. Führe beide Befehle aus und achte auf übersprungene Tests. Ohne diese Einstellung entfallen die Prüfungen mit dem Original.

```text
python -I -B tests/test_portable_cursor.py -v
python -I -B tests/test_cursor_branch.py -v
```

Die Tests prüfen ausgewählte Datensätze, Gesprächszweige, gebundene Anhänge und das erneute Öffnen einer isolierten Datenbank. Halte aktive Profile getrennt. Der Start der Cursor-Anwendung und die interaktive Fortsetzung sind ungeprüft.

### Passenden Weg wählen

| Ziel | Lokal möglich | Grenze |
| --- | --- | --- |
| Geschlossene Sitzung übertragen | Verwende `delivery-review` und nach Freigabe `delivery-stage`. Prüfe die übertragene Kopie mit `delivery-receive` und einer separat aufbewahrten Prüfsumme des Manifests. | Hopsesh `machine-resume` bleibt gesperrt. Eine echte Fortsetzung auf einem anderen Rechner erfordert ein genehmigtes Zweitgerät, einen freigegebenen Transport und eine Clientidentität. |
| JSONL aus Codex oder Claude konvertieren | Verwende `transcript-archive-review` und `transcript-archive-stage` mit `target` gleich `stream`. Gib für die Konvertierung unter `convertTo` den jeweils anderen Client an (`claude` oder `codex`). Ohne diese Angabe entsteht ein bytegenaues Archiv. Bewahre die Quelle auf. Prüfe den Konvertierungsbericht und einen möglichen Befund `archiveOnly`. | Die Python-Verarbeitung erlaubt 100.000 Datensätze, 32 MiB je Zeile und 256 MiB insgesamt. Der historische Eintrag `Fount-runtime` für den externen Konverter erfordert `foundationc` und LLVM 21 und bleibt gesperrt. |
| Container-Abbild prüfen | Prüfe ein geschlossenes Docker- oder OCI-Archiv mit `image-review`. Fordere bei Bedarf die Prüfung der Schichten an. | Die Prüfung braucht keinen laufenden Dienst. Das eigenständige Paket startet keine Docker- oder Podman-Container. |
| Git-Wiederherstellung prüfen | Verwende `bundle-check-review` und nach Freigabe `bundle-check` mit Git. Vergleiche die Zielrevisionen der Referenzen mit unabhängigen Belegen und prüfe wiederhergestellte Dateien und LFS-Objekte. | Das externe Programm `bundle-drill` unterliegt Einschränkungen. Kopiere, installiere oder starte es nicht über MegaHub. Beachte die [Hinweise zu Drittanbietern](THIRD_PARTY.md). |

### Fehlende Komponente bereitstellen

Prüfe zuerst Lizenz, Revision, erwartete Prüfsummen, Eingaben, Nebenwirkungen und Rückweg. Verwende vorrangig eine geprüfte lokale Kopie. Setze nur die für den Vorgang nötigen Variablen im aktuellen Terminal. Gib absolute Pfade zu den tatsächlichen Dateien oder Verzeichnissen an.

| Variable | Ziel |
| --- | --- |
| `MEGAHUB_RUNTIME` | Verzeichnis mit den angezeigten relativen Komponentenpfaden |
| `MEGAHUB_BACKUP` | Verzeichnis mit Programm und Lizenz, etwa `restic.exe` und `restic.LICENSE` |
| `MEGAHUB_POSTGRES` | Verzeichnis der PostgreSQL-Programme |
| `MEGAHUB_DEPENDENCIES` | Verzeichnis des festgelegten Offline-Archivlesers, sofern angefordert |
| `MEGAHUB_NODE`, `MEGAHUB_NODE_SHA256` | Node-Programm für Codecs und seine unabhängig geprüfte SHA-256-Prüfsumme |

Fehlt die passende Version, beschaffe mit Genehmigung nur diese Komponente aus der freigegebenen Originalveröffentlichung oder einem autorisierten Build. Erhalte die Verzeichnisstruktur und vorhandene Dateien. Übernimm eine neue Prüfsumme niemals allein aufgrund einer lokalen Übereinstimmung. Ohne prüfbare Version bleibt der Vorgang ausgesetzt. Wiederhole die Abfrage, prüfe den Plan gesondert und bestätige Schreibzugriffe erst nach Kontrolle des Ziels. Entferne anschließend die vorübergehenden Einstellungen.
