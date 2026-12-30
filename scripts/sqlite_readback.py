"""Compare selected ordinary tables on two private, checkpointed snapshots."""
import contextlib
import hashlib
import sqlite3

from sqlite_rows import fingerprint
from transfer import _require as check


def _tables(path, names):
    # The resources adapter made and fully checkpointed both replicas.
    # No persistent connection to original data or selection supplied as SQL.
    results = []
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?immutable=1&mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16 << 20)
        budget = iter(range(50000))
        db.set_progress_handler(lambda: next(budget, None) is None, 10000)
        ordinary = {row[1] for row in db.execute("PRAGMA table_list")
                    if row[0] == "main" and row[2] == "table"}
        for name in names:
            check(name in ordinary, "ordinary SQLite table required")
            ident = '"' + name.replace('"', '""') + '"'
            check(not db.execute("PRAGMA main.foreign_key_check(" + ident + ")").fetchone(),
                  "broken SQLite relationships")
            rows = db.execute("SELECT * FROM main." + ident + " NOT INDEXED")
            columns = [c[0] for c in rows.description]
            digest = hashlib.sha256(fingerprint(columns, [None] * len(columns)))
            count = 0
            for row in rows:
                digest.update(fingerprint(columns, row))
                count += 1
            results.append(dict(rows=count, columns=len(columns), sha256=digest.hexdigest()))
    return results


def compare_backup(replica, clean, names):
    """Streaming table scans in physical key order, including multiplicity and SQLite types."""
    try:
        proof = _tables(replica, names)
        check(_tables(clean, names) == proof, "SQLite backup differs from checkpoint")
        return proof
    except sqlite3.DatabaseError:
        raise ValueError("SQLite readback failed or exceeded its limit") from None
