"""Private indexed storage for per-instance quota observations."""

from __future__ import annotations

import fcntl
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .private_io import (
    _private_parent,
    _require_leaf_identity,
    _require_private_leaf,
    ensure_private_file,
    quarantine_private_file,
)

_MAX_BYTES = 32 * 1024 * 1024
_SAMPLES = (
    "CREATE TABLE samples (provider TEXT NOT NULL, instance TEXT NOT NULL, "
    "epoch REAL NOT NULL, lane TEXT NOT NULL, percent REAL NOT NULL, "
    "PRIMARY KEY(provider, instance, epoch, lane, percent)) WITHOUT ROWID"
)
_EXPIRY = "CREATE INDEX expiry ON samples (epoch)"
_SCHEMA = {("table", "samples", _SAMPLES), ("index", "expiry", _EXPIRY)}
_SIDECARS = ("-journal", "-wal", "-shm")


class _InvalidHistorySchema(sqlite3.DatabaseError):
    pass


def _corrupt(error: sqlite3.DatabaseError) -> bool:
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return isinstance(error, _InvalidHistorySchema) or code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}


@contextmanager
def _connect(path: Path, *, write: bool, recover: bool = False):
    if write:
        ensure_private_file(path)
    with _private_parent(path, tighten=write) as (target, parent, name):
        owned = _require_private_leaf(target, parent, name)
        if owned is None:
            raise FileNotFoundError(target)
        if owned.st_size > _MAX_BYTES:
            raise OSError("percent history exceeds its storage cap")
        for suffix in _SIDECARS:
            sidecar = target.with_name(name + suffix)
            info = _require_private_leaf(sidecar, parent, sidecar.name)
            if info is not None and info.st_size > _MAX_BYTES:
                raise OSError("percent history journal exceeds its storage cap")
        mode = "?mode=rw" if write or recover else "?mode=ro"
        with closing(sqlite3.connect(target.as_uri() + mode, uri=True, timeout=0.25)) as db:
            _require_leaf_identity(target, parent, name, owned)
            db.execute("PRAGMA trusted_schema = OFF")
            if hasattr(sqlite3, "SQLITE_DBCONFIG_DEFENSIVE"):
                db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
            if write:
                db.execute("PRAGMA secure_delete = ON")
                db.execute("PRAGMA cache_size = -2048")
                db.execute("PRAGMA cache_spill = ON")
                page_bytes = db.execute("PRAGMA page_size").fetchone()[0]
                db.execute(f"PRAGMA max_page_count = {_MAX_BYTES // page_bytes}")
                if not db.execute("SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone():
                    db.execute("PRAGMA auto_vacuum = INCREMENTAL")
                db.execute("BEGIN IMMEDIATE")
            schema = set(db.execute("SELECT type,name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"))
            if write and not schema:
                db.execute(_SAMPLES)
                db.execute(_EXPIRY)
                schema = _SCHEMA
            if schema and schema != _SCHEMA:
                raise _InvalidHistorySchema("unexpected percent history schema")
            yield db if schema else None
            if write:
                db.commit()


def _read_rows(path: Path, *, recover: bool = False) -> list[tuple] | None:
    with _connect(path, write=False, recover=recover) as db:
        if db is not None:
            return db.execute("SELECT provider,instance,lane,percent,epoch FROM samples ORDER BY epoch").fetchall()
    return None


def read_rows(path: Path) -> list[tuple] | None:
    try:
        try:
            return _read_rows(path)
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:
                raise
            # The first schema read needs to roll back a crashed writer.
            # Use the same directory lock as writes and open an existing DB.
            with _private_parent(path, tighten=False) as (target, parent, _):
                fcntl.flock(parent, fcntl.LOCK_EX)
                return _read_rows(target, recover=True)
    except FileNotFoundError:
        pass
    except sqlite3.DatabaseError as error:
        if not _corrupt(error):
            raise
    return None


def write_rows(path: Path, rows: list[tuple], *, cutoffs: dict | None, cap: int) -> None:
    with _private_parent(path, tighten=True) as (target, parent, name):
        fcntl.flock(parent, fcntl.LOCK_EX)
        original = _require_private_leaf(target, parent, name)
        try:
            _write_rows(target, rows, cutoffs=cutoffs, cap=cap)
        except sqlite3.DatabaseError as error:
            if not _corrupt(error) or original is None:
                raise
            # Check sidecars before moving anything. The indexed reader
            # falls back to the legacy file until this replacement commits.
            files = [(target, original)]
            for suffix in _SIDECARS:
                sidecar = target.with_name(name + suffix)
                info = _require_private_leaf(sidecar, parent, sidecar.name)
                if info is not None:
                    files.append((sidecar, info))
            for damaged, info in files:
                if quarantine_private_file(damaged, expected_identity=(info.st_dev, info.st_ino)) is None:
                    raise
            _write_rows(target, rows, cutoffs=cutoffs, cap=cap)


def _write_rows(path: Path, rows: list[tuple], *, cutoffs: dict | None, cap: int) -> None:
    with _connect(path, write=True) as db:
        if cutoffs is not None:
            identities = db.execute("SELECT DISTINCT provider,instance FROM samples").fetchall()
            db.executemany("DELETE FROM samples WHERE provider = ? AND instance = ?",
                           [identity for identity in identities if identity not in cutoffs])
            db.executemany("DELETE FROM samples WHERE provider = ? AND instance = ? AND epoch < ?",
                           [(*identity, cutoff) for identity, cutoff in cutoffs.items()])
        db.executemany("INSERT OR IGNORE INTO samples(provider,instance,lane,percent,epoch) VALUES (?,?,?,?,?)",
                       rows)
        db.execute(
            "DELETE FROM samples WHERE (provider,instance,epoch,lane,percent) IN ("
            "SELECT provider,instance,epoch,lane,percent FROM samples ORDER BY epoch DESC LIMIT -1 OFFSET ?)",
            (cap,),
        )
        if db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2:
            db.execute("PRAGMA incremental_vacuum(64)")
