# Client compatibility

[Deutsch](#deutsch) · [Installation](INSTALL.md) · [Optional components](OPTIONAL.md)

**Moving a repository, reading a transcript and continuing a conversation are separate operations.** Start with a closed, authorized copy. Keep the source, attachments and journal until you have checked the result in its destination.

## English

### What the package verifies

The [catalogue](FUNCTIONS.json) maps 245 use cases to routes. The 64 standalone mappings use 11 actions. The 175 optional mappings use 29 actions. Five actions occur in both sets, giving **35 distinct actions** across those mappings. One other mapping is partial, four are blocked and one is excluded. The [inventory check](tests/test_catalog_rc4.py) verifies the counts and resolves shipped test methods. A null control means the package supplies no corresponding test. Route availability alone cannot confirm a successful client import.

| Client | Evidence you can repeat | What remains to check |
| --- | --- | --- |
| Codex and Claude Code | [Installation and repair](tests/test_client_install.py), [skill transfer](tests/move_skill.py), [MCP settings comparison](tests/test_mcp_compare.py) and [closed JSONL recovery](tests/test_transcript_stream.py) | Check prompts, tool permissions and the first interactive turn in the destination client. |
| Gemini CLI | [Index JSON and replay JSONL rewind markers](tests/test_session_index.py). With the pinned reader, [archive the source](tests/test_portable_cursor.py). | No settings import or interactive session restart verified. |
| Antigravity | [Read trajectory metadata](tests/test_session_index.py) for a detached export and reject inconsistent identity. | Desktop import, settings and live transcript restoration remain unverified. |
| Cursor desktop | [Check branch identity](tests/test_cursor_branch.py). With the pinned reader, [reopen selected records in separate databases](tests/test_portable_cursor.py). | Application discovery and continuing a live session remain unverified. |

No row establishes interactive continuation on a second machine. Hopsesh `machine-resume` remains blocked. The legacy Foundation conversion requires LLVM 21. Offline image inspection does not run containers. Review the [optional requirements](OPTIONAL.md) and [third-party conditions](THIRD_PARTY.md) before providing the separate CC BY-SA 4.0 agent-migrator reader.

### Projects, skills and settings

- **Any client with a supported Git project** can use the same project copy, verification and rollback workflow. Run `python -I -B scripts/migrate.py project --help` for the options. Project verification covers the selected workspace. It does not open the editor or move a signed-in profile.
- **Codex and Claude Code** have a dedicated project skill transfer between `.agents/skills` and `.claude/skills`. The [working example](tests/move_skill.py) imports a synthetic skill, checks it, protects a subsequent edit and tests rollback. The [configuration adapter](scripts/configuration.py) stages proposals for supported rules, prompts, agent files and MCP settings. Review omissions and conflicts before adopting them. It does not activate integrations.
- **Other clients** can receive selected files as part of a project copy. Their skill discovery, configuration mapping and permissions need separate verification. Sign-in and running processes stay with the original client. Review files for secrets before moving them. An exact archive can retain sensitive content.

### Conversations

“Optional” means that the route requires additional reviewed components on the host. A projection represents the source in a new format. It can leave some records in the archive only.

| Client | What you can archive or inspect | Conversion and offline recovery | Interactive continuation |
| --- | --- | --- | --- |
| Codex | Built-in JSONL stream archive with checks on the order and bytes of the segments | Reassemble the source or project it into Claude Code JSONL. Inspect `archiveOnly` for records omitted from the projection. | No interactive turn in this workflow |
| Claude Code | Built-in JSONL stream archive and conversation identity checks | Reassemble the source or project it into Codex JSONL. Review side branches and tool records before using the result. | No interactive turn in this workflow |
| Gemini CLI | Index a closed JSON or JSONL export. The optional `native-archive` route preserves the accepted source bytes. | Optional `readers-stage` converts supported dialogue to Oh My Pi (OMP). It checks ordered messages and associated tool results. | No Gemini session opened |
| Google Antigravity | The trajectory index reports metadata. The optional format adapter accepts a detached CLI session database. | Optional conversion from Codex or Claude Code to Antigravity. The format adapter can also read a supported CLI database. No desktop profile restore. | No interactive continuation verified |
| Cursor desktop | Select a conversation by ID from a closed SQLite copy with the optional pinned reader. Include the approved assets explicitly. | Stage and reopen separate project and global databases. The reader checks the listing and the selected records. See [Cursor details](#cursor-details). | No Cursor restart or interactive continuation verified |
| Cursor CLI | Optional single-session database reader | Experimental text projection. This route uses a different format from the desktop conversation store. | No interactive continuation verified |
| Other supported formats | Optional snapshot of the authorized source file or directory | Isolated conversion using the [format adapter](scripts/formats.py). Some destinations produce import packages. | No interactive continuation verified |

### Choosing a route

1. **Keep the original.** For Codex and Claude Code, use `transcriptArchive` with `target` set to `stream`. For optional native archives the supported source names are `codex`, `claude`, `gemini` and `ir`. The last is an intermediate representation. See the [stream tests](tests/test_transcript_stream.py) and [native archive example](tests/test_portable_cursor.py).
2. **Change formats.** Review the source identity, target version and proposed losses. Use `transcript-archive-review` before `transcript-archive-stage`, `readers-review` before `readers-stage`, or `formats-review` before `formats-stage`. Bind the reviewed source digest and use the confirmation for the final plan. Keep the journal separate from client profiles.
3. **Verify the result.** Compare messages, attachments, tool results and branch selection. Historical calls remain data. A successful file readback does not establish that the destination accepts a new turn. Check the client separately with an approved test identity before retiring a source.

The optional `session-migrate` 0.13.0 adapter also recognizes Pi, Oh My Pi, OpenCode, GitHub Copilot CLI, Mistral Vibe, Muse, Qwen, Kimi, Grok, Kilo, OpenHands, Hermes, MastraCode and Devin. It validates the selected source and target at runtime. A recognized format alone does not establish support for every pairing or version. For a same-format snapshot, set `preserveIdentity` to `true`. A cross-format projection gets a new identity.

### Cursor details

**Hold external reader operations pending approval.** Verify the exact third-party source, rights and execution environment first. Run only on an isolated, authorized copy.

Use `cursor-selected` for a closed database and `cursor-restore-review` before `cursor-restore-stage` for a separate receiver. Bind the workspace when the original registry is available. If explicit parent links identify multiple branches, select a terminal `cursorLeaf`. The projection follows that path. The archive retains the other selected conversation rows, including sibling branches. Without parent links, ancestry remains unverified. A conflicting session identifier in a message header blocks both selection and restoration.

The [branch and receiver tests](tests/test_cursor_branch.py) use synthetic records. Tests that need the pinned original reader run only when its approved local checkout is available.

## Deutsch

### Welche Prüfungen das Paket enthält

Der [Katalog](FUNCTIONS.json) ordnet 245 Anwendungsfälle zu. 64 Basiszuordnungen verwenden 11 Aktionen. 175 optionale Zuordnungen verwenden 29 Aktionen. Fünf Aktionen kommen in beiden Mengen vor. Damit ergeben sich **35 unterschiedliche Aktionen** in diesen beiden Gruppen. Eine weitere Zuordnung ist teilweise umgesetzt, vier sind gesperrt und eine ist ausgeschlossen. Die [Katalogprüfung](tests/test_catalog_rc4.py) prüft die Zahlen und die mitgelieferten Testmethoden. Bei `null` enthält das Paket keinen entsprechenden Test. Ein verfügbarer Befehl allein belegt keinen erfolgreichen Import.

| Client | Wiederholbare Prüfung | Was offen bleibt |
| --- | --- | --- |
| Codex und Claude Code | [Installation und Reparatur](tests/test_client_install.py), [Skilltransfer](tests/move_skill.py), [Vergleich der MCP-Einstellungen](tests/test_mcp_compare.py) und [Wiederherstellung geschlossener JSONL-Dateien](tests/test_transcript_stream.py) | Prompts, Werkzeugrechte und die erste interaktive Antwort im Zielclient prüfen. |
| Gemini CLI | [JSON indexieren und Rücksprungmarken in JSONL auswerten](tests/test_session_index.py). Mit dem gebundenen Leser die [Quelle archivieren](tests/test_portable_cursor.py). | Einstellungsimport und interaktiver Neustart sind ungeprüft. |
| Antigravity | [Metadaten eines separaten Verlaufs lesen](tests/test_session_index.py) und widersprüchliche Kennungen zurückweisen. | Desktop-Import, Einstellungen und Wiederaufnahme der Unterhaltung sind ungeprüft. |
| Cursor Desktop | [Gesprächszweige prüfen](tests/test_cursor_branch.py). Mit dem gebundenen Leser [ausgewählte Einträge in separaten Datenbanken erneut öffnen](tests/test_portable_cursor.py). | Erkennung durch die Anwendung und interaktive Fortsetzung sind ungeprüft. |

Keine dieser Prüfungen belegt eine interaktive Fortsetzung auf einem zweiten Rechner. Bei Hopsesh bleibt `machine-resume` gesperrt. Die ältere Foundation-Konvertierung benötigt LLVM 21. Die Offline-Prüfung von Images startet keine Container. Vor der Bereitstellung des separaten agent-migrator-Lesers unter CC BY-SA 4.0 die [optionalen Voraussetzungen](OPTIONAL.md) und [Drittanbieterhinweise](THIRD_PARTY.md) prüfen.

### Projekte, Skills und Einstellungen

- **Für alle Clients mit einem unterstützten Git-Projekt** stehen Projektkopie, Prüfung und Rücknahme zur Verfügung. Die Optionen zeigt `python -I -B scripts/migrate.py project --help`. Die Prüfung erfasst den ausgewählten Arbeitsbereich. Sie öffnet keinen Editor und überträgt kein angemeldetes Profil.
- **Codex und Claude Code** können Projekt-Skills zwischen `.agents/skills` und `.claude/skills` übertragen. Das [ausführbare Beispiel](tests/move_skill.py) importiert und prüft einen künstlichen Test-Skill, schützt eine nachträgliche Änderung und erprobt die Rücknahme. Der [Konfigurationsadapter](scripts/configuration.py) bereitet Vorschläge für unterstützte Regeln, Prompts, Agentendateien und MCP-Einstellungen vor. Prüfe Auslassungen und Konflikte vor der Übernahme. Der Adapter aktiviert keine Integrationen.
- **Bei anderen Clients** lassen sich ausgewählte Dateien im Projekt mitnehmen. Ob der Client die Skills erkennt und Einstellungen sowie Rechte richtig zuordnet, musst du getrennt prüfen. Anmeldung und laufende Prozesse bleiben beim ursprünglichen Client. Prüfe Dateien vor der Übernahme auf Geheimnisse. Ein exaktes Archiv kann vertrauliche Inhalte enthalten.

### Gespräche

Eine Projektkopie, das Lesen eines Verlaufs und die Fortsetzung eines Gesprächs sind getrennte Schritte. Beginne mit einer freigegebenen, geschlossenen Kopie. Bewahre Quelle, Anhänge und Journal bis zur Prüfung am Ziel auf.

„Optional“ setzt zusätzliche geprüfte Komponenten auf dem Rechner voraus. Eine Projektion bildet den Verlauf in einem neuen Format ab. Einzelne Einträge können ausschließlich im Archiv erhalten bleiben.

| Client | Archiv und Prüfung | Konvertierung und lokale Wiederherstellung | Interaktive Fortsetzung |
| --- | --- | --- | --- |
| Codex | Eingebautes JSONL-Archiv mit Prüfung der Reihenfolge und der Bytes aller Segmente | Quelle zusammensetzen oder in Claude-Code-JSONL übertragen. `archiveOnly` zeigt Einträge, die in der Projektion fehlen. | Kein interaktiver Dialog in diesem Ablauf |
| Claude Code | Eingebautes JSONL-Archiv mit Prüfung der Gesprächskennung | Quelle zusammensetzen oder in Codex-JSONL übertragen. Vor der Nutzung Seitenzweige und Werkzeugdaten prüfen. | Kein interaktiver Dialog in diesem Ablauf |
| Gemini CLI | Geschlossenen JSON- oder JSONL-Export indizieren. Der optionale Weg `native-archive` erhält die akzeptierten Originalbytes. | Optional überträgt `readers-stage` unterstützte Dialoge nach Oh My Pi (OMP) und prüft Reihenfolge und zugehörige Werkzeugergebnisse. | Keine Gemini-Sitzung geöffnet |
| Google Antigravity | Der Verlaufskatalog erfasst Metadaten der Trajektorie. Der optionale Formatadapter liest eine getrennte CLI-Sitzungsdatenbank. | Optionale Übertragung von Codex oder Claude Code nach Antigravity. Der Formatadapter liest auch unterstützte CLI-Datenbanken. Kein Wiederaufbau eines Desktop-Profils. | Interaktive Fortsetzung ungeprüft |
| Cursor Desktop | Mit dem optionalen, versionsgebundenen Leser ein Gespräch per Kennung aus einer geschlossenen SQLite-Kopie auswählen. Freigegebene Anhänge ausdrücklich zuordnen. | Getrennte Projekt- und globale Datenbanken aufbauen und erneut öffnen. Der Leser prüft die Liste und die ausgewählten Einträge. Siehe [Cursor im Detail](#cursor-im-detail). | Neustart und interaktive Fortsetzung ungeprüft |
| Cursor CLI | Optionaler Leser für eine einzelne Sitzungsdatenbank | Experimentelle Textprojektion. Das Format unterscheidet sich vom Gesprächsspeicher der Desktop-Anwendung. | Interaktive Fortsetzung ungeprüft |
| Weitere unterstützte Formate | Optionale Kopie der freigegebenen Datei oder des Quellordners | Isolierte Konvertierung mit dem [Formatadapter](scripts/formats.py). Für manche Ziele entsteht ein Importpaket. | Interaktive Fortsetzung ungeprüft |

### Den passenden Weg wählen

1. **Original sichern.** Für Codex und Claude Code in `transcriptArchive` das Ziel `target` auf `stream` setzen. Die optionalen nativen Archive akzeptieren `codex`, `claude`, `gemini` und das Zwischenformat `ir`. Siehe [Segmentprüfungen](tests/test_transcript_stream.py) und [Archivbeispiel](tests/test_portable_cursor.py).
2. **Format wechseln.** Quellkennung, Zielversion und mögliche Verluste prüfen. Je nach Weg gilt `transcript-archive-review` vor `transcript-archive-stage`, `readers-review` vor `readers-stage` oder `formats-review` vor `formats-stage`. Den geprüften Quellhash eintragen und die Bestätigung des endgültigen Plans verwenden. Das Journal außerhalb der Clientprofile halten.
3. **Ergebnis prüfen.** Nachrichten, Anhänge, Werkzeugergebnisse und Zweigauswahl vergleichen. Frühere Werkzeugaufrufe bleiben Daten. Auch nach erfolgreichem Rücklesen ist offen, ob der Zielclient einen neuen Dialogschritt annimmt. Vor der Stilllegung der Quelle den Client gesondert mit einer freigegebenen Testidentität prüfen.

Der optionale Adapter für `session-migrate` 0.13.0 kennt außerdem Pi, Oh My Pi, OpenCode, GitHub Copilot CLI, Mistral Vibe, Muse, Qwen, Kimi, Grok, Kilo, OpenHands, Hermes, MastraCode und Devin. Er prüft die gewählte Quelle und das Ziel zur Laufzeit. Die Formaterkennung allein belegt keine beliebige Kombination oder Version. Bei einer Kopie im selben Format `preserveIdentity` auf `true` setzen. Bei einem Formatwechsel erhält die Projektion eine neue Kennung.

### Cursor im Detail

**Bis zur gesonderten Freigabe zurückstellen.** Kläre zuerst die genaue Fremdquelle, Rechte und Ausführungsumgebung des externen Lesers. Verwende ausschließlich eine isolierte, freigegebene Kopie.

Für eine geschlossene Datenbank das Ziel `cursor-selected` verwenden. Für einen getrennten Empfänger zuerst `cursor-restore-review`, dann `cursor-restore-stage` ausführen. Den Arbeitsbereich binden, wenn das ursprüngliche Verzeichnis der Sitzungen verfügbar ist. Bei mehreren belegten Zweigen über `cursorLeaf` eine Endnachricht auswählen. Die Projektion folgt diesem Pfad. Das Archiv erhält auch die übrigen ausgewählten Gesprächseinträge einschließlich der Seitenzweige. Fehlen Verweise auf Vorgänger, bleibt die Abstammung ungeprüft. Eine widersprüchliche Sitzungskennung im Nachrichtenkopf sperrt Auswahl und Wiederherstellung.

Die [Tests für Zweige und Empfänger](tests/test_cursor_branch.py) nutzen künstliche Datensätze. Tests mit dem versionsgebundenen Originalleser laufen nur, wenn dessen freigegebene lokale Quellkopie vorhanden ist.
