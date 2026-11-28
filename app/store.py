"""SQLite storage: quotes, approvals and an insert-only audit_log.

audit_log is never updated or deleted by this service, and triggers make
SQLite refuse any UPDATE or DELETE on it.
"""
import json
import os
import sqlite3
from datetime import datetime, timezone

from app import settings

PENDING_SPECIALIST, PENDING_APPROVER = "pending_specialist", "pending_approver"
APPROVED, REJECTED, DUPLICATE = "approved", "rejected", "duplicate"

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    draft_id     TEXT PRIMARY KEY,
    rfq_id       TEXT NOT NULL,
    customer_id  TEXT NOT NULL,
    status       TEXT NOT NULL,
    duplicate_of TEXT,
    route        TEXT,
    approver_id  TEXT,
    data         TEXT NOT NULL,      -- the full routing result as JSON
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id    TEXT NOT NULL REFERENCES quotes(draft_id),
    step        TEXT NOT NULL,       -- 'specialist' or 'approver'
    assigned_to TEXT,                -- routed approver id; NULL = any specialist
    decision    TEXT,                -- NULL until decided: approved, rejected, cancelled
    decided_by  TEXT,
    decided_at  TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id      TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    action        TEXT NOT NULL,
    at            TEXT NOT NULL,
    status_before TEXT,
    status_after  TEXT,
    details       TEXT
);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is insert-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is insert-only'); END;
"""


class NotFound(Exception):
    pass


class Forbidden(Exception):
    pass


class Conflict(Exception):
    pass


def db_path():
    return os.environ.get("QUOTES_DB", settings.BASE_DIR / "data" / "quotes.db")


def connect() -> sqlite3.Connection:
    path = db_path()
    if str(path) != ":memory:":
        os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None)  # explicit transactions
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _audit(conn, draft_id, user_id, action, before, after, details=None):
    conn.execute(
        "INSERT INTO audit_log (draft_id, user_id, action, at, status_before, status_after, details)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (draft_id, user_id, action, _now(), before, after,
         json.dumps(details) if details else None))


def save_quote(conn, item: dict, user_id: str = "system") -> bool:
    """Store one routing result. Returns False if the draft is already stored
    (re-running the batch never resets a quote's status).

    Status comes from the result: pending_specialist, or duplicate (which gets
    no approval request).
    """
    if conn.execute("SELECT 1 FROM quotes WHERE draft_id = ?", (item["draft_id"],)).fetchone():
        return False
    now = _now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO quotes (draft_id, rfq_id, customer_id, status, duplicate_of, route,"
            " approver_id, data, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (item["draft_id"], item["rfq_id"], item["customer_id"], item["status"],
             item.get("duplicate_of"), item.get("route"), item.get("approver_id"),
             json.dumps(item), now, now))
        if item["status"] != DUPLICATE:
            conn.execute("INSERT INTO approvals (draft_id, step) VALUES (?, 'specialist')",
                         (item["draft_id"],))
            if item.get("route") == "approver_required":
                conn.execute("INSERT INTO approvals (draft_id, step, assigned_to)"
                             " VALUES (?, 'approver', ?)", (item["draft_id"], item.get("approver_id")))
        _audit(conn, item["draft_id"], user_id, "created", None, item["status"],
               {"duplicate_of": item["duplicate_of"]} if item.get("duplicate_of") else None)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return True


def _quote_dict(row) -> dict:
    return {**json.loads(row["data"]), "status": row["status"], "approver_id": row["approver_id"]}


def list_quotes(conn, status: str | None = None) -> list:
    sql, args = "SELECT * FROM quotes", ()
    if status:
        sql, args = sql + " WHERE status = ?", (status,)
    return [_quote_dict(r) for r in conn.execute(sql + " ORDER BY draft_id", args)]


def get_quote(conn, draft_id: str) -> dict:
    row = conn.execute("SELECT * FROM quotes WHERE draft_id = ?", (draft_id,)).fetchone()
    if not row:
        raise NotFound(draft_id)
    return _quote_dict(row)


def get_audit(conn, draft_id: str) -> list:
    get_quote(conn, draft_id)  # NotFound if unknown
    rows = conn.execute("SELECT user_id, action, at, status_before, status_after, details"
                        " FROM audit_log WHERE draft_id = ? ORDER BY id", (draft_id,))
    return [{**dict(r), "details": json.loads(r["details"]) if r["details"] else None}
            for r in rows]


def decide(conn, draft_id: str, user_id: str, user_role: str, action: str,
           reason: str | None = None) -> dict:
    """Apply 'approve' or 'reject'.

    Only a specialist (while pending_specialist) or the routed approver (while
    pending_approver) may act. Raises NotFound, Forbidden or Conflict (the quote
    is already finished). The check, update and audit row share one transaction.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM quotes WHERE draft_id = ?", (draft_id,)).fetchone()
        if not row:
            raise NotFound(draft_id)
        before = row["status"]
        if before == PENDING_SPECIALIST:
            step, allowed = "specialist", user_role == "quote_specialist"
        elif before == PENDING_APPROVER:
            step, allowed = "approver", user_id == row["approver_id"]
        else:
            raise Conflict(f"quote is {before}")
        if not allowed:
            raise Forbidden(f"{user_id} may not {action} a quote in {before}")

        if action == "reject":
            after = REJECTED
        elif step == "specialist" and row["route"] == "approver_required":
            after = PENDING_APPROVER
        else:
            after = APPROVED
        now = _now()
        conn.execute("UPDATE quotes SET status = ?, updated_at = ? WHERE draft_id = ?",
                     (after, now, draft_id))
        conn.execute("UPDATE approvals SET decision = ?, decided_by = ?, decided_at = ?"
                     " WHERE draft_id = ? AND step = ? AND decision IS NULL",
                     (REJECTED if action == "reject" else APPROVED, user_id, now, draft_id, step))
        if action == "reject":  # later steps will never happen
            conn.execute("UPDATE approvals SET decision = 'cancelled', decided_at = ?"
                         " WHERE draft_id = ? AND decision IS NULL", (now, draft_id))
        _audit(conn, draft_id, user_id, action, before, after,
               {"step": step, "reason": reason} if reason else {"step": step})
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"draft_id": draft_id, "action": action, "status_before": before, "status_after": after}
