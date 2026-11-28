"""HTTP API: list quotes, read the audit trail, approve or reject.

Run: uvicorn app.api:app --port 8000

Acting endpoints need an X-User-Id header naming a user from approvers.csv.
Reads (GET) are open. Only a specialist (pending_specialist) or the routed
approver (pending_approver) may approve or reject; anyone else gets 403.
"""
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from app import reporting, store


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = store.connect()
    store.init_db(conn)
    conn.close()
    yield


app = FastAPI(title="Ridgeline Quote Approvals", lifespan=lifespan)


def get_conn():
    conn = store.connect()
    try:
        yield conn
    finally:
        conn.close()


def current_user(x_user_id: str | None = Header(default=None)):
    """The calling approver or specialist, from the X-User-Id header."""
    if not x_user_id:
        raise HTTPException(401, "X-User-Id header required")
    user = reporting.load_approvers().get(x_user_id)
    if user is None:
        raise HTTPException(403, f"unknown user {x_user_id}")
    return user


class Decision(BaseModel):
    reason: str | None = None


@app.get("/")
def index():
    """Landing page so the bare URL does not 404."""
    return {
        "service": "Ridgeline Quote Approvals",
        "docs": "/docs",
        "endpoints": [
            "GET /quotes",
            "GET /quotes/{draft_id}/audit",
            "POST /quotes/{draft_id}/approve  (X-User-Id header)",
            "POST /quotes/{draft_id}/reject  (X-User-Id header)",
        ],
    }


@app.get("/quotes")
def list_quotes(status: str | None = None, conn=Depends(get_conn)):
    return store.list_quotes(conn, status)


@app.get("/quotes/{draft_id}/audit")
def quote_audit(draft_id: str, conn=Depends(get_conn)):
    try:
        return store.get_audit(conn, draft_id)
    except store.NotFound:
        raise HTTPException(404, f"quote {draft_id} not found")


def _act(action: str, draft_id: str, body: Decision | None, user, conn):
    try:
        return store.decide(conn, draft_id, user.approver_id, user.role, action,
                            body.reason if body else None)
    except store.NotFound:
        raise HTTPException(404, f"quote {draft_id} not found")
    except store.Forbidden as e:
        raise HTTPException(403, str(e))
    except store.Conflict as e:
        raise HTTPException(409, str(e))


@app.post("/quotes/{draft_id}/approve")
def approve(draft_id: str, body: Decision | None = None,
            user=Depends(current_user), conn=Depends(get_conn)):
    return _act("approve", draft_id, body, user, conn)


@app.post("/quotes/{draft_id}/reject")
def reject(draft_id: str, body: Decision | None = None,
           user=Depends(current_user), conn=Depends(get_conn)):
    return _act("reject", draft_id, body, user, conn)
