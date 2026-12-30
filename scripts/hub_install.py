"""Offline installation, resumable preparation and receipt-bound program updates."""
from pathlib import Path
import hashlib, json, os, shutil, uuid, sys

if __name__ == "__main__":
    if sys.version_info[:2] < (3, 12):
        sys.exit("Use Python 3.12 or later with SQLite support.")
    try:
        import sqlite3
    except ImportError:
        sys.exit("Use a Python installation with SQLite support.")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.modules["hub_install"] = sys.modules[__name__]

import transfer as t
import portable_layout as layout
from native import sha, require, clean
from sessions import read
import secure_io

ROOT=Path(__file__).resolve().parents[1]
NAME="codex-project-migration-and-recovery"
GEMINI="2e1e776ff2f706a0a4f06b53c82cdd1d073e7d72db8c48ee3c01ef42287cf830"
AGY="a96005a611213c9136a0d54c3b842076c2ee93ee7fd40455e24bd84da1203018"


def _verified_cache(folder, installation, program_at):
    """Recognize only bytecode reproduced from sibling source, never load a .pyc.

    RC5 could leave caches when started without -B. Keep them with the retained
    copy. A previous copy is compiled with its original absolute filename.
    """
    import importlib.util
    import marshal
    import re
    import struct
    t._ordinary(folder, directory=True)
    require(folder.relative_to(installation).as_posix() in ("scripts/__pycache__", "tests/__pycache__")
            and any(folder.iterdir()), "unexpected installation directory: " + folder.name)
    tag = re.escape(sys.implementation.cache_tag)
    for cache in folder.iterdir():
        name = cache.relative_to(installation).as_posix()
        match = re.fullmatch(r"([\w-]+)\." + tag + r"(?:\.opt-([12]))?\.pyc", cache.name)
        require(match, "unexpected file in bytecode cache: " + name)
        source = folder.parent / (match[1] + ".py")
        require(source.is_file(), "missing source for bytecode: " + name)
        data = secure_io.read_bytes(source, 8 << 20)
        filename = str(program_at / source.relative_to(installation))
        try:
            code = compile(data.decode("utf-8-sig"), filename, "exec", dont_inherit=True,
                           optimize=int(match[2] or 0))
        except (ValueError, SyntaxError, RecursionError):
            raise ValueError("unverifiable bytecode source: " + name) from None
        payload = marshal.dumps(code)
        require(t._ordinary(cache).st_size == len(payload) + 16,
                "unexpected bytecode size; preserve the cache outside the installation: " + name)
        raw = secure_io.read_bytes(cache, len(payload) + 16)
        # Timestamp caches may have different mtimes after transport. Only the
        # exact code, interpreter, flags and matching size or source hash count.
        flags = int.from_bytes(raw[4:8], "little")
        require(raw[:4] == importlib.util.MAGIC_NUMBER and raw[16:] == payload and
                (flags == 0 and raw[12:16] == struct.pack("<I", len(data)) or
                 flags in (1, 3) and raw[8:16] == importlib.util.source_hash(data)),
                "unverified bytecode; preserve and move the cache outside the installation: " + name)


def _tree(path, *, program_at=None):
    t._directory(path)
    out={}
    for folder,dirs,files in os.walk(path, onerror=lambda e: (_ for _ in ()).throw(e)):
        # Installation creates only directories implied by manifest files.
        # Even an empty new subtree represents later work.
        require(dirs or files,"unexpected empty directory in installation")
        if program_at is not None and "__pycache__" in dirs:
            _verified_cache(Path(folder)/"__pycache__", path, program_at)
            dirs.remove("__pycache__")
        for name in dirs:t._ordinary(Path(folder)/name,directory=True)
        for name in files:
            p=Path(folder)/name
            t._ordinary(p)
            out[p.relative_to(path).as_posix()]=sha(p)
    return out


def _digest(obj):
    return hashlib.sha256(t._json(obj)).hexdigest()


def _portable_part(part):
    # Reject device aliases including NUL.txt, COM¹ and "CON .txt" even when
    # a release is inspected on Linux before being transferred to Windows.
    stem=part.partition(".")[0].rstrip(" ").upper()
    return (part and not part.endswith((" ", ".")) and
            not any(ord(c)<32 or c in '<>:"/\\|?*' for c in part) and
            stem not in {"CON","PRN","AUX","NUL","CONIN$","CONOUT$"} and
            not (len(stem)==4 and stem[:3] in ("COM","LPT") and stem[3] in "0123456789¹²³"))


def _install_path(raw):
    if os.name=="nt" and isinstance(raw,str):
        require(all(_portable_part(q) for q in Path(raw).parts[1:]),
                "invalid path or reserved Windows name")
    return t._path(raw)


def _names(files):
    require(isinstance(files,dict) and files,"empty or invalid file index")
    seen=set()
    folders={}
    for name,value in files.items():
        require(isinstance(name,str),"invalid installation path")
        path=Path(name)
        key=name.casefold()
        require(path.parts and path.as_posix()==name and not path.anchor and
                all(_portable_part(part) for part in path.parts)
                and key not in seen and key not in folders and isinstance(value,str) and len(value)==64
                and all(c in "0123456789abcdef" for c in value),"invalid or duplicate installation path")
        for parent in path.parents:
            rel=parent.as_posix()
            require(rel.casefold() not in seen and folders.setdefault(rel.casefold(),rel)==rel,
                    "ambiguous installation directory")
        seen.add(key)


def _manifest():
    release=ROOT/"RELEASE.json"
    require(release.is_file(),"missing release index")
    t._ordinary(release)
    pin=sha(release)
    index=read(release)
    require(isinstance(index,dict) and index.get("name")==NAME
            and index.get("version")==__import__("migrate").VERSION,
            "release version mismatch")
    files=index.get("files")
    _names(files)
    if layout.STANDALONE and "LICENSE" in getattr(layout.release_scope,"RELEASE_PATHS",()):
        require(index.get("license")=="MIT" and "LICENSE" in files,"missing product license or license file")
    require("scripts/migrate.py" in files and "SKILL.md" in files and
            not any(n.casefold()=="release.json" for n in files), "incomplete or self-referencing release")
    for rel,digest in files.items():
        path=ROOT/rel
        require(path.is_file() and clean(path)==path,"missing or indirect release file: "+rel)
        t._ordinary(path)
        require(sha(path)==digest,"release file mismatch: "+rel)
    require(sha(release)==pin,"release changed during inspection")
    files["RELEASE.json"]=pin
    return files


def _client(paths,expected=None):
    for p in paths:
        if p and Path(p).is_file():
            try:
                f=clean(Path(p));digest=sha(f)
                return dict(path=str(f),sha256=digest,stage="verified" if digest==expected else
                            "changed" if expected else "present")
            except (OSError,ValueError):
                continue
    return dict(stage="not-found")


def portable():
    """Only inspect the running interpreter and the delivered program, never a client profile."""
    import importlib.util
    import platform
    import sys
    files = _manifest()
    packages = {}
    for name in ("cryptography","PIL"):
        packages[name] = importlib.util.find_spec(name) is not None
    if layout.STANDALONE:
        return dict(product="Universal Migration MegaHub",version=__import__("migrate").VERSION,
                    files=len(files),digest=_digest(files),release=files["RELEASE.json"],
                    **({"license":"MIT"} if "LICENSE" in getattr(layout.release_scope,"RELEASE_PATHS",()) else {}),
                    interpreter=platform.python_version(),system=sys.platform,packages=packages,
                    core=["session-index","workspace-review","export-review","capsule-inspect","install-review"],
                    optional={"exchange":["cryptography"],"capsule-images":["Pillow"],"files":["Git"]},
                    writes=False,externalToolsChecked=False)
    return dict(product="Universal Migration Hub", version=__import__("migrate").VERSION,
                files=len(files), digest=_digest(files), release=files["RELEASE.json"],
                interpreter=platform.python_version(), system=sys.platform, packages=packages,
                core=["session-index","skill-compare","capsule-inspect","install-review","original-matrix"],
                optional={"tool-map":["pinned hub-map-260.exe"], "exchange":["cryptography"], "bundle-check":["git"],
                          "reference-preview":["pinned Node.js","WSL Ubuntu-24.04","Rulesync"],
                          "backup-inspect":["engine-specific tools, see README.md"]},
                writes=False, externalToolsChecked=False)


def status():
    import rebuild, tool_map, host_discovery
    pins={name:spec[1] for name,spec in rebuild._PINS.items()}
    if not layout.STANDALONE:
        import repair
        pins.update(repair.BINARIES)
    observed=host_discovery.detect(pins=pins,extra_dirs=(layout.BACKUP,layout.DEPENDENCIES))
    if layout.STANDALONE:
        return dict(environment=observed,localOnly=True,accountChecked=False,
                    release=sha(ROOT/"RELEASE.json"),distribution="standalone",
                    skillLocations=dict(host_discovery.SKILL_LOCATIONS),
                    clients={key:observed["tools"].get(key,{"stage":"not-found"})
                             for key in ("codex","claude","gemini")})
    home=Path.home()
    local=home/"AppData/Local"
    runtimes=[ROOT.parent.parent/"Runtime",layout.DEPENDENCIES]
    clients={
        "codex":_client([shutil.which("codex"),home/".local/bin/codex.exe"]),
        "claude-code":_client([home/".local/bin/claude.exe",shutil.which("claude")]),
        "antigravity-cli":_client([r/"antigravity-1.6.4/agy.exe" for r in runtimes]+[
            local/"agy/bin/agy.exe",shutil.which("agy")],AGY),
        "antigravity-app":_client([local/"Programs/antigravity/Antigravity.exe"]),
        "gemini-cli":_client([r/"gemini-0.74.1/node_modules/@google/gemini-cli/bundle/gemini.js"
                               for r in runtimes]+[shutil.which("gemini")],GEMINI)}
    return dict(environment=observed,clients=clients,toolMap=_client([tool_map.RUNTIME],tool_map.PIN),backupTools=rebuild.inventory()["programs"],entry=str(ROOT/"scripts/migrate.py"),
                release=sha(ROOT/"RELEASE.json") if (ROOT/"RELEASE.json").is_file() else None,
                localOnly=True,accountChecked=False)


def _client_pin(client,dest):
    return _digest([client,str(dest),t._identity(dest.parents[2])])


def _client_destination(cfg,j,*,create=False,withdraw=False):
    """Only these fixed leaves may be published. Never stage in a discovery root."""
    import host_discovery
    require(layout.STANDALONE,"client installation requires the standalone distribution")
    require(set(cfg)<={"component","client","digest","clientPin","previous"}
            and cfg.get("component","program")=="program","invalid client installation fields")
    root,other=host_discovery.skill_roots(cfg["client"])
    home=root.parent.parent
    dest=root/NAME
    t._directory(home)
    require(os.name=="nt" or not home.stat().st_mode & 0o022,
            "user home must not be writable by others")
    if "clientPin" in cfg or create:
        require(cfg.get("clientPin")==_client_pin(cfg["client"],dest),"review this client and home first")
    for folder in (other,root):
        if folder is None or (folder==other and withdraw):
            continue
        for path in (folder.parent,folder):
            if not os.path.lexists(path):
                if not create or folder!=root:
                    break
                path.mkdir(mode=0o700)
            t._directory(path)
            require(os.name=="nt" or not path.stat().st_mode & 0o022,
                    "user skill path must not be writable by others")
        else:
            if folder==other:
                require(not os.path.lexists(folder/NAME),"skill already present at the other Codex location")
    existing=next(path for path in (root,root.parent,home) if os.path.lexists(path))
    require(existing.stat().st_dev==j.stat().st_dev,
            "choose a private journal on the same filesystem as the user skill")
    return dest


def _paths(p,*,action=None):
    cfg=p["installation"]
    require(type(cfg) is dict,"invalid installation options")
    j=_install_path(p["journal"])
    client="client" in cfg
    if client:
        require(set(p)=={"schema","owner","journal","installation"},"one client installation per plan")
        if action in ("install-stage","install-rollback"):
            require("clientPin" in cfg and "digest" in cfg,"review this client and release first")
        dest=_client_destination(cfg,j,withdraw=action=="install-rollback" and "previous" not in cfg)
    else:
        require(set(cfg)<={"target","bundle","sha256","digest","component","previous"}, "unknown installation field")
        dest=_install_path(cfg["target"])
    require(not (j.is_relative_to(ROOT) or ROOT.is_relative_to(j)), "journal overlaps installation source")
    protected=[ROOT,j]+[Path.home()/d for d in (".codex",".claude",".ssh",".gemini",".agents",
                                                    ".aws",".config",".gnupg",".antigravity")]
    protected.extend(Path(os.environ[k]).resolve() for k in ("CODEX_HOME","CLAUDE_CONFIG_DIR","GEMINI_CLI_HOME")
                     if os.environ.get(k))
    protected.extend(layout.profiles())
    require(not any(j.is_relative_to(q) or q.is_relative_to(j) for q in protected[2:]),
            "protected journal")
    # The sole exception is the exact default root for this client. The
    # journal, previous journal and all other profile fences stay intact.
    blocked=[ROOT,j]+[q for q in protected[2:] if not client or q!=dest.parent.parent]
    if client:
        for key,default in (("CODEX_HOME",".codex"),("CLAUDE_CONFIG_DIR",".claude"),
                            ("GEMINI_CLI_HOME",".gemini"),("AGY_DATA_DIR",".antigravity"),
                            ("XDG_CONFIG_HOME",".config")):
            if os.environ.get(key) and Path(os.environ[key])!=Path.home()/default:
                blocked.append(Path(os.environ[key]).resolve())
    require(not any(dest.is_relative_to(q) or q.is_relative_to(dest) for q in blocked),
            "protected or overlapping installation")
    if not client:
        t._directory(dest.parent)
    t._directory(j)
    if os.path.lexists(dest):
        t._directory(dest)
    if "previous" in cfg:
        previous=cfg["previous"]
        require(cfg.get("component","program")=="program" and type(previous) is dict
                and set(previous)=={"journal","digest"}, "program update requires the previous journal and digest")
        old=_install_path(previous["journal"])
        require(not any(old.is_relative_to(q) or q.is_relative_to(old) for q in [*protected,dest]),
                "protected or overlapping previous journal")
        t._directory(old)
    return cfg,j,dest


def _receipt(path):
    value=secure_io.read_json(path, maximum=65536, journal=True)
    require(type(value) is dict, "invalid installation receipt")
    return value


def _move(source,target):
    """Exclusive rename. A concurrent empty directory must never be replaced."""
    require(not os.path.lexists(target), "installation location in use")
    if os.name=="nt":
        source.rename(target)
    else:
        import ctypes
        libc=ctypes.CDLL(None,use_errno=True)
        require(hasattr(libc,"renameat2"), "exclusive rename unavailable on this system")
        # Linux renameat2(AT_FDCWD, ..., RENAME_NOREPLACE).
        if libc.renameat2(-100,os.fsencode(source),-100,os.fsencode(target),1):
            raise OSError(ctypes.get_errno(),"exclusive installation rename failed")


def _publish(path,value):
    temp=path.with_name("receipt-"+uuid.uuid4().hex+".tmp")
    secure_io.create_json(temp,value)
    _move(temp,path)


def _partial(folder,manifest,*,program_at=None,staging=False):
    """Check all existing files and all directory names, including empty ones."""
    t._directory(folder)
    allowed={q.as_posix() for name in manifest for q in Path(name).parents}
    current={}
    dirs=[]
    for parent,children,files in os.walk(folder,onerror=lambda e: (_ for _ in ()).throw(e)):
        if not staging and "__pycache__" in children:
            _verified_cache(Path(parent)/"__pycache__", folder, program_at or folder)
            children.remove("__pycache__")
        for name in children:
            p=Path(parent)/name
            t._ordinary(p,directory=True)
            rel=p.relative_to(folder).as_posix()
            if rel not in allowed:
                problem = "unexpected directory" if any(p.iterdir()) else "unexpected empty directory"
                raise ValueError(problem + " in installation: " + rel)
            dirs.append(rel)
        for name in files:
            p=Path(parent)/name
            t._ordinary(p)
            rel=p.relative_to(folder).as_posix()
            require(rel in manifest and sha(p)==manifest[rel],"later edits in incomplete installation: "+rel)
            current[rel]=manifest[rel]
    return current,_digest([current,sorted(dirs)])


def _prior(plan,folder,manifest):
    cfg=plan["installation"]
    previous=cfg["previous"]
    old=Path(previous["journal"])
    receipt=_receipt(old/"install-result.json")
    approved=_receipt(old/"approved-plan.json")
    if "pendingDigest" in receipt:
        require(receipt["pendingDigest"]==_digest(_receipt(old/"install-pending.json")),
                "previous installation journal changed; restore the original pending receipt")
    if "client" in cfg:
        destination=_client_destination(cfg,Path(plan["journal"]),withdraw=True)
        target=str(destination)
        state=_receipt(old/"install-pending.json")
        require(receipt.get("target")==target and receipt.get("client")==cfg["client"]
                and receipt.get("clientPin")==_client_pin(cfg["client"],destination)
                and receipt.get("approval")==state["approval"] and state["digest"]==previous["digest"]
                and state["identity"]==receipt["identity"],"unrelated previous client installation")
    else:
        target=cfg["target"]
    if "approval" not in receipt:
        import migrate
        # Older program receipts did not carry the target. Rebuild both
        # documented forms of the previous approval rather than guessing it.
        legacy=dict(schema=1,owner=plan["owner"],journal=str(old),
                    installation=dict(target=cfg["target"],digest=previous["digest"]))
        permitted={migrate.digest(legacy)}
        legacy["installation"]["component"]="program"
        permitted.add(migrate.digest(legacy))
        require(approved.get("plan") in permitted,"unbound legacy installation")
    require(approved["owner"]==plan["owner"] and receipt["component"]=="program"
            and receipt["digest"]==previous["digest"] and receipt["identity"]==t._identity(folder)
            and receipt.get("target",target)==target
            and receipt.get("approval",approved["plan"])==approved["plan"],
            "unrelated or replaced previous installation")
    if previous["digest"]==_digest(manifest):
        present,fingerprint=_partial(folder,manifest,program_at=Path(target))
        require(len(present)<len(manifest),"already complete, reuse the previous journal")
        return dict(operation="repair",fingerprint=fingerprint,missing=len(manifest)-len(present),
                    identity=receipt["identity"])
    fingerprint=_digest(_tree(folder,program_at=Path(target)))
    require(fingerprint==previous["digest"],"later edits or incomplete previous installation")
    return dict(operation="update",fingerprint=fingerprint,missing=0,identity=receipt["identity"])


def _prepare(child,manifest):
    present,_=_partial(child,manifest,staging=True)
    for name,pin in manifest.items():
        if name in present:
            continue
        target=child/name
        target.parent.mkdir(parents=True,exist_ok=True)
        clean(target.parent)
        # A stopped copy leaves only an unreferenced private temporary file
        # outside the package. Never publish or overwrite a partial member.
        tmp=child.parent/("member-"+uuid.uuid4().hex+".tmp")
        with clean(ROOT/name).open("rb") as src,tmp.open("xb") as dst:
            shutil.copyfileobj(src,dst)
            dst.flush()
            os.fsync(dst.fileno())
        require(sha(tmp)==pin,"source changed during installation")
        _move(tmp,target)


def _program(plan,action,j,dest,manifest,digest,*,preview=False,withdraw_only=False):
    previous = plan["installation"].get("previous")
    if previous and action != "install-review" and not preview:
        # The coordinator already owns the new journal. A prior uninstall and
        # this update must not both move the same previously installed tree.
        old = Path(previous["journal"])
        _receipt(old/"install-result.json")
        with t._lock(old, coordinator=True):
            return _program_locked(plan,action,j,dest,manifest,digest,preview,withdraw_only)
    return _program_locked(plan,action,j,dest,manifest,digest,preview,withdraw_only)


def _program_locked(plan,action,j,dest,manifest,digest,preview,withdraw_only):
    import migrate
    cfg=plan["installation"]
    rec=j/"install-result.json"
    pending=j/"install-pending.json"
    approval=migrate.digest(dict(plan,installation=dict(cfg,digest=digest)))
    exists=os.path.lexists
    saved=_receipt(rec) if exists(rec) else None
    state=_receipt(pending) if exists(pending) else None
    update="previous" in cfg
    client="client" in cfg
    storage=j if client else dest.parent
    if state:
        require(state["approval"]==approval and state["digest"]==digest and
                uuid.UUID(state["ticket"]).hex==state["ticket"],"different pending installation")
        ticket=state["ticket"]
        work=storage/(".hub-stage-"+ticket)
        child=work/"program"
        previous=storage/(".hub-before-"+ticket)
    if saved:
        if "pendingDigest" in saved:
            require(state and saved["pendingDigest"]==_digest(state),
                    "installation journal changed; restore the original pending receipt")
        if client:
            require(saved.get("client")==cfg["client"] and saved.get("clientPin")==cfg["clientPin"]
                    and saved.get("target")==str(dest) and saved.get("approval")==approval and state,
                    "foreign client installation receipt")
        require(saved["component"]=="program" and saved["digest"]==digest and
                saved.get("approval",approval)==approval and saved.get("target",str(dest))==str(dest)
                and (not update or state and state.get("prior")),"foreign installation receipt")
    retained=storage/(dest.name+".previous-"+(ticket if update and state else digest[:12]))
    if withdraw_only:
        require(saved and state and action=="install-rollback","completed installation required")
        retained=storage/(dest.name+".withdrawn-"+ticket)
    if saved and action=="install-rollback":
        # If interrupted after withdrawal, resume by restoring only the
        # verified previous tree. Never overwrite a replacement target.
        moved=exists(retained) and (not exists(dest) or update and not exists(previous))
        current=retained if moved else dest
        require(exists(current) and t._identity(current)==saved["identity"],
                "later edits, replacement or incomplete installation")
        present,_=_partial(current,manifest,program_at=dest)
        require(present==manifest,"later edits, replacement or incomplete installation; missing: "+
                next((rel for rel in manifest if rel not in present),""))
        if update:
            old=previous if exists(previous) else dest
            require(_prior(plan,old,manifest)==state["prior"],"previous installation changed")
        if client:
            require(_client_destination(cfg,j,withdraw=not update)==dest,"client location changed")
        restore=update and not withdraw_only
        if not moved:
            require(not exists(retained),"rollback location in use")
        if preview:
            return dict(operation="uninstall" if withdraw_only else "rollback", retained=str(retained),
                        restorePrevious=restore, previousCopy=str(previous) if update else None)
        if not moved:
            _move(dest,retained)
        if restore and exists(previous):
            _move(previous,dest)
        require(t._identity(retained)==saved["identity"] and _tree(retained,program_at=dest)==manifest,
                "withdrawn installation changed")
        if restore:
            require(_prior(plan,dest,manifest)==state["prior"],"restored previous installation changed")
        result=dict(withdrawn=True,retained=str(retained),restoredPrevious=restore)
        if update and withdraw_only:
            result["previousCopy"]=str(previous)
        return result
    if saved:
        if action=="install-review" and exists(dest) and saved["identity"]==t._identity(dest):
            members,_=_partial(dest,manifest)
            if len(members)<len(manifest):
                return dict(operation="repair-required",missing=len(manifest)-len(members),
                            previous=dict(journal=str(j),digest=digest),newJournalRequired=True)
        require(exists(dest) and saved["identity"]==t._identity(dest) and _tree(dest,program_at=dest)==manifest,
                "later edits, replacement or incomplete installation")
        return dict(saved,operation="installed") if action=="install-review" else saved
    if state:
        require(t._identity(work)==state["workIdentity"],"installation scratch changed")
        promoted=not exists(child)
        require(t._identity(dest if promoted else child)==state["identity"],"staged installation replaced")
        if promoted:
            require(_tree(dest,program_at=dest)==manifest,"later edits after interrupted activation")
        else:
            _partial(child,manifest,staging=True)
        if update:
            old=previous if exists(previous) else dest
            require(_prior(plan,old,manifest)==state["prior"],"previous installation changed")
        if not promoted and (not update or exists(previous)):
            require(not exists(dest),"unexpected occupied installation target")
    else:
        prior=_prior(plan,dest,manifest) if update else None
        if action=="install-review":
            return dict(operation=prior["operation"] if prior else "occupied" if exists(dest) else "install",
                        missing=prior["missing"] if prior else 0)
        require(action=="install-stage" and (update or not exists(dest)), "install only in a new location")
        ticket=uuid.uuid4().hex
        work=storage/(".hub-stage-"+ticket)
        child=work/"program"
        previous=storage/(".hub-before-"+ticket)
        work.mkdir(mode=0o700)
        child.mkdir(mode=0o700)
        state=dict(ticket=ticket,approval=approval,digest=digest,identity=t._identity(child),
                   workIdentity=t._identity(work),prior=prior)
        if update:
            state["previous"]=cfg["previous"]
        _publish(pending,state)
        promoted=False
    if action=="install-review":
        return dict(operation="resume",promoted=promoted)
    require(action=="install-stage","resume the installation before withdrawing it")
    if not promoted:
        _prepare(child,manifest)
        require(_tree(child)==manifest and t._identity(child)==state["identity"],"staged program changed")
        if client:
            require(_client_destination(cfg,j,create=True)==dest,"client location changed")
        if update and not exists(previous):
            require(_prior(plan,dest,manifest)==state["prior"],"previous installation changed")
            _move(dest,previous)
        try:
            _move(child,dest)
        except OSError:
            if update and not exists(dest) and _prior(plan,previous,manifest)==state["prior"]:
                _move(previous,dest)
            raise
    require(_tree(dest)==manifest and t._identity(dest)==state["identity"],"installed program changed")
    result=dict(component="program",digest=digest,files=len(manifest),identity=state["identity"],
                pendingDigest=_digest(state),
                target=str(dest),approval=approval,operation=state["prior"]["operation"] if update else "install")
    if client:
        result.update(client=cfg["client"],clientPin=cfg["clientPin"])
    result["stagingDirectory"]=str(work)
    if update:
        result["previousCopy"]=str(previous)
    _publish(rec,result)
    return result


def run(plan,action):
    require(action in ("install-review","install-stage","install-rollback"),"unknown installation action")
    cfg,j,dest=_paths(plan,action=action)
    component=cfg.get("component","program")
    require(component=="program","runtime package unavailable")
    manifest=_manifest()
    if "client" in cfg:
        header=(ROOT/"SKILL.md").read_text(encoding="utf-8").splitlines()
        require(header[:2]==["---","name: "+NAME] and "---" in header[2:],
                "standalone skill does not declare the expected client name")
    require("bundle" not in cfg and "sha256" not in cfg,"unexpected package")
    digest=_digest(manifest)
    if action!="install-review":
        require(digest==cfg.get("digest"),"unreviewed installation")
    result=_program(plan,action,j,dest,manifest,digest)
    if action=="install-review":
        result.update(component=component,files=len(manifest),digest=digest,occupied=os.path.lexists(dest))
        if "client" in cfg:
            result.update(client=cfg["client"],clientPin=_client_pin(cfg["client"],dest),target=str(dest))
    return result


def _journal_check(path, plan):
    # Reject redirected log/lock files before coordinator access. An interrupted
    # first acquisition can leave just the lock in an otherwise fresh journal.
    secure_io.private_directory(path)
    for name in ("migration.lock", "steps.jsonl"):
        file = path / name
        if os.path.lexists(file):
            secure_io.private_file(file, journal=True)
    approval = path / "approved-plan.json"
    if os.path.lexists(approval):
        require(_receipt(approval) == dict(plan=__import__("migrate").digest(plan), owner=plan["owner"]),
                "this journal belongs to a different plan or release")
    else:
        require(all(p.name == "migration.lock" for p in path.iterdir()), "choose a fresh, empty journal")


def installer(action, target, journal, previous=None, confirm=None):
    """JSON-free front end. Only a reviewed, action-specific pin authorizes writes."""
    import migrate
    require(layout.STANDALONE, "run this command from the extracted standalone package")
    require(action in ("install", "repair", "update", "rollback", "uninstall"), "unknown installation action")
    changing = action in ("repair", "update")
    withdrawal = action in ("rollback", "uninstall")
    require(changing == (previous is not None), "use --previous only and always for update or repair")
    manifest = _manifest()
    require(set(manifest) == set(layout.release_scope.RELEASE_PATHS) | {"RELEASE.json"},
            "unexpected release inventory; extract a fresh verified package")
    digest = _digest(manifest)
    cfg = dict(target=str(_install_path(target)), digest=digest)
    plan = dict(schema=1, owner="local-operator", journal=str(_install_path(journal)), installation=cfg)
    _, j, dest = _paths(plan)
    binding = None
    if changing:
        # Apply all profile, overlap and path checks before opening the previous receipt.
        cfg["previous"] = dict(journal=str(_install_path(previous)), digest="")
        _paths(plan)
        old = Path(cfg["previous"]["journal"])
        cfg["previous"]["digest"] = _receipt(old / "install-result.json")["digest"]
        require((cfg["previous"]["digest"] == digest) == (action == "repair"),
                "use repair for the same release and update for a different release")
    if withdrawal:
        require(os.path.lexists(j / "install-result.json"), "no completed installation in this journal")
        pending = _receipt(j / "install-pending.json")
        if pending.get("previous"):
            cfg["previous"] = pending["previous"]
        require(action != "rollback" or pending.get("prior") and pending["prior"]["operation"] == "update",
                "rollback requires a complete previous release; use uninstall to withdraw the current copy")
        _paths(plan)
    _journal_check(j, plan)

    if withdrawal:
        def withdraw(preview):
            _journal_check(j, plan)
            _paths(plan, action="install-rollback")
            return _program(plan, "install-rollback", j, dest, manifest, digest,
                            preview=preview, withdraw_only=action == "uninstall")
        details = withdraw(True)
        # Bind all reviewed retained/restore destinations, including legacy
        # receipts whose ticket is stored only in the pending journal.
        binding = dict(identity=_receipt(j / "install-result.json")["identity"], paths=details,
                       pending=_digest(pending))
    else:
        details = migrate.run(plan, "review")
        require(details["operation"] != "occupied", "target in use; choose a new location or review an update")
        require(details["operation"] != "repair-required", "use repair with a new journal and --previous")
        require(details["operation"] in (action, "resume", "installed"), "review the installation action")
        if changing:
            pending = j / "install-pending.json"
            binding = (_receipt(pending)["prior"] if os.path.lexists(pending)
                       else _prior(plan, dest, manifest))
            require(binding["operation"] == action, "previous action changed")

    token = _digest(dict(action=action, approval=migrate.digest(plan), prior=binding,
                         journal=t._identity(j), parent=t._identity(dest.parent)))
    report = dict(action=action, target=str(dest), journal=str(j), version=migrate.VERSION,
                  plan=token, files=len(manifest), writes=False)
    if "LICENSE" in getattr(layout.release_scope,"RELEASE_PATHS",()):
        report["license"]="MIT"
    if "previous" in cfg:
        report["previous"] = cfg["previous"]["journal"]
    if confirm is None:
        return dict(report, operation=details["operation"],
                    **{k: details[k] for k in ("missing", "retained", "restorePrevious", "previousCopy")
                       if k in details},
                    next="Review the paths and operation, then repeat with --confirm followed by plan.")
    require(confirm == token, "confirmation does not match this action, release, target or journal; preview again")
    if withdrawal:
        with t._lock(j, coordinator=True):
            require(_digest(_receipt(j / "install-pending.json"))==binding["pending"] and
                    withdraw(True)==details,
                    "withdrawal paths changed after confirmation; preview again")
            result = withdraw(False)
    else:
        result = migrate.run(plan, "install-stage", migrate.digest(plan))
    return dict(report, writes=True, result=result)


def _main():
    import argparse
    parser = argparse.ArgumentParser(description="Review a local installation. Writes require --confirm PLAN.")
    parser.add_argument("action", choices=("install", "update", "repair", "rollback", "uninstall"))
    parser.add_argument("--target", required=True, help="absolute local program directory")
    parser.add_argument("--journal", required=True, help="existing private directory for this operation")
    parser.add_argument("--previous", help="previous installation journal for repair or update")
    parser.add_argument("--confirm", metavar="PLAN", help="action-specific digest from the preview")
    try:
        result = installer(**vars(parser.parse_args()))
    except (OSError, ValueError, KeyError, TypeError, ImportError, AttributeError) as error:
        if isinstance(error, FileNotFoundError):
            message = "A required path is missing. Check the package, target parent and journal directories."
        elif isinstance(error, OSError):
            message = "Cannot access or move installation files. Check permissions and close active copies."
        elif isinstance(error, ValueError):
            message = str(error)
        else:
            message = "Invalid installation receipt or incomplete package. Keep the existing files for review."
        print(json.dumps(dict(error=message)), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
