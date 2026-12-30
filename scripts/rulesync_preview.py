"""Read back the original Rulesync converter in a disposable, offline project."""
import inspect
import re
import os
from native import windows_root
from pathlib import Path, PurePosixPath
import subprocess
import tempfile

import configuration as cfg
import portable_layout as layout
import sys
from resources import _check, _direct, _sha

_RUNTIME = "87fe9c47477905b7ed80e572bac9fcee960388069256ffbc76f6f8ef6f8254a4"
_NODE = "a7ec1b37e6ff9d187e4198c5b6df9a4eb1c74dd31804fb3bac55cc4ceca1ac01"


def _isolated():
    # Sent as trusted Python source on stdin. No project code or shell interpolation.
    import ctypes as c
    import errno
    import hashlib
    import os
    from pathlib import Path
    import sys

    root, tmp, node_sha, *args = sys.argv[1:]
    if os.uname().machine != "x86_64" or Path.cwd() != Path(tmp):
        raise RuntimeError("unexpected runtime")
    for node in (Path.home()/".local/opt/node-v24.22.3-linux-x64/bin/node",
                 Path("/usr/local/bin/node"), Path("/usr/bin/node")):
        if not node.is_file() or node.resolve(strict=True) != node:
            continue
        with node.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == node_sha:
                break
    else:
        raise RuntimeError("pinned Linux Node required")
    lib = c.CDLL(None, use_errno=True)

    def check(code):
        if code < 0:
            raise OSError("isolation unavailable")
        return code

    class Rule(c.Structure):
        _pack_ = 1
        _fields_ = [("access", c.c_uint64), ("parent", c.c_int32)]

    # Landlock ABI 3 covers TRUNCATE. Node can read the pinned package, write
    # only in the scratch tree and execute no other program.
    if check(lib.syscall(444, 0, 0, 1)) < 3:
        raise OSError("Landlock ABI 3 required")
    mask = (1 << 15) - 1
    fd = check(lib.syscall(444, c.byref(c.c_uint64(mask)), 8, 0))

    def grant(path, access):
        handle = os.open(path, os.O_PATH | os.O_CLOEXEC)
        check(lib.syscall(445, fd, 1, c.byref(Rule(access, handle)), 0))
        # Keep DrvFS directory identities stable across exec on WSL.
        if path in (root, tmp):
            os.set_inheritable(handle, True)
        else:
            os.close(handle)

    grant(node, 5)
    grant(root, 12)
    grant(tmp, mask & ~(1 | 64 | 512 | 1024 | 2048 | 4096))
    for name in "libdl.so.2 libstdc++.so.6 libm.so.6 libgcc_s.so.1 libpthread.so.0 libc.so.6".split():
        grant("/lib/x86_64-linux-gnu/" + name, 4)
    grant("/lib64/ld-linux-x86-64.so.2", 5)
    grant("/dev/null", 6)
    sec = c.CDLL("libseccomp.so.2")
    sec.seccomp_init.restype = c.c_void_p
    ctx = c.c_void_p(sec.seccomp_init(0x7fff0000))
    if not ctx.value:
        raise OSError("seccomp unavailable")
    for name in (b"connect bind listen accept accept4 socket socketpair sendto ptrace "
                 b"process_vm_readv process_vm_writev io_uring_setup").split():
        nr = check(sec.seccomp_syscall_resolve_name(name))
        check(sec.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, nr, 0))
    check(lib.prctl(38, 1, 0, 0, 0))
    check(lib.syscall(446, fd, 0))
    os.close(fd)
    check(sec.seccomp_load(ctx))
    for probe, mode in [("/etc/os-release", "rb"), (root + "/package.json", "r+b")]:
        try:
            open(probe, mode).close()
        except PermissionError:
            continue
        raise RuntimeError("files not isolated")
    if lib.socket(2, 1, 0) != -1 or c.get_errno() != errno.EPERM:
        raise RuntimeError("network not isolated")
    os.chdir(tmp + "/project")
    env = dict(HOME=tmp + "/home", TMPDIR=tmp + "/tmp", OPENSSL_CONF=tmp + "/openssl.cnf",
               LANG="C.UTF-8", PATH="/nonexistent", CI="1", NO_COLOR="1")
    os.execve(node, [str(node), root + "/node_modules/rulesync/dist/cli/index.js", *args], env)


def _tree(folder):
    result = {}
    pending = [folder]
    while pending:
        for path in _direct(pending.pop(), True).iterdir():
            if path.is_dir():
                pending.append(_direct(path, True))
            else:
                result[path.relative_to(folder).as_posix()] = _sha(path)
    return result


def _invoke(box, args=("convert","--from","claudecode","--to","codexcli","--features","rules,skills")):
    _check(os.name == "nt" or sys.platform == "linux", "requires Linux x86_64 or Windows with WSL")
    runtime = layout.RUNTIME / "config28/4/runtime"
    _check(runtime.is_dir(), "install the pinned Rulesync tree under MEGAHUB_RUNTIME/config28/4/runtime")
    _check(cfg._plan_digest(_tree(runtime)) == _RUNTIME, "Rulesync runtime drift")

    def linux(path):
        _check(len(path.drive) == 2 and path.drive[0].isalpha(), "WSL drive expected")
        return "/mnt/" + path.drive[0].lower() + path.as_posix()[2:]

    program = inspect.getsource(_isolated) + "\n_isolated()\n"
    if os.name == "nt":
        wsl = Path(windows_root("Rulesync via WSL"))/"System32/wsl.exe"
        command = [wsl, "-d", "Ubuntu-24.04", "--exec", "/usr/bin/env", "-i", "PATH=/usr/bin:/bin",
                   "LANG=C.UTF-8", "/usr/bin/python3", "-I", "-B", "-S", "-", linux(runtime), linux(box)]
        env = {k:v for k,v in os.environ.items() if k.upper() in ("WINDIR", "SYSTEMROOT")}
    else:
        command = [sys.executable, "-I", "-B", "-S", "-", str(runtime), str(box)]
        env = {"LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"}
    command.extend([_NODE, *args])
    result = subprocess.run(command, input=program.encode(), cwd=box, env=env, timeout=90,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    _check(result.returncode == 0, "offline Rulesync refused or isolation unavailable")


    return result.stdout


def reference(plan, action):
    opts = plan["rulesyncReference"]
    _check(isinstance(opts,dict) and set(opts) <= {"operation","document","search","target","features"},
           "invalid Rulesync options")
    if opts.get("operation") == "docs":
        _check(set(opts) in ({"operation"},{"operation","document"},{"operation","search"}), "docs arguments")
        args = ["docs"]
        if "document" in opts:
            _check(re.fullmatch(r"[a-z0-9][a-z0-9-]*(?:/[a-z0-9][a-z0-9-]*){0,4}",opts["document"]),
                   "document identifier")
            args.append(opts["document"])
        if "search" in opts:
            _check(re.fullmatch(r"[A-Za-z0-9][\w -]{0,80}",opts["search"]), "documentation search")
            args.extend(["--search",opts["search"]])
    else:
        _check(set(opts) == {"operation","target","features"} and opts["operation"] == "gitignore"
               and opts["target"] in ("claudecode","codexcli") and type(opts["features"]) is list
               and opts["features"] and set(opts["features"]) <= {"rules","skills","commands","mcp"},
               "gitignore arguments")
        args = ["gitignore","--targets",opts["target"],"--features",",".join(opts["features"])]
    result = dict(operation=opts["operation"], runtimeSha256=_RUNTIME, activated=False)
    if action == "reference-review":
        return result
    journal = _direct(Path(plan["journal"]),True)
    with tempfile.TemporaryDirectory(dir=journal) as tmp:
        box = Path(tmp)
        for folder in ("project","home","tmp"):
            (box/folder).mkdir()
        cfg._write(box/"openssl.cnf", b"# isolated\n")
        before = _tree(box)
        data = _invoke(box,args)
        if args[0] == "gitignore":
            data = _direct(box/"project/.gitignore").read_bytes()
            before["project/.gitignore"] = cfg._digest(data)
        _check(_tree(box) == before and 0 < len(data) <= cfg._LIMIT, "unexpected reference output")
        return dict(result, text=data.decode("utf8"), sha256=cfg._digest(data))


def _select(report, output):
    sources, expected = {}, {}
    for row in report["files"]:
        if row["kind"] not in ("rule", "instructions", "skill"):
            continue
        dest, data = row["destination"], output[row["proposal"]]
        source = row["source"] if row["kind"] == "skill" else "CLAUDE.md"
        sources[source] = data
        expected[dest] = cfg._digest(data)
    for name in sources:
        if name != "CLAUDE.md":
            main = "/".join(PurePosixPath(name).parts[:3]) + "/SKILL.md"
            _check(main in sources, "incomplete or excluded skill")
            if main == name:
                meta, _ = cfg._markdown(sources[main].decode("utf-8-sig"))
                _check(meta and set(meta) == {"name", "description"}, "skill metadata required")
    _check(sources, "no eligible rules or skills")
    return sources, expected


def run(plan, action):
    if action in ("reference-review","reference-preview"):
        return reference(plan,action)
    _check(action in ("rulesync-review", "rulesync-preview"), "unexpected Rulesync action")
    conf, root, target, receipt = cfg._validate(plan)
    _check(conf["scope"] == "project" and conf["from"] == "claude", "Claude project required")
    report, output = cfg._build(plan, conf, root)
    sources, expected = _select(report, output)
    summary = dict(plan=report["plan"], tool="rulesync", version="56.0.1", activated=False,
                   runtimeSha256=_RUNTIME, nodeSha256=_NODE, expected=expected,
                   selectedInputs={k:cfg._digest(v) for k,v in sources.items()},
                   exclusions=[row["source"] for row in report["files"]
                               if row["kind"] not in ("rule", "instructions", "skill")])
    proof = receipt.with_name("rulesync-preview.json")
    _check(not os.path.lexists(proof), "preview already recorded")
    if action == "rulesync-review":
        return dict(summary, writes=False)
    with tempfile.TemporaryDirectory(dir=receipt.parent) as tmp:
        box = Path(tmp)
        for folder in ("project", "home", "tmp"):
            (box/folder).mkdir()
        cfg._write(box/"openssl.cnf", b"# isolated\n")
        for name, data in sources.items():
            dest = box/"project"/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            cfg._write(dest, data)
        before = _tree(box)
        _invoke(box)
        after = _tree(box)
        _check(all(after.get(k) == v for k,v in before.items()), "Rulesync changed input")
        _check(after.keys() - before.keys() == {"project/" + k for k in expected},
               "unexpected or missing converted files")
        actual = {k:after["project/" + k] for k in expected}
        result = dict(summary, actual=actual, byteExact=actual == expected, conversionCompleted=True)
    cfg._write(proof, cfg._json(result))
    return result
