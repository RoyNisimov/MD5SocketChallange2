from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
from typing import Any, Iterator
import json
import os
import time

class Database:

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = sqlite3.connect(self.db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            self._conn = conn
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> Database:
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._conn is not None:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        self.close()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        conn = self.connect()
        cursor = conn.execute(sql, params)
        conn.commit()
        return cursor

    def executemany(
            self, sql: str, seq_of_params: list[tuple[Any, ...]]
    ) -> sqlite3.Cursor:
        conn = self.connect()
        cursor = conn.executemany(sql, seq_of_params)
        conn.commit()
        return cursor

    def fetch_one(
            self, sql: str, params: tuple[Any, ...] = ()
    ) -> dict[str, Any] | None:
        cursor = self.connect().execute(sql, params)
        row = cursor.fetchone()
        return dict(row) if row is not None else None

    def fetch_all(
            self, sql: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        cursor = self.connect().execute(sql, params)
        return [dict(row) for row in cursor.fetchall()]

    def iter_rows(
            self, sql: str, params: tuple[Any, ...] = (), chunk_size: int = 100
    ) -> Iterator[dict[str, Any]]:
        cursor = self.connect().execute(sql, params)
        while rows := cursor.fetchmany(chunk_size):
            for row in rows:
                yield dict(row)

    def executescript(self, script: str) -> sqlite3.Cursor:
        conn = self.connect()
        cursor = conn.executescript(script)
        conn.commit()
        return cursor

    @staticmethod
    def hash_func(m: str) -> str:
        return hashlib.sha3_256(m.encode("utf-8")).hexdigest()

    def register(self, username: str, passwd: str):
        salt = os.urandom(16).hex()
        self.execute("INSERT INTO users (username_hash, salt, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (Database.hash_func(username), salt, Database.hash_func(salt + passwd), time.time()))

    def log_in(self, username: str, passwd: str) -> bool:
        row = self.execute("SELECT user_id, salt, password_hash FROM users WHERE username_hash = ?",
                          (Database.hash_func(username),)).fetchone()
        return row is not None and Database.hash_func(row[1] + passwd) == row[2]

if __name__ == '__main__':
    SCHEMA = '''CREATE TABLE users (
    user_id       INTEGER PRIMARY KEY,          -- the database picks it
    username_hash TEXT    NOT NULL UNIQUE,      -- md5(username), no salt
    salt          TEXT    NOT NULL,             -- random, per user
    password_hash TEXT    NOT NULL,             -- md5(salt + password)
    is_admin      INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0, 1)),
    is_blocked    INTEGER NOT NULL DEFAULT 0 CHECK (is_blocked IN (0, 1)),
    created_at    REAL    NOT NULL,
    last_login_at REAL
);

CREATE TABLE sessions (                         -- one row per TCP connection
    session_id      INTEGER PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES users (user_id),
    ip              TEXT    NOT NULL,
    port            INTEGER NOT NULL,
    client_name     TEXT,                       -- display name from HELLO
    processes       INTEGER,                    -- from HELLO
    connected_at    REAL    NOT NULL,
    last_seen_at    REAL    NOT NULL,
    disconnected_at REAL                        -- NULL = still connected
);

CREATE TABLE jobs (
    job_id       INTEGER PRIMARY KEY,           -- sent as "job-000017"
    task_type    TEXT    NOT NULL DEFAULT 'md5',
    target       TEXT    NOT NULL,              -- the hash we search for
    range_start  INTEGER NOT NULL,
    range_end    INTEGER NOT NULL CHECK (range_end >= range_start),
    status       TEXT    NOT NULL DEFAULT 'WAITING'
                 CHECK (status IN ('WAITING', 'ASSIGNED', 'DONE', 'FOUND')),
    session_id   INTEGER REFERENCES sessions (session_id),  -- who holds / held it
    assigned_at  REAL,
    lease_until  REAL,                          -- deadline; PROGRESS extends it
    finished_at  REAL,
    found_number INTEGER,
    attempts     INTEGER NOT NULL DEFAULT 0     -- how many times it was handed out
);

CREATE TABLE commands (                         -- admin web -> socket server
    command_id INTEGER PRIMARY KEY,
    command    TEXT    NOT NULL
               CHECK (command IN ('BLOCK_USER', 'UNBLOCK_USER', 'SET_CHUNK_SIZE')),
    argument   INTEGER NOT NULL,                -- user_id, or the new chunk size
    created_by INTEGER NOT NULL REFERENCES users (user_id),
    created_at REAL    NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'PENDING'
               CHECK (status IN ('PENDING', 'DONE', 'FAILED')),
    done_at    REAL,
    result     TEXT                             -- e.g. "closed 1 session, released 1 job"
);'''
    with open("server_config.json", 'r') as f:
        conf = json.loads(f.read())
    p = conf["db_path"]
    with Database(p) as db:
        db.executescript(SCHEMA)