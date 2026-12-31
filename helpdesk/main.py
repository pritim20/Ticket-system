"""
HelpDesk Pro - Customer Ticket / Token Management System
=========================================================

One backend file (Flask + SQLite) that powers three portals:

  * Customer  -> /login            raise tickets with screenshots, track status
  * Admin     -> /admin/login      triage, assign department + employee, SLA monitor
  * Employee  -> /employee/login   investigate, update status, resolve, notify customer

Run:
    pip install -r requirements.txt
    python main.py
    open http://127.0.0.1:5000

Demo accounts are created on first run (see README.md or the console output).
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import smtplib
import socket
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from functools import wraps

from flask import (
    Flask, abort, flash, g, redirect, render_template, request,
    send_from_directory, session, url_for,
)
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("HELPDESK_DB", os.path.join(BASE_DIR, "helpdesk.db"))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
ALLOWED_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "pdf", "txt", "log",
               "csv", "doc", "docx", "xls", "xlsx", "zip", "mp4", "webm", "mov"}
IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}

# SLA = maximum hours to resolve, by priority
SLA_HOURS = {"Critical": 4, "High": 8, "Medium": 24, "Low": 72}
PRIORITIES = ["Critical", "High", "Medium", "Low"]
CATEGORIES = ["Login / Account", "Payment / Billing", "Bug / Error", "Performance",
              "Network / Connectivity", "Feature Request", "Data Issue", "Other"]
# Workflow:  Open -> Assigned -> In Progress -> (On Hold) -> Resolved -> Closed
STATUSES = ["Open", "Assigned", "In Progress", "On Hold", "Resolved", "Closed", "Reopened"]
ACTIVE_STATUSES = ("Open", "Assigned", "In Progress", "On Hold", "Reopened")
DEPARTMENTS = [
    ("Technical Support", "Application errors, bugs and crashes"),
    ("Billing & Payments", "Invoices, refunds, failed payments"),
    ("Network & Infrastructure", "Connectivity, downtime, servers"),
    ("Account Management", "Login, access and profile issues"),
    ("Customer Success", "General queries and feature requests"),
]
# Suggested department per category (admin can override)
CATEGORY_DEPT = {
    "Login / Account": "Account Management", "Payment / Billing": "Billing & Payments",
    "Bug / Error": "Technical Support", "Performance": "Technical Support",
    "Network / Connectivity": "Network & Infrastructure", "Feature Request": "Customer Success",
    "Data Issue": "Technical Support", "Other": "Customer Success",
}

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("HELPDESK_SECRET", secrets.token_hex(32)),
    MAX_CONTENT_LENGTH=25 * 1024 * 1024,  # 25 MB per request
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)
os.makedirs(UPLOAD_DIR, exist_ok=True)
ASSET_VERSION = secrets.token_hex(4)  # cache-bust static JS/CSS on every server restart


class PortalSessionInterface(SecureCookieSessionInterface):
    """Gives each portal (customer/admin/employee) its own session cookie,
    so logging into one in a tab doesn't sign another tab's portal out."""

    def get_cookie_name(self, app):
        if request.path.startswith("/admin"):
            return "session_admin"
        if request.path.startswith("/employee"):
            return "session_employee"
        return "session_customer"


app.session_interface = PortalSessionInterface()


# --------------------------------------------------------------------------
# Database helpers
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS departments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    description TEXT
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT UNIQUE NOT NULL,
    phone TEXT,
    company TEXT,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('customer','admin','employee')),
    department_id INTEGER REFERENCES departments(id),
    designation TEXT,
    is_active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_no TEXT UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    priority TEXT NOT NULL,
    description TEXT NOT NULL,
    error_message TEXT,
    environment TEXT,
    steps TEXT,
    status TEXT NOT NULL DEFAULT 'Open',
    department_id INTEGER REFERENCES departments(id),
    assigned_to INTEGER REFERENCES users(id),
    escalation_level INTEGER DEFAULT 0,
    root_cause TEXT,
    resolution TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    assigned_at TEXT,
    first_response_at TEXT,
    resolved_at TEXT,
    closed_at TEXT,
    rating INTEGER,
    feedback TEXT
);
CREATE TABLE IF NOT EXISTS ticket_updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id),
    user_id INTEGER REFERENCES users(id),
    kind TEXT NOT NULL,          -- created|comment|status|assignment|escalation|resolution|note|system
    message TEXT NOT NULL,
    is_internal INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id),
    update_id INTEGER REFERENCES ticket_updates(id),
    stored_name TEXT NOT NULL,
    original_name TEXT NOT NULL,
    size INTEGER,
    uploaded_by INTEGER REFERENCES users(id),
    is_internal INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    ticket_id INTEGER REFERENCES tickets(id),
    message TEXT NOT NULL,
    is_read INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS password_resets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    otp_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tickets_customer ON tickets(customer_id);
CREATE INDEX IF NOT EXISTS idx_tickets_assignee ON tickets(assigned_to);
CREATE INDEX IF NOT EXISTS idx_updates_ticket ON ticket_updates(ticket_id);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, is_read);
"""


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def q(sql: str, args=(), one=False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def ex(sql: str, args=()) -> int:
    db = get_db()
    cur = db.execute(sql, args)
    db.commit()
    return cur.lastrowid


def now() -> datetime:
    return datetime.now().replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def parse(ts: str | None) -> datetime | None:
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S") if ts else None


def init_db():
    """Create tables and seed demo data on first run."""
    db = sqlite3.connect(DB_PATH)
    db.executescript(SCHEMA)
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        ts = iso(now())
        for name, desc in DEPARTMENTS:
            db.execute("INSERT INTO departments(name, description) VALUES (?,?)", (name, desc))
        dept = {r[1]: r[0] for r in db.execute("SELECT id, name FROM departments")}

        def add_user(name, email, pwd, role, dep=None, designation=None, company=None):
            db.execute(
                "INSERT INTO users(name,email,password_hash,role,department_id,designation,company,created_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (name, email, generate_password_hash(pwd), role, dep, designation, company, ts))

        add_user("Admin", "admin@helpdesk.com", "admin123", "admin", designation="Support Manager")
        db.commit()
        print("\n  Admin account created:")
        print("    Admin -> admin@helpdesk.com / admin123")
        print("  Add employees from the Admin > Team page, and customers register themselves.\n")
    db.close()


# --------------------------------------------------------------------------
# Auth, CSRF and context
# --------------------------------------------------------------------------
def current_user():
    if "user" not in g:
        uid = session.get("uid")
        g.user = q("SELECT * FROM users WHERE id=? AND is_active=1", (uid,), one=True) if uid else None
    return g.user


def role_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            user = current_user()
            if not user:
                login_ep = {"admin": "admin_login", "employee": "employee_login"}.get(roles[0], "customer_login")
                return redirect(url_for(login_ep, next=request.path))
            if user["role"] not in roles:
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


@app.before_request
def csrf_protect():
    if request.method == "POST":
        token = request.form.get("_csrf")
        if not token or token != session.get("_csrf"):
            abort(400, "Invalid or missing CSRF token. Please reload the page and try again.")


_last_sla_run = {"t": datetime.min}


@app.before_request
def sla_watchdog():
    """Auto-escalate breached tickets. Runs at most once per minute."""
    if (now() - _last_sla_run["t"]).total_seconds() < 60:
        return
    _last_sla_run["t"] = now()
    run_sla_checks()


@app.context_processor
def inject_globals():
    user = current_user()
    unread = 0
    if user:
        unread = q("SELECT COUNT(*) c FROM notifications WHERE user_id=? AND is_read=0",
                   (user["id"],), one=True)["c"]
    return dict(user=user, unread=unread, now=now())


# --------------------------------------------------------------------------
# Utility functions (SLA, notifications, files, formatting)
# --------------------------------------------------------------------------
def fmt(ts: str | None, short=False) -> str:
    dt = parse(ts)
    if not dt:
        return "—"
    return dt.strftime("%d %b, %H:%M") if short else dt.strftime("%d %b %Y, %I:%M %p")


def fmt_date(ts: str | None) -> str:
    dt = parse(ts)
    return dt.strftime("%d %b %Y") if dt else "—"


def fmt_time(ts: str | None) -> str:
    dt = parse(ts)
    return dt.strftime("%I:%M %p") if dt else "—"


def ago(ts: str | None) -> str:
    dt = parse(ts)
    if not dt:
        return "—"
    s = int((now() - dt).total_seconds())
    if s < 60:
        return "just now"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= size:
            return f"{s // size}{unit} ago"
    return "just now"


def human_delta(seconds: float) -> str:
    seconds = int(abs(seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def sla_info(t) -> dict:
    """Return SLA state for a ticket row: ok | risk | breached | met | missed."""
    due = parse(t["due_at"])
    created = parse(t["created_at"])
    total = max((due - created).total_seconds(), 1)
    if t["status"] in ("Resolved", "Closed"):
        done = parse(t["resolved_at"]) or parse(t["closed_at"]) or now()
        met = done <= due
        return {"state": "met" if met else "missed", "label": "SLA met" if met else "SLA missed", "pct": 100}
    remaining = (due - now()).total_seconds()
    used = min(100, max(0, int((total - remaining) / total * 100)))
    if remaining < 0:
        return {"state": "breached", "label": f"Breached {human_delta(remaining)} ago", "pct": 100}
    if used >= 75:
        return {"state": "risk", "label": f"{human_delta(remaining)} left", "pct": used}
    return {"state": "ok", "label": f"{human_delta(remaining)} left", "pct": used}


def send_email(to: str, subject: str, body: str):
    """Send via SMTP if configured (SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM), else log."""
    host = os.environ.get("SMTP_HOST")
    if not host:
        print(f"[email] to={to} | {subject}")
        return
    try:
        msg = EmailMessage()
        msg["From"] = os.environ.get("SMTP_FROM", os.environ.get("SMTP_USER", "helpdesk@localhost"))
        msg["To"], msg["Subject"] = to, subject
        msg.set_content(body)
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", 587)), timeout=10) as s:
            s.starttls()
            if os.environ.get("SMTP_USER"):
                s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASS", ""))
            s.send_message(msg)
    except Exception as e:  # never break the request because of email
        print(f"[email error] {e}")


def notify(user_id: int, ticket_id: int | None, message: str, email=True):
    ex("INSERT INTO notifications(user_id,ticket_id,message,created_at) VALUES (?,?,?,?)",
       (user_id, ticket_id, message, iso(now())))
    if email:
        u = q("SELECT email FROM users WHERE id=?", (user_id,), one=True)
        if u:
            send_email(u["email"], f"[HelpDesk] {message[:70]}", message)


def notify_admins(ticket_id: int, message: str):
    for a in q("SELECT id FROM users WHERE role='admin' AND is_active=1"):
        notify(a["id"], ticket_id, message, email=False)


def log_update(ticket_id: int, user_id: int | None, kind: str, message: str, internal=False) -> int:
    ts = iso(now())
    uid = ex("INSERT INTO ticket_updates(ticket_id,user_id,kind,message,is_internal,created_at) VALUES (?,?,?,?,?,?)",
             (ticket_id, user_id, kind, message, 1 if internal else 0, ts))
    ex("UPDATE tickets SET updated_at=? WHERE id=?", (ts, ticket_id))
    return uid


def allowed(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


def is_image(name: str) -> bool:
    return "." in name and name.rsplit(".", 1)[1].lower() in IMAGE_EXT


def save_files(ticket_id: int, update_id: int | None, user_id: int, internal=False) -> int:
    count = 0
    for f in request.files.getlist("attachments"):
        if not f or not f.filename:
            continue
        if not allowed(f.filename):
            flash(f"Skipped '{f.filename}': file type not allowed.", "error")
            continue
        original = secure_filename(f.filename) or "file"
        stored = f"{uuid.uuid4().hex}_{original}"
        path = os.path.join(UPLOAD_DIR, stored)
        f.save(path)
        ex("INSERT INTO attachments(ticket_id,update_id,stored_name,original_name,size,uploaded_by,is_internal,created_at)"
           " VALUES (?,?,?,?,?,?,?,?)",
           (ticket_id, update_id, stored, original, os.path.getsize(path), user_id, 1 if internal else 0, iso(now())))
        count += 1
    return count


def run_sla_checks():
    """Escalation matrix:
       Level 1 -> SLA breached (notify admins + assignee)
       Level 2 -> breached by another full SLA window (critical escalation to management)
    """
    with app.app_context():
        rows = q(f"SELECT * FROM tickets WHERE status IN ({','.join('?'*len(ACTIVE_STATUSES))})", ACTIVE_STATUSES)
        for t in rows:
            due = parse(t["due_at"])
            window = timedelta(hours=SLA_HOURS.get(t["priority"], 24))
            level = t["escalation_level"]
            target = 2 if now() > due + window else 1 if now() > due else 0
            if target > level:
                ex("UPDATE tickets SET escalation_level=? WHERE id=?", (target, t["id"]))
                msg = (f"{t['ticket_no']} auto-escalated to Level {target}: SLA "
                       f"{'critically ' if target == 2 else ''}breached ({t['priority']} priority).")
                log_update(t["id"], None, "escalation", msg, internal=True)
                notify_admins(t["id"], msg)
                if t["assigned_to"]:
                    notify(t["assigned_to"], t["id"], msg, email=False)


def get_ticket_or_404(ticket_id: int):
    t = q("""SELECT t.*, c.name customer_name, c.email customer_email, c.phone customer_phone,
                    c.company customer_company, d.name dept_name, e.name assignee_name, e.email assignee_email
             FROM tickets t
             JOIN users c ON c.id=t.customer_id
             LEFT JOIN departments d ON d.id=t.department_id
             LEFT JOIN users e ON e.id=t.assigned_to
             WHERE t.id=?""", (ticket_id,), one=True)
    if not t:
        abort(404)
    return t


def ticket_bundle(t, include_internal: bool):
    """Timeline + attachments for a ticket detail page."""
    cond = "" if include_internal else "AND u.is_internal=0"
    updates = q(f"""SELECT u.*, us.name author, us.role author_role FROM ticket_updates u
                    LEFT JOIN users us ON us.id=u.user_id
                    WHERE u.ticket_id=? {cond} ORDER BY u.created_at, u.id""", (t["id"],))
    acond = "" if include_internal else "AND a.is_internal=0"
    files = q(f"""SELECT a.*, us.name uploader, us.role uploader_role FROM attachments a
                  LEFT JOIN users us ON us.id=a.uploaded_by
                  WHERE a.ticket_id=? {acond} ORDER BY a.created_at""", (t["id"],))
    by_update = {}
    for f in files:
        by_update.setdefault(f["update_id"], []).append(f)
    return updates, files, by_update


# Helpers available in every template (including imported macros)
app.jinja_env.globals.update(
    csrf_token=csrf_token, PRIORITIES=PRIORITIES, CATEGORIES=CATEGORIES, STATUSES=STATUSES,
    SLA_HOURS=SLA_HOURS, sla_info=sla_info, fmt=fmt, fmt_date=fmt_date, fmt_time=fmt_time,
    ago=ago, is_image=is_image, ASSET_VERSION=ASSET_VERSION,
)

TICKET_LIST_SQL = """SELECT t.*, c.name customer_name, d.name dept_name, e.name assignee_name
                     FROM tickets t JOIN users c ON c.id=t.customer_id
                     LEFT JOIN departments d ON d.id=t.department_id
                     LEFT JOIN users e ON e.id=t.assigned_to"""


def filtered_tickets(base_where: list, base_args: list):
    """Apply common query-string filters: q, status, priority, dept, sla."""
    where, args = list(base_where), list(base_args)
    term = request.args.get("q", "").strip()
    if term:
        where.append("(t.ticket_no LIKE ? OR t.title LIKE ? OR c.name LIKE ?)")
        args += [f"%{term}%"] * 3
    if request.args.get("status"):
        if request.args["status"] == "active":
            where.append(f"t.status IN ({','.join('?'*len(ACTIVE_STATUSES))})")
            args += ACTIVE_STATUSES
        elif request.args["status"] == "done":
            where.append("t.status IN ('Resolved','Closed')")
        else:
            where.append("t.status=?")
            args.append(request.args["status"])
    if request.args.get("priority"):
        where.append("t.priority=?")
        args.append(request.args["priority"])
    if request.args.get("dept"):
        where.append("t.department_id=?")
        args.append(request.args["dept"])
    if request.args.get("unassigned"):
        where.append("t.assigned_to IS NULL")
    sql = TICKET_LIST_SQL + (" WHERE " + " AND ".join(where) if where else "")
    sql += """ ORDER BY CASE WHEN t.status IN ('Resolved','Closed') THEN 1 ELSE 0 END,
               CASE t.priority WHEN 'Critical' THEN 0 WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END,
               t.due_at"""
    rows = q(sql, args)
    sla = request.args.get("sla")
    if sla:
        rows = [r for r in rows if sla_info(r)["state"] == sla]
    return rows


def counts(where="1=1", args=()):
    r = q(f"""SELECT COUNT(*) total,
                SUM(status='Open') open_, SUM(status='Assigned') assigned,
                SUM(status='In Progress') progress, SUM(status='On Hold') hold,
                SUM(status='Reopened') reopened,
                SUM(status IN ('Resolved','Closed')) done,
                SUM(escalation_level>0 AND status NOT IN ('Resolved','Closed')) escalated,
                SUM(assigned_to IS NULL AND status NOT IN ('Resolved','Closed')) unassigned
              FROM tickets t WHERE {where}""", args, one=True)
    return {k: (r[k] or 0) for k in r.keys()}


# --------------------------------------------------------------------------
# Public + authentication routes
# --------------------------------------------------------------------------
@app.route("/")
def index():
    user = current_user()
    if user:
        return redirect(url_for(f"{user['role']}_dashboard"))
    return render_template("index.html")


def do_login(role: str, template_title: str):
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pwd = request.form.get("password", "")
        u = q("SELECT * FROM users WHERE email=? AND role=? AND is_active=1", (email, role), one=True)
        if u and check_password_hash(u["password_hash"], pwd):
            session.clear()
            session["uid"] = u["id"]
            nxt = request.args.get("next", "")
            if nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            return redirect(url_for(f"{role}_dashboard"))
        flash("Invalid email or password for this portal.", "error")
    return render_template("login.html", role=role, title=template_title)


@app.route("/login", methods=["GET", "POST"])
def customer_login():
    return do_login("customer", "Customer Portal")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    return do_login("admin", "Admin Console")


@app.route("/employee/login", methods=["GET", "POST"])
def employee_login():
    return do_login("employee", "Employee Workspace")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        pwd = request.form.get("password", "")
        if not name or "@" not in email or len(pwd) < 6:
            flash("Please enter your name, a valid email and a password of 6+ characters.", "error")
        elif q("SELECT 1 FROM users WHERE email=?", (email,), one=True):
            flash("An account with this email already exists.", "error")
        else:
            uid = ex("INSERT INTO users(name,email,phone,company,password_hash,role,created_at) VALUES (?,?,?,?,?,?,?)",
                     (name, email, request.form.get("phone", "").strip(), request.form.get("company", "").strip(),
                      generate_password_hash(pwd), "customer", iso(now())))
            session.clear()
            session["uid"] = uid
            flash("Welcome! Your account is ready.", "success")
            return redirect(url_for("customer_dashboard"))
    return render_template("register.html")


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        u = q("SELECT * FROM users WHERE email=? AND role='customer'", (email,), one=True)
        if u:
            otp = f"{secrets.randbelow(1000000):06d}"
            ex("INSERT INTO password_resets(user_id,otp_hash,expires_at,created_at) VALUES (?,?,?,?)",
               (u["id"], generate_password_hash(otp), iso(now() + timedelta(minutes=10)), iso(now())))
            send_email(u["email"], "[HelpDesk] Your password reset OTP",
                       f"Your OTP to reset your HelpDesk Pro password is {otp}.\nIt expires in 10 minutes. "
                       f"If you didn't request this, you can ignore this email.")
        flash("If that email is registered, an OTP has been sent to it.", "success")
        return redirect(url_for("reset_password", email=email))
    return render_template("forgot_password.html")


@app.route("/reset-password", methods=["GET", "POST"])
def reset_password():
    email = request.args.get("email", "").strip().lower()
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        otp = request.form.get("otp", "").strip()
        pwd = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        u = q("SELECT * FROM users WHERE email=? AND role='customer'", (email,), one=True)
        if not u:
            flash("Invalid email or OTP.", "error")
        elif len(pwd) < 6:
            flash("Password must be at least 6 characters.", "error")
        elif pwd != confirm:
            flash("New password and confirm password do not match.", "error")
        else:
            row = q("""SELECT * FROM password_resets WHERE user_id=? AND used=0 AND expires_at>?
                       ORDER BY id DESC LIMIT 1""", (u["id"], iso(now())), one=True)
            if not row or not check_password_hash(row["otp_hash"], otp):
                flash("Invalid or expired OTP.", "error")
            else:
                ex("UPDATE password_resets SET used=1 WHERE id=?", (row["id"],))
                ex("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pwd), u["id"]))
                flash("Password updated. Please sign in with your new password.", "success")
                return redirect(url_for("customer_login"))
        return render_template("reset_password.html", email=email)
    return render_template("reset_password.html", email=email)


@app.route("/customer/logout", methods=["POST"], endpoint="customer_logout")
@app.route("/admin/logout", methods=["POST"], endpoint="admin_logout")
@app.route("/employee/logout", methods=["POST"], endpoint="employee_logout")
def logout():
    role = current_user()["role"] if current_user() else "customer"
    session.clear()
    return redirect(url_for({"admin": "admin_login", "employee": "employee_login"}.get(role, "customer_login")))


# --------------------------------------------------------------------------
# Shared: attachments + notifications
# --------------------------------------------------------------------------
def can_view_ticket(user, t) -> bool:
    if user["role"] == "admin":
        return True
    if user["role"] == "customer":
        return t["customer_id"] == user["id"]
    return t["assigned_to"] == user["id"]


@app.route("/customer/attachment/<int:att_id>", endpoint="customer_attachment")
@app.route("/admin/attachment/<int:att_id>", endpoint="admin_attachment")
@app.route("/employee/attachment/<int:att_id>", endpoint="employee_attachment")
@role_required("customer", "admin", "employee")
def attachment(att_id):
    a = q("SELECT * FROM attachments WHERE id=?", (att_id,), one=True)
    if not a:
        abort(404)
    t = q("SELECT * FROM tickets WHERE id=?", (a["ticket_id"],), one=True)
    user = current_user()
    if not can_view_ticket(user, t) or (a["is_internal"] and user["role"] == "customer"):
        abort(403)
    return send_from_directory(UPLOAD_DIR, a["stored_name"], download_name=a["original_name"],
                               as_attachment=request.args.get("dl") == "1")


@app.route("/customer/notifications", endpoint="customer_notifications")
@app.route("/admin/notifications", endpoint="admin_notifications")
@app.route("/employee/notifications", endpoint="employee_notifications")
@role_required("customer", "admin", "employee")
def notifications():
    user = current_user()
    rows = q("""SELECT n.*, t.ticket_no FROM notifications n LEFT JOIN tickets t ON t.id=n.ticket_id
                WHERE n.user_id=? ORDER BY n.created_at DESC, n.id DESC LIMIT 100""", (user["id"],))
    return render_template("notifications.html", rows=rows)


@app.route("/customer/notifications/read", methods=["POST"], endpoint="customer_notifications_read")
@app.route("/admin/notifications/read", methods=["POST"], endpoint="admin_notifications_read")
@app.route("/employee/notifications/read", methods=["POST"], endpoint="employee_notifications_read")
@role_required("customer", "admin", "employee")
def notifications_read():
    user = current_user()
    ex("UPDATE notifications SET is_read=1 WHERE user_id=?", (user["id"],))
    return redirect(request.referrer or url_for(f"{user['role']}_notifications"))


@app.route("/customer/notifications/delete", methods=["POST"], endpoint="customer_notifications_delete")
@app.route("/admin/notifications/delete", methods=["POST"], endpoint="admin_notifications_delete")
@app.route("/employee/notifications/delete", methods=["POST"], endpoint="employee_notifications_delete")
@role_required("customer", "admin", "employee")
def notifications_delete():
    user = current_user()
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
    if ids:
        ex(f"DELETE FROM notifications WHERE user_id=? AND id IN ({','.join('?'*len(ids))})",
           (user["id"], *ids))
        flash(f"Deleted {len(ids)} notification{'s' if len(ids) != 1 else ''}.", "success")
    else:
        flash("Select at least one notification to delete.", "error")
    return redirect(request.referrer or url_for(f"{user['role']}_notifications"))


@app.route("/customer/notifications/<int:nid>", endpoint="customer_notification_open")
@app.route("/admin/notifications/<int:nid>", endpoint="admin_notification_open")
@app.route("/employee/notifications/<int:nid>", endpoint="employee_notification_open")
@role_required("customer", "admin", "employee")
def notification_open(nid):
    user = current_user()
    n = q("SELECT * FROM notifications WHERE id=? AND user_id=?", (nid, user["id"]), one=True)
    if not n:
        abort(404)
    ex("UPDATE notifications SET is_read=1 WHERE id=?", (nid,))
    if n["ticket_id"]:
        if user["role"] == "customer":
            t = q("SELECT ticket_no FROM tickets WHERE id=?", (n["ticket_id"],), one=True)
            return redirect(url_for("customer_ticket", ticket_no=t["ticket_no"]))
        return redirect(url_for(f"{user['role']}_ticket", ticket_id=n["ticket_id"]))
    return redirect(url_for(f"{user['role']}_notifications"))


# --------------------------------------------------------------------------
# CUSTOMER PANEL
# --------------------------------------------------------------------------
@app.route("/customer/dashboard")
@role_required("customer")
def customer_dashboard():
    uid = current_user()["id"]
    c = counts("customer_id=?", (uid,))
    recent = q(TICKET_LIST_SQL + " WHERE t.customer_id=? ORDER BY t.updated_at DESC LIMIT 6", (uid,))
    updates = q("""SELECT u.*, t.ticket_no, us.name author FROM ticket_updates u
                   JOIN tickets t ON t.id=u.ticket_id LEFT JOIN users us ON us.id=u.user_id
                   WHERE t.customer_id=? AND u.is_internal=0 AND u.user_id IS NOT ?
                   ORDER BY u.created_at DESC LIMIT 6""", (uid, uid))
    return render_template("customer/dashboard.html", c=c, recent=recent, updates=updates)


@app.route("/customer/tickets/new", methods=["GET", "POST"])
@role_required("customer")
def customer_new_ticket():
    user = current_user()
    if request.method == "POST":
        f = request.form
        title, category = f.get("title", "").strip(), f.get("category")
        priority, desc = f.get("priority"), f.get("description", "").strip()
        if not title or not desc or category not in CATEGORIES or priority not in PRIORITIES:
            flash("Please fill subject, category, priority and description.", "error")
            return render_template("customer/new_ticket.html", form=f)
        ts = now()
        due = ts + timedelta(hours=SLA_HOURS[priority])
        dept = q("SELECT id FROM departments WHERE name=?", (CATEGORY_DEPT.get(category),), one=True)
        tid = ex("""INSERT INTO tickets(customer_id,title,category,priority,description,
                    status,department_id,created_at,updated_at,due_at)
                    VALUES (?,?,?,?,?, 'Open', ?,?,?,?)""",
                 (user["id"], title, category, priority, desc,
                  dept["id"] if dept else None, iso(ts), iso(ts), iso(due)))
        ticket_no = f"TKT-{ts.year}-{tid:05d}"
        ex("UPDATE tickets SET ticket_no=? WHERE id=?", (ticket_no, tid))
        upd = log_update(tid, user["id"], "created", f"Ticket raised: {title}")
        n = save_files(tid, upd, user["id"])
        notify(user["id"], tid, f"Your ticket {ticket_no} has been registered. We will resolve it within "
                                f"{SLA_HOURS[priority]} hours ({priority} priority).")
        notify_admins(tid, f"New {priority} ticket {ticket_no} from {user['name']}: {title}"
                           + (f" ({n} attachment{'s' if n != 1 else ''})" if n else ""))
        flash(f"Ticket {ticket_no} created. Save this token number to track your issue.", "success")
        return redirect(url_for("customer_ticket", ticket_no=ticket_no))
    return render_template("customer/new_ticket.html", form={})


@app.route("/customer/tickets")
@role_required("customer")
def customer_tickets():
    rows = filtered_tickets(["t.customer_id=?"], [current_user()["id"]])
    return render_template("customer/tickets.html", rows=rows)


@app.route("/customer/history")
@role_required("customer")
def customer_history():
    uid = current_user()["id"]
    term = request.args.get("q", "").strip()
    if term:
        tickets = q(TICKET_LIST_SQL + """ WHERE t.customer_id=? AND (t.ticket_no LIKE ? OR t.title LIKE ?)
                    ORDER BY t.created_at DESC LIMIT 50""", (uid, f"%{term}%", f"%{term}%"))
    else:
        tickets = q(TICKET_LIST_SQL + " WHERE t.customer_id=? ORDER BY t.created_at DESC LIMIT 50", (uid,))
    results = [{"t": t} for t in tickets]
    return render_template("customer/history.html", term=term, results=results)


@app.route("/customer/track")
@role_required("customer")
def customer_track():
    no = request.args.get("ticket_no", "").strip().upper()
    t = q("SELECT ticket_no FROM tickets WHERE ticket_no=? AND customer_id=?", (no, current_user()["id"]), one=True)
    if not t:
        flash(f"No ticket found with ID '{no}' on your account.", "error")
        return redirect(request.referrer or url_for("customer_dashboard"))
    return redirect(url_for("customer_ticket", ticket_no=t["ticket_no"]))


@app.route("/customer/tickets/<ticket_no>", methods=["GET", "POST"])
@role_required("customer")
def customer_ticket(ticket_no):
    user = current_user()
    row = q("SELECT id FROM tickets WHERE ticket_no=? AND customer_id=?", (ticket_no, user["id"]), one=True)
    if not row:
        abort(404)
    t = get_ticket_or_404(row["id"])
    if request.method == "POST":
        action = request.form.get("action")
        if action == "comment":
            msg = request.form.get("message", "").strip()
            if msg or request.files.get("attachments"):
                upd = log_update(t["id"], user["id"], "comment", msg or "(attachment added)")
                save_files(t["id"], upd, user["id"])
                if t["status"] == "On Hold":
                    ex("UPDATE tickets SET status='In Progress' WHERE id=?", (t["id"],))
                    log_update(t["id"], None, "status", "Customer replied — status changed to In Progress")
                target = t["assigned_to"]
                if target:
                    notify(target, t["id"], f"Customer replied on {t['ticket_no']}.", email=False)
                else:
                    notify_admins(t["id"], f"Customer replied on unassigned ticket {t['ticket_no']}.")
                flash("Your message was added to the ticket.", "success")
        elif action == "close" and t["status"] == "Resolved":
            rating = request.form.get("rating", type=int)
            ex("UPDATE tickets SET status='Closed', closed_at=?, rating=?, feedback=? WHERE id=?",
               (iso(now()), rating if rating in range(1, 6) else None, request.form.get("feedback", "").strip(), t["id"]))
            log_update(t["id"], user["id"], "status", f"Customer confirmed the fix and closed the ticket"
                       + (f" · rated {rating}/5" if rating else ""))
            if t["assigned_to"]:
                notify(t["assigned_to"], t["id"], f"{t['ticket_no']} closed by customer"
                       + (f" with rating {rating}/5." if rating else "."), email=False)
            flash("Thanks! Ticket closed.", "success")
        elif action == "reopen" and t["status"] in ("Resolved", "Closed"):
            reason = request.form.get("reason", "").strip() or "Issue still persists."
            ex("UPDATE tickets SET status='Reopened', resolved_at=NULL, closed_at=NULL WHERE id=?", (t["id"],))
            log_update(t["id"], user["id"], "status", f"Ticket reopened by customer: {reason}")
            if t["assigned_to"]:
                notify(t["assigned_to"], t["id"], f"{t['ticket_no']} was reopened by the customer.", email=False)
            notify_admins(t["id"], f"{t['ticket_no']} reopened by customer.")
            flash("Ticket reopened. Our team will look into it again.", "success")
        return redirect(url_for("customer_ticket", ticket_no=ticket_no))
    updates, files, by_update = ticket_bundle(t, include_internal=False)
    return render_template("customer/ticket.html", t=t, updates=updates, files=files, by_update=by_update)


# --------------------------------------------------------------------------
# ADMIN PANEL
# --------------------------------------------------------------------------
@app.route("/admin/dashboard")
@role_required("admin")
def admin_dashboard():
    c = counts()
    active = q(f"SELECT * FROM tickets WHERE status IN ({','.join('?'*len(ACTIVE_STATUSES))})", ACTIVE_STATUSES)
    states = [sla_info(t)["state"] for t in active]
    sla = {"breached": states.count("breached"), "risk": states.count("risk"), "ok": states.count("ok")}
    done = q("SELECT * FROM tickets WHERE status IN ('Resolved','Closed')")
    met = sum(1 for t in done if sla_info(t)["state"] == "met")
    compliance = round(met / len(done) * 100) if done else 100
    res_hours = [(parse(t["resolved_at"]) - parse(t["created_at"])).total_seconds() / 3600
                 for t in done if t["resolved_at"]]
    avg_res = round(sum(res_hours) / len(res_hours), 1) if res_hours else 0
    by_status = [(s, q("SELECT COUNT(*) c FROM tickets WHERE status=?", (s,), one=True)["c"]) for s in STATUSES]
    by_priority = [(p, q(f"SELECT COUNT(*) c FROM tickets WHERE priority=? AND status IN "
                         f"({','.join('?'*len(ACTIVE_STATUSES))})", (p, *ACTIVE_STATUSES), one=True)["c"])
                   for p in PRIORITIES]
    by_dept = q(f"""SELECT d.name, COUNT(t.id) c FROM departments d
                    LEFT JOIN tickets t ON t.department_id=d.id AND t.status IN ({','.join('?'*len(ACTIVE_STATUSES))})
                    GROUP BY d.id ORDER BY c DESC""", ACTIVE_STATUSES)
    ratings = q("SELECT AVG(rating) r FROM tickets WHERE rating IS NOT NULL", one=True)["r"]
    return render_template("admin/dashboard.html", c=c, sla=sla, compliance=compliance, avg_res=avg_res,
                           by_status=by_status, by_priority=by_priority, by_dept=by_dept,
                           csat=round(ratings, 1) if ratings else None)


@app.route("/admin/tickets")
@role_required("admin")
def admin_tickets():
    rows = filtered_tickets([], [])
    depts = q("SELECT * FROM departments ORDER BY name")
    return render_template("admin/tickets.html", rows=rows, depts=depts)


@app.route("/admin/tickets/<int:ticket_id>", methods=["GET", "POST"])
@role_required("admin")
def admin_ticket(ticket_id):
    user = current_user()
    t = get_ticket_or_404(ticket_id)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "assign":
            dept_id = request.form.get("department_id", type=int)
            emp_id = request.form.get("employee_id", type=int)
            emp = q("SELECT * FROM users WHERE id=? AND role='employee' AND is_active=1", (emp_id,), one=True)
            dept = q("SELECT * FROM departments WHERE id=?", (dept_id,), one=True)
            if not dept or not emp:
                flash("Choose a department and an employee.", "error")
            else:
                status = t["status"] if t["status"] in ("In Progress", "On Hold") else "Assigned"
                ex("""UPDATE tickets SET department_id=?, assigned_to=?, status=?, assigned_at=?,
                      first_response_at=COALESCE(first_response_at, ?) WHERE id=?""",
                   (dept_id, emp_id, status, iso(now()), iso(now()), t["id"]))
                note = request.form.get("note", "").strip()
                log_update(t["id"], user["id"], "assignment",
                           f"Assigned to {emp['name']} ({dept['name']})" + (f" — {note}" if note else ""), internal=True)
                log_update(t["id"], None, "status",
                           f"Your ticket has been assigned to our {dept['name']} team.")
                notify(emp_id, t["id"], f"New ticket assigned to you: {t['ticket_no']} — {t['title']} "
                                        f"({t['priority']}, due {fmt(t['due_at'], True)})")
                notify(t["customer_id"], t["id"],
                       f"{t['ticket_no']}: your issue is now with our {dept['name']} team.")
                flash(f"Assigned to {emp['name']}.", "success")
        elif action == "priority":
            p = request.form.get("priority")
            if p in PRIORITIES and p != t["priority"]:
                due = parse(t["created_at"]) + timedelta(hours=SLA_HOURS[p])
                ex("UPDATE tickets SET priority=?, due_at=?, escalation_level=0 WHERE id=?", (p, iso(due), t["id"]))
                log_update(t["id"], user["id"], "system",
                           f"Priority changed {t['priority']} → {p}. New SLA due {fmt(iso(due))}.", internal=True)
                flash("Priority and SLA updated.", "success")
        elif action == "escalate":
            lvl = min((t["escalation_level"] or 0) + 1, 3)
            reason = request.form.get("reason", "").strip() or "Manual escalation by admin"
            ex("UPDATE tickets SET escalation_level=? WHERE id=?", (lvl, t["id"]))
            log_update(t["id"], user["id"], "escalation", f"Escalated to Level {lvl}: {reason}", internal=True)
            if t["assigned_to"]:
                notify(t["assigned_to"], t["id"], f"{t['ticket_no']} escalated to Level {lvl}: {reason}")
            flash(f"Escalated to Level {lvl}.", "success")
        elif action == "reply":
            msg = request.form.get("message", "").strip()
            internal = request.form.get("internal") == "1"
            if msg:
                upd = log_update(t["id"], user["id"], "note" if internal else "comment", msg, internal=internal)
                save_files(t["id"], upd, user["id"], internal=internal)
                ex("UPDATE tickets SET first_response_at=COALESCE(first_response_at, ?) WHERE id=?",
                   (iso(now()), t["id"]))
                if not internal:
                    notify(t["customer_id"], t["id"], f"Update on {t['ticket_no']}: {msg[:140]}")
                flash("Note added." if internal else "Reply sent to customer.", "success")
        elif action == "status":
            s = request.form.get("status")
            if s in STATUSES and s != t["status"]:
                extra = ""
                if s == "Resolved":
                    extra = ", resolved_at=COALESCE(resolved_at, ?)"
                elif s == "Closed":
                    extra = ", closed_at=?"
                args = (s, iso(now()), t["id"]) if extra else (s, t["id"])
                ex(f"UPDATE tickets SET status=?{extra} WHERE id=?", args)
                log_update(t["id"], user["id"], "status", f"Status changed to {s}")
                notify(t["customer_id"], t["id"], f"{t['ticket_no']} status changed to {s}.")
                flash("Status updated.", "success")
        return redirect(url_for("admin_ticket", ticket_id=ticket_id))
    updates, files, by_update = ticket_bundle(t, include_internal=True)
    depts = q("SELECT * FROM departments ORDER BY name")
    employees = q(f"""SELECT u.*, d.name dept_name,
                        (SELECT COUNT(*) FROM tickets x WHERE x.assigned_to=u.id
                         AND x.status IN ({','.join('?'*len(ACTIVE_STATUSES))})) load
                     FROM users u LEFT JOIN departments d ON d.id=u.department_id
                     WHERE u.role='employee' AND u.is_active=1 ORDER BY u.name""", ACTIVE_STATUSES)
    return render_template("admin/ticket.html", t=t, updates=updates, files=files, by_update=by_update,
                           depts=depts, employees=employees)


@app.route("/admin/sla")
@role_required("admin")
def admin_sla():
    active = filtered_tickets([f"t.status IN ({','.join('?'*len(ACTIVE_STATUSES))})"], list(ACTIVE_STATUSES))
    breached = [t for t in active if sla_info(t)["state"] == "breached"]
    risk = [t for t in active if sla_info(t)["state"] == "risk"]
    escalated = [t for t in active if t["escalation_level"]]
    done = q("SELECT * FROM tickets WHERE status IN ('Resolved','Closed')")
    per_priority = []
    for p in PRIORITIES:
        dp = [t for t in done if t["priority"] == p]
        met = sum(1 for t in dp if sla_info(t)["state"] == "met")
        per_priority.append({"p": p, "hours": SLA_HOURS[p], "total": len(dp), "met": met,
                             "pct": round(met / len(dp) * 100) if dp else None})
    resolved = q(TICKET_LIST_SQL + " WHERE t.status IN ('Resolved','Closed') ORDER BY t.resolved_at DESC LIMIT 10")
    return render_template("admin/sla.html", breached=breached, risk=risk, escalated=escalated,
                           per_priority=per_priority, resolved=resolved)


@app.route("/admin/history")
@role_required("admin")
def admin_history():
    term = request.args.get("q", "").strip()
    results = []
    if term:
        tickets = q(TICKET_LIST_SQL + " WHERE t.ticket_no LIKE ? OR c.name LIKE ? ORDER BY t.created_at DESC LIMIT 25",
                    (f"%{term}%", f"%{term}%"))
        for t in tickets:
            updates, files, by_update = ticket_bundle(t, include_internal=True)
            results.append({"t": t, "updates": updates, "by_update": by_update})
    return render_template("admin/history.html", term=term, results=results)


@app.route("/admin/team", methods=["GET", "POST"])
@role_required("admin")
def admin_team():
    if request.method == "POST":
        f = request.form
        name, email, pwd = f.get("name", "").strip(), f.get("email", "").strip().lower(), f.get("password", "")
        dept_raw = f.get("department_id", "")
        new_dept_name = f.get("new_department_name", "").strip()
        dept = None
        if dept_raw == "__new__":
            if new_dept_name:
                existing = q("SELECT id FROM departments WHERE name=?", (new_dept_name,), one=True)
                dept = existing["id"] if existing else ex(
                    "INSERT INTO departments(name, description) VALUES (?,?)", (new_dept_name, ""))
        else:
            dept = int(dept_raw) if dept_raw.isdigit() else None
        if not name or "@" not in email or len(pwd) < 6 or not dept:
            flash("Name, valid email, department and a 6+ character password are required.", "error")
        elif q("SELECT 1 FROM users WHERE email=?", (email,), one=True):
            flash("Email already in use.", "error")
        else:
            ex("INSERT INTO users(name,email,password_hash,role,department_id,created_at)"
               " VALUES (?,?,?,?,?,?)",
               (name, email, generate_password_hash(pwd), "employee", dept, iso(now())))
            flash(f"Employee {name} added.", "success")
        return redirect(url_for("admin_team"))
    team = q(f"""SELECT u.*, d.name dept_name,
                   (SELECT COUNT(*) FROM tickets x WHERE x.assigned_to=u.id
                    AND x.status IN ({','.join('?'*len(ACTIVE_STATUSES))})) load,
                   (SELECT COUNT(*) FROM tickets x WHERE x.assigned_to=u.id
                    AND x.status IN ('Resolved','Closed')) solved
                FROM users u LEFT JOIN departments d ON d.id=u.department_id
                WHERE u.role='employee' ORDER BY d.name, u.name""", ACTIVE_STATUSES)
    depts = q("SELECT * FROM departments ORDER BY name")
    return render_template("admin/team.html", team=team, depts=depts)


@app.route("/admin/team/<int:eid>/edit", methods=["GET", "POST"])
@role_required("admin")
def admin_team_edit(eid):
    emp = q("SELECT * FROM users WHERE id=? AND role='employee'", (eid,), one=True)
    if not emp:
        flash("Employee not found.", "error")
        return redirect(url_for("admin_team"))
    depts = q("SELECT * FROM departments ORDER BY name")
    if request.method == "POST":
        f = request.form
        name, email = f.get("name", "").strip(), f.get("email", "").strip().lower()
        dept_raw = f.get("department_id", "")
        dept = int(dept_raw) if dept_raw.isdigit() else None
        if not name or "@" not in email or not dept:
            flash("Name, valid email and department are required.", "error")
        elif q("SELECT 1 FROM users WHERE email=? AND id!=?", (email, eid), one=True):
            flash("Email already in use.", "error")
        else:
            ex("UPDATE users SET name=?, email=?, department_id=? WHERE id=?",
               (name, email, dept, eid))
            flash(f"Employee {name} updated.", "success")
            return redirect(url_for("admin_team"))
    return render_template("admin/team_edit.html", emp=emp, depts=depts)


@app.route("/admin/team/<int:eid>/delete", methods=["POST"])
@role_required("admin")
def admin_team_delete(eid):
    emp = q("SELECT * FROM users WHERE id=? AND role='employee'", (eid,), one=True)
    if not emp:
        flash("Employee not found.", "error")
        return redirect(url_for("admin_team"))
    ex("UPDATE tickets SET assigned_to=NULL WHERE assigned_to=?", (eid,))
    ex("UPDATE ticket_updates SET user_id=NULL WHERE user_id=?", (eid,))
    ex("UPDATE attachments SET uploaded_by=NULL WHERE uploaded_by=?", (eid,))
    ex("DELETE FROM notifications WHERE user_id=?", (eid,))
    ex("DELETE FROM users WHERE id=? AND role='employee'", (eid,))
    flash(f"Employee {emp['name']} and all their data were deleted.", "success")
    return redirect(url_for("admin_team"))


# --------------------------------------------------------------------------
# EMPLOYEE PANEL
# --------------------------------------------------------------------------
@app.route("/employee/dashboard")
@role_required("employee")
def employee_dashboard():
    uid = current_user()["id"]
    c = counts("assigned_to=?", (uid,))
    mine = filtered_tickets(["t.assigned_to=?", f"t.status IN ({','.join('?'*len(ACTIVE_STATUSES))})"],
                            [uid, *ACTIVE_STATUSES])
    due_soon = [t for t in mine if sla_info(t)["state"] in ("risk", "breached")]
    resolved_week = q("SELECT COUNT(*) c FROM tickets WHERE assigned_to=? AND resolved_at>=?",
                      (uid, iso(now() - timedelta(days=7))), one=True)["c"]
    return render_template("employee/dashboard.html", c=c, mine=mine[:8], due_soon=due_soon,
                           resolved_week=resolved_week)


@app.route("/employee/tickets")
@role_required("employee")
def employee_tickets():
    rows = filtered_tickets(["t.assigned_to=?"], [current_user()["id"]])
    return render_template("employee/tickets.html", rows=rows)


@app.route("/employee/tickets/<int:ticket_id>", methods=["GET", "POST"])
@role_required("employee")
def employee_ticket(ticket_id):
    user = current_user()
    t = get_ticket_or_404(ticket_id)
    if t["assigned_to"] != user["id"]:
        abort(403)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "start" and t["status"] in ("Assigned", "Open", "Reopened", "On Hold"):
            ex("UPDATE tickets SET status='In Progress', first_response_at=COALESCE(first_response_at, ?) WHERE id=?",
               (iso(now()), t["id"]))
            log_update(t["id"], user["id"], "status", f"{user['name']} started working on your issue.")
            notify(t["customer_id"], t["id"], f"{t['ticket_no']}: an engineer is now working on your issue.")
            flash("Status set to In Progress.", "success")
        elif action == "note":
            msg = request.form.get("message", "").strip()
            if msg:
                upd = log_update(t["id"], user["id"], "note", msg, internal=True)
                save_files(t["id"], upd, user["id"], internal=True)
                flash("Investigation note saved (internal).", "success")
        elif action == "notify":
            msg = request.form.get("message", "").strip()
            hold = request.form.get("hold") == "1"
            if msg:
                upd = log_update(t["id"], user["id"], "comment", msg)
                save_files(t["id"], upd, user["id"])
                if hold:
                    ex("UPDATE tickets SET status='On Hold' WHERE id=?", (t["id"],))
                    log_update(t["id"], None, "status", "Waiting for customer response (On Hold)")
                notify(t["customer_id"], t["id"], f"Update on {t['ticket_no']}: {msg[:140]}")
                flash("Customer notified.", "success")
        elif action == "resolve":
            rc = request.form.get("root_cause", "").strip()
            res = request.form.get("resolution", "").strip()
            if not res:
                flash("Resolution details are required to resolve a ticket.", "error")
            else:
                ex("UPDATE tickets SET status='Resolved', root_cause=?, resolution=?, resolved_at=? WHERE id=?",
                   (rc, res, iso(now()), t["id"]))
                upd = log_update(t["id"], user["id"], "resolution",
                                 f"Resolved: {res}" + (f"\nRoot cause: {rc}" if rc else ""))
                save_files(t["id"], upd, user["id"])
                if request.form.get("notify") == "1":
                    notify(t["customer_id"], t["id"],
                           f"Good news! {t['ticket_no']} has been resolved: {res[:140]}. "
                           f"Please confirm and close, or reopen if the issue persists.")
                notify_admins(t["id"], f"{t['ticket_no']} resolved by {user['name']}.")
                flash("Ticket resolved and customer notified.", "success")
        return redirect(url_for("employee_ticket", ticket_id=ticket_id))
    updates, files, by_update = ticket_bundle(t, include_internal=True)
    history = q("SELECT ticket_no, title, status, created_at FROM tickets WHERE customer_id=? AND id!=? "
                "ORDER BY created_at DESC LIMIT 5", (t["customer_id"], t["id"]))
    return render_template("employee/ticket.html", t=t, updates=updates, files=files, by_update=by_update,
                           history=history)


@app.route("/employee/history")
@role_required("employee")
def employee_history():
    uid = current_user()["id"]
    term = request.args.get("q", "").strip()
    results = []
    if term:
        tickets = q(TICKET_LIST_SQL + """ WHERE t.assigned_to=? AND (t.ticket_no LIKE ? OR c.name LIKE ?)
                    ORDER BY t.created_at DESC LIMIT 25""", (uid, f"%{term}%", f"%{term}%"))
        results = [{"t": t} for t in tickets]
    return render_template("employee/history.html", term=term, results=results)


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, msg="You don't have access to this page."), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, msg="We couldn't find that page or ticket."), 404


@app.errorhandler(413)
def too_large(_e):
    return render_template("error.html", code=413, msg="Upload too large. Max 25 MB per submission."), 413


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400, msg=getattr(e, "description", "Bad request.")), 400


init_db()  # create tables / demo data on import (works with `python main.py` and WSGI servers)


def _local_ips() -> set[str]:
    """Best-effort set of this machine's LAN IPv4 addresses, for the dev HTTPS cert."""
    ips = {"127.0.0.1"}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        ips.add(socket.gethostbyname(socket.gethostname()))
    except OSError:
        pass
    return ips


def _dev_https_cert() -> tuple[str, str]:
    """Generate a throwaway self-signed cert (valid for localhost + this machine's LAN IPs)
    so the browser's screen-capture API works over https:// on a LAN, not just localhost.
    Regenerated each run (cheap) so it always matches the current LAN IP."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "helpdesk.local")])
    san = [x509.DNSName("localhost")]
    for ip in _local_ips():
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(ip)))
        except ValueError:
            pass
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(days=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_dir = tempfile.mkdtemp(prefix="helpdesk_cert_")
    cert_path, key_path = os.path.join(cert_dir, "cert.pem"), os.path.join(cert_dir, "key.pem")
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                   serialization.NoEncryption()))
    return cert_path, key_path


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    https_port = int(os.environ.get("HTTPS_PORT", 5443))
    print(f"  HelpDesk Pro running at  http://127.0.0.1:{port}")

    if os.environ.get("HELPDESK_NO_HTTPS") != "1":
        try:
            cert_path, key_path = _dev_https_cert()
            lan_ip = next((ip for ip in _local_ips() if ip != "127.0.0.1"), "127.0.0.1")
            print(f"  + HTTPS (for screen capture on LAN) at  https://{lan_ip}:{https_port}"
                  f"  (self-signed - browsers will warn once, click through)\n")
            threading.Thread(
                target=lambda: app.run(host="0.0.0.0", port=https_port, debug=False,
                                        ssl_context=(cert_path, key_path), use_reloader=False),
                daemon=True,
            ).start()
        except ImportError:
            print("  (install the 'cryptography' package to also serve HTTPS for LAN screen capture)\n")

    app.run(host="0.0.0.0", port=port, debug=os.environ.get("FLASK_DEBUG") == "1")
