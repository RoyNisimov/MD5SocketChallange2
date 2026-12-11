from __future__ import annotations

from datetime import datetime
from functools import wraps
import json
import os
from pathlib import Path
import time
from typing import Any, Callable

from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template_string,
    request,
    session,
    url_for,
)

from database import Database

CONFIG_PATH = Path("server_config.json")
with CONFIG_PATH.open("r", encoding="utf-8") as f:
    CONF: dict[str, Any] = json.load(f)

DB_PATH: str = CONF["db_path"]
ADMIN_PORT: int = int(CONF.get("admin_port", 5001))
ADMIN_HOST: str = str(CONF.get("admin_host", "127.0.0.1"))

app = Flask(__name__)
app.secret_key = (
    CONF.get("flask_secret_key")
    or os.environ.get("FLASK_SECRET_KEY")
    or os.urandom(32).hex()
)


def get_db() -> Database:
    """פותח חיבור Database חדש לבקשה הנוכחית עם timeout=5."""
    db: Database | None = getattr(request, "_db_conn", None)
    if db is None:
        db = Database(DB_PATH, timeout=5.0, busy_timeout_ms=5000)
        request._db_conn = db
    return db


@app.teardown_request
def close_db(exc: BaseException | None = None) -> None:
    db: Database | None = getattr(request, "_db_conn", None)
    if db is not None:
        db.close_thread_connection()
        request._db_conn = None


def admin_required(view_func: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(view_func)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        admin_id = session.get("admin_user_id")
        if not admin_id:
            return redirect(url_for("login"))

        # וידוא מול המסד שהמשתמש עדיין קיים, פעיל ולא נחסם
        user = get_db().fetch_one(
            "SELECT user_id, is_admin, is_blocked FROM users WHERE user_id = ?;",
            (int(admin_id),),
        )
        if not user or not user["is_admin"] or user["is_blocked"]:
            session.clear()
            flash("אין הרשאת מנהל פעילה.", "error")
            return redirect(url_for("login"))

        return view_func(*args, **kwargs)

    return wrapped


def fmt_ts(ts: float | int | None) -> str:
    if ts is None:
        return "—"
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")


def compute_summary(db: Database) -> dict[str, Any]:
    status_counts = {"WAITING": 0, "ASSIGNED": 0, "DONE": 0, "FOUND": 0}
    rows = db.fetch_all("SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status;")
    for r in rows:
        st = r["status"]
        if st in status_counts:
            status_counts[st] = int(r["cnt"])

    range_stats = db.fetch_one(
        """
        SELECT
            COALESCE(SUM(range_end - range_start + 1), 0) AS total_numbers,
            COALESCE(SUM(CASE WHEN status IN ('DONE', 'FOUND') THEN (range_end - range_start + 1) ELSE 0 END), 0) AS checked_numbers
        FROM jobs;
        """
    ) or {"total_numbers": 0, "checked_numbers": 0}

    total_numbers = int(range_stats["total_numbers"] or 0)
    checked_numbers = int(range_stats["checked_numbers"] or 0)
    checked_pct = round((checked_numbers / total_numbers) * 100.0, 2) if total_numbers > 0 else 0.0

    return {
        "checked_pct": checked_pct,
        "checked_numbers": checked_numbers,
        "total_numbers": total_numbers,
        "counts": status_counts,
    }


def compute_leaderboard(db: Database) -> list[dict[str, Any]]:
    rows = db.fetch_all(
        """
        SELECT
            u.user_id,
            u.is_admin,
            u.is_blocked,
            COUNT(j.job_id) AS completed_jobs,
            COALESCE(SUM(j.range_end - j.range_start + 1), 0) AS checked_numbers,
            COALESCE(SUM(j.attempts), 0) AS total_attempts
        FROM jobs j
        JOIN sessions s ON j.session_id = s.session_id
        JOIN users u ON s.user_id = u.user_id
        WHERE j.status IN ('DONE', 'FOUND')
        GROUP BY u.user_id
        ORDER BY checked_numbers DESC, completed_jobs DESC, u.user_id ASC;
        """
    )
    return [
        {
            "user_id": int(r["user_id"]),
            "is_admin": bool(r["is_admin"]),
            "is_blocked": bool(r["is_blocked"]),
            "completed_jobs": int(r["completed_jobs"]),
            "checked_numbers": int(r["checked_numbers"]),
            "total_attempts": int(r["total_attempts"]),
        }
        for r in rows
    ]


@app.route("/login", methods=["GET", "POST"])
def login() -> str | Response:
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        passwd = request.form.get("password", "")
        auth = get_db().log_in(username, passwd)
        if not auth or not auth["is_admin"]:
            flash("שם משתמש או סיסמה שגויים, או שאין הרשאת מנהל.", "error")
            return render_template_string(LOGIN_TEMPLATE)

        session.clear()
        session["admin_user_id"] = int(auth["user_id"])
        return redirect(url_for("dashboard"))

    return render_template_string(LOGIN_TEMPLATE)


@app.route("/logout", methods=["POST"])
def logout() -> Response:
    session.clear()
    return redirect(url_for("login"))


@app.route("/", methods=["GET"])
@admin_required
def dashboard() -> str:
    db = get_db()
    summary = compute_summary(db)

    users_raw = db.fetch_all(
        """
        SELECT user_id, is_admin, is_blocked, created_at, last_login_at
        FROM users
        ORDER BY user_id ASC;
        """
    )
    users = [
        {
            "user_id": int(u["user_id"]),
            "is_admin": bool(u["is_admin"]),
            "is_blocked": bool(u["is_blocked"]),
            "created_at_str": fmt_ts(u["created_at"]),
            "last_login_at_str": fmt_ts(u["last_login_at"]),
        }
        for u in users_raw
    ]

    sessions_raw = db.fetch_all(
        """
        SELECT
            s.session_id,
            s.user_id,
            s.ip,
            s.port,
            s.client_name,
            s.processes,
            s.connected_at,
            s.last_seen_at,
            u.is_admin,
            u.is_blocked
        FROM sessions s
        JOIN users u ON s.user_id = u.user_id
        WHERE s.disconnected_at IS NULL
        ORDER BY s.connected_at DESC;
        """
    )
    active_sessions = [
        {
            "session_id": int(s["session_id"]),
            "user_id": int(s["user_id"]),
            "ip": s["ip"],
            "port": int(s["port"]),
            "client_name": s["client_name"] or "(ללא שם)",
            "processes": s["processes"] if s["processes"] is not None else "—",
            "connected_at_str": fmt_ts(s["connected_at"]),
            "last_seen_at_str": fmt_ts(s["last_seen_at"]),
            "is_admin": bool(s["is_admin"]),
            "is_blocked": bool(s["is_blocked"]),
        }
        for s in sessions_raw
    ]

    status_filter = request.args.get("status", "ALL").upper()
    valid_statuses = {"ALL", "WAITING", "ASSIGNED", "DONE", "FOUND"}
    if status_filter not in valid_statuses:
        status_filter = "ALL"

    if status_filter == "ALL":
        jobs_raw = db.fetch_all(
            """
            SELECT job_id, task_type, target, range_start, range_end, status, session_id, attempts, found_number
            FROM jobs
            ORDER BY job_id ASC
            LIMIT 200;
            """
        )
    else:
        jobs_raw = db.fetch_all(
            """
            SELECT job_id, task_type, target, range_start, range_end, status, session_id, attempts, found_number
            FROM jobs
            WHERE status = ?
            ORDER BY job_id ASC
            LIMIT 200;
            """,
            (status_filter,),
        )

    commands_raw = db.fetch_all(
        """
        SELECT command_id, command, argument, created_by, created_at, status, done_at, result
        FROM commands
        ORDER BY command_id DESC
        LIMIT 30;
        """
    )
    commands = [
        {
            "command_id": int(c["command_id"]),
            "command": c["command"],
            "argument": int(c["argument"]),
            "created_by": int(c["created_by"]),
            "created_at_str": fmt_ts(c["created_at"]),
            "status": c["status"],
            "done_at_str": fmt_ts(c["done_at"]),
            "result": c["result"] or "—",
        }
        for c in commands_raw
    ]

    leaderboard = compute_leaderboard(db)

    return render_template_string(
        DASHBOARD_TEMPLATE,
        summary=summary,
        users=users,
        active_sessions=active_sessions,
        jobs=jobs_raw,
        status_filter=status_filter,
        commands=commands,
        leaderboard=leaderboard,
    )


@app.route("/commands", methods=["POST"])
@admin_required
def submit_command() -> Response:
    cmd = request.form.get("command", "").strip().upper()
    raw_arg = request.form.get("argument", "").strip()
    status_filter = request.form.get("status_filter", "ALL")

    if cmd not in {"BLOCK_USER", "UNBLOCK_USER", "SET_CHUNK_SIZE"}:
        flash("פקודה לא מוכרת.", "error")
        return redirect(url_for("dashboard", status=status_filter))

    try:
        arg = int(raw_arg)
    except ValueError:
        flash("הארגומנט חייב להיות מספר שלם.", "error")
        return redirect(url_for("dashboard", status=status_filter))

    db = get_db()

    if cmd == "BLOCK_USER":
        target_user = db.fetch_one(
            "SELECT user_id, is_admin FROM users WHERE user_id = ?;",
            (arg,),
        )
        if not target_user:
            flash(f"משתמש #{arg} לא קיים.", "error")
            return redirect(url_for("dashboard", status=status_filter))
        if target_user["is_admin"]:
            flash("אי אפשר לחסום משתמש שהוא מנהל.", "error")
            return redirect(url_for("dashboard", status=status_filter))

    elif cmd == "SET_CHUNK_SIZE" and arg <= 0:
        flash("גודל משימה חייב להיות גדול מ-0.", "error")
        return redirect(url_for("dashboard", status=status_filter))

    admin_id = int(session["admin_user_id"])
    now = time.time()

    with db.transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO commands (command, argument, created_by, created_at, status)
            VALUES (?, ?, ?, ?, 'PENDING');
            """,
            (cmd, arg, admin_id, now),
        )
        new_id = cur.lastrowid

    flash(f"פקודה #{new_id} ({cmd} -> {arg}) נשלחה לתור (PENDING).", "ok")
    return redirect(url_for("dashboard", status=status_filter))


@app.route("/api/status", methods=["GET"])
@admin_required
def api_status() -> Response:
    db = get_db()
    summary = compute_summary(db)
    recent_commands = db.fetch_all(
        """
        SELECT command_id, command, argument, status, done_at, result
        FROM commands
        ORDER BY command_id DESC
        LIMIT 15;
        """
    )
    active_count = db.fetch_one(
        "SELECT COUNT(*) AS cnt FROM sessions WHERE disconnected_at IS NULL;"
    )
    return jsonify(
        {
            "summary": summary,
            "active_sessions_count": int(active_count["cnt"]) if active_count else 0,
            "commands": [
                {
                    "command_id": int(c["command_id"]),
                    "command": c["command"],
                    "argument": int(c["argument"]),
                    "status": c["status"],
                    "done_at_str": fmt_ts(c["done_at"]),
                    "result": c["result"] or "—",
                }
                for c in recent_commands
            ],
        }
    )


@app.route("/api/leaderboard", methods=["GET"])
@admin_required
def api_leaderboard() -> Response:
    return jsonify({"leaderboard": compute_leaderboard(get_db())})


LOGIN_TEMPLATE = """<!doctype html>
<html lang="he" dir="rtl">
<head>
  <meta charset="utf-8">
  <title>התחברות מנהל</title>
  <style>
    body { font-family: system-ui, sans-serif; background: #111318; color: #f1f5f9; display: grid; place-items: center; min-height: 100vh; margin: 0; }
    .card { background: #1a1f29; padding: 2rem; border-radius: 10px; width: 340px; border: 1px solid #2b3344; }
    label { display: block; margin-top: 1rem; font-size: 0.9rem; color: #cbd5e1; }
    input { width: 100%; box-sizing: border-box; padding: 0.6rem; margin-top: 0.35rem; border-radius: 6px; border: 1px solid #394359; background: #0f1217; color: #fff; }
    button { margin-top: 1.4rem; width: 100%; padding: 0.7rem; border: 0; border-radius: 6px; background: #3b82f6; color: #fff; font-weight: 600; cursor: pointer; }
    .msg-error { background: #451a1a; border: 1px solid #991b1b; padding: 0.6rem; border-radius: 6px; margin-bottom: 1rem; font-size: 0.9rem; }
  </style>
</head>
<body>
  <form class="card" method="post">
    <h2>כניסת מנהל</h2>
    {% for cat, msg in get_flashed_messages(with_categories=true) %}
      <div class="msg-{{ cat }}">{{ msg }}</div>
    {% endfor %}
    <label>שם משתמש</label>
    <input type="text" name="username" required autofocus>
    <label>סיסמה</label>
    <input type="password" name="password" required>
    <button type="submit">התחבר</button>
  </form>
</body>
</html>
"""

DASHBOARD_TEMPLATE = """<!doctype html>
<html lang="he" dir="rtl">
<head>
  <meta charset="utf-8">
  <title>ממשק ניהול שרת</title>
  <style>
    body { font-family: system-ui, sans-serif; background: #0f1217; color: #e2e8f0; margin: 0; padding: 1.5rem; }
    .top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 1.2rem; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 0.8rem; margin-bottom: 1.2rem; }
    .card { background: #171c26; border: 1px solid #283142; border-radius: 8px; padding: 1rem; margin-bottom: 1.2rem; }
    .stat-val { font-size: 1.5rem; font-weight: 700; margin-top: 0.25rem; }
    table { width: 100%; border-collapse: collapse; font-size: 0.9rem; }
    th, td { border-bottom: 1px solid #262f40; padding: 0.55rem; text-align: right; }
    th { color: #94a3b8; font-weight: 600; }
    button, select, input { padding: 0.45rem 0.7rem; border-radius: 6px; border: 1px solid #374151; background: #0f1217; color: #f8fafc; }
    button { cursor: pointer; background: #2563eb; border-color: #2563eb; font-weight: 600; }
    button.danger { background: #dc2626; border-color: #dc2626; }
    button.secondary { background: #334155; border-color: #475569; }
    .inline-form { display: inline; }
    .row-form { display: flex; gap: 0.6rem; align-items: center; flex-wrap: wrap; }
    .badge { padding: 0.15rem 0.45rem; border-radius: 4px; font-size: 0.8rem; background: #263042; }
    .st-PENDING { color: #facc15; }
    .st-DONE { color: #4ade80; }
    .st-FAILED { color: #f87171; }
    .flash-ok { background: #143322; border: 1px solid #166534; padding: 0.6rem 0.9rem; border-radius: 6px; margin-bottom: 1rem; }
    .flash-error { background: #3b1616; border: 1px solid #991b1b; padding: 0.6rem 0.9rem; border-radius: 6px; margin-bottom: 1rem; }
  </style>
</head>
<body>
  <div class="top">
    <h1>ממשק ניהול שרת</h1>
    <form method="post" action="{{ url_for('logout') }}">
      <button type="submit" class="secondary">התנתק</button>
    </form>
  </div>

  {% for cat, msg in get_flashed_messages(with_categories=true) %}
    <div class="flash-{{ cat }}">{{ msg }}</div>
  {% endfor %}

  <div class="grid">
    <div class="card">
      <div>אחוז טווח נבדק</div>
      <div class="stat-val" id="stat-pct">{{ summary.checked_pct }}%</div>
      <small id="stat-range">{{ summary.checked_numbers }} / {{ summary.total_numbers }}</small>
    </div>
    <div class="card"><div>WAITING</div><div class="stat-val" id="cnt-WAITING">{{ summary.counts.WAITING }}</div></div>
    <div class="card"><div>ASSIGNED</div><div class="stat-val" id="cnt-ASSIGNED">{{ summary.counts.ASSIGNED }}</div></div>
    <div class="card"><div>DONE</div><div class="stat-val" id="cnt-DONE">{{ summary.counts.DONE }}</div></div>
    <div class="card"><div>FOUND</div><div class="stat-val" id="cnt-FOUND">{{ summary.counts.FOUND }}</div></div>
  </div>

  <div class="card">
    <h2>שינוי גודל משימה (SET_CHUNK_SIZE)</h2>
    <form method="post" action="{{ url_for('submit_command') }}" class="row-form">
      <input type="hidden" name="command" value="SET_CHUNK_SIZE">
      <input type="hidden" name="status_filter" value="{{ status_filter }}">
      <label>גודל חדש:</label>
      <input type="number" name="argument" min="1" required placeholder="למשל 100000">
      <button type="submit">שלח פקודה</button>
    </form>
  </div>

  <div class="card">
    <h2>פקודות אחרונות</h2>
    <table>
      <thead>
        <tr>
          <th>#</th>
          <th>פקודה</th>
          <th>ארגומנט</th>
          <th>סטטוס</th>
          <th>הושלם ב־</th>
          <th>תוצאה</th>
        </tr>
      </thead>
      <tbody id="commands-body">
        {% for c in commands %}
        <tr>
          <td>{{ c.command_id }}</td>
          <td>{{ c.command }}</td>
          <td>{{ c.argument }}</td>
          <td class="st-{{ c.status }}"><strong>{{ c.status }}</strong></td>
          <td>{{ c.done_at_str }}</td>
          <td>{{ c.result }}</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </div>

  <div class="card">
    <h2>חיבורים פעילים (<span id="active-sessions-count">{{ active_sessions|length }}</span>)</h2>
    <table>
      <thead>
        <tr>
          <th>Session</th>
          <th>User ID</th>
          <th>שם תצוגה</th>
          <th>כתובת</th>
          <th>Processes</th>
          <th>התחבר</th>
          <th>פעולה</th>
        </tr>
      </thead>
      <tbody>
        {% for s in active_sessions %}
        <tr>
          <td>{{ s.session_id }}</td>
          <td>{{ s.user_id }}</td>
          <td>{{ s.client_name }}</td>
          <td>{{ s.ip }}:{{ s.port }}</td>
          <td>{{ s.processes }}</td>
          <td>{{ s.connected_at_str }}</td>
          <td>
            {% if s.is_admin %}
              <span class="badge">מנהל</span>
            {% elif s.is_blocked %}
              <form method="post" action="{{ url_for('submit_command') }}" class="inline-form">
                <input type="hidden" name="command" value="UNBLOCK_USER">
                <input type="hidden" name="argument" value="{{ s.user_id }}">
                <button type="submit" class="secondary">שחרר חסימה</button>
              </form>
            {% else %}
              <form method="post" action="{{ url_for('submit_command') }}" class="inline-form">
                <input type="hidden" name="command" value="BLOCK_USER">
                <input type="hidden" name="argument" value="{{ s.user_id }}">
                <button type="submit" class="danger">חסום</button>
              </form>
            {% endif %}
          </td>
        </tr>
        {% else %}
        <tr><td colspan="7">אין חיבורים פעילים.</td></tr>
        {% endfor %}
      </tbody>
    </table>
  </div>

  <div class="card">
    <h2>משתמשים</h2>
    <table>
      <thead>
        <tr>
          <th>User ID</th>
          <th>מנהל</th>
          <th>חסום</th>
          <th>נרשם</th>
          <th>התחברות אחרונה</th>
          <th>פעולה</th>
        </tr>
      </thead>
      <tbody>
        {% for u in users %}
        <tr>
          <td>{{ u.user_id }}</td>
          <td>{{ "כן" if u.is_admin else "לא" }}</td>
          <td>{{ "כן" if u.is_blocked else "לא" }}</td>
          <td>{{ u.created_at_str }}</td>
          <td>{{ u.last_login_at_str }}</td>
          <td>
            {% if u.is_admin %}
              <span class="badge">מנהל</span>
            {% elif u.is_blocked %}
              <form method="post" action="{{ url_for('submit_command') }}" class="inline-form">
                <input type="hidden" name="command" value="UNBLOCK_USER">
                <input type="hidden" name="argument" value="{{ u.user_id }}">
                <button type="submit" class="secondary">שחרר חסימה</button>
              </form>
            {% else %}
              <form method="post" action="{{ url_for('submit_command') }}" class="inline-form">
                <input type="hidden" name="command" value="BLOCK_USER">
                <input type="hidden" name="argument" value="{{ u.user_id }}">
                <button type="submit" class="danger">חסום</button>
              </form>
            {% endif %}
          </td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </div>

  <div class="card">
    <h2>משימות (200 ראשונות)</h2>
    <form method="get" class="row-form" style="margin-bottom: 0.8rem;">
      <label>סינון סטטוס:</label>
      <select name="status" onchange="this.form.submit()">
        {% for st in ["ALL", "WAITING", "ASSIGNED", "DONE", "FOUND"] %}
          <option value="{{ st }}" {% if status_filter == st %}selected{% endif %}>{{ st }}</option>
        {% endfor %}
      </select>
    </form>
    <table>
      <thead>
        <tr>
          <th>Job ID</th>
          <th>סוג</th>
          <th>יעד</th>
          <th>טווח</th>
          <th>סטטוס</th>
          <th>Session</th>
          <th>ניסיונות</th>
          <th>נמצא</th>
        </tr>
      </thead>
      <tbody>
        {% for j in jobs %}
        <tr>
          <td>{{ j.job_id }}</td>
          <td>{{ j.task_type }}</td>
          <td>{{ j.target }}</td>
          <td>{{ j.range_start }} – {{ j.range_end }}</td>
          <td>{{ j.status }}</td>
          <td>{{ j.session_id or "—" }}</td>
          <td>{{ j.attempts }}</td>
          <td>{{ j.found_number if j.found_number is not none else "—" }}</td>
        </tr>
        {% else %}
        <tr><td colspan="8">אין משימות להצגה.</td></tr>
        {% endfor %}
      </tbody>
    </table>
  </div>

  <div class="card">
    <h2>טבלת מובילים (טווחים שנבדקו)</h2>
    <table>
      <thead>
        <tr>
          <th>#</th>
          <th>User ID</th>
          <th>מספרים שנבדקו</th>
          <th>משימות הושלמו</th>
          <th>ניסיונות</th>
        </tr>
      </thead>
      <tbody id="leaderboard-body">
        {% for row in leaderboard %}
        <tr>
          <td>{{ loop.index }}</td>
          <td>{{ row.user_id }}</td>
          <td>{{ row.checked_numbers }}</td>
          <td>{{ row.completed_jobs }}</td>
          <td>{{ row.total_attempts }}</td>
        </tr>
        {% else %}
        <tr><td colspan="5">אין נתונים עדיין.</td></tr>
        {% endfor %}
      </tbody>
    </table>
  </div>

  <script>
    async function pollLiveData() {
      try {
        const [stRes, lbRes] = await Promise.all([
          fetch("{{ url_for('api_status') }}", { cache: "no-store" }),
          fetch("{{ url_for('api_leaderboard') }}", { cache: "no-store" })
        ]);
        if (!stRes.ok || !lbRes.ok) return;

        const st = await stRes.json();
        const lb = await lbRes.json();

        document.getElementById("stat-pct").textContent = `${st.summary.checked_pct}%`;
        document.getElementById("stat-range").textContent = `${st.summary.checked_numbers} / ${st.summary.total_numbers}`;
        document.getElementById("active-sessions-count").textContent = st.active_sessions_count;

        for (const key of ["WAITING", "ASSIGNED", "DONE", "FOUND"]) {
          const el = document.getElementById(`cnt-${key}`);
          if (el) el.textContent = st.summary.counts[key] ?? 0;
        }

        const cmdBody = document.getElementById("commands-body");
        if (cmdBody && Array.isArray(st.commands)) {
          cmdBody.innerHTML = st.commands.map(c => `
            <tr>
              <td>${c.command_id}</td>
              <td>${c.command}</td>
              <td>${c.argument}</td>
              <td class="st-${c.status}"><strong>${c.status}</strong></td>
              <td>${c.done_at_str}</td>
              <td>${c.result}</td>
            </tr>
          `).join("");
        }

        const lbBody = document.getElementById("leaderboard-body");
        if (lbBody && Array.isArray(lb.leaderboard)) {
          lbBody.innerHTML = lb.leaderboard.length
            ? lb.leaderboard.map((r, i) => `
                <tr>
                  <td>${i + 1}</td>
                  <td>${r.user_id}</td>
                  <td>${r.checked_numbers}</td>
                  <td>${r.completed_jobs}</td>
                  <td>${r.total_attempts}</td>
                </tr>
              `).join("")
            : `<tr><td colspan="5">אין נתונים עדיין.</td></tr>`;
        }
      } catch (_) {}
    }

    setInterval(pollLiveData, 2000);
  </script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(host=ADMIN_HOST, port=ADMIN_PORT, debug=False)