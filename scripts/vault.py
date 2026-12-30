"""Private, local incremental snapshots. Reuse the pinned restic executable and key discipline."""
import json, os, re, shutil, tempfile, uuid
from pathlib import Path
import hub_install, rebuild, transfer as t
from native import require, sha
import secure_io


def read(path):
    return secure_io.read_json(path, maximum=256 << 20, journal=True)


def paths(plan):
    s = plan["vault"]
    require(s.get("quiescent") is True and s.get("reviewed") is True,
            "release writers and review the authorized source first")
    require(set(s) <= {"quiescent","reviewed","source","repository","key","target","snapshot",
                       "select","sourceDigest","expected","line"}, "unsupported vault field")
    j=t._path(plan["journal"])
    repo,key=[t._path(s[n]) for n in ("repository","key")]
    endpoints=[t._path(s[n]) for n in ("source","target") if n in s]
    require(len(endpoints)==1, "one source or one new target required")
    endpoint=endpoints[0]
    require(key.name.endswith(".megahub-key") and key.parent not in (repo.parent,j.parent,endpoint.parent),
            "store the private recovery key separately")
    require(re.fullmatch(r"[a-zA-Z0-9._-]{1,80}",s["line"]), "invalid backup line")
    roots=[repo,key,j,endpoint]
    protected=[Path.home()/n for n in (".codex",".gemini",".claude",".ssh",".gnupg",".aws",".agents")]
    for i,p in enumerate(roots):
        t._directory(p.parent)
        require(not any(p.is_relative_to(q) or q.is_relative_to(p)
                        for q in roots[:i]+protected),"overlapping or live profile paths")
    token=t._digest(t._json([plan["owner"],s["line"]]))
    return s,repo,key,j,endpoint,token


# Dependency manifests are data, even in nested projects. Keep Git metadata
# and all unidentified lock files under the live-writer exclusion.
_PACKAGE_LOCKS = {"cargo.lock", "uv.lock", "poetry.lock", "yarn.lock", "gemfile.lock",
                  "composer.lock", "flake.lock", "pipfile.lock", "pdm.lock", "bun.lock",
                  "pubspec.lock", "mix.lock", "podfile.lock"}


def _live_lock(name):
    p = Path(name.casefold())
    return (p.name.endswith((".lck", ".pid")) or
            p.name.endswith(".lock") and (".git" in p.parts or p.name not in _PACKAGE_LOCKS))


def scan(root):
    t._directory(root)
    entries=t._scan([root])
    files={name:v[2] for (_,name),v in entries.items() if v}
    require(files,"empty backup")
    require(not any(Path(n).name.lower() in (".env","auth.json","credentials.json","cookies","id_rsa")
                    or n.lower().endswith((".megahub-key","-wal","-shm",".pem",".pfx")) or _live_lock(n)
                    for n in files), "remove secrets, live databases and locks first")
    # Every nonempty folder is implied by a child. Include the otherwise
    # invisible leaf directories without changing existing file-only pins.
    parents={Path(name).parent.as_posix() for _,name in entries}
    files.update({name+"/":None for (_,name),v in entries.items() if v is None and name not in parents})
    return files


def file_count(entries):
    return sum(value is not None for value in entries.values())


def fingerprint(files):
    return t._digest(t._json(files))


def _stage(dest,root,chosen):
    # Keep even an interrupted copy private. copytree would inherit source modes.
    root.mkdir(mode=0o700)
    for rel,digest in chosen.items():
        path=root/rel
        directory=path if digest is None else path.parent
        parent=root
        for part in directory.relative_to(root).parts:
            parent=parent/part
            parent.mkdir(mode=0o700,exist_ok=True)
        if digest is not None:
            shutil.copy2(dest/rel,path)
    require(scan(root)==chosen,"restore conflict")


def run(plan,action):
    s,repo,key,j,endpoint,token=paths(plan)
    source="source" in s
    if source:
        require(not set(s)&{"select","snapshot","expected"},"backup fields only")
        data=scan(endpoint)
        digest=fingerprint(data)
        if action=="vault-review":
            return dict(engine="restic",fileCount=file_count(data),sourceDigest=digest,new=not repo.exists())
        require(action=="vault-backup" and digest==s.get("sourceDigest"),"source changed since review")
    else:
        snapshot=s["snapshot"]
        require(re.fullmatch("[a-f0-9]{64}",snapshot) and re.fullmatch("[a-f0-9]{64}",s["expected"]),
                "explicit snapshot and receipt required")
        only=s.get("select",[])
        require(isinstance(only,list) and all(
            isinstance(v,str) and re.fullmatch(r"[\w. ()-]+(?:/[\w. ()-]+)*",v)
            and not set(v.split("/"))&{".",".."} for v in only)
            and len(only)==len(set(only)),"select literal relative files")
        if action=="vault-review":
            return dict(engine="restic",snapshot=snapshot,selection=len(only),occupied=os.path.lexists(endpoint))
        require(action in ("vault-restore","vault-rollback"), "invalid destination action")
    t._directory(j)
    receipt=j/"restic-verified.json"
    prepared=j/"restic-prepared.json"
    for record in (receipt,prepared):
        if os.path.lexists(record):
            secure_io.private_file(record, journal=True)
    binding=fingerprint(plan)
    pending=None
    if prepared.exists():
        pending=read(prepared)
        require(not source and pending.get("plan")==binding and pending.get("snapshot")==snapshot
                and pending.get("parent")==t._identity(endpoint.parent)
                and (not receipt.exists() or read(receipt)==pending),"restore journal conflict")
        # Older prepared receipts identify the stage by the plan digest alone.
        name=pending.get("stage",".vault-"+binding)
        require(isinstance(name,str) and (name==".vault-"+binding or
                re.fullmatch(r"\.vault-[a-f0-9]{32}",name)),"invalid restore stage")
        stage=endpoint.parent/name
    elif receipt.exists() and not source:
        # Earlier releases wrote a final receipt only.
        require("plan" not in read(receipt),"missing restore preparation")
    if action=="vault-rollback":
        require((receipt.is_file() or pending) and endpoint.is_dir(), "restore receipt and target required")
        saved=pending or read(receipt)
        current=scan(endpoint)
        require(saved["snapshot"]==snapshot and saved["files"]==current
                and (set(current)==set(only) if only else fingerprint(current)==s["expected"])
                and t._identity(endpoint)==saved["identity"], "changed restore, keep the target")
        quarantine=endpoint.with_name(endpoint.name+".withdrawn-"+snapshot[:12])
        require(not os.path.lexists(quarantine),"rollback path occupied")
        hub_install._move(endpoint,quarantine)
        return dict(withdrawn=True,retained=str(quarantine))
    with tempfile.TemporaryDirectory(dir=j) as tmp:
        if not os.path.lexists(key):
            require(source and not os.path.lexists(repo),"recovery key required")
            rebuild._write_key(key,token)
        password=rebuild._read_key(key,token)
        native=rebuild._native("restic",Path(tmp),repo,password)
        if not os.path.lexists(repo):
            require(source,"repository missing")
            repo.mkdir(mode=0o700)
            native("init")
        t._directory(repo)
        t._ordinary(repo/"config")
        if source:
            if receipt.exists():
                saved=read(receipt)
                require(saved["digest"]==digest,"journal conflict")
                snapshot=saved["snapshot"]
                summary=saved["summary"]
            else:
                rows=native("backup","--json","--host","offline","--tag",s["line"],".",cwd=endpoint)
                last,=[r for r in map(json.loads,rows.splitlines()) if r.get("message_type")=="summary"]
                snapshot=last["snapshot_id"]
                summary={k:last.get(k) for k in ("data_added","files_new","files_changed","files_unmodified")}
            require(re.fullmatch("[a-f0-9]{64}",snapshot),"invalid snapshot")
        native("check","--read-data")
        # Always verify the full tree before extracting a subset.
        dest=Path(tmp)/"cold"
        native("restore",snapshot,"--target",str(dest),"--verify")
        back=scan(dest)
        if source:
            require(back==data==scan(endpoint),"source or cold restore drift")
            result=dict(snapshot=snapshot,digest=digest,files=file_count(data),summary=summary,verified=True)
            if not receipt.exists():hub_install._publish(receipt,result)
            return result
        require(fingerprint(back)==s["expected"],"receipt mismatch")
        if only:
            require(set(only)<=back.keys(),"selection not present")
        chosen={k:back[k] for k in only} if only else back
        if receipt.exists() and not pending:
            saved=read(receipt)
            require(saved["snapshot"]==snapshot and saved["files"]==chosen==scan(endpoint)
                    and saved["identity"]==t._identity(endpoint),
                    "later target change")
        else:
            if not pending:
                require(not os.path.lexists(endpoint),"new target required")
                parent=t._identity(endpoint.parent)
                # Never reuse or remove a partial copy without a prepared receipt.
                stage=endpoint.parent/(".vault-"+uuid.uuid4().hex)
                _stage(dest,stage,chosen)
                pending=dict(files=chosen,identity=t._identity(stage),snapshot=snapshot,
                             parent=parent,plan=binding,stage=stage.name)
                hub_install._publish(prepared,pending)
            require(read(prepared)==pending and pending["files"]==chosen
                    and t._identity(endpoint.parent)==pending["parent"],"restore journal conflict")
            if not os.path.lexists(endpoint):
                require(not receipt.exists() and os.path.lexists(stage)
                        and t._identity(stage)==pending["identity"] and scan(stage)==chosen,
                        "changed or missing prepared restore")
                hub_install._move(stage,endpoint)
            require(not os.path.lexists(stage) and t._identity(endpoint)==pending["identity"]
                    and scan(endpoint)==chosen,"later target change")
            if not receipt.exists():
                hub_install._publish(receipt,pending)
        return dict(verified=True,files=file_count(chosen),snapshot=snapshot,selective=bool(only))
