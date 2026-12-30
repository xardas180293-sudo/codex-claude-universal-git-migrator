"""Triage untrusted CLI output. Only a separate, bound observation can confirm a cause."""
import re


# Match complete adapter messages or the final exception line. A path, project
# name or quoted fragment on an earlier traceback line is not a diagnosis.
_ADAPTER = {
    "F01": (("unknown worktree", "all and only registered worktrees must be mapped",
             "archived, missing or different checkout"),
            "Alle registrierten Worktrees und die Sitzung der richtigen Quellwurzel zuordnen."),
    "F02": (("foreign worktree link", "foreign registration", "invalid git pointer",
             "nonportable common directory pointer", "external worktree setting",
             "nonportable submodule administration", "git administration changed"),
            "Gemeinsame Verwaltung und beide Git-Verweise prüfen. Nur die geprüfte Zielkopie neu binden."),
    "F03": (("nonlocal environment", "profile overlap", "global profile migration"),
            "Lokales Profil, Arbeitswurzel und getrenntes Journal prüfen. Kein globales Profil verschieben."),
    "F04": (("workspace schema", "unsupported schema threadresume",
             "unsupported schema threadsettingsupdate", "unsupported schema threadread"),
            "Version und Schema der gebundenen CLI prüfen. Direkt starten und Shellrichtlinien wahren."),
    "F05": (("cli changed", "unbound version"),
            "Absoluten CLI-Pfad und die freigegebenen Dateihashes erneut abgleichen."),
    "F06": ((),
            "Für den geprüften lokalen Auftrag app-server über --stdio ohne interaktive Oberfläche verwenden."),
    "F07": (("active writer", "external or current writer"),
            "Geladene Sitzung und Writer prüfen. Keinen weiteren Writer oder Ersatzchat starten."),
    "F08": (("unexpected or interrupted rpc", "schema output already exists"),
            "Lokalen Serverstart und Schemaausgabe in der isolierten Probe prüfen. Kein Netzersatz."),
    "F09": (("identity mismatch", "thread state"),
            "ID und Rollout per thread/read prüfen. Vor einer Wiederaufnahme den Writer klären."),
    "F10": (("invalid cursor", "inconsistent fallback turns", "incomplete turn items",
             "truncated fallback turns", "empty history", "attachment count", "item projection mismatch",
             "native turn order differs from rollout", "duplicate or invalid turn ids",
             "stale history projection", "paginated rollout has unbound turn metadata",
             "paginated rollout requires its sealed thread_history_1.sqlite"),
            "Alle Seiten mit vollständigen Turns, Items und Anhängen gegen die Sicherung prüfen."),
    "F11": (("resume identity or roots", "settings did not persist", "stale workspace roots",
             "restart reverted path", "unexpected previous root", "stale binding"),
            "cwd und runtimeWorkspaceRoots gemeinsam binden und nach Neustart erneut prüfen."),
    "F12": (("active writer or desktop process", "process inventory unavailable",
             "cannot observe normal process exit", "close desktop normally before retry"),
            "Desktop regulär schließen und Prozessruhe erneut prüfen. Keine Sperre aufheben."),
    "F13": (("missing or duplicate id", "session identity", "rollout owner", "mixed session metadata",
             "ambiguous session metadata", "foreign thread settings", "conflicting session name index"),
            "Ursprüngliche ID und Rollout prüfen. Abweichende Verläufe getrennt erhalten."),
    "F14": (("desktop roots changed", "desktop drift", "desktop busy or drifted",
             "changed or foreign thread root hint", "foreign thread root hint",
             "common directory mismatch", "concurrent desktop change"),
            "Projekt, Mitglieder und Wurzelhinweise am ruhenden Desktop-Speicher abgleichen."),
    "F15": (("sqlite restart probe failed", "invalid database header", "expected sqlite",
             "database not closed, use the resources adapter first", "pending rollback journal",
             "ambiguous or truncated wal", "wal changed", "target database already active"),
            "Datenbank und Nebendateien erhalten. WAL über den Ressourcenadapter auf einer Kopie prüfen."),
    "F16": (("registration missing", "python version differs from the profile",
             "mise profile requires resolved versions", "incomplete dependency graph",
             "missing or changed dependency", "ambiguous dependency path", "unreachable dependency"),
            "Version, Verbraucher und alle lokalen Abhängigkeiten gegen die freigegebenen Pins prüfen."),
    "F17": (("not a closed private log", "unverified build", "unknown output location",
             "retained build changed"),
            "Ausgabeort und geschlossene private Dateien prüfen. Aktive und geteilte Bestände erhalten."),
    "F18": (("active lock or external objects", "writer not released",
             "review and writer exclusion required", "inputs changed during backup"),
            "Schreibruhe, Sperren und externe Objektspeicher prüfen. Keine Sperrdatei entfernen."),
    "F19": (("interrupted switch: inspect and roll back", "missing cutover evidence",
             "restore the original binding first", "rehearsal mismatch", "attachment mismatch",
             "attachment schema mismatch", "attachment integrity", "foreign attachment",
             "archived or missing source", "missing or truncated local lfs object", "corrupt lfs object",
             "drill artifact changed", "base bundle missing", "discontinuous bundle chain",
             "interrupted repair: retain journal for review", "staged index or rollout changed"),
            "Wechsel stoppen. Original, Journal, Anhänge und Sicherungsobjekte vor der Rücknahme abgleichen."),
}


def _adapter_failure(message, errors):
    line = message.rstrip().rsplit("\n", 1)[-1].strip()
    line = re.sub(r"^(?:valueerror|runtimeerror|oserror|permissionerror):\s*", "", line)
    if "267" in errors and "app-server" in line:
        return "F03"
    if ("powershell" in line or ".ps1" in line) and (
            "running scripts is disabled" in line or "pssecurityexception" in line):
        return "F04"
    if re.search(r"(?<![\w-])codex(?:\.exe)?(?![\w.-])", line) and (
            "commandnotfoundexception" in line or "is not recognized as" in line):
        return "F05"
    if (re.search(r"""\bterm(?:\s*(?:=|is set to)\s*)["']?dumb\b""", line)
            and re.search(r"\b(?:tui|codex)\b", line)
            and re.search(r"\b(?:refusing|refused|unsupported|cannot|failed|error)\b", line)):
        return "F06"
    if line.startswith(("stale registration: ", "tool changed: ")):
        return "F16"
    if line.startswith("resource locked: "):
        return "F18"
    return next((code for code, (messages, _) in _ADAPTER.items() if line in messages), None)


def _legacy(text):
    message = text.casefold()
    errors = set(re.findall(
        r"\b(?:win(?:error)?|os(?:\s*error)?|errno)\s*[:=(]?\s*(\d+)\b", message
    ))
    if "1455" in errors:
        return dict(code="F20", remedy="Windows-Commitlimit und freien Speicher prüfen. "
                    "Parallele Last senken und vor dem Fortsetzen den Journalstand prüfen.")
    if "123" in errors and re.search(r"\b(?:rg|ripgrep)\b", message):
        return dict(code="F21", remedy="An rg jeden vorhandenen Suchpfad einzeln übergeben. "
                    "Dateimuster als --glob angeben und die Trefferabdeckung prüfen.")
    if "10050" in errors or re.search(r"\bwsaenetdown\b", message):
        return dict(code="F23", remedy="Den gebundenen lokalen app-server über native.server "
                    "mit --stdio prüfen. Bei Startfehler abbrechen, keinen Netzwerkversuch starten.")
    if ("5" in errors and re.search(r"\barg0\b", message)
            and re.search(r"\b(?:tmp|temp|tmpdir|tempdir)\b", message)):
        return dict(code="F24", remedy="Das tmp-Verzeichnis im gebundenen CODEX_HOME und "
                    "die Schreibbarkeit für den aktuellen Nutzer prüfen. native.environment "
                    "bindet TEMP, TMP und TMPDIR ohne Rechteerweiterung.")
    if "empty or invalid stdio" in message or (re.search(r"\bjsondecodeerror\b", message)
            and re.search(r"\b(?:stdio|stdout)\b", message)
            and re.search(r"\bchar 0\b|\bempty (?:stdio|stdout)\b|"
                          r"\b(?:stdio|stdout)\s*[:=]\s*(?:b?''|b?\"\"|eof\b|0 bytes?\b)", message)):
        return dict(code="F25", remedy="Den Start von app-server --stdio und das erste "
                    "Antwortbyte prüfen. Bei EOF oder ungültiger JSON-Antwort die RPC-Sitzung "
                    "abbrechen und den lokalen Startfehler prüfen.")
    if re.search(r"(?<![\w-])-32601\b", message):
        return dict(code="F26", remedy="Die Methode mit dem Schema der gebundenen CLI abgleichen. "
                    "Nur für thread/items/list erlaubt native.RPC den Rückweg über "
                    "thread/turns/list mit itemsView=full und vollständiger Turn-Prüfung.")
    code = _adapter_failure(message, errors)
    if code:
        return dict(code=code, remedy=_ADAPTER[code][1])
    return None


_REDACT = re.compile(
    r"(?i)^\s*(?:[>#]|[„“«]|(?:zitat|quote|example|beispiel|histor(?:y|isch\w*)|früher|"
    r"previous(?:ly)?|damals|gestern|alte[rns]? (?:meldung|fehler)|resolved|behoben)\b)"
    r"|\b(?:früher|vormals|historisch|historical|zitiert(?:e[rs]?)?|quoted|previously|vergangenheit)\b"
    r"|\b(?:kein(?:e[nrms]?)?|ohne|never|no longer|"
    r"resolved|behoben|entkräftet|nicht mehr|nur ein beispiel)\b(?!\s*(?:namen|name)\b)"
    r"|(?:^|\s)no\s+(?:active|writer|rpc|winerror|error|issue)\b"
    r"|\b(?:nicht|not)\s+(?:deaktiviert|disabled|blocked|active|vorhanden|aufgetreten)\b"
    r"|\b(?:did not|does not|never)\s+(?:report|return|occur|fail|receive|have|encounter)\b"
)

_CODEX = re.compile(r"(?<![\w-])codex(?:\.exe)?(?![\w.-])")
_TERMINAL = re.compile(r"""\bterm\s*(?:=|is set to|ist auf)\s*['"„“]?dumb\b""")
_POLICY = re.compile(
    r"\b(?:running scripts|script execution)\b.{0,65}\b(?:disabled|prohibited)\b"
    r"|\bausführ(?:ung|en)\s+von\s+skript(?:s|en)?\b.{0,70}\b(?:deaktiviert|gesperrt)\b"
)
_WRITER = re.compile(
    r"\b(?:already has (?:an? )?active writer|bereits (?:einen )?aktiven (?:writer|schreibprozess))\b"
    r"|(?<![\w-])-32600\b.{0,150}\bactive writer\b"
)
_PREFIX = re.compile(r"^(?:(?:warning|warnung|fehler|error|rpc error)\s*[:\-]\s*)+")


def _lines(text):
    quoted = False
    for raw in text[:65536].splitlines():
        line = re.sub(r"\x1b\[[\d;]*m", "", raw).strip().casefold()
        if line.startswith(chr(96) * 3):
            quoted = not quoted
            continue
        if quoted or not line or _REDACT.search(line):
            continue
        if line[0] in ('"', "'", chr(96)) and line.endswith(line[0]):
            continue
        yield line


# Only an actual stopped Hub result qualifies for these remedies.
_HUB_ERRORS = {
    "F33": ("patch-review", ("invalid patch envelope", "patch source drift",
                             "patch parsing, binding or rehearsal failed"),
            "Originalrevision, Patchgrenzen und SHA-256 der Ausgangsdateien prüfen. Keine Patches ausführen."),
    "F31": ("exchange-review", ("wrong package receipt","wrong package location",
            "package changed, preserve all copies","checkpoint binding changed",
            "damaged checkpoint or wrong key","journal overlaps input","fresh exchange journal required",
            "fresh restore journal required","separate package journal required","missing local dependency"),
            "Getrenntes Journal, Paketbeleg, Tresor, Schlüssel und lokale Python-Abhängigkeiten prüfen. Originale erhalten."),
    "F27": ("matrix-review", ("matrix receipt changed", "matrix output changed",
                              "companion changed", "wrong continuation client", "source drift"),
            "Original, Folge und Belege getrennt prüfen. Geänderte Ausgabe erhalten und ein neues Journal verwenden."),
    "F28": ("vault-review", ("source changed since review", "changed restore, keep the target",
                             "receipt mismatch", "later target change"),
            "Sicherung und getrennten Schlüssel prüfen. Nur in ein neues Ziel wiederherstellen."),
    "F29": ("install-review", ("release version mismatch", "release file mismatch", "dependency mismatch",
                               "wrong private runtime package", "later edits, replacement or incomplete installation",
                               "release changed during inspection", "unreviewed installation"),
            "Geänderte Installation erhalten. Paket und Dateiliste erneut gegen die freigegebene Version prüfen."),
    "F30": ("google-review", ("client reference mismatch",),
            "Die beiden freigegebenen Originale und ihre lokale Zuordnung vor der Installation abgleichen."),
}


def _hub_error(line):
    import json
    if not line.startswith("{"):
        return
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return
    if not isinstance(record, dict) or record.get("status") != "stopped":
        return
    for code, (review, messages, _) in _HUB_ERRORS.items():
        if ((str(record.get("action", "")).startswith(review.split("-")[0] + "-") or record.get("action")==review.split("-")[0])
                and str(record.get("reason", "")).split(": ", 1)[0] in messages):
            return code


def assess(text: str) -> dict:
    """Report independent candidates, never the input, exception details or file names."""
    lines = list(_lines(text))
    found = {}
    def add(code):
        found[code] = _ADAPTER[code][1]

    for n, line in enumerate(lines):
        stop = _hub_error(line)
        if stop:
            found[stop] = _HUB_ERRORS[stop][2]
            continue
        # A detached bare adapter phrase in a traceback is not the final exception.
        if n == len(lines) - 1 or re.match(r"^(?:valueerror|runtimeerror|oserror|permissionerror):", line):
            item = _legacy(_PREFIX.sub("", line))
            if item:
                found[item["code"]] = item["remedy"]
        # Group only adjacent diagnostic lines. Context for multiline traceback and
        # PowerShell error records must not leak into unrelated subsequent errors.
        block = " ".join(lines[max(0, n - 4):n + 1])
        block = re.sub(r"\s+", " ", block)
        if _POLICY.search(block) or ("pssecurityexception" in line and
                                     (".ps1" in block or "powershell" in block)):
            add("F04")
        if (_CODEX.search(block) and re.search(
                r"\b(?:commandnotfoundexception|is not recognized as|"
                r"nicht als (?:name |bezeichnung )?(?:eines? |für )?(?:cmdlets?|befehl|programm))", block)
                and re.search(r"codex(?:\.exe)?['\"’“”]?\s+(?:wird|ist|is|was)|"
                              r"codex(?:\.exe)?(?:\s*[:(]|.{0,80}\bcommandnotfoundexception)", block)):
            add("F05")
        if _TERMINAL.search(block) and re.search(r"\b(?:tui|codex)\b", block) and re.search(
                r"\b(?:may not work|might not work|unsupported|refus(?:ing|ed)|cannot|failed|"
                r"funktioniert (?:möglicherweise )?nicht|nicht unterstützt)\b", block):
            add("F06")
        if _WRITER.search(line):
            add("F07")
        if re.search(r"\brpc\b.*(?<![\w-])-3260[02]\b", line) and not _WRITER.search(line):
            if re.search(r"\b(?:invalid (?:params|request)|ungültige (?:parameter|anforderung))\b", line):
                add("F08")
        for current in (line, block):
            # Contextual Win32 codes also occur in translated error messages.
            current = re.sub(r"\b(?:windows-fehler|betriebssystemfehler|os-fehler|win32 error|win32-fehler)"
                             r"\s*[:(]?\s*", "winerror ", current)
            item = _legacy(current)
            if item and item["code"] >= "F20":
                found[item["code"]] = item["remedy"]
    def route(code):
        if code in _HUB_ERRORS:
            return _HUB_ERRORS[code][0]
        if code in ("F01", "F02", "F18"):
            return "inspect"
        if code in ("F09", "F10", "F13"):
            return "reindex-review"
        if code in ("F11", "F14", "F19"):
            return "doctor"
        if code in ("F15", "F16", "F17"):
            return "inspect"
        return "repair-review"
    result = [dict(code=code, remedy=hint) for code, hint in found.items()]
    return dict(findings=result, confirmed=False, writes=False,
                next=route(result[0]["code"]) if result else "inspect",
                actions=list(dict.fromkeys(route(code) for code in found)),
                checks=["binary", "shell", "workspace", "writer", "local-stdio", "journal"])


def diagnose(text: str) -> dict | None:
    """Keep the original single-error and null contracts for existing consumers."""
    result = assess(text)["findings"]
    if not result:
        return None
    return result[0] if len(result) == 1 else dict(result[0], findings=result)
