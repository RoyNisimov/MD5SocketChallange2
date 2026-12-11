from __future__ import annotations

from hashlib import md5
import json
import socket
import threading
import time
from typing import Any

from Protocol import Protocol
from database import Database


class Server:
    def __init__(self, server_name: str, config_path: str = "server_config.json") -> None:
        with open(config_path, "r", encoding="utf-8") as f:
            conf: dict[str, Any] = json.load(f)

        self.server_name = server_name
        self.port: int = int(conf["port"])
        self.db_path: str = str(conf["db_path"])
        self.start: int = int(conf["search_start"])
        self.end: int = int(conf["search_end"])
        self.chunk_size: int = int(conf["chunk_size"])
        self.algorithm: str = str(conf.get("algorithm", "md5"))
        self.target_hash: str = str(conf["target_hash"])
        self.lease_seconds: float = float(conf.get("lease_seconds", 60.0))

        self.found: bool = False
        self._state_lock = threading.RLock()
        self._clients_lock = threading.Lock()
        # מיפוי user_id -> רשימת חיבורים פעילים (connection, protocol, session_id)
        self._active_by_user: dict[int, list[dict[str, Any]]] = {}
        self._all_protocols: list[Protocol] = []
        self._stop_event = threading.Event()

        self._init_jobs_if_empty()

        self.soc = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.soc.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.soc.bind(("0.0.0.0", self.port))
        self.soc.listen()
        print(f"Spinning up server '{self.server_name}' on 0.0.0.0:{self.port}")

        self.worker_thread = threading.Thread(
            target=self._command_worker_loop,
            name="CommandWorker",
            daemon=True,
        )
        self.worker_thread.start()

        try:
            while not self._stop_event.is_set():
                conn, address = self.soc.accept()
                c_thread = threading.Thread(
                    target=self.handle_client,
                    args=(conn, address),
                    daemon=True,
                )
                c_thread.start()
        except Exception as e:
            print(f"Server loop error: {e}")
        finally:
            self._stop_event.set()
            self.soc.close()

    def _init_jobs_if_empty(self) -> None:
        """יוצר משימות WAITING לטווח [start, end] אם הטבלה ריקה."""
        if self.end < self.start or self.chunk_size <= 0:
            raise ValueError("Invalid search range or chunk_size in config.")

        with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
            with db.transaction() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                existing = conn.execute("SELECT COUNT(*) AS cnt FROM jobs;").fetchone()
                if existing and int(existing["cnt"]) > 0:
                    return

                rows: list[tuple[str, str, int, int]] = []
                cur_start = self.start
                while cur_start <= self.end:
                    cur_end = min(cur_start + self.chunk_size - 1, self.end)
                    rows.append((self.algorithm, self.target_hash, cur_start, cur_end))
                    cur_start = cur_end + 1

                conn.executemany(
                    """
                    INSERT INTO jobs (task_type, target, range_start, range_end, status)
                    VALUES (?, ?, ?, ?, 'WAITING');
                    """,
                    rows,
                )

    def _register_active_client(
        self, user_id: int, conn_sock: socket.socket, protocol: Protocol, session_id: int | None
    ) -> None:
        with self._clients_lock:
            entry = {
                "sock": conn_sock,
                "protocol": protocol,
                "session_id": session_id,
            }
            self._active_by_user.setdefault(user_id, []).append(entry)

    def _unregister_active_client(self, user_id: int | None, conn_sock: socket.socket) -> None:
        if user_id is None:
            return
        with self._clients_lock:
            lst = self._active_by_user.get(user_id)
            if not lst:
                return
            self._active_by_user[user_id] = [item for item in lst if item["sock"] is not conn_sock]
            if not self._active_by_user[user_id]:
                del self._active_by_user[user_id]

    def _cleanup_session_and_jobs(self, session_id: int | None) -> None:
        """סוגר סשן פעיל ומחזיר משימות ASSIGNED שלו לתור WAITING."""
        if session_id is None:
            return
        now = time.time()
        try:
            with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
                with db.transaction() as conn:
                    conn.execute("BEGIN IMMEDIATE;")
                    conn.execute(
                        """
                        UPDATE sessions
                        SET disconnected_at = COALESCE(disconnected_at, ?),
                            last_seen_at = ?
                        WHERE session_id = ?;
                        """,
                        (now, now, session_id),
                    )
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'WAITING',
                            session_id = NULL,
                            assigned_at = NULL,
                            lease_until = NULL
                        WHERE session_id = ? AND status = 'ASSIGNED';
                        """,
                        (session_id,),
                    )
        except Exception as e:
            print(f"Cleanup error for session {session_id}: {e}")

    def handle_client(self, connection: socket.socket, address: tuple[str, int]) -> None:
        protocol = Protocol()
        protocol.set_socket(connection)
        protocol.logged_in = False
        protocol.user_id = None
        protocol.is_admin = False
        protocol.session_id = None
        protocol.client_name = None
        protocol.processes = None
        protocol.peer_ip = address[0]
        protocol.peer_port = int(address[1])

        with self._clients_lock:
            self._all_protocols.append(protocol)

        try:
            while not self._stop_event.is_set():
                msg = protocol.recv_message()
                if not msg:
                    break

                if msg.get("version") != protocol.version:
                    protocol.send_error(
                        Protocol.ERROR_VERSION, f"Version is {protocol.version}"
                    )
                    continue

                self.handle_message(protocol, msg)
        except (ConnectionResetError, BrokenPipeError, OSError):
            pass
        except Exception as e:
            print(f"Client loop error ({address}): {e}")
        finally:
            self._unregister_active_client(getattr(protocol, "user_id", None), connection)
            self._cleanup_session_and_jobs(getattr(protocol, "session_id", None))
            with self._clients_lock:
                if protocol in self._all_protocols:
                    self._all_protocols.remove(protocol)
            try:
                connection.close()
            except OSError:
                pass

    def handle_message(self, protocol: Protocol, message: dict[str, Any]) -> None:
        msg_type = message.get("type")
        try:
            if msg_type == Protocol.HELLO:
                protocol.client_name = message.get("client_name")
                proc = message.get("processes")
                protocol.processes = int(proc) if proc is not None else None
                if protocol.session_id is not None:
                    now = time.time()
                    with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
                        db.execute(
                            """
                            UPDATE sessions
                            SET client_name = COALESCE(?, client_name),
                                processes = COALESCE(?, processes),
                                last_seen_at = ?
                            WHERE session_id = ?;
                            """,
                            (protocol.client_name, protocol.processes, now, protocol.session_id),
                        )
                protocol.send_welcome(self.server_name, self.algorithm, self.target_hash)

            elif msg_type == Protocol.REGISTER:
                username = str(message.get("username", ""))
                password = str(message.get("password", ""))
                if 3 <= len(username) <= 20 and len(password) >= 6:
                    with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
                        r = db.register(username, password)
                    if r is None:
                        protocol.send_error(
                            Protocol.ERROR_REGISTRATION, msg="Registration failed"
                        )
                    else:
                        protocol.send_register_ok()
                else:
                    protocol.send_error(
                        Protocol.ERROR_REGISTRATION, msg="Registration failed"
                    )

            elif msg_type == Protocol.LOGIN:
                username = str(message.get("username", ""))
                password = str(message.get("password", ""))
                u_hash = Database.hash_func(username)
                now = time.time()

                with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
                    with db.transaction() as conn:
                        conn.execute("BEGIN IMMEDIATE;")
                        user_row = conn.execute(
                            """
                            SELECT user_id, salt, password_hash, is_admin, is_blocked
                            FROM users
                            WHERE username_hash = ?;
                            """,
                            (u_hash,),
                        ).fetchone()

                        if user_row is None:
                            protocol.send_error(Protocol.ERROR_BAD_LOGIN, msg="BAD LOGIN")
                            return

                        if int(user_row["is_blocked"]) == 1:
                            protocol.send_error("BLOCKED", msg="User is blocked")
                            return

                        expected = Database.hash_func(user_row["salt"] + password)
                        if expected != user_row["password_hash"]:
                            protocol.send_error(Protocol.ERROR_BAD_LOGIN, msg="BAD LOGIN")
                            return

                        user_id = int(user_row["user_id"])
                        conn.execute(
                            "UPDATE users SET last_login_at = ? WHERE user_id = ?;",
                            (now, user_id),
                        )
                        cur = conn.execute(
                            """
                            INSERT INTO sessions
                                (user_id, ip, port, client_name, processes, connected_at, last_seen_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                user_id,
                                protocol.peer_ip,
                                protocol.peer_port,
                                protocol.client_name,
                                protocol.processes,
                                now,
                                now,
                            ),
                        )
                        session_id = int(cur.lastrowid)

                protocol.logged_in = True
                protocol.user_id = user_id
                protocol.is_admin = bool(user_row["is_admin"])
                protocol.session_id = session_id
                self._register_active_client(
                    user_id, protocol._socket if hasattr(protocol, "_socket") else None, protocol, session_id
                )
                protocol.send_login_ok()

            elif msg_type == Protocol.REQUEST_WORK:
                if not protocol.logged_in or protocol.user_id is None:
                    return

                with self._state_lock:
                    if self.found:
                        protocol.send_no_more_work()
                        return

                now = time.time()
                lease_until = now + self.lease_seconds

                with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
                    with db.transaction() as conn:
                        conn.execute("BEGIN IMMEDIATE;")

                        # בדיקת חסימה בתוך אותה טרנזקציה בדיוק ברגע ההקצאה
                        u = conn.execute(
                            "SELECT is_blocked FROM users WHERE user_id = ?;",
                            (protocol.user_id,),
                        ).fetchone()
                        if u is None or int(u["is_blocked"]) == 1:
                            protocol.send_error("BLOCKED", msg="User is blocked")
                            conn.execute(
                                """
                                UPDATE sessions
                                SET disconnected_at = COALESCE(disconnected_at, ?),
                                    last_seen_at = ?
                                WHERE session_id = ?;
                                """,
                                (now, now, protocol.session_id),
                            )
                            # סגירת הסוקט תפעיל את ה-finally שמחזיר ASSIGNED ל-WAITING
                            if hasattr(protocol, "_socket") and protocol._socket:
                                protocol._socket.close()
                            return

                        found_any = conn.execute(
                            "SELECT 1 FROM jobs WHERE status = 'FOUND' LIMIT 1;"
                        ).fetchone()
                        if found_any is not None:
                            with self._state_lock:
                                self.found = True
                            protocol.send_no_more_work()
                            return

                        job = conn.execute(
                            """
                            SELECT job_id, range_start, range_end, target
                            FROM jobs
                            WHERE status = 'WAITING'
                            ORDER BY range_start ASC, job_id ASC
                            LIMIT 1;
                            """
                        ).fetchone()

                        if job is None:
                            protocol.send_no_more_work()
                            return

                        job_id = int(job["job_id"])
                        r_start = int(job["range_start"])
                        r_end = int(job["range_end"])
                        target = str(job["target"])

                        conn.execute(
                            """
                            UPDATE jobs
                            SET status = 'ASSIGNED',
                                session_id = ?,
                                assigned_at = ?,
                                lease_until = ?
                            WHERE job_id = ?;
                            """,
                            (protocol.session_id, now, lease_until, job_id),
                        )
                        conn.execute(
                            "UPDATE sessions SET last_seen_at = ? WHERE session_id = ?;",
                            (now, protocol.session_id),
                        )

                protocol.send_work(f"job-{job_id}", r_start, r_end, target)

            elif msg_type == Protocol.FOUND:
                if not protocol.logged_in:
                    return

                number = int(message["number"])
                attempts = int(message.get("attempts", 0))
                h = md5(str(number).encode("utf-8")).hexdigest()
                now = time.time()

                with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
                    with db.transaction() as conn:
                        conn.execute("BEGIN IMMEDIATE;")
                        conn.execute(
                            """
                            UPDATE jobs
                            SET status = ?,
                                finished_at = ?,
                                found_number = ?,
                                attempts = attempts + ?
                            WHERE session_id = ? AND status = 'ASSIGNED'
                              AND range_start <= ? AND range_end >= ?;
                            """,
                            (
                                "FOUND" if h == self.target_hash else "DONE",
                                now,
                                number if h == self.target_hash else None,
                                attempts,
                                protocol.session_id,
                                number,
                                number,
                            ),
                        )

                if h == self.target_hash:
                    print(f"FOUND! {h}, {number}")
                    with self._state_lock:
                        self.found = True
                    with self._clients_lock:
                        for p in list(self._all_protocols):
                            try:
                                p.send_stop(number)
                            except Exception:
                                pass

        except Exception as e:
            print(f"handle_message error: {e}")
            try:
                protocol.send_error(Protocol.ERROR, msg="Handling failed")
            except Exception:
                pass

    def _command_worker_loop(self) -> None:
        """בודק פעם בשנייה שורות PENDING בטבלת commands ומבצע אותן."""
        while not self._stop_event.is_set():
            try:
                self._process_pending_commands()
            except Exception as e:
                print(f"Command worker loop error: {e}")
            time.sleep(1.0)

    def _process_pending_commands(self) -> None:
        with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
            pending = db.fetch_all(
                """
                SELECT command_id, command, argument
                FROM commands
                WHERE status = 'PENDING'
                ORDER BY command_id ASC;
                """
            )

        for cmd_row in pending:
            cmd_id = int(cmd_row["command_id"])
            cmd = str(cmd_row["command"])
            arg = int(cmd_row["argument"])
            try:
                if cmd == "BLOCK_USER":
                    res_text = self._exec_block_user(arg)
                elif cmd == "UNBLOCK_USER":
                    res_text = self._exec_unblock_user(arg)
                elif cmd == "SET_CHUNK_SIZE":
                    res_text = self._exec_set_chunk_size(arg)
                else:
                    raise ValueError(f"Unsupported command: {cmd}")

                self._mark_command(cmd_id, "DONE", res_text)
            except Exception as e:
                self._mark_command(cmd_id, "FAILED", str(e))

    def _mark_command(self, command_id: int, status: str, result: str) -> None:
        now = time.time()
        with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
            with db.transaction() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    UPDATE commands
                    SET status = ?, done_at = ?, result = ?
                    WHERE command_id = ? AND status = 'PENDING';
                    """,
                    (status, now, result[:500], command_id),
                )

    def _exec_block_user(self, target_user_id: int) -> str:
        with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
            with db.transaction() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                user = conn.execute(
                    "SELECT user_id, is_admin FROM users WHERE user_id = ?;",
                    (target_user_id,),
                ).fetchone()
                if user is None:
                    raise ValueError(f"User {target_user_id} not found")
                if int(user["is_admin"]) == 1:
                    raise ValueError("Cannot block an admin user")

                conn.execute(
                    "UPDATE users SET is_blocked = 1 WHERE user_id = ?;",
                    (target_user_id,),
                )

        # ניתוק חיבורים פעילים של המשתמש (ה-finally של כל Thread יחזיר משימות לתור)
        disconnected_sockets = 0
        with self._clients_lock:
            entries = list(self._active_by_user.get(target_user_id, []))

        for item in entries:
            proto: Protocol = item["protocol"]
            sock: socket.socket | None = item["sock"]
            try:
                proto.send_error("BLOCKED", msg="You have been blocked by an admin")
            except Exception:
                pass
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                    disconnected_sockets += 1
                except OSError:
                    pass

        return f"Blocked user {target_user_id}; closed {disconnected_sockets} active connection(s)"

    def _exec_unblock_user(self, target_user_id: int) -> str:
        with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
            with db.transaction() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                cur = conn.execute(
                    "UPDATE users SET is_blocked = 0 WHERE user_id = ?;",
                    (target_user_id,),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"User {target_user_id} not found")

        return f"Unblocked user {target_user_id}"

    def _exec_set_chunk_size(self, new_chunk_size: int) -> str:
        if new_chunk_size <= 0:
            raise ValueError("chunk_size must be positive")

        with Database(self.db_path, timeout=10.0, busy_timeout_ms=10_000) as db:
            with db.transaction() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                waiting_rows = conn.execute(
                    """
                    SELECT job_id, task_type, target, range_start, range_end
                    FROM jobs
                    WHERE status = 'WAITING'
                    ORDER BY range_start ASC, job_id ASC;
                    """
                ).fetchall()

                if not waiting_rows:
                    with self._state_lock:
                        self.chunk_size = new_chunk_size
                    return f"Chunk size updated to {new_chunk_size} (no WAITING jobs to re-chunk)"

                # וידוא רציפות של טווחי WAITING הקיימים וארגון למקטעים רציפים
                contiguous_segments: list[tuple[str, str, int, int]] = []
                prev_end: int | None = None
                seg_start: int | None = None
                seg_end: int | None = None
                seg_type = str(waiting_rows[0]["task_type"])
                seg_target = str(waiting_rows[0]["target"])

                for r in waiting_rows:
                    r_start = int(r["range_start"])
                    r_end = int(r["range_end"])
                    if prev_end is not None and r_start != prev_end + 1:
                        raise ValueError(
                            f"Gap in WAITING jobs: expected range_start={prev_end + 1}, got {r_start}"
                        )
                    if seg_start is None:
                        seg_start = r_start
                        seg_end = r_end
                    elif r_start == (seg_end or 0) + 1 and str(r["task_type"]) == seg_type and str(r["target"]) == seg_target:
                        seg_end = r_end
                    else:
                        contiguous_segments.append((seg_type, seg_target, seg_start, seg_end or seg_start))
                        seg_type = str(r["task_type"])
                        seg_target = str(r["target"])
                        seg_start = r_start
                        seg_end = r_end
                    prev_end = r_end

                if seg_start is not None:
                    contiguous_segments.append((seg_type, seg_target, seg_start, seg_end or seg_start))

                # מחיקת משימות WAITING הקיימות והכנסת החדשות
                conn.execute("DELETE FROM jobs WHERE status = 'WAITING';")

                new_jobs: list[tuple[str, str, int, int]] = []
                last_created_end: int | None = None
                for t_type, tgt, s_start, s_end in contiguous_segments:
                    cur = s_start
                    while cur <= s_end:
                        nxt_end = min(cur + new_chunk_size - 1, s_end)
                        if last_created_end is not None and cur != last_created_end + 1:
                            raise ValueError(
                                f"Discontinuity detected while splitting: {cur} != {last_created_end + 1}"
                            )
                        new_jobs.append((t_type, tgt, cur, nxt_end))
                        last_created_end = nxt_end
                        cur = nxt_end + 1

                conn.executemany(
                    """
                    INSERT INTO jobs (task_type, target, range_start, range_end, status)
                    VALUES (?, ?, ?, ?, 'WAITING');
                    """,
                    new_jobs,
                )

        with self._state_lock:
            self.chunk_size = new_chunk_size

        return f"Chunk size updated to {new_chunk_size}; created {len(new_jobs)} WAITING job(s)"


if __name__ == "__main__":
    s = Server("Server67")