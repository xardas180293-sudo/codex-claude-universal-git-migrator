# Universal Migration MegaHub

[![Ein goldener geflügelter Schlangendrache verbindet blaue Datenboxen für die Projektmigration.](assets/hero.de.png)](https://thomas-duringer.com/)

**3.4.0-rc.6** · Windows / Linux x64 · CPython 3.12 / 3.13 · [MIT](LICENSE) · [CI](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/actions/workflows/ci.yml)

**[Download](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases)** · [Schnellstart](#schnellstart) · [Demo](#demo) · [Clients](#clients) · [Grenzen](#grenzen) · [English](README.md)

Dein Branch liegt noch lokal. Zwei Dateien sind für den Commit vorgemerkt, ein Stash liegt bereit und die letzte Korrektur ist erst halb fertig. **MegaHub kopiert diesen Arbeitsstand in einen neuen Ordner** und prüft ihn gegen das Original. Du entscheidest, ob du die Kopie behältst. Die Quelle bleibt an ihrem Platz.

## Was zieht mit?

Ein frisches `git clone` vom Server und eine Kopie deines lokalen Projekts im Vergleich.

| Daten | Klon | MegaHub |
| --- | --- | --- |
| Commits vom Server | Ja | Lokaler Stand |
| Änderungen mit und ohne Staging | Nein | Ja |
| Neue und ignorierte Dateien | Nein | Außer bei ausdrücklichem Ausschluss |
| Stashes und lokale Branches | Nein | Ja |
| Weitere Worktrees | Nein | Ziele je Pfad |
| Git LFS | Lädt ggf. nach | Lokale Objekte |

**Prüfe zuerst den Zielort.** Ignorierte Dateien können Zugangsdaten enthalten. Nutze für Kopie, Exporte und Journal einen privaten Speicherort. Beende schreibende Anwendungen und behalte eine unabhängige Sicherung.

## Demo

<details open>
<summary>Windows · RC6 · Animation einklappen</summary>

![MegaHub kopiert und prüft ein Git-Projekt. Eine Änderung am Ziel verhindert die Rücknahme.](assets/demo.gif)

</details>

Die Aufnahme zeigt ausgewählte Ausgaben von **3.4.0-rc.6** für ein Testprojekt. Die Kopie enthält die geänderte `plan.txt` und die neue `todo.txt`. Nach der Prüfung ändert sich `todo.txt` erneut am Ziel. Die Rücknahme stoppt zum Schutz der Änderung. [Animation in Originalgröße öffnen](assets/demo.gif).

## Schnellstart

Du brauchst **Python 3.12 oder 3.13 mit SQLite in der 64-Bit-Version** und Git unter Windows oder Linux. Lade `MegaHub-3.4.0-rc.6.zip` und die Prüfsummendatei `MegaHub-3.4.0-rc.6.zip.sha256` von der [offiziellen Release-Seite](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases), sobald sie dort angeboten werden. Ein privater Entwurf ist nur mit Zugriffsrecht sichtbar. Fehlt eine Datei, brich ab. Lies vor einem Update die [Installationsanleitung](INSTALL.de.md). GitHubs automatische Quellcodearchive haben eine andere Struktur und Prüfsumme.

Führe im Downloadordner **zuerst nur die erste Zeile** aus. Vergleiche die vollständige Prüfsumme mit der vertrauenswürdigen Release-Angabe. Brich bei jeder Abweichung ab. Die Prüfung erkennt veränderte Dateien. Wer beide Dateien austauschen kann, könnte auch eine passende Prüfsumme hinterlegen. Prüfe deshalb zuerst die Herkunft von Repository und Release.

Führe die weiteren Zeilen einzeln aus. Verwende einen neuen Ordner namens `megahub`. Prüfe vor der letzten Zeile, ob `portable` die Version **3.4.0-rc.6** meldet.

Unter Linux steht `python3.12` für die gewählte Version. Für 3.13 verwende durchgehend `python3.13`.

**Windows PowerShell** · Prüfe den angezeigten Pfad vor dem ersten Python-Aufruf. Fehlt `python.exe` im Suchpfad oder ist die Auswahl falsch, setze `$python` direkt auf den vollständigen Pfad zu deinem geprüften Python 3.12 oder 3.13 (64 Bit). Bleibe im selben PowerShell-Fenster.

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

Die [Übung](tests/move_skill.py) arbeitet in temporären Projekten. Sie überträgt einen Wortzähler, schützt eine lokale Änderung, stellt die eigene Testdatei wieder her und nimmt den Import zurück. Am Ende erscheint diese Zeile.

```text
Codex to Claude project: 4 words, local edit protected, import rolled back.
```

## Dein eigenes Git-Projekt kopieren

Schließe Programme, die ins Projekt schreiben. Bleibe im geprüften MegaHub-Ordner. Ersetze die absoluten Beispielpfade durch dein Projekt (`source`), ein **neues** Ziel (`copy`) und ein neues privates Journal (`$j` unter Windows, `move-1` unter Linux) außerhalb beider Bäume. Der übergeordnete Ordner muss schon existieren und privat sein. Für jeden externen verknüpften Worktree ergänze `--worktree VON NACH`. Brich bei einem Fehler ab.

**Windows PowerShell** · Erstelle das Journal einmal in einem vertrauenswürdigen Ordner. Brich bei einem Fehler ab. Ändere nie die Rechte eines vorhandenen Journals. Bewahre den angezeigten Pfad auf und nutze für Kopie, Prüfung und Rücknahme dasselbe Journal.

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

![Vorschau prüfen, Kopie bestätigen, Ergebnis prüfen und bei Bedarf zurücknehmen.](assets/steps.de.png)

1. **Vorschau prüfen.** Stimmen Dateien, Ziele, Worktrees und Git-Einstellungen? Prüfe `gitConfig.inactiveKeys` und Warnungen. Sicherungen können Zugangsdaten enthalten.
2. **Kopieren.** Wiederhole nur den Python-Befehl mit `--confirm DIGEST`. Ersetze `DIGEST` durch den Wert von `confirm` aus genau dieser Vorschau.
3. **Prüfen.** Ersetze `project copy` durch `project verify`. Starte zuerst ohne `--confirm` und bestätige anschließend mit dem neuen Wert. Lass die Quelle und das Journal unverändert.
4. **Zurücknehmen.** Verwende bei Bedarf `project rollback` mit denselben Pfaden und eigener Vorschau und Bestätigung. Sichere neue Arbeit vorab getrennt. Behalte bei einem Abbruch das Journal und alle Teilkopien.

**Windows PowerShell** · Wähle nach bestätigter Kopie jeweils nur die gewünschte Vorschau. Ergänze gegebenenfalls dieselben Worktree-Pfade. Prüfe jede Vorschau vor der zugehörigen Bestätigung.

```powershell
& $python -I -B scripts/migrate.py project verify "D:\Work\source" "D:\Work\copy" --journal $j.FullName
& $python -I -B scripts/migrate.py project rollback "D:\Work\source" "D:\Work\copy" --journal $j.FullName
```

### In der Kopie weiterarbeiten

Prüfe zuerst die Git-Einstellungen des Zielkontos. Vergleiche im Ziel `git status --short --branch`, `git stash list` und `git worktree list` mit deinem Ausgangsstand. Prüfe Identität und getrennte Abruf- und Push-Adressen privat vor dem ersten Commit oder Netzwerkzugriff. Lokale Hooks und ungeprüfte Einstellungen bleiben inaktiv. Eine fehlende Adresse kann einen Push verhindern. Ohne lokale Identität kann Git die des Zielkontos verwenden.

Behalte das Original, bis deine Werkzeuge am Ziel funktionieren. Für den nächsten Umzug wird `copy` zur Quelle. Wähle ein freies Ziel und ein neues Journal. Frühere Konfigurationen und Hooks bleiben getrennt erhalten. [Git, Python-Umgebungen und Wiederherstellung](GUIDE.md#deutsch) · [Installieren oder aktualisieren](INSTALL.de.md)

## Werkzeuge und Clients

Die Grafik zeigt, wie die Werkzeuge von MegaHub zusammenspielen.

[![MegaHub verbindet fünf Clients mit 64 eigenständigen und 175 optionalen Katalogzuordnungen. Grafik in voller Auflösung öffnen.](assets/architecture.png)](assets/architecture.png)

[GitHub · codex-claude-universal-git-migrator](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator)

- **Projekte.** Kopieren, prüfen und zurücknehmen. Mit restic oder Kopia kannst du zusätzliche Sicherungen anlegen.
- **Skills.** Zwischen Codex und Claude Code übertragen und auf lokale Änderungen prüfen.
- **Gespräche.** Unterstützte Verläufe archivieren. Optionale Leseprogramme erschließen weitere Formate.
- **Austausch.** Pakete mit Prüfsummen erstellen. Ein Zusatzpaket ermöglicht die Verschlüsselung.

Der [Katalog](FUNCTIONS.json) ordnet **64 Basisgruppen 11 Aktionen** und **175 optionale Gruppen 29 Aktionen** zu. Mehrere Anwendungsfälle nutzen dieselbe Aktion. Ersetze oben `portable` durch `availability`, um lokale Voraussetzungen zu prüfen. [Zusatzprogramme](OPTIONAL.md#deutsch)

## Clients

| Client | Nachweis und Umfang |
| --- | --- |
| Codex | Übertragung von Projektskills getestet. Prüfe den gewählten Gesprächszweig im JSONL-Archiv. |
| Claude Code | Übertragung von Projektskills getestet. Prüfe Gesprächsarchiv und Index. |
| Gemini CLI | Indexierung geprüft. Kontrolliere exportierte Nachrichten und Werkzeugergebnisse. |
| Google Antigravity | Prüfungen auf Dateiebene. Bestimmte Konvertierungen brauchen Zusatzprogramme. |
| Cursor | Prüfungen auf Dateiebene. Der externe SQLite-Leser erfordert eine gesonderte Rechte- und Laufzeitprüfung. |

[Clientmatrix](CLIENT_MATRIX.md#deutsch) · [Praxisanleitung](GUIDE.md#deutsch) · [Versionshinweise](RELEASE_NOTES.md#deutsch)

## Grenzen

- Bei der Umwandlung von Gesprächsverläufen können Einträge entfallen. Behalte den Export und prüfe den Bericht. Die interaktive Fortsetzung über Client- oder Rechnergrenzen hinweg ist nicht nachgewiesen.
- MegaHub meldet dich nicht an und überträgt keine aktive Anmeldung. Prüfe Projektdateien vor dem Umzug auf Zugangsdaten.
- Gewöhnliche Hardlinks im Projekt werden zu eigenständigen Dateien. Plane Platz für jede Kopie ein. Für Programmdateien, Journale und Schlüssel gelten strengere Prüfungen.
- Nicht unterstützte Verknüpfungen, partielle Klone, eigenständige verschachtelte Repositories und fehlende LFS-Objekte können die Kopie stoppen. Behebe die gemeldete Ursache vor dem nächsten Versuch.
- macOS ist ungetestet. Für Hopsesh, Foundation/LLVM 21 und Container gelten die [Grenzen der Zusatzprogramme](OPTIONAL.md#deutsch).

## Projekt

[Mitwirken](CONTRIBUTING.md#deutsch) · [Sicherheitsproblem melden](SECURITY.md#deutsch) · [Änderungen](CHANGELOG.md#deutsch) · [MIT-Lizenz (Englisch)](LICENSE) · [Bedingungen Dritter (Englisch)](THIRD_PARTY.md)

### Autor

**[Thomas Duringer](https://thomas-duringer.com/)** · Senior IAM Engineer

Entwickler des Universal Migration MegaHub · **[Draconis Labs](https://thomas-duringer.com/)**

[Website](https://thomas-duringer.com/)

Universal Migration MegaHub ist ein unabhängiges Projekt von Draconis Labs. Es ist weder mit Anthropic, OpenAI, Google oder Cursor verbunden noch wird es von diesen Anbietern offiziell unterstützt.
