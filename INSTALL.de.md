# Universal Migration MegaHub installieren

[Produktseite](README.de.md) · [English](INSTALL.md) · [Zusatzprogramme](OPTIONAL.md#deutsch) · [Praxisanleitung](GUIDE.md#deutsch)

**3.4.0-rc.6 · Windows und Linux x64.** Du kannst direkt im geprüften Ordner arbeiten. Eine verwaltete Kopie lohnt sich, wenn du das Programm mit einem Journal aktualisieren, reparieren oder zurücknehmen möchtest. Damit Codex oder Claude Code den Hub als Skill findet, verwende die separate [Skill-Installation (Englisch)](GUIDE.md#install-as-a-skill).

## 1. Voraussetzungen prüfen

Du brauchst Python 3.12 oder 3.13 für x64 mit SQLite aus vertrauenswürdiger Quelle und einen privaten lokalen Ordner außerhalb deiner Clientprofile. Für den Git-Klon und die erste Übertragungsübung muss Git im Suchpfad liegen. Die lokale Übung läuft ohne Anmeldung, Zusatzpakete oder Administratorrechte.

**Windows PowerShell** · Prüfe den angezeigten Pfad vor dem ersten Python-Aufruf. Fehlt `python.exe` im Suchpfad oder ist die Auswahl falsch, setze `$python` direkt auf den vollständigen Pfad zu deinem geprüften Python 3.12 oder 3.13 (64 Bit). Bleibe im selben PowerShell-Fenster.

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

Ersetze unter Linux für Python 3.13 durchgehend `python3.12` durch `python3.13`. Achte auf die gewählte Version, `64` und eine SQLite-Version. Halte temporäre Dateien außerhalb des Programmordners.

## 2. Die Ausgabe beziehen und prüfen

**Empfohlenes ZIP.** Private Entwürfe sind nur für Berechtigte sichtbar. Öffne die [offiziellen GitHub-Releases](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases). Prüfe Kontoname und Projekt im Browser. Wähle die Vorabversion **v3.4.0-rc.6** und lade das Paket **MegaHub-3.4.0-rc.6.zip** sowie **MegaHub-3.4.0-rc.6.zip.sha256** in einen leeren Arbeitsordner. Die automatisch erzeugten Quellarchive haben andere Prüfsummen. Falls diese Version oder die Prüfsumme fehlt, brich ab.

Öffne ein Terminal im Downloadordner. Vergleiche alle 64 Hexadezimalstellen mit dem Eintrag für genau diesen Dateinamen. Eine Übereinstimmung bestätigt die heruntergeladenen Bytes relativ zur Prüfsumme. Die Identität des Herausgebers hängt von deinem Vertrauen in die Release-Quelle ab. Ein Angreifer mit Zugriff auf beide Dateien könnte beide ersetzen. Nutze bei höheren Anforderungen einen unabhängig geprüften Referenzwert.

Windows PowerShell

```powershell
Get-FileHash -Algorithm SHA256 .\MegaHub-3.4.0-rc.6.zip
```

Linux

```sh
sha256sum ./MegaHub-3.4.0-rc.6.zip
```

Fehlt die Prüfsumme oder weicht sie ab, brich ab. Nach erfolgreichem Vergleich entpackst du das Archiv in einen neuen privaten Ordner. Nutze unter Windows `& $python -I -B -m zipfile -e MegaHub-3.4.0-rc.6.zip megahub` oder unter Linux `python3.12 -I -B -m zipfile -e MegaHub-3.4.0-rc.6.zip megahub`. Wechsle mit `cd megahub` in den Ordner mit `RELEASE.json`, `scripts` und `tests`.

**Alternative für Git-Nutzer.** Beginne in einem leeren Arbeitsordner. Ersetze bei `git switch` den Platzhalter `COMMIT` durch die vollständige geprüfte Commit-ID aus den [Release-Hinweisen](https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator/releases) für **v3.4.0-rc.6**. Prüfe, ob `git rev-parse HEAD` exakt diese ID meldet. Die letzte Zeile sollte keine Ausgabe liefern. Brich bei Abweichungen ab. Nach diesem Klon kannst du direkt mit Schritt 3 fortfahren.

```sh
git clone --no-checkout https://github.com/xardas180293-sudo/codex-claude-universal-git-migrator.git megahub
cd megahub
git switch --detach COMMIT
git rev-parse HEAD
git status --porcelain
```

## 3. Programm prüfen und Übertragung ausprobieren

Führe jede Zeile einzeln aus. Prüfe, ob `portable` den Namen Universal Migration MegaHub und die Version **3.4.0-rc.6** meldet. Der Befehl überprüft die Paketdateien. Herkunft und Funktionsfähigkeit externer Programme musst du gesondert klären.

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

Die Übung überträgt einen Wortzähler zwischen temporären Codex- und Claude-Code-Projekten. Sie prüft die importierten Dateien und den Schutz einer lokalen Änderung bei der Rücknahme. Bei Erfolg erscheint diese Zeile.

```text
Codex to Claude project: 4 words, local edit protected, import rolled back.
```

Nun kannst du [ein Git-Projekt kopieren](README.de.md#dein-eigenes-git-projekt-kopieren). Falls du eine zusätzliche Funktion brauchst, prüfe zuerst die [optionalen Komponenten](OPTIONAL.md#deutsch).

Lies vor der ersten Projektkopie die [Hinweise zu Git und Python](GUIDE.md#deutsch). Unbekannte Einstellungen und Husky-Hooks bleiben im Ziel inaktiv. Prüfe bei einer lokalen `.venv` vor der Übertragung den Plan zum Neuaufbau.

## 4. Auf Wunsch eine verwaltete Kopie einrichten

Bewahre die geprüfte Quelle separat auf. Starte das Installationsprogramm immer von einer geprüften Quelle außerhalb der verwalteten Kopie. Wähle einen **neuen** Zielpfad in einem vorhandenen privaten Ordner. Erstelle für den Vorgang einen leeren, nur für dich zugänglichen Journalordner. Dort speichert der Hub die Belege für Prüfung und Wiederherstellung.

Quelle, Ziel und Journal müssen getrennt voneinander und außerhalb aktiver Profile liegen. Ersetze die Beispiele durch absolute lokale Pfade. Verwende unter Linux für jedes neue Journal den Modus `0700`.

Windows PowerShell · Erstelle in einem vertrauenswürdigen Ordner zwei neue private Ordner für das Installationsziel und das Journal. Brich bei jedem Fehler ab. Ändere nie die Rechte vorhandener Ordner. Bewahre beide Pfade auf.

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

Linux mit einem privaten Ordner `/work`

```sh
mkdir -m 700 /work/install-1
python3.12 -I -B scripts/hub_install.py install --target /work/hub --journal /work/install-1
```

**Vor dem Schreiben prüfen.** Die Installationsvorschau meldet `writes: false`. Vergleiche Aktion, Version, Ziel und Journal. Wiederhole denselben Installationsbefehl mit `--confirm PLAN`. Ersetze `PLAN` durch den Wert des Felds `plan` aus genau dieser Vorschau. Die Befehle für `project` nutzen dafür das Feld `confirm`. Verwende jede Bestätigung nur für den jeweils geprüften Vorgang.

Unter Windows wiederhole nach der Prüfung nur den Installationsbefehl mit `--confirm PLAN`. Prüfe anschließend die Installation mit `& $python -I -B (Join-Path $target 'scripts/migrate.py') portable`. In den weiteren Beispielen steht `python` für den geprüften Interpreter. Nutze unter Windows `& $python`, `--target $target` und `--journal $j.FullName`. Bewahre vor Update oder Reparatur den bisherigen Journalpfad mit `$previous = $j.FullName` auf, erstelle nur das Journal ab `$j = New-Item` erneut mit derselben Rechteprüfung und ergänze `--previous $previous`.

```sh
python -I -B scripts/hub_install.py install --target /work/hub --journal /work/install-1 --confirm PLAN
python -I -B /work/hub/scripts/migrate.py portable
```

Bewahre Quelle, Journal und Belege auf. Der Installer lässt PATH und Clientprofile unverändert. Speichere eigene Dateien außerhalb des verwalteten Programmordners.

## 5. Aktualisieren oder reparieren

Erstelle für jede Änderung ein **neues** Journal. Gib das bisherige Installationsjournal mit `--previous` an. Beide Beispiele gehen von `install-1` aus. Wähle nur die zutreffende Zeile.

- **Update** mit einer separat geprüften neueren Version. Erstelle vorher `/work/install-2`.
- **Reparatur** mit einer separaten Kopie derselben installierten Version. Erstelle vorher `/work/repair`. Reparieren lassen sich ausschließlich fehlende Programmdateien.

```sh
python -I -B scripts/hub_install.py update --target /work/hub --journal /work/install-2 --previous /work/install-1
python -I -B scripts/hub_install.py repair --target /work/hub --journal /work/repair --previous /work/install-1
```

Prüfe Pfade und gegebenenfalls die Liste fehlender Dateien. Wiederhole den ausgewählten Befehl mit `--confirm PLAN` aus seiner Vorschau. Prüfe am Ziel erneut mit `portable`. Jetzt ist das neue Journal maßgeblich. Bewahre die alte Kopie und ihr Journal für die Wiederherstellung auf.

**Ältere Installationen per JSON.** Der Kurzweg verwendet als Eigentümer `local-operator`. Bewahre den ursprünglichen Eigentümerwert sowie Pläne, Pakete und Belege auf. Bei einer Installation über einen JSON-Plan oder einem anderen Eigentümer nutze weiter den [Ablauf mit Plan (Englisch)](GUIDE.md#install-update-repair-and-withdraw-with-a-plan). Ändere den Eigentümer niemals in einem Beleg.

## 6. Zurücksetzen oder deinstallieren

Nutze die geprüfte Quelle der aktuell installierten Version und das zugehörige Journal. Wähle **eine** der beiden Vorschauen. Im Beispiel gehört `install-2` zu einem abgeschlossenen Update. Nach einer Erstinstallation verwende `install-1` und wähle `uninstall`.

```sh
python -I -B scripts/hub_install.py rollback --target /work/hub --journal /work/install-2
python -I -B scripts/hub_install.py uninstall --target /work/hub --journal /work/install-2
```

Kontrolliere die vorgeschlagenen Wiederherstellungspfade. Wiederhole dann den gewählten Befehl mit der zugehörigen Bestätigung `--confirm PLAN`.

- **Rollback** stellt nach einem Update die geprüfte Vorgängerversion wieder her. Prüfe sie mit `portable` und nutze danach wieder ihre ursprüngliche Quelle und ihr Journal. Die unvollständige Kopie vor einer Reparatur lässt sich so nicht aktivieren.
- **Deinstallation** verschiebt die verwaltete Kopie aus dem Zielordner, ohne eine ältere Version zu aktivieren. Der Beleg nennt den Aufbewahrungsort. Behalte die Journale, bis die Wiederherstellung abgeschlossen ist.

## Wenn ein Vorgang abbricht

- **Unterbrochene Installation.** Erhalte Dateien und Journal. Rufe dieselbe Vorschau mit demselben Paket und den bisherigen Argumenten auf. Prüfe den gemeldeten Stand vor der Bestätigung.
- **Bestätigung abgelehnt.** Prüfe die aktuellen Pfade und Dateien. Kläre Änderungen und erstelle eine neue Vorschau. Ein geänderter Vorgang braucht eine neue Bestätigung.
- **Eigene oder zusätzliche Dateien.** Sichere deine Änderungen separat. Zusätzliche Dateien, Verknüpfungen oder leere Ordner können den Austausch blockieren. Leere kein Ziel, um ein Update zu erzwingen. Wähle bei Bedarf einen neuen Zielpfad.
- **Abweichende Paketdateien.** Halte an und beschaffe eine neue geprüfte Kopie. Für vertrauliche Meldungen beachte die [Sicherheitshinweise](SECURITY.md#deutsch).

## Zurückbehaltene Ordner

Gleiche vor jeder Bereinigung die Nachbarordner der Installation mit Beleg und Journal ab. `.hub-stage-*` und `.hub-before-*` können zu unterbrochenen Vorgängen gehören. `*.previous-*` kann die Vorgängerversion enthalten, `*.withdrawn-*` die zurückgenommene Kopie. Bewahre geänderte, für die Wiederherstellung benötigte oder unklare Bestände auf. Entferne eine nachweislich entbehrliche Kopie erst nach Prüfung einer unabhängigen Sicherung und aller laufenden Vorgänge, Journale, Clients und Rückwege. Lösche nie nach einem Namensmuster.
