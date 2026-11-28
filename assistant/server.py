"""Voice Secretary MCP server.

Exposes the same tasks and money tools as the claude.ai Voice Secretary page
over MCP (Streamable HTTP), so any MCP client can manage the same data:
Meta Muse (via the Muse Connector Platform), Claude, Cursor, and so on.

Run locally:
    ASSISTANT_TOKEN=change-me python server.py          # http://127.0.0.1:8000/mcp

Environment:
    ASSISTANT_TOKEN   Required. Clients send it as "Authorization: Bearer <token>".
    ASSISTANT_DB      SQLite file path (default: ./assistant.db).
    ASSISTANT_TZ      IANA time zone used for "today" (default: Asia/Tokyo).
    PUBLIC_HOST       Public hostname when deployed (e.g. assistant.example.com);
                      enables the Host header check for that name.
    HOST / PORT       Bind address (default 127.0.0.1:8000).
"""

from __future__ import annotations

import hmac
import os
import re
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

DB_PATH = os.environ.get("ASSISTANT_DB", os.path.join(os.path.dirname(__file__), "assistant.db"))
TZ = ZoneInfo(os.environ.get("ASSISTANT_TZ", "Asia/Tokyo"))

Priority = Literal["high", "normal", "low"]
TxType = Literal["expense", "income"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, due TEXT NOT NULL DEFAULT '',
  priority TEXT NOT NULL DEFAULT 'normal', note TEXT NOT NULL DEFAULT '',
  done INTEGER NOT NULL DEFAULT 0, done_at INTEGER, created_at INTEGER NOT NULL,
  source TEXT NOT NULL DEFAULT 'mcp'
);
CREATE TABLE IF NOT EXISTS money (
  id TEXT PRIMARY KEY, type TEXT NOT NULL, amount INTEGER NOT NULL,
  category TEXT NOT NULL DEFAULT '', memo TEXT NOT NULL DEFAULT '',
  date TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS money_date ON money(date);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def today() -> date:
    return datetime.now(TZ).date()


def check_date(value: str | None, field: str = "date") -> str:
    v = (value or "").strip()
    if not v:
        return ""
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise ToolError(f"{field} must be YYYY-MM-DD, got {value!r}") from None


def check_month(value: str | None) -> str:
    v = (value or "").strip() or today().isoformat()[:7]
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", v):
        raise ToolError(f"month must be YYYY-MM, got {value!r}")
    return v


def task_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "title": r["title"], "due": r["due"] or None, "priority": r["priority"],
            "done": bool(r["done"]), "note": r["note"] or None}


def tx_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "type": r["type"], "amount": r["amount"], "category": r["category"],
            "memo": r["memo"], "date": r["date"]}


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def month_summary(conn: sqlite3.Connection, month: str) -> dict:
    rows = conn.execute("SELECT * FROM money WHERE date LIKE ? ORDER BY date DESC, created_at DESC",
                        (month + "-%",)).fetchall()
    income = sum(r["amount"] for r in rows if r["type"] == "income")
    expense = sum(r["amount"] for r in rows if r["type"] == "expense")
    cats: dict[str, int] = {}
    for r in rows:
        if r["type"] == "expense":
            cats[r["category"] or "その他"] = cats.get(r["category"] or "その他", 0) + r["amount"]
    budget = int(get_setting(conn, "budget") or 0) or None
    return {"month": month, "income": income, "expense": expense, "budget": budget,
            "budget_left": (budget - expense) if budget else None,
            "by_category": dict(sorted(cats.items(), key=lambda kv: -kv[1])),
            "items": [tx_out(r) for r in rows[:100]]}


mcp = MCPServer(
    name="voice-secretary",
    title="Voice Secretary",
    description="Personal to-do list and household budget (家計簿) you can manage by voice.",
    instructions=(
        "This server holds the user's to-do list and money records. "
        "Dates are YYYY-MM-DD in the user's time zone; call get_today first when the user says "
        "'tomorrow', 'Friday', etc. Amounts are whole Japanese yen. "
        "Use add_transaction for spending ('ランチ980円') and income ('バイト代が入った'). "
        "Mark tasks finished with update_task(done=true) rather than deleting them."
    ),
)

RO = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DELETE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)


@mcp.tool(annotations=RO)
def get_today() -> dict:
    """Return today's date, weekday and current time in the user's time zone."""
    now = datetime.now(TZ)
    return {"date": now.date().isoformat(), "weekday": now.strftime("%A"), "time": now.strftime("%H:%M"),
            "timezone": str(TZ)}


@mcp.tool(annotations=RO)
def briefing() -> dict:
    """Today's briefing: open tasks that are overdue, due today or within 3 days, high-priority tasks,
    and this month's income, spending and budget left."""
    t = today()
    soon = (t + timedelta(days=3)).isoformat()
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM tasks WHERE done=0").fetchall()
        s = month_summary(conn, t.isoformat()[:7])
    overdue = [task_out(r) for r in rows if r["due"] and r["due"] < t.isoformat()]
    due_today = [task_out(r) for r in rows if r["due"] == t.isoformat()]
    upcoming = [task_out(r) for r in rows if r["due"] and t.isoformat() < r["due"] <= soon]
    important = [task_out(r) for r in rows if r["priority"] == "high" and not r["due"]]
    s.pop("items")
    return {"date": t.isoformat(), "open_tasks": len(rows), "overdue": overdue, "due_today": due_today,
            "due_within_3_days": upcoming, "high_priority_no_due": important, "money_this_month": s}


@mcp.tool(annotations=RO)
def list_tasks(include_done: bool = False) -> list[dict]:
    """List to-do tasks, open first, sorted by priority then due date. Set include_done to also return finished ones."""
    with closing(db()) as conn:
        q = "SELECT * FROM tasks" + ("" if include_done else " WHERE done=0")
        rows = conn.execute(q).fetchall()
    rows = sorted(rows, key=lambda r: (r["done"], PRIORITY_ORDER.get(r["priority"], 1), r["due"] or "9999",
                                       r["created_at"]))
    return [task_out(r) for r in rows]


@mcp.tool(annotations=WRITE)
def add_task(title: str, due: str = "", priority: Priority = "normal", note: str = "") -> dict:
    """Add a to-do task. due is YYYY-MM-DD (optional). Returns the new task."""
    title = title.strip()
    if not title:
        raise ToolError("title is empty")
    row = {"id": uuid.uuid4().hex[:12], "title": title[:200], "due": check_date(due, "due"),
           "priority": priority if priority in PRIORITY_ORDER else "normal", "note": note.strip()[:500],
           "created_at": int(time.time() * 1000)}
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO tasks(id,title,due,priority,note,created_at) VALUES(:id,:title,:due,:priority,:note,:created_at)", row)
        return task_out(conn.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone())


@mcp.tool(annotations=WRITE)
def update_task(id: str, title: str | None = None, due: str | None = None, priority: Priority | None = None,
                note: str | None = None, done: bool | None = None) -> dict:
    """Change a task. Pass only the fields to change; done=true marks it finished. due='' clears the due date."""
    sets: dict[str, object] = {}
    if title is not None:
        if not title.strip():
            raise ToolError("title is empty")
        sets["title"] = title.strip()[:200]
    if due is not None:
        sets["due"] = check_date(due, "due")
    if priority is not None:
        sets["priority"] = priority
    if note is not None:
        sets["note"] = note.strip()[:500]
    if done is not None:
        sets["done"] = int(done)
        sets["done_at"] = int(time.time() * 1000) if done else None
    with closing(db()) as conn, conn:
        if sets:
            cols = ", ".join(f"{k}=:{k}" for k in sets)
            cur = conn.execute(f"UPDATE tasks SET {cols} WHERE id=:id", {**sets, "id": id})
            if cur.rowcount == 0:
                raise ToolError(f"no task with id {id!r}")
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no task with id {id!r}")
        return task_out(row)


@mcp.tool(annotations=DELETE)
def delete_task(id: str) -> dict:
    """Delete a task permanently. Prefer update_task(done=true) when the user finished it."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no task with id {id!r}")
        conn.execute("DELETE FROM tasks WHERE id=?", (id,))
        return {"deleted": task_out(row)}


@mcp.tool(annotations=WRITE)
def add_transaction(type: TxType, amount: int, category: str = "", memo: str = "", date: str = "") -> dict:
    """Record money. type: expense (spent) or income (received). amount: whole yen.
    category: short Japanese label such as 食費, 交通, 日用品, 交際, 趣味, 学業, サブスク, 給料, その他.
    date: YYYY-MM-DD, defaults to today."""
    amt = abs(int(amount))
    if amt == 0:
        raise ToolError("amount must be non-zero")
    row = {"id": uuid.uuid4().hex[:12], "type": "income" if type == "income" else "expense", "amount": amt,
           "category": (category.strip() or ("収入" if type == "income" else "その他"))[:40],
           "memo": memo.strip()[:200], "date": check_date(date) or today().isoformat(),
           "created_at": int(time.time() * 1000)}
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO money VALUES(:id,:type,:amount,:category,:memo,:date,:created_at)", row)
    return {k: row[k] for k in ("id", "type", "amount", "category", "memo", "date")}


@mcp.tool(annotations=RO)
def list_transactions(month: str = "") -> dict:
    """Money summary for a month (YYYY-MM, defaults to this month): income, expense, budget left,
    spending by category, and up to 100 records."""
    with closing(db()) as conn:
        return month_summary(conn, check_month(month))


@mcp.tool(annotations=DELETE)
def delete_transaction(id: str) -> dict:
    """Delete one money record."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT * FROM money WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no record with id {id!r}")
        conn.execute("DELETE FROM money WHERE id=?", (id,))
        return {"deleted": tx_out(row)}


@mcp.tool(annotations=WRITE)
def set_budget(amount: int) -> dict:
    """Set the monthly spending budget in yen. 0 removes the budget."""
    amt = max(0, int(amount))
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO settings(key,value) VALUES('budget',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (str(amt),))
    return {"budget": amt or None}


class BearerAuth:
    """Rejects HTTP requests that lack 'Authorization: Bearer <ASSISTANT_TOKEN>'."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") != "/healthz":
            auth = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not (auth.startswith(b"Bearer ") and hmac.compare_digest(auth[7:].strip(), self.token)):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        if scope["type"] == "http" and scope.get("path") == "/healthz":
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"ok"})
            return
        await self.app(scope, receive, send)


def build_app():
    token = os.environ.get("ASSISTANT_TOKEN", "")
    if len(token) < 16:
        raise SystemExit("Set ASSISTANT_TOKEN to a random secret of at least 16 characters.")
    public = os.environ.get("PUBLIC_HOST", "").strip()
    if not public and os.environ.get("FLY_APP_NAME"):  # set automatically on Fly.io
        public = os.environ["FLY_APP_NAME"] + ".fly.dev"
    host = os.environ.get("HOST", "127.0.0.1")
    security = None
    if public:
        security = TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                             allowed_hosts=[public, f"{public}:*"],
                                             allowed_origins=[f"https://{public}"])
    app = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=security, host=host)
    return BearerAuth(app, token)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(build_app(), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")))
