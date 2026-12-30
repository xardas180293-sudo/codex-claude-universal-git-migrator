"""Preview native agent tool schemas. No values, tools, profiles or command execution."""
import portable_layout as layout
import json
from pathlib import Path
import re
import subprocess

from native import windows_root, clean, require, sha
import transfer

PIN = "754069c3033242c40edec2a4e3b4100e5f1830e7d237078c3aa1eb87418bc2d1"
REV = "9ab2650bd62b85f5d5a64697409ec88eac36ef50"
HOSTS = ("codex", "claude", "gemini")
IDENT = re.compile("[A-Za-z_][A-Za-z0-9_-]{0,79}")
RUNTIME = layout.DEPENDENCIES / "hub-map-260.exe"


def run(plan, action):
    cfg = plan.get("toolMap")
    require(action == "tool-map" and type(cfg) is dict and set(cfg)-{"runtime"} == {"from","to","calls"}
            and ("runtime" not in cfg or type(cfg["runtime"]) is str)
            and cfg["from"] in HOSTS and cfg["to"] in HOSTS and type(cfg["calls"]) is list
            and 0 < len(cfg["calls"]) <= 256, "explicit tool schemas required")
    calls = []
    for row in cfg["calls"]:
        require(type(row) is dict and set(row) == {"name","fields"} and type(row["fields"]) is list
                and len(row["fields"]) <= 64 and all(type(k) is str and IDENT.fullmatch(k)
                for k in [row["name"], *row["fields"]]) and len(set(row["fields"])) == len(row["fields"]),
                "only unique field names allowed")
        calls.append([cfg["from"], cfg["to"], row["name"], row["fields"]])
    windows_root("The pinned tool mapper")
    path = Path(cfg.get("runtime", RUNTIME))
    require(re.fullmatch(r"[a-zA-Z]:",path.drive), "local drive required")
    exe = clean(path)
    require(exe.name == RUNTIME.name and not str(exe).startswith("\\\\"), "local mapping runtime required")
    if exe != RUNTIME:
        require(list(exe.parent.iterdir()) == [exe], "use a dedicated runtime directory")
    transfer._ordinary(exe)
    require(sha(exe) == PIN, "mapping runtime drift")
    results = _invoke(exe, calls)
    reverse = [[dst,src,name,list(fields)] for (src,dst,_,_),(name,fields) in zip(calls,results,strict=True)]
    restored = _invoke(exe, reverse)
    items = []
    for call,(name,fields),(back,positions) in zip(calls,results,restored,strict=True):
        renamed = {call[3][i]:field for field,i in fields.items() if call[3][i]!=field}
        order = list(fields.values())
        recovered = sum(call[3][order[i]] == key for key,i in positions.items())
        items.append(dict(name=name, fields=list(fields), renamed=renamed,
                          changed=name!=call[2] or bool(renamed), restoredFields=recovered,
                          nameRestored=back==call[2], reversible=back==call[2] and recovered==len(order)))
    return dict(items=items, revision=REV, runtimeSha256=PIN, executedCalls=0, targetSupportVerified=False)


def _invoke(exe,calls):
    system_root = windows_root("The pinned tool mapper")
    require(sha(exe) == PIN, "mapping runtime drift")
    try:
        proc = subprocess.run([exe], cwd=exe.parent, input=json.dumps(calls).encode(), capture_output=True,
                              timeout=10, env={"SystemRoot": system_root, "WINDIR": system_root})
    except subprocess.TimeoutExpired:
        raise ValueError("tool schema preview timed out") from None
    require(not proc.returncode and sha(exe)==PIN, "mapping failed")
    results = json.loads(proc.stdout)
    for call,(name,fields) in zip(calls,results,strict=True):
        require(sorted(fields.values()) == list(range(len(call[3]))), "field lost or duplicated")
    return results
