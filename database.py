from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Iterator


class Database:
    def __init__(
        self,
        db_path: str | Path,
        timeout: float = 10.0,
        busy_timeout_ms: int = 10_000,
    ) -> None:
        self.db_path = str(db_path)
        self.timeout = timeout
        self.busy_timeout_ms = busy_timeout_ms
        self._local = threading.local()
        self._lock = threading.RLock()
        self._configure_database_once()

    def _create_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=self.timeout)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)};")
        return conn

    def _configure_database_once(self) -> None:
        with self._lock:
            conn = self._create_connection()
            try:
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.commit()
            finally:
                conn.close()

    def connect(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._create_connection()
            self._local.conn = conn
        return conn

    def close_thread_connection(self) -> None:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def __enter__(self) -> Database:
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        with self._lock:
            conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
            if conn is not None:
                try:
                    if exc_type is None:
                        conn.commit()
                    else:
                        conn.rollback()
                finally:
                    self.close_thread_connection()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self.connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def executescript(self, script: str) -> sqlite3.Cursor:
        with self._lock:
            conn = self.connect()
            cursor = conn.executescript(script)
            conn.commit()
            return cursor

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        with self._lock:
            conn = self.connect()
            cursor = conn.execute(sql, params)
            conn.commit()
            return cursor

    def executemany(
        self, sql: str, seq_of_params: list[tuple[Any, ...]]
    ) -> sqlite3.Cursor:
        with self._lock:
            conn = self.connect()
            cursor = conn.executemany(sql, seq_of_params)
            conn.commit()
            return cursor

    def fetch_one(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> dict[str, Any] | None:
        with self._lock:
            cursor = self.connect().execute(sql, params)
            row = cursor.fetchone()
            return dict(row) if row is not None else None

    def fetch_all(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        with self._lock:
            cursor = self.connect().execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]

    @staticmethod
    def hash_func(m: str) -> str:
        return hashlib.sha3_256(m.encode("utf-8")).hexdigest()

    def register(self, username: str, passwd: str) -> int | None:
        salt = os.urandom(16).hex()
        username_hash = self.hash_func(username)
        password_hash = self.hash_func(salt + passwd)
        now = time.time()
        try:
            with self.transaction() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO users (username_hash, salt, password_hash, created_at)
                    VALUES (?, ?, ?, ?);
                    """,
                    (username_hash, salt, password_hash, now),
                )
                return cur.lastrowid
        except sqlite3.IntegrityError:
            return None

    def log_in(self, username: str, passwd: str) -> dict[str, Any] | None:
        username_hash = self.hash_func(username)
        now = time.time()
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT user_id, salt, password_hash, is_admin, is_blocked
                FROM users
                WHERE username_hash = ?;
                """,
                (username_hash,),
            ).fetchone()

            if row is None or row["is_blocked"]:
                return None

            expected = self.hash_func(row["salt"] + passwd)
            if expected != row["password_hash"]:
                return None

            conn.execute(
                "UPDATE users SET last_login_at = ? WHERE user_id = ?;",
                (now, row["user_id"]),
            )
            return {
                "user_id": row["user_id"],
                "is_admin": bool(row["is_admin"]),
            }


if __name__ == "__main__":
    SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id       INTEGER PRIMARY KEY,
    username_hash TEXT    NOT NULL UNIQUE,
    salt          TEXT    NOT NULL,
    password_hash TEXT    NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0, 1)),
    is_blocked    INTEGER NOT NULL DEFAULT 0 CHECK (is_blocked IN (0, 1)),
    created_at    REAL    NOT NULL,
    last_login_at REAL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id      INTEGER PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES users (user_id),
    ip              TEXT    NOT NULL,
    port            INTEGER NOT NULL,
    client_name     TEXT,
    processes       INTEGER,
    connected_at    REAL    NOT NULL,
    last_seen_at    REAL    NOT NULL,
    disconnected_at REAL
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id       INTEGER PRIMARY KEY,
    task_type    TEXT    NOT NULL DEFAULT 'md5',
    target       TEXT    NOT NULL,
    range_start  INTEGER NOT NULL,
    range_end    INTEGER NOT NULL CHECK (range_end >= range_start),
    status       TEXT    NOT NULL DEFAULT 'WAITING'
                 CHECK (status IN ('WAITING', 'ASSIGNED', 'DONE', 'FOUND')),
    session_id   INTEGER REFERENCES sessions (session_id),
    assigned_at  REAL,
    lease_until  REAL,
    finished_at  REAL,
    found_number INTEGER,
    attempts     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS commands (
    command_id INTEGER PRIMARY KEY,
    command    TEXT    NOT NULL
               CHECK (command IN ('BLOCK_USER', 'UNBLOCK_USER', 'SET_CHUNK_SIZE')),
    argument   INTEGER NOT NULL,
    created_by INTEGER NOT NULL REFERENCES users (user_id),
    created_at REAL    NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'PENDING'
               CHECK (status IN ('PENDING', 'DONE', 'FAILED')),
    done_at    REAL,
    result     TEXT
);
"""
    with open("server_config.json", "r", encoding="utf-8") as f:
        conf = json.load(f)

    db = Database(conf["db_path"])
    with db:
        db.executescript(SCHEMA)