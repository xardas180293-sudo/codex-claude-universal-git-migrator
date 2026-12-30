"""Private, self-contained view of a single authorized catalogue page.

Only allowlisted labels and integer counts can enter the HTML. Never serialize
the underlying rows, even in comments, data attributes or embedded JSON.
"""
from collections import Counter
import hashlib

FORMATS = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini", "antigravity": "Antigravity"}
FILTERS = {"all": "Alle", "review": "Prüfen", "clear": "Ohne Befund"}
STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f4f6f7;color:#162d37;font:1rem/1.5 system-ui,sans-serif}
main{width:min(100% - 2rem,58rem);margin:2rem auto 4rem}
header{border-top:5px solid #007369;padding:1.3rem 0 .4rem}
header p{margin:0;color:#415e68}
.kicker{font-size:.8rem;letter-spacing:.12em;font-weight:700;color:#006359}
h1{font-size:clamp(1.7rem,5vw,2.4rem);line-height:1.15;margin:.45rem 0 .8rem}
h2{font-size:1.1rem;margin:0 0 .35rem}
section,aside{margin-top:1.1rem;padding:1rem 1.15rem;border-radius:.65rem;background:white}
fieldset{min-width:0;margin:1.25rem 0 0;padding:0;border:0}
legend{font-weight:650;margin-bottom:.6rem}
input{position:absolute;width:1px;height:1px;opacity:0}
label{display:inline-flex;align-items:center;min-height:44px;background:white;border:1px solid #aebfc2;
 border-radius:1.5rem;padding:.45rem .95rem;margin:0 .4rem .55rem 0;cursor:pointer}
input:checked+label{background:#005e58;color:white;border-color:#005e58}
input:focus-visible+label,summary:focus-visible{outline:3px solid #1647b3;outline-offset:3px}
#review:checked~div .clear,#clear:checked~div .review{display:none}
details{border:1px solid #d5dfe2;border-radius:.6rem;margin:.5rem 0;background:white;overflow-wrap:anywhere}
summary{padding:1rem;cursor:pointer;font-weight:650}
summary span{display:inline-block;margin-left:.45rem;border-radius:.35rem;padding:.1rem .5rem;
 font-size:.86rem;background:#e2f4ee;color:#165246}
.review summary span{background:#fff0d6;color:#783e00}
details div{border-top:1px solid #d5dfe2;padding:.85rem 1rem}
p{margin:.45rem 0}
dl{display:flex;flex-wrap:wrap;gap:.45rem 1.25rem;margin:0 0 .5rem}
dl div{border:0;padding:0}dt{font-size:.85rem;color:#415e68}dd{margin:0;font-weight:650}
aside{background:#e5efef}
@media(max-width:30rem){main{margin-top:.8rem}summary span{display:block;width:fit-content;margin:.4rem 0 0}}
"""


def _card(row, duplicates, unindexed):
    hints = []
    if row["sessionId"] in duplicates:
        hints.append("Mehrere Exporte teilen eine Kennung. Vor einer Übernahme die Quelle im privaten Plan eindeutig auswählen.")
    if row.get("metadataOnly"):
        hints.append("Nur Metadaten vorhanden. Für die Wiederherstellung wird der passende Gesprächsexport benötigt.")
    elif not row["messages"]:
        hints.append("Kein sichtbarer Dialog. Zuerst eine vollständige, geschlossene Kopie beschaffen.")
    if row["issues"]:
        hints.append("Die Diagnose meldet Auffälligkeiten. Den Export schreibfrei prüfen und mit der Sicherung vergleichen.")
    if row["format"] == "codex" and row["sessionId"] in unindexed:
        hints.append("Im geprüften Index fehlt die Sitzung. Vor einer Indexreparatur die Zuordnung an einer Kopie nachweisen.")
    claude = row.get("claudeIndexIssues", [])
    if "sidechain" in claude:
        hints.append("Dieser Nebenverlauf ist kein eigenständiger Hauptdialog.")
    if "missing" in claude:
        hints.append("Im Claude-Index fehlt der Hauptdialog. Den Index an einer geschlossenen Kopie neu aufbauen.")
    if "project-mismatch" in claude or "copy-path-mismatch" in claude:
        hints.append("Projekt oder Dateipfad im Claude-Index passt nicht zur Kopie. Die Zuordnung nach dem Umzug prüfen.")
    if set(claude) - {"sidechain", "missing", "project-mismatch", "copy-path-mismatch"}:
        hints.append("Der Claude-Index ist nicht eindeutig bestätigt. Dialog, Anzahl und Sichtbarkeit abgleichen.")
    kind = "review" if hints else "clear"
    if not hints:
        hints.append("Vor der Übernahme eine Wiederherstellungsprobe an einer isolierten Kopie durchführen.")
    counts = [("Nachrichten", row["messages"]), ("Datensätze", row["records"]),
              ("Auffälligkeiten", sum(row["issues"].values()))]
    metrics = "".join(f"<div><dt>{label}</dt><dd>{n:d}</dd></div>" for label, n in counts)
    advice = "".join(f"<p>{text}</p>" for text in hints)
    source = row["source"] + 1
    card = (f'<details class="{kind}"><summary>Export {source:02d} · {FORMATS[row["format"]]}'
            f' <span>{FILTERS[kind]}</span></summary><div><dl>{metrics}</dl>{advice}</div></details>')
    return kind, card


def render(result, offset):
    diagnostics = result["diagnostics"]
    duplicates = set(diagnostics["duplicateSessions"])
    unindexed = set(diagnostics["unindexed"] or [])
    cards, counts = [], Counter()
    for row in result["items"]:
        kind, card = _card(row, duplicates, unindexed)
        cards.append(card)
        counts[kind] += 1
        counts["all"] += 1
    shown = len(cards)
    total = result["total"]
    overview = f"Einträge {offset + 1:d} bis {offset + shown:d} von {total:d}" if shown else (
        f"Keine Einträge auf dieser Seite. Insgesamt {total:d} Treffer.")
    controls = ""
    if shown:
        buttons = []
        for key, label in FILTERS.items():
            selected = " checked" if key == "all" else ""
            disabled = "" if counts[key] else " disabled"
            buttons.append(f'<input type="radio" name="scope" id="{key}"{selected}{disabled}>'
                           f'<label for="{key}">{label} ({counts[key]:d})</label>')
        controls = ('<fieldset><legend>Diese Seite filtern</legend>' + "".join(buttons)
                    + '<div>' + "".join(cards) + '</div></fieldset>')
    more = ""
    if result["next"] is not None:
        more = f'<p>Für die nächste Seite im Leseplan den Wert <code>offset</code> auf {result["next"]:d} setzen.</p>'
    html = f"""<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sitzungen prüfen</title><style>{STYLE}</style></head>
<body><main><header><p class="kicker">LOKALE KOPIE · NUR LESEN</p>
<h1>Sitzungen prüfen</h1><p>{overview}</p></header>
{controls}
<aside><h2>Wiederherstellung vorbereiten</h2>
<p>Die Exportnummer entspricht der Position in der Quellliste, beginnend bei 1.
Die Detailansicht zeigt die nächsten Prüfschritte. Diese Ansicht ändert keine Dateien.</p>
<p>Auch ein Export ohne Befund kann unvollständig sein. Originale behalten und
den wiederhergestellten Dialog vor dem Wechsel vergleichen.</p>{more}</aside>
</main></body></html>"""
    return dict(operation="list", presentation="html", html=html,
                htmlSha256=hashlib.sha256(html.encode("utf8")).hexdigest(),
                shown=shown, total=total, next=result["next"], writes=False, nativeResume=False)
