"""HTTP endpoints for a local, synthetic bank policy exercise."""

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager, closing
from datetime import date, datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .answering import answer_question, citation
from .config import DATA_DIR, DB_PATH, MODEL, ROOT
from .index import get_chunk, state


ACCOUNTS = {
    "sz_staff": dict(label="深圳柜员", tenant="demo", branch="sz", role="staff"),
    "gz_staff": dict(label="广州柜员", tenant="demo", branch="gz", role="staff"),
    "risk_officer": dict(label="深圳风险岗", tenant="demo", branch="sz", role="risk"),
    "partner_staff": dict(label="第二租户柜员", tenant="partner", branch="sz", role="staff"),
    "maintainer": dict(label="演练管理员", tenant="demo", branch="sz", role="admin"),
}
TOPICS = json.loads((DATA_DIR / "topics.json").read_text(encoding="utf-8"))
SESSION_KEY = secrets.token_bytes(32)
SESSION_TTL = 8 * 3600
Method = Literal["hybrid", "lexical", "vector"]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


def audit_db():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


@asynccontextmanager
async def lifespan(app: FastAPI):
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(audit_db()) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ask_audit (
                request_id TEXT PRIMARY KEY,
                account TEXT NOT NULL,
                as_of TEXT NOT NULL,
                method TEXT NOT NULL,
                status TEXT NOT NULL,
                elapsed_ms REAL NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS ask_audit_owner ON ask_audit(account, created_at DESC)")
    yield


app = FastAPI(title="银行制度 RAG 演练", lifespan=lifespan, docs_url=None, redoc_url=None)


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str


class AskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Question
    as_of: date = Field(default_factory=date.today)
    method: Method = "hybrid"


def signature(payload: str) -> str:
    return hmac.new(SESSION_KEY, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def issue_token(account: str) -> str:
    payload = f"{account}.{int(time.time()) + SESSION_TTL}.{secrets.token_hex(12)}"
    return f"{payload}.{signature(payload)}"


def authenticated_account(authorization: Annotated[str | None, Header()] = None) -> dict:
    if authorization and authorization.startswith("Bearer ") and len(authorization) < 256:
        account, separator, token = authorization.partition(" ")[2].partition(".")
        tail = token.split(".")
        if separator and account in ACCOUNTS and len(tail) == 3:
            expiry, nonce, supplied = tail
            payload = f"{account}.{expiry}.{nonce}"
            if (expiry.isascii() and expiry.isdecimal() and len(expiry) <= 12
                    and int(expiry) > time.time() and supplied.isascii()
                    and hmac.compare_digest(supplied, signature(payload))):
                return {"id": account, **ACCOUNTS[account]}
    raise HTTPException(401, "演练会话已失效，请重新进入账号。")


Account = Annotated[dict, Depends(authenticated_account)]


@app.get("/")
def home():
    return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/style.css")
def stylesheet():
    return FileResponse(ROOT / "web" / "style.css", headers={"Cache-Control": "no-cache"})


@app.get("/app.js")
def frontend():
    return FileResponse(ROOT / "web" / "app.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
def health(response: Response):
    index = state(DB_PATH)
    models = MODEL.health() if MODEL else {}
    vectors = bool(index["vector_dimensions"] and models.get("embedding"))
    if not index["ready"]:
        response.status_code = 503
    return {
        "status": "ready" if index["ready"] else "index_pending",
        "corpus": {"documents": index["document_count"], "chunks": index["chunk_count"],
                   "vector_dimensions": index["vector_dimensions"], "fingerprint": index["fingerprint"]},
        "methods": ["lexical", "vector", "hybrid"] if vectors else ["lexical"],
        "generator": models.get("generator", "extractive"),
        "embedder": models.get("embedding") if vectors else None,
    }


@app.post("/api/login")
def login(body: LoginBody, response: Response):
    if body.account not in ACCOUNTS:
        raise HTTPException(404, "未知演练账号。")
    response.headers["Cache-Control"] = "no-store"
    return {"token": issue_token(body.account), "account": {"id": body.account, **ACCOUNTS[body.account]}}


@app.post("/api/ask")
def ask(body: AskBody, account: Account, response: Response):
    response.headers["Cache-Control"] = "no-store"
    index = state(DB_PATH)
    if not index["ready"]:
        raise HTTPException(503, "制度索引未就绪。")
    as_of = body.as_of.isoformat()
    result = answer_question(
        DB_PATH, scope=account, question=body.question, as_of=as_of,
        method=body.method, topics=TOPICS, model=MODEL,
        use_vectors=bool(MODEL and index["vector_dimensions"]),
    )
    request_id = uuid4().hex
    with closing(audit_db()) as conn, conn:
        conn.execute(
            "INSERT INTO ask_audit VALUES (?, ?, ?, ?, ?, ?, ?)",
            (request_id, account["id"], as_of, result["trace"]["method"], result["status"],
             result["trace"]["timings_ms"]["total"], datetime.now(timezone.utc).isoformat()),
        )
    return {"request_id": request_id, **result}


@app.get("/api/evidence/{chunk_id}")
def evidence(chunk_id: str, as_of: date, account: Account, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not state(DB_PATH)["ready"]:
        raise HTTPException(503, "制度索引未就绪。")
    row = get_chunk(DB_PATH, tenant=account["tenant"], branch=account["branch"],
                    role=account["role"], as_of=as_of.isoformat(), chunk_id=chunk_id)
    if row is None:
        raise HTTPException(404, "该证据在当前查询范围内不可用。")
    return citation(row)


@app.get("/api/audit")
def audit(account: Account, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with closing(audit_db()) as conn:
        rows = conn.execute(
            "SELECT request_id, as_of, method, status, elapsed_ms, created_at "
            "FROM ask_audit WHERE account = ? ORDER BY created_at DESC LIMIT 25",
            (account["id"],),
        ).fetchall()
    return {"items": [dict(row) for row in rows]}
