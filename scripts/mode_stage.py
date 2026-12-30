"""Move detached routing metadata. Reopen it with the original Skein reader."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

import continuity as ct
import mode_compare
import resources
import transcript_tools
import transfer
from native import require, sha

# An offline cc-switch-shaped interchange. It must not be used as a live profile.
# Synthetic .invalid markers retain the native/gateway distinction without URLs.
_TIERS = {k: "ANTHROPIC_DEFAULT_" + k.upper() + "_MODEL" for k in mode_compare._TIERS}
_READ = """
import sys, json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from skein.providers import load_modes
rows = load_modes(Path(sys.argv[2]))
print(json.dumps([dict(id=m.id, name=m.name, app_type=m.app_type,
 is_current=m.is_current, is_official=m.is_official, tier_models=m.tier_models)
 for m in rows],ensure_ascii=True,allow_nan=False))
"""


def _create(path, rows):
    ct.newfile(path, b"")
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, settings_config TEXT,"
                    " is_current INTEGER, PRIMARY KEY (app_type,id))")
        for r in rows:
            env = {_TIERS[t]: v for t,v in r["tier_models"].items()}
            if not r["is_official"]:
                env["ANTHROPIC_BASE_URL"] = "https://offline.invalid"
            con.execute("INSERT INTO providers VALUES (?,?,?,?,?)", (r["id"], r["app_type"],
                        r["name"], json.dumps({"env":env},sort_keys=True), int(r["is_current"])))
        con.commit()
        require(con.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "mode copy incomplete")
    finally:
        con.close()


def _read(package, path, rows):
    transfer._ordinary(path)
    r = subprocess.run([sys.executable, "-I", "-B", "-S", "-X", "utf8", "-c", _READ,
                        str(package), str(path)], cwd=path.parent, capture_output=True, timeout=15,
                       env={"HOME":str(path.parent),"USERPROFILE":str(path.parent), **{k:os.environ[k] for k in ("SystemRoot","WINDIR","TEMP","TMP") if k in os.environ}})
    require(not r.returncode and ct.encode(ct.unpack(r.stdout)) == ct.encode(rows),
            "Skein cannot represent this mode snapshot")


def run(plan, action):
    require(set(plan) == {"owner","schema","journal","modeTransfer"} and
            action in ("modes-review","modes-stage"), "separate mode transfer required")
    c = plan["modeTransfer"]
    require(type(c) is dict and c.keys()-{"sha256","before"} == {"closed","root","snapshot"}
            and c["closed"] is True, "closed snapshots only")
    root,j = map(ct._detached_folder, (c["root"],plan["journal"]))
    require(not (j.is_relative_to(root) or root.is_relative_to(j)), "overlapping paths")
    resources._owned(root,plan["owner"])
    out = j/"routing-copy"
    require(not os.path.lexists(out), "use a fresh journal")
    assets = []
    for field in ("before","snapshot"):
        if field in c:
            ref = c[field]
            require(type(ref) is dict and set(ref)=={"path","sha256"}, "pinned exports required")
            assets.append(dict(ref, kind="skein-modes" if field=="snapshot" else "skein-modes-before"))
    state = ct._observations({"assets":assets}, root)
    rows = state["skein-modes"]
    delta = mode_compare.compare_modes(state.get("skein-modes-before",[]), rows)
    require(all(r["is_official"] or "official" not in r["id"].lower() for r in rows),
            "inconsistent gateway classification")
    raw = ct.encode(rows)
    pin = ct.digest(raw)
    require(len(raw)<=65536 and ("sha256" not in c or c["sha256"]==pin), "mode export changed")
    folder = ct.layout.RUNTIME/"transcript28"
    package, proof = transcript_tools._installed("skein", folder)
    result = dict(sha256=pin, modes=len(rows), change=delta, original=proof, writes=False,
                  profileChanged=False, credentials=False, endpoints=False, scope="offline-routing-metadata")
    if action=="modes-review":
        return result
    require(c.get("sha256")==pin, "review and bind the portable modes")
    with tempfile.TemporaryDirectory(dir=j) as tmp:
        stage=Path(tmp)/"modes"
        stage.mkdir(mode=0o700)
        db=stage/"offline.sqlite"
        _create(db, rows)
        before=sha(db)
        _read(package,db,rows)
        ct.newfile(stage/"modes.json",raw)
        require(sha(db)==before and sha(stage/"modes.json")==pin and
                ct._observations({"assets":assets},root)==state and not os.path.lexists(out),
                "mode readback changed")
        stage.rename(out)
    _read(package,out/"offline.sqlite",rows)
    return dict(result,writes=True,reopened=True,sqliteSha256=before,artifact="routing-copy/modes.json")
