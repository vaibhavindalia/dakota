"""Shared SQLite connection configuration utilities for Dakota.

Applies safe WAL journaling (once per database path), bounded cache sizing,
in-memory temp storage, and busy timeouts without duplicating PRAGMA boilerplate.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

_WAL_LOCK = threading.Lock()
_WAL_INITIALIZED_PATHS: set[str] = set()


def reset_wal_cache() -> None:
    """Reset per-path WAL initialization tracking (primarily for tests/temp DBs)."""
    with _WAL_LOCK:
        _WAL_INITIALIZED_PATHS.clear()


def open_sqlite_connection(
    db_path: Path | str,
    *,
    timeout: float = 10.0,
    row_factory: type | None = sqlite3.Row,
) -> sqlite3.Connection:
    """Open a tuned SQLite connection with WAL mode and safe performance PRAGMAs."""
    path_str = str(db_path)
    conn = sqlite3.connect(path_str, timeout=timeout)
    if row_factory is not None:
        conn.row_factory = row_factory

    busy_ms = max(1000, int(timeout * 1000))
    conn.execute(f"PRAGMA busy_timeout={busy_ms};")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-16000;")

    if path_str != ":memory:":
        try:
            resolved = str(Path(path_str).resolve())
        except Exception:
            resolved = path_str

        with _WAL_LOCK:
            needs_wal = resolved not in _WAL_INITIALIZED_PATHS
        if needs_wal:
            try:
                mode_row = conn.execute("PRAGMA journal_mode=WAL;").fetchone()
                conn.execute("PRAGMA synchronous=NORMAL;")
                if mode_row and str(mode_row[0]).lower() == "wal":
                    with _WAL_LOCK:
                        _WAL_INITIALIZED_PATHS.add(resolved)
            except sqlite3.OperationalError:
                # Database may be on read-only media or locked during schema init; continue safely.
                pass
        else:
            try:
                conn.execute("PRAGMA synchronous=NORMAL;")
            except sqlite3.OperationalError:
                pass

    return conn
