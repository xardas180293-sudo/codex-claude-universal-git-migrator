"""Assign an actual converted Codex rollout in a disposable, offline app-server profile."""
import contextlib
import io
import os
from pathlib import Path
import tempfile

import continuity as ct
import native
import sessions
import transfer
from native import clean, identity, require, sha


def _empty_project(cwd):
    transfer._directory(cwd)
    require(cwd != Path(cwd.anchor) and not any(cwd.iterdir()), "empty detached project required")
    require(not any(part.casefold() in (".codex", ".claude", ".git", ".agents") for part in cwd.parts)
            and not any(os.path.lexists(parent / name) for parent in cwd.parents
                        for name in (".codex", ".git", ".claude")), "project under client or repository")


def review(plan):
    import client_matrix
    spec, cfg = plan["offlineProject"], plan["continuity"]
    require(type(spec) is dict and set(spec) == {"cli", "cliSha256"}, "offline project binding")
    require(cfg.get("offline") is True and len(cfg["sessions"]) == 1, "one offline session required")
    row, = cfg["sessions"]
    require(row.get("renderer") == "teleporter" and row["from"] == "claude_code" and row["to"] == "codex",
            "offline project requires a Claude to Codex teleport")
    cwd = client_matrix._detached(cfg["cwd"], client_matrix._profiles())
    _empty_project(cwd)
    binary = native.launcher(spec["cli"], spec["cliSha256"])
    transfer._ordinary(binary)
    return dict(clientSha256=spec["cliSha256"], cwd=str(cwd), verified=False,
                liveProfile=False, modelTurn=False, retainedProfile=False)


def verify(plan, converted, proof):
    import handoff
    import transcript_tools
    cfg = plan["continuity"]
    row, = converted["sessions"]
    sid = identity(row["targetId"])
    journal = clean(plan["journal"])
    rollout = sessions.under(journal / "delivery" / identity(row["logical"]), row["relative"])
    require(row["route"] == "teleporter" and sha(rollout) == row["nativePin"], "changed projection")
    runtime, _ = ct.reg(cfg)
    # A previous probe profile is never reused, even on a repeated conversion.
    with tempfile.TemporaryDirectory(dir=journal, prefix="project-probe-") as directory:
        base = clean(directory)
        handoff._private(base, create=True, inherit=True)
        request = dict(projectProbe=True, tools=str(runtime / "transcript28"), cli=plan["offlineProject"]["cli"],
                       pin=proof["clientSha256"], cwd=proof["cwd"], sid=sid, source=str(rollout),
                       sourcePin=row["nativePin"])
        result = transcript_tools._call(request, base)
    require(result["verified"] is True and result["threadId"] == sid
            and result["cwd"] == proof["cwd"] and sha(rollout) == row["nativePin"], "invalid project proof")
    return dict(proof, **result)


def probe(request):
    """Run only inside the isolated renderer worker with no inherited application profile."""
    import sys
    import desktop
    import transcript_tools
    require(sys.flags.isolated and sys.flags.no_site, "isolated process required")
    package, receipt = transcript_tools._installed("teleporter", Path(request["tools"]))
    binary = native.launcher(request["cli"], request["pin"])
    base, cwd = clean(Path.cwd()), clean(request["cwd"])
    _empty_project(cwd)
    require(not any(base.iterdir()), "fresh probe directory required")
    env = ct.workspace_env(base)
    home = Path(env["CODEX_HOME"])
    ct.newfile(home / "config.toml", b'model_provider="offline"\n[model_providers.offline]\n'
               b'name="Offline"\nbase_url="http://127.0.0.1:1/v1"\nwire_api="responses"\n')
    sid = identity(request["sid"])
    path = ct.rollout(base, sid)
    ct.newfile(path, clean(request["source"]).read_bytes())
    require(sha(path) == request["sourcePin"], "changed rollout")
    sys.path.insert(0, str(package))
    import claude_sessions as upstream

    def checked(thread, project):
        require(thread["id"] == sid and native.norm(thread["cwd"]) == cwd
                and native.norm(thread["path"]) == path and thread["modelProvider"] == "offline"
                and thread.get("projectId") == project, "thread project mismatch")

    class Client:
        # Refuse even a request to resume: a new offline rollout must be
        # independently readable before the assignment, without model access.
        def rpc(self, method, params):
            require(method in ("thread/read", "project/create", "thread/metadata/update"),
                    "only detached project operations permitted")
            return rpc.call(method, **params)

    with native.server(binary, home, cwd, isolated_env=env) as rpc:
        thread = rpc.read(sid)
        checked(thread, None)
        with contextlib.redirect_stdout(io.StringIO()):
            project = upstream.assign_codex_project(Client(), sid, thread["cwd"], None)
        key = project["id"]
        require(type(key) is str and key and len(project["roots"]) == 1 and
                native.norm(project["roots"][0]["path"]) == cwd, "wrong project root")
        checked(rpc.read(sid), key)
    # Reopen through the existing desktop project verifier. It checks the
    # native project roots and rejects any other thread assigned to the project.
    ctx = dict(keys={label: ["global", label] for label in desktop.SINGLE_PROJECT},
               members=[sid], projectId=key)
    require(desktop.is_single(ctx["keys"]), "desktop contract changed")
    desktop.project_root(dict(home=str(home), desktop=ctx, thread=sid,
                              repository=str(cwd), **{"from": str(cwd)}), binary, cwd)
    with sessions.readonly(sessions.profile(home)) as db:
        db.execute("pragma trusted_schema=off")
        rows = db.execute("select project_id,cwd from threads where id=?", (sid,)).fetchall()
        require(len(rows) == 1 and rows[0][0] == key and native.norm(rows[0][1]) == cwd,
                "assignment was not persisted")
    with native.server(binary, home, cwd, isolated_env=env) as rpc:
        checked(rpc.read(sid), key)
    require(sha(binary) == request["pin"], "client changed")
    _empty_project(cwd)
    return dict(projectId=key, threadId=sid, cwd=str(cwd), verified=True, reopened=True,
                databaseVerified=True, upstreamRevision=receipt["revision"])
