"""Round-trip owned synthetic data, never caller SQL, dumps, connection settings or services."""
from contextlib import contextmanager
import hashlib
import os
from native import windows_root
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile

import portable_layout
import rebuild
import sessions
import transfer
from transfer import _require as check


_PINS = {
    "initdb": "7a089fe412426a5b0ff8e289e5e996ae57e6d6ce90877b16c89f4f0ebeea0bfd",
    "pg_ctl": "68ca5bcc5bcd643c4a509e495511437f34c70e9315c3bd6d2c3a934cdcf2ce60",
    "postgres": "b928174c4dbf3bd476cdd944d6c6964cc3f8d5315b2b70a452449824ce8cf5c5",
    "pg_dump": "54760dfd4b3cdfce92a1f3dcfd8ac01fe9d1aee8f1480a76684ad1297ecf3aed",
    "pg_restore": rebuild._PG_RESTORE,
    "psql": "596ea73aabf50dac193c7aba92d115b4039728b9b41ea27764ecd7abe0deae08",
}


def _tools():
    check(os.name == "nt", "requires the pinned local Windows PostgreSQL distribution")
    transfer._directory(rebuild._PG)
    tools = {}
    for name, pin in _PINS.items():
        exe = rebuild._PG / (name + ".exe")
        check(exe.is_file() and exe.resolve() == exe and rebuild.r._sha(exe) == pin,
              "missing or changed PostgreSQL tool: " + name)
        tools[name] = exe
    return tools


@contextmanager
def _cluster(work, tools):
    """Ephemeral local listener with a per-cluster credential. No user startup or service files."""
    system_root = windows_root("The pinned PostgreSQL cluster")
    work.mkdir(mode=0o700)
    env = rebuild._environment(work)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    env.update(PGHOST="127.0.0.1", PGPORT=port, PGDATABASE="postgres", PGUSER="fixture_owner",
               PGCONNECT_TIMEOUT="5", PGREQUIREAUTH="scram-sha-256", PGSSLMODE="disable",
               PGGSSENCMODE="disable", PGPASSWORD=secrets.token_hex(32),
               PATH=str(rebuild._PG) + os.pathsep + str(Path(system_root) / "system32"))
    pid = work / "data/postmaster.pid"

    def invoke(tool, *args, data=b""):
        if tool not in ("initdb", "pg_ctl"):
            lines = pid.read_bytes().splitlines()
            check(len(lines) >= 4 and lines[3] == port.encode("ascii"), "unexpected local server")
        options = dict(cwd=work, env=env, creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
        cmd = [tools[tool], *args]
        if tool == "pg_ctl":
            # Never keep captured pipes open in the background server.
            cp = subprocess.run(cmd, **options, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            cp = subprocess.run(cmd, **options, input=data, capture_output=True)
        check(cp.returncode == 0, "isolated PostgreSQL operation failed: " + tool)
        return cp.stdout

    # initdb on Windows requires a real password file. Remove it before first startup.
    with tempfile.NamedTemporaryFile(dir=work, delete_on_close=False) as pw:
        pw.write((env["PGPASSWORD"] + "\n").encode())
        pw.close()
        invoke("initdb", "-D", "data", "-U", "fixture_owner", "--auth=scram-sha-256",
               "--pwfile=" + Path(pw.name).name, "--encoding=UTF8", "--locale=C")
    try:
        invoke("pg_ctl", "-D", "data", "-l", "cluster.log", "-w", "-t", "60", "-o",
               "-h 127.0.0.1 -p " + port + " -c shared_buffers=16MB -c max_connections=12", "start")
        yield invoke
    finally:
        if pid.exists():
            invoke("pg_ctl", "-D", "data", "-w", "-t", "60", "-m", "fast", "stop")
        check(not pid.exists(), "preserve PostgreSQL scratch until shutdown is confirmed")


def _sql(invoke, query):
    return invoke("psql", "-XAtqw", "-v", "ON_ERROR_STOP=1", "-c", query).strip()


_SCHEMA = """
CREATE TABLE items(id serial PRIMARY KEY, label text NOT NULL UNIQUE);
CREATE TABLE measurements(item integer NOT NULL REFERENCES items, score integer NOT NULL);
CREATE INDEX scores_by_value ON measurements(score);
CREATE VIEW totals AS SELECT id,label,score FROM items JOIN measurements ON item=id;
"""
_READ = "SELECT id,label,score FROM totals ORDER BY id"
_TRIAL = """
BEGIN;
DO $$ BEGIN
    BEGIN
        INSERT INTO measurements VALUES(-1,42);
        RAISE EXCEPTION 'missing foreign key';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO items(label) SELECT label FROM items LIMIT 1;
        RAISE EXCEPTION 'missing unique key';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
END $$;
UPDATE measurements SET score=score+1;
SELECT count(*),sum(score) FROM totals;
ROLLBACK;
"""


def _input(cfg):
    check(type(cfg) is dict and cfg.keys() == {"synthetic", "rows"} and cfg["synthetic"] is True,
          "only explicitly synthetic PostgreSQL data allowed")
    rows = cfg["rows"]
    check(type(rows) is list and 1 <= len(rows) <= 1024, "expected 1 to 1024 rows")
    labels = set()
    for row in rows:
        check(type(row) is dict and row.keys() == {"key", "value"} and
              type(row["key"]) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,48}", row["key"]) and
              row["key"] not in labels and type(row["value"]) is int and
              -1_000_000_000 <= row["value"] <= 1_000_000_000, "invalid or duplicate synthetic row")
        labels.add(row["key"])
    return rows


def _exercise(work, tools, rows, path):
    with _cluster(work / "source", tools) as invoke:
        _sql(invoke, _SCHEMA)
        # COPY accepts only constrained values in data mode. The SQL is fixed.
        invoke("psql", "-Xqw", "-v", "ON_ERROR_STOP=1", "-c", "COPY items(label) FROM STDIN",
               data="".join(row["key"] + "\n" for row in rows).encode("ascii"))
        invoke("psql", "-Xqw", "-v", "ON_ERROR_STOP=1", "-c", "COPY measurements FROM STDIN",
               data="".join(f"{i}\t{r['value']}\n" for i, r in enumerate(rows, 1)).encode("ascii"))
        expected = "\n".join(f"{i}|{r['key']}|{r['value']}" for i, r in enumerate(rows, 1)).encode()
        check(_sql(invoke, _READ).splitlines() == expected.splitlines(), "source rows differ")
        archive = invoke("pg_dump", "-w", "-Fc", "--no-owner", "--no-privileges")
        check(archive.startswith(b"PGDMP") and len(archive) <= 8 << 20, "invalid custom archive")
    # Shut down the source before opening the receiver. A disk path is never executed as a dump.
    with path.open("xb") as out:
        out.write(archive)
        out.flush()
        os.fsync(out.fileno())
    cat = rebuild.pg_catalogue(path)
    check(path.read_bytes() == archive, "PostgreSQL export readback failed")
    with _cluster(work / "receiver", tools) as invoke:
        invoke("pg_restore", "-w", "-Fc", "--exit-on-error", "--single-transaction", "--no-owner",
               "--no-privileges", "-d", "postgres", data=archive)
        check(_sql(invoke, _READ).splitlines() == expected.splitlines(), "restored join differs")
        check(_sql(invoke, "SELECT indisvalid FROM pg_index WHERE indexrelid="
                           "'scores_by_value'::regclass") == b"t", "index not valid")
        next_id = _sql(invoke, "BEGIN; INSERT INTO items(label) VALUES('probe.') RETURNING id; ROLLBACK")
        check(next_id == str(len(rows)+1).encode(), "sequence state mismatch")
        total = sum(r["value"] for r in rows)
        check(_sql(invoke, _TRIAL) == f"{len(rows)}|{total+len(rows)}".encode() and
              _sql(invoke, _READ).splitlines() == expected.splitlines(), "rollback or constraints failed")
    digest = hashlib.sha256(archive).hexdigest()
    check(rebuild.r._sha(path) == digest, "export changed during restore")
    return dict(archive="postgres/export.dump", sha256=digest, bytes=len(archive), catalogue=cat["readback"],
                rowsSha256=hashlib.sha256(expected).hexdigest(), rows=len(rows), sum=total,
                nextId=len(rows)+1, transactionSum=total+len(rows), rollback=True, foreignKey=True,
                unique=True, indexValid=True, joinedView=True, sourceStopped=True, receiverStopped=True)


def run(plan, action):
    check(action in ("postgres-review", "postgres-drill"), "unknown PostgreSQL operation")
    rows = _input(plan["postgres"])
    journal = transfer._path(plan["journal"])
    transfer._directory(journal)
    protected = portable_layout.profiles() | {rebuild._PG.parent, Path(__file__).resolve().parents[1]}
    check(not any(journal.is_relative_to(p) or p.is_relative_to(journal) for p in protected),
          "keep the PostgreSQL journal separate from profiles and program files")
    output = journal / "postgres"
    check(not os.path.lexists(output), "retain existing PostgreSQL export and use a fresh journal")
    tools = _tools()
    check(shutil.disk_usage(journal).free >= 512 << 20, "insufficient PostgreSQL scratch space")
    report = dict(synthetic=True, externalDatabase=False, tools=dict(_PINS), format="custom",
                  rows=len(rows), writes=False, verified=False)
    if action == "postgres-review":
        return report
    output.mkdir(mode=0o700)
    transfer._directory(output)
    work = Path(tempfile.mkdtemp(prefix="pg-", dir=output))
    identity = transfer._identity(work)
    try:
        proof = _exercise(work, tools, rows, output / "export.dump")
    finally:
        # Never clear a cluster whose shutdown is unconfirmed.
        transfer._directory(work)
        check(transfer._identity(work) == identity, "PostgreSQL scratch replaced")
        if not any(os.path.lexists(work / part / "data/postmaster.pid") for part in ("source", "receiver")):
            shutil.rmtree(work)
    report.update(proof, verified=True, writes=True)
    sessions.create(output / "verified.json", report)
    return report
