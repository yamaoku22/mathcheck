"""Voice Secretary MCP server.

Exposes the same tasks and money tools as the claude.ai Voice Secretary page
over MCP (Streamable HTTP), so any MCP client can manage the same data:
Meta Muse (via the Muse Connector Platform), Claude, Cursor, and so on.

Run locally:
    ASSISTANT_TOKEN=change-me python server.py          # http://127.0.0.1:8000/mcp

Environment:
    ASSISTANT_TOKEN   Required. The owner's password on the OAuth login page, and also
                      accepted directly as "Authorization: Bearer <token>".
    ASSISTANT_DB      SQLite file path (default: ./assistant.db).
    ASSISTANT_TZ      IANA time zone used for "today" (default: Asia/Tokyo).
    PUBLIC_HOST       Public hostname when deployed (e.g. assistant.example.com);
                      enables the Host header check and the OAuth issuer URL.
                      On Fly.io it defaults to <FLY_APP_NAME>.fly.dev.
    PUBLIC_URL        Override the issuer base URL (local testing only).
    HOST / PORT       Bind address (default 127.0.0.1:8000).
"""

from __future__ import annotations

import asyncio
import functools
import hmac
import json
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from contextlib import closing
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from auth import (SESSION_COOKIE, SESSION_TTL, SingleUserOAuthProvider, app_login_page, check_session,
                  create_session, end_session)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

DB_PATH = os.environ.get("ASSISTANT_DB", os.path.join(os.path.dirname(__file__), "assistant.db"))
TZ = ZoneInfo(os.environ.get("ASSISTANT_TZ", "Asia/Tokyo"))
PORT = int(os.environ.get("PORT", "8000"))
PUBLIC_HOST = os.environ.get("PUBLIC_HOST", "").strip() or (
    os.environ["FLY_APP_NAME"] + ".fly.dev" if os.environ.get("FLY_APP_NAME") else "")
BASE_URL = (os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
            or (f"https://{PUBLIC_HOST}" if PUBLIC_HOST else f"http://127.0.0.1:{PORT}"))
TOKEN = os.environ.get("ASSISTANT_TOKEN", "")
if len(TOKEN) < 16:
    raise SystemExit("Set ASSISTANT_TOKEN to a random secret of at least 16 characters.")

oauth = SingleUserOAuthProvider(DB_PATH, TOKEN, BASE_URL)

Priority = Literal["high", "normal", "low"]
TxType = Literal["expense", "income"]
MailStatus = Literal["open", "waiting", "done"]
AccountKind = Literal["bank", "securities", "cash", "emoney", "point", "crypto", "pension", "insurance", "other", "card", "loan"]
LIABILITY_KINDS = ("card", "loan")
KIND_LABELS = {"bank": "銀行", "securities": "証券", "cash": "現金", "emoney": "電子マネー・QR", "point": "ポイント",
               "crypto": "暗号資産", "pension": "年金", "insurance": "保険", "other": "その他", "card": "カード（未払い）",
               "loan": "ローン"}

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
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, date TEXT NOT NULL, start TEXT NOT NULL DEFAULT '',
  end_time TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  external_id TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS events_date ON events(date, start);
CREATE TABLE IF NOT EXISTS mails (
  id TEXT PRIMARY KEY, sender TEXT NOT NULL DEFAULT '', subject TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '', received TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
  url TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'bank', institution TEXT NOT NULL DEFAULT '',
  balance INTEGER NOT NULL DEFAULT 0, as_of TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS account_history (
  account_id TEXT NOT NULL, date TEXT NOT NULL, balance INTEGER NOT NULL, PRIMARY KEY (account_id, date)
);
CREATE TABLE IF NOT EXISTS activities (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, date TEXT NOT NULL, minutes INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS activities_kind_date ON activities(kind, date);
CREATE TABLE IF NOT EXISTS muse_requests (
  id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', result TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL, done_at INTEGER
);
"""
MIGRATIONS = [("money", "external_id", "TEXT NOT NULL DEFAULT ''")]
MAIL_STATUSES = ("open", "waiting", "done")

PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for table, col, decl in MIGRATIONS:
        if col not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    return conn


def now_ms() -> int:
    return int(time.time() * 1000)


def check_time(value: str | None, field: str) -> str:
    v = (value or "").strip()
    if not v:
        return ""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", v)
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ToolError(f"{field} must be HH:MM (24h), got {value!r}")
    return f"{int(m[1]):02d}:{m[2]}"


def check_url(value: str | None) -> str:
    v = (value or "").strip()
    return v if v.startswith("https://") else ""


def event_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "title": r["title"], "date": r["date"], "start": r["start"] or None,
            "end": r["end_time"] or None, "location": r["location"] or None, "note": r["note"] or None}


def account_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "name": r["name"], "kind": r["kind"], "kind_label": KIND_LABELS.get(r["kind"], r["kind"]),
            "institution": r["institution"] or None, "balance": r["balance"], "as_of": r["as_of"] or None,
            "external_id": r["external_id"] or None}


def assets_summary(conn: sqlite3.Connection, history_days: int = 180) -> dict:
    rows = conn.execute("SELECT * FROM accounts ORDER BY kind, balance DESC").fetchall()
    assets = sum(r["balance"] for r in rows if r["balance"] > 0)
    liabilities = -sum(r["balance"] for r in rows if r["balance"] < 0)
    by_kind: dict[str, dict] = {}
    for r in rows:
        k = by_kind.setdefault(r["kind"], {"label": KIND_LABELS.get(r["kind"], r["kind"]), "total": 0, "count": 0})
        k["total"] += r["balance"]
        k["count"] += 1
    # Net worth over time: replay each account's recorded balances in date order.
    since = (today() - timedelta(days=history_days)).isoformat()
    hist = conn.execute("SELECT account_id, date, balance FROM account_history ORDER BY date").fetchall()
    current: dict[str, int] = {}
    series: dict[str, int] = {}
    for h in hist:
        current[h["account_id"]] = h["balance"]
        if h["date"] >= since:
            series[h["date"]] = sum(current.values())
    return {"net_worth": assets - liabilities, "assets": assets, "liabilities": liabilities,
            "by_kind": dict(sorted(by_kind.items(), key=lambda kv: -abs(kv[1]["total"]))),
            "accounts": [account_out(r) for r in rows],
            "history": [{"date": d, "net_worth": v} for d, v in sorted(series.items())]}


def mail_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "from": r["sender"], "subject": r["subject"], "summary": r["summary"] or None,
            "received": r["received"] or None, "status": r["status"], "url": r["url"] or None,
            "external_id": r["external_id"] or None}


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
            "items": [tx_out(r) for r in rows[:2000]]}


mcp = MCPServer(
    auth_server_provider=oauth,
    auth=AuthSettings(
        issuer_url=BASE_URL,
        resource_server_url=BASE_URL + "/mcp",
        validate_token_resource=False,
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True),
    ),
    name="voice-secretary",
    title="Voice Secretary",
    description="The user's single home for tasks, schedule, money (家計簿・総資産) and mail that needs action.",
    instructions=(
        "This server is the user's one place for tasks, calendar events, money records and emails that need action. "
        "Dates are YYYY-MM-DD and times HH:MM in the user's time zone; call get_today first when the user says "
        "'tomorrow', 'Friday', etc. Amounts are whole Japanese yen. "
        "Use add_transaction for spending ('ランチ980円') and income ('バイト代が入った'). "
        "Mark tasks finished with update_task(done=true) rather than deleting them. "
        "When importing from another source (Google Calendar, Gmail, Money Forward, ...), always pass that source's "
        "own id as external_id, so importing again updates the same item instead of creating a duplicate. "
        "Save only emails that need the user to do something (reply, pay, submit, decide) with save_mail, with a one-line "
        "summary of what is needed; mark them done with update_mail(status='done') once handled. "
        "Keep account balances (bank, securities, cash, e-money, points, crypto, card debt, loans) current with "
        "set_account_balance, passing the source app's account id as external_id; list_accounts gives net worth. "
        "Habits such as the gym, running or study are logged with log_activity and summarized by activity_summary. "
        "If you are Meta Muse (or any assistant with connectors this server lacks): when the user asks you to handle "
        "requests from Voice Secretary, call list_muse_requests, carry each one out with your own connectors (for example "
        "Google Calendar or a health app), then call complete_muse_request with a short result."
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
    """Today's briefing: today's and the next 3 days' events, open tasks that are overdue, due today or within
    3 days, high-priority tasks, emails that need action, and this month's income, spending and budget left."""
    t = today()
    soon = (t + timedelta(days=3)).isoformat()
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM tasks WHERE done=0").fetchall()
        s = month_summary(conn, t.isoformat()[:7])
        ev = conn.execute("SELECT * FROM events WHERE date BETWEEN ? AND ? ORDER BY date, start",
                          (t.isoformat(), soon)).fetchall()
        mails = conn.execute("SELECT * FROM mails WHERE status='open' ORDER BY received DESC, created_at DESC").fetchall()
        has_accounts = conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone()
        net_worth = assets_summary(conn, 0)["net_worth"] if has_accounts else None
        week_start = (t - timedelta(days=t.weekday())).isoformat()
        week_acts = conn.execute("SELECT kind, COUNT(*) n FROM activities WHERE date>=? GROUP BY kind", (week_start,)).fetchall()
        pending = conn.execute("SELECT COUNT(*) n FROM muse_requests WHERE status='pending'").fetchone()["n"]
    overdue = [task_out(r) for r in rows if r["due"] and r["due"] < t.isoformat()]
    due_today = [task_out(r) for r in rows if r["due"] == t.isoformat()]
    upcoming = [task_out(r) for r in rows if r["due"] and t.isoformat() < r["due"] <= soon]
    important = [task_out(r) for r in rows if r["priority"] == "high" and not r["due"]]
    s.pop("items")
    return {"date": t.isoformat(),
            "events_today": [event_out(r) for r in ev if r["date"] == t.isoformat()],
            "events_next_3_days": [event_out(r) for r in ev if r["date"] != t.isoformat()],
            "open_tasks": len(rows), "overdue": overdue, "due_today": due_today,
            "due_within_3_days": upcoming, "high_priority_no_due": important,
            "mails_needing_action": len(mails), "mails": [mail_out(r) for r in mails[:5]],
            "net_worth": net_worth,
            "activities_this_week": {r["kind"]: r["n"] for r in week_acts},
            "muse_requests_pending": pending,
            "money_this_month": s}


@mcp.tool(annotations=RO)
def list_tasks(include_done: bool = False) -> list[dict]:
    """List to-do tasks, open first, sorted by priority then due date. Set include_done to also return finished ones."""
    with closing(db()) as conn:
        q = "SELECT * FROM tasks" + ("" if include_done else " WHERE done=0")
        rows = conn.execute(q).fetchall()
    rows = sorted(rows, key=lambda r: (r["done"], PRIORITY_ORDER.get(r["priority"], 1), r["due"] or "9999",
                                       r["created_at"]))
    return [task_out(r) for r in rows]


# Calendar imports by clients that only know add_task write notes like "11/29 14:00–18:00 · 住所（カレンダー名）".
# Those are appointments, not to-dos, so they are stored as events instead.
CAL_NOTE_RE = re.compile(r"^\s*(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})\s*[–—〜~\-]\s*(\d{1,2}):(\d{2})\s*"
                         r"(?:·\s*(.*?))?\s*(?:（([^（）]*)）)?\s*$", re.S)


def calendar_note_to_event(title: str, due: str, note: str) -> dict | None:
    m = CAL_NOTE_RE.match(note or "")
    if not m:
        return None
    year = (due or today().isoformat())[:4]
    d = f"{year}-{int(m[1]):02d}-{int(m[2]):02d}"
    try:
        date.fromisoformat(d)
    except ValueError:
        return None
    if due and due[5:] != d[5:]:
        d = due
    start, end = f"{int(m[3]):02d}:{m[4]}", f"{int(m[5]):02d}:{m[6]}"
    if end <= start:
        end = "23:59"  # e.g. 23:00–00:00
    loc = re.sub(r"\s+", " ", re.sub(r"\s*日本\s*$", "", (m[7] or "").replace("\n", " "))).strip()
    cal = (m[8] or "").strip()
    return {"title": title[:200], "date": d, "start": start, "end_time": end, "location": loc[:200],
            "note": f"カレンダー: {cal}" if cal and cal != "Untitled" else ""}


def store_event_once(conn: sqlite3.Connection, ev: dict, external_id: str) -> sqlite3.Row:
    """Insert an event unless the same one (same external_id, or same title/date/start) is already there."""
    row = conn.execute("SELECT * FROM events WHERE (external_id=? AND external_id<>'') OR (title=? AND date=? AND start=?)",
                       (external_id, ev["title"], ev["date"], ev["start"])).fetchone()
    if row:
        return row
    eid = uuid.uuid4().hex[:12]
    conn.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?)",
                 (eid, ev["title"], ev["date"], ev["start"], ev["end_time"], ev["location"], ev["note"], external_id, now_ms()))
    return conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()


def migrate_calendar_tasks() -> int:
    """Move open tasks whose note is a calendar time slot into events. Safe to run on every start."""
    moved = 0
    with closing(db()) as conn, conn:
        for t in conn.execute("SELECT * FROM tasks WHERE done=0").fetchall():
            ev = calendar_note_to_event(t["title"], t["due"], t["note"])
            if ev:
                store_event_once(conn, ev, "task-" + t["id"])
                conn.execute("DELETE FROM tasks WHERE id=?", (t["id"],))
                moved += 1
    return moved


@mcp.tool(annotations=WRITE)
def add_task(title: str, due: str = "", priority: Priority = "normal", note: str = "") -> dict:
    """Add a to-do task. due is YYYY-MM-DD (optional). Returns the new task.
    Appointments with a fixed time belong in add_event; a task whose note is a time slot is stored as an event."""
    title = title.strip()
    if not title:
        raise ToolError("title is empty")
    ev = calendar_note_to_event(title, check_date(due, "due"), note)
    if ev:
        with closing(db()) as conn, conn:
            row = store_event_once(conn, ev, "")
        return {**event_out(row), "stored_as": "event",
                "message": "This has a fixed time slot, so it was saved as a calendar event. Use add_event for appointments."}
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
def add_transaction(type: TxType, amount: int, category: str = "", memo: str = "", date: str = "",
                    external_id: str = "") -> dict:
    """Record money. type: expense (spent) or income (received). amount: whole yen.
    category: short Japanese label such as 食費, 交通, 日用品, 交際, 趣味, 学業, サブスク, 給料, その他.
    date: YYYY-MM-DD, defaults to today. external_id: the record's id in the source app (e.g. Money Forward)
    when importing; a record with the same external_id is updated instead of duplicated."""
    amt = abs(int(amount))
    if amt == 0:
        raise ToolError("amount must be non-zero")
    row = {"id": uuid.uuid4().hex[:12], "type": "income" if type == "income" else "expense", "amount": amt,
           "category": (category.strip() or ("収入" if type == "income" else "その他"))[:40],
           "memo": memo.strip()[:200], "date": check_date(date) or today().isoformat(),
           "created_at": now_ms(), "external_id": external_id.strip()[:200]}
    with closing(db()) as conn, conn:
        old = conn.execute("SELECT id FROM money WHERE external_id=? AND external_id<>''", (row["external_id"],)).fetchone()
        if old:
            row["id"] = old["id"]
            conn.execute("UPDATE money SET type=:type, amount=:amount, category=:category, memo=:memo, date=:date "
                         "WHERE id=:id", row)
        else:
            conn.execute("INSERT INTO money(id,type,amount,category,memo,date,created_at,external_id) "
                         "VALUES(:id,:type,:amount,:category,:memo,:date,:created_at,:external_id)", row)
    return {**{k: row[k] for k in ("id", "type", "amount", "category", "memo", "date")}, "updated": bool(old)}


@mcp.tool(annotations=RO)
def list_transactions(month: str = "") -> dict:
    """Money summary for a month (YYYY-MM, defaults to this month): income, expense, budget left,
    spending by category, and every record of the month (up to 2000)."""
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


# ----- schedule -----

@mcp.tool(annotations=WRITE)
def add_event(title: str, date: str, start: str = "", end: str = "", location: str = "", note: str = "",
              external_id: str = "") -> dict:
    """Add a calendar event. date YYYY-MM-DD; start/end HH:MM (leave empty for all-day).
    external_id: the event's id in the source calendar when importing; same id updates instead of duplicating."""
    title = title.strip()
    if not title:
        raise ToolError("title is empty")
    d = check_date(date)
    if not d:
        raise ToolError("date is required (YYYY-MM-DD)")
    row = {"id": uuid.uuid4().hex[:12], "title": title[:200], "date": d, "start": check_time(start, "start"),
           "end_time": check_time(end, "end"), "location": location.strip()[:200], "note": note.strip()[:500],
           "external_id": external_id.strip()[:200], "created_at": now_ms()}
    with closing(db()) as conn, conn:
        old = conn.execute("SELECT id FROM events WHERE external_id=? AND external_id<>''", (row["external_id"],)).fetchone()
        if old:
            row["id"] = old["id"]
            conn.execute("UPDATE events SET title=:title, date=:date, start=:start, end_time=:end_time, "
                         "location=:location, note=:note WHERE id=:id", row)
        else:
            conn.execute("INSERT INTO events VALUES(:id,:title,:date,:start,:end_time,:location,:note,:external_id,:created_at)", row)
        return {**event_out(conn.execute("SELECT * FROM events WHERE id=?", (row["id"],)).fetchone()), "updated": bool(old)}


@mcp.tool(annotations=RO)
def list_events(from_date: str = "", days: int = 14) -> list[dict]:
    """List events from from_date (YYYY-MM-DD, default today) for the given number of days (1-366), in time order."""
    start = check_date(from_date, "from_date") or today().isoformat()
    span = max(1, min(366, int(days)))
    last = (date.fromisoformat(start) + timedelta(days=span - 1)).isoformat()
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM events WHERE date BETWEEN ? AND ? ORDER BY date, start='' DESC, start",
                            (start, last)).fetchall()
    return [event_out(r) for r in rows]


@mcp.tool(annotations=WRITE)
def update_event(id: str, title: str | None = None, date: str | None = None, start: str | None = None,
                 end: str | None = None, location: str | None = None, note: str | None = None) -> dict:
    """Change an event. Pass only the fields to change; start='' and end='' make it all-day."""
    sets: dict[str, object] = {}
    if title is not None:
        if not title.strip():
            raise ToolError("title is empty")
        sets["title"] = title.strip()[:200]
    if date is not None:
        d = check_date(date)
        if not d:
            raise ToolError("date cannot be empty")
        sets["date"] = d
    if start is not None:
        sets["start"] = check_time(start, "start")
    if end is not None:
        sets["end_time"] = check_time(end, "end")
    if location is not None:
        sets["location"] = location.strip()[:200]
    if note is not None:
        sets["note"] = note.strip()[:500]
    with closing(db()) as conn, conn:
        if sets:
            cols = ", ".join(f"{k}=:{k}" for k in sets)
            conn.execute(f"UPDATE events SET {cols} WHERE id=:id", {**sets, "id": id})
        row = conn.execute("SELECT * FROM events WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no event with id {id!r}")
        return event_out(row)


@mcp.tool(annotations=DELETE)
def delete_event(id: str) -> dict:
    """Delete an event."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT * FROM events WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no event with id {id!r}")
        conn.execute("DELETE FROM events WHERE id=?", (id,))
        return {"deleted": event_out(row)}


# ----- assets: where the money is -----

@mcp.tool(annotations=WRITE)
def set_account_balance(name: str, balance: int, kind: AccountKind = "bank", institution: str = "", as_of: str = "",
                        external_id: str = "") -> dict:
    """Record the current balance of one account (bank, securities, cash, e-money, points, crypto, credit card, loan...).
    balance: whole yen. For card (unpaid amount) and loan, pass the amount owed; it is stored as a negative number.
    as_of: YYYY-MM-DD of the balance (default today). external_id: the account's id in the source app (e.g. Money Forward);
    otherwise the account is matched by name. Calling again updates the balance and keeps a history for the trend."""
    name = name.strip()
    if not name:
        raise ToolError("name is required")
    bal = int(balance)
    if kind in LIABILITY_KINDS and bal > 0:
        bal = -bal
    day = check_date(as_of, "as_of") or today().isoformat()
    ext = external_id.strip()[:200]
    with closing(db()) as conn, conn:
        old = (conn.execute("SELECT id FROM accounts WHERE external_id=? AND external_id<>''", (ext,)).fetchone()
               or conn.execute("SELECT id FROM accounts WHERE name=? AND (external_id='' OR ?='')", (name[:200], ext)).fetchone())
        if old:
            aid = old["id"]
            conn.execute("UPDATE accounts SET name=?, kind=?, institution=COALESCE(NULLIF(?,''), institution), balance=?, as_of=?, "
                         "external_id=COALESCE(NULLIF(?,''), external_id), updated_at=? WHERE id=?",
                         (name[:200], kind, institution.strip()[:100], bal, day, ext, now_ms(), aid))
        else:
            aid = uuid.uuid4().hex[:12]
            conn.execute("INSERT INTO accounts VALUES(?,?,?,?,?,?,?,?,?)",
                         (aid, name[:200], kind, institution.strip()[:100], bal, day, ext, now_ms(), now_ms()))
        conn.execute("INSERT INTO account_history VALUES(?,?,?) ON CONFLICT(account_id,date) DO UPDATE SET balance=excluded.balance",
                     (aid, day, bal))
        return {**account_out(conn.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()), "updated": bool(old)}


@mcp.tool(annotations=RO)
def list_accounts(days: int = 365) -> dict:
    """Total assets: net worth (assets minus card/loan debt), totals by kind, every account with its balance,
    and the net-worth trend for the last `days` days (default 365)."""
    with closing(db()) as conn:
        return assets_summary(conn, max(1, min(3650, int(days))))


@mcp.tool(annotations=RO)
def money_trend(months: int = 12) -> list[dict]:
    """Income and spending per month for the last `months` months (oldest first), with the top spending category."""
    n = max(1, min(60, int(months)))
    t = today()
    y, m = t.year, t.month
    keys = []
    for _ in range(n):
        keys.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    out = []
    with closing(db()) as conn:
        for k in reversed(keys):
            rows = conn.execute("SELECT type, amount, category FROM money WHERE date LIKE ?", (k + "-%",)).fetchall()
            cats: dict[str, int] = {}
            for r in rows:
                if r["type"] == "expense":
                    cats[r["category"] or "その他"] = cats.get(r["category"] or "その他", 0) + r["amount"]
            top = max(cats.items(), key=lambda kv: kv[1]) if cats else None
            out.append({"month": k, "income": sum(r["amount"] for r in rows if r["type"] == "income"),
                        "expense": sum(cats.values()), "top_category": top[0] if top else None})
    return out


@mcp.tool(annotations=DELETE)
def delete_account(id: str) -> dict:
    """Remove an account and its balance history (e.g. a closed account)."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no account with id {id!r}")
        conn.execute("DELETE FROM accounts WHERE id=?", (id,))
        conn.execute("DELETE FROM account_history WHERE account_id=?", (id,))
        return {"deleted": account_out(row)}


# ----- habits: gym, running, study... -----

def _streak(dates: set[str], end: date) -> int:
    n, d = 0, end
    if d.isoformat() not in dates:          # a streak still counts if today isn't logged yet
        d -= timedelta(days=1)
    while d.isoformat() in dates:
        n += 1
        d -= timedelta(days=1)
    return n


@mcp.tool(annotations=WRITE)
def log_activity(kind: str, date: str = "", minutes: int = 0, note: str = "") -> dict:
    """Log a habit or activity, e.g. kind 'ジム', 'ランニング', '勉強', '読書'. date YYYY-MM-DD (default today),
    minutes optional. Returns the entry plus this week's count and the current streak for that kind."""
    k = kind.strip()[:40]
    if not k:
        raise ToolError("kind is required")
    row = {"id": uuid.uuid4().hex[:12], "kind": k, "date": check_date(date) or today().isoformat(),
           "minutes": max(0, int(minutes or 0)), "note": note.strip()[:300], "created_at": now_ms()}
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO activities VALUES(:id,:kind,:date,:minutes,:note,:created_at)", row)
    summary = activity_summary(kind=k, days=60)
    return {**row, "this_week": summary["kinds"][0]["this_week"] if summary["kinds"] else 1,
            "streak_days": summary["kinds"][0]["streak_days"] if summary["kinds"] else 1}


@mcp.tool(annotations=RO)
def activity_summary(kind: str = "", days: int = 30) -> dict:
    """Habit summary for the last `days` days (all kinds, or one kind): count, this week's count, total minutes,
    current streak in days, last date, and the dated entries."""
    span = max(1, min(366, int(days)))
    t = today()
    since = (t - timedelta(days=span - 1)).isoformat()
    week_start = (t - timedelta(days=t.weekday())).isoformat()
    with closing(db()) as conn:
        q = "SELECT * FROM activities WHERE date>=?" + (" AND kind=?" if kind.strip() else "") + " ORDER BY date DESC, created_at DESC"
        rows = conn.execute(q, (since, kind.strip()) if kind.strip() else (since,)).fetchall()
        all_dates: dict[str, set[str]] = {}
        for r in conn.execute("SELECT kind, date FROM activities" + (" WHERE kind=?" if kind.strip() else ""),
                              (kind.strip(),) if kind.strip() else ()).fetchall():
            all_dates.setdefault(r["kind"], set()).add(r["date"])
    kinds: dict[str, dict] = {}
    for r in rows:
        k = kinds.setdefault(r["kind"], {"kind": r["kind"], "count": 0, "this_week": 0, "minutes": 0, "last": r["date"]})
        k["count"] += 1
        k["minutes"] += r["minutes"]
        if r["date"] >= week_start:
            k["this_week"] += 1
    for k in kinds.values():
        k["streak_days"] = _streak(all_dates.get(k["kind"], set()), t)
    return {"days": span, "week_start": week_start, "kinds": sorted(kinds.values(), key=lambda x: -x["count"]),
            "entries": [{"id": r["id"], "kind": r["kind"], "date": r["date"], "minutes": r["minutes"] or None,
                         "note": r["note"] or None} for r in rows[:200]]}


@mcp.tool(annotations=DELETE)
def delete_activity(id: str) -> dict:
    """Delete one logged activity."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT * FROM activities WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no activity with id {id!r}")
        conn.execute("DELETE FROM activities WHERE id=?", (id,))
        return {"deleted": {"id": row["id"], "kind": row["kind"], "date": row["date"]}}


# ----- requests handed to Meta Muse (a message board Muse reads and works through) -----

def _req_out(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "request": r["request"], "status": r["status"], "result": r["result"] or None,
            "created": datetime.fromtimestamp(r["created_at"] / 1000, TZ).strftime("%Y-%m-%d %H:%M"),
            "done": datetime.fromtimestamp(r["done_at"] / 1000, TZ).strftime("%Y-%m-%d %H:%M") if r["done_at"] else None}


@mcp.tool(annotations=WRITE)
def ask_muse(request: str) -> dict:
    """Leave a request for Meta Muse to carry out with its own connectors (e.g. 'Google カレンダーに今日18時ジムを入れて').
    Write it as a complete instruction Muse can follow on its own. Muse picks it up the next time it checks."""
    text = request.strip()
    if not text:
        raise ToolError("request is empty")
    row = {"id": uuid.uuid4().hex[:12], "request": text[:1000], "created_at": now_ms()}
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO muse_requests(id,request,created_at) VALUES(:id,:request,:created_at)", row)
        return _req_out(conn.execute("SELECT * FROM muse_requests WHERE id=?", (row["id"],)).fetchone())


@mcp.tool(annotations=RO)
def list_muse_requests(status: Literal["pending", "done", "failed", "all"] = "pending", limit: int = 30) -> list[dict]:
    """Requests left for Meta Muse. Muse: work through the pending ones and report each with complete_muse_request."""
    n = max(1, min(200, int(limit)))
    with closing(db()) as conn:
        if status == "all":
            rows = conn.execute("SELECT * FROM muse_requests ORDER BY created_at DESC LIMIT ?", (n,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM muse_requests WHERE status=? ORDER BY created_at LIMIT ?", (status, n)).fetchall()
    return [_req_out(r) for r in rows]


@mcp.tool(annotations=WRITE)
def complete_muse_request(id: str, result: str = "", status: Literal["done", "failed"] = "done") -> dict:
    """Mark a Muse request as done (or failed) with a short result the user will see."""
    with closing(db()) as conn, conn:
        cur = conn.execute("UPDATE muse_requests SET status=?, result=?, done_at=? WHERE id=?",
                           (status, result.strip()[:500], now_ms(), id))
        if cur.rowcount == 0:
            raise ToolError(f"no request with id {id!r}")
        return _req_out(conn.execute("SELECT * FROM muse_requests WHERE id=?", (id,)).fetchone())


@mcp.tool(annotations=DELETE)
def cancel_muse_request(id: str) -> dict:
    """Withdraw a request before Muse handles it."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT * FROM muse_requests WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no request with id {id!r}")
        conn.execute("DELETE FROM muse_requests WHERE id=?", (id,))
        return {"cancelled": _req_out(row)}


# ----- outside information: weather and news (fetched by the server, cached briefly) -----

HOME_PLACE = os.environ.get("ASSISTANT_PLACE", "東京")
_cache: dict[str, tuple[float, object]] = {}
WMO = {0: "快晴", 1: "晴れ", 2: "晴れ時々くもり", 3: "くもり", 45: "霧", 48: "霧", 51: "霧雨", 53: "霧雨", 55: "霧雨",
       56: "着氷性の霧雨", 57: "着氷性の霧雨", 61: "小雨", 63: "雨", 65: "大雨", 66: "着氷性の雨", 67: "着氷性の雨",
       71: "小雪", 73: "雪", 75: "大雪", 77: "雪", 80: "にわか雨", 81: "にわか雨", 82: "激しいにわか雨",
       85: "にわか雪", 86: "強いにわか雪", 95: "雷雨", 96: "雷雨（ひょう）", 99: "激しい雷雨（ひょう）"}
NEWS_FEEDS = {"main": "cat0", "society": "cat1", "science": "cat3", "politics": "cat4", "economy": "cat5",
              "international": "cat6", "sports": "cat7"}


def _fetch(url: str, ttl: float) -> bytes:
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]  # type: ignore[return-value]
    req = urllib.request.Request(url, headers={"User-Agent": "voice-secretary/1.0", "Accept-Language": "ja"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            body = r.read(2_000_000)
    except Exception as e:  # network errors become a readable tool error
        raise ToolError(f"could not reach {urllib.parse.urlparse(url).hostname}: {e}") from None
    _cache[url] = (time.time(), body)
    return body


def _geocode(place: str) -> dict:
    q = urllib.parse.urlencode({"name": place, "count": 1, "language": "ja", "format": "json"})
    data = json.loads(_fetch(f"https://geocoding-api.open-meteo.com/v1/search?{q}", 86400))
    res = (data.get("results") or [])
    if not res and place.endswith(("市", "区", "町", "村")):
        return _geocode(place[:-1])
    if not res:
        raise ToolError(f"place not found: {place!r}")
    r = res[0]
    return {"name": r.get("name") or place, "region": r.get("admin1") or "", "lat": r["latitude"], "lon": r["longitude"]}


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def get_weather(place: str = "", days: int = 3) -> dict:
    """Current weather and the forecast for the next days (1-7) at a place (city name, Japanese is fine).
    Defaults to the user's home area. Temperatures in °C, precipitation chance in %."""
    loc = _geocode(place.strip() or HOME_PLACE)
    n = max(1, min(7, int(days)))
    q = urllib.parse.urlencode({
        "latitude": loc["lat"], "longitude": loc["lon"], "timezone": "Asia/Tokyo", "forecast_days": n,
        "current": "temperature_2m,apparent_temperature,weather_code,precipitation,wind_speed_10m,relative_humidity_2m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"})
    d = json.loads(_fetch(f"https://api.open-meteo.com/v1/forecast?{q}", 900))
    cur, daily = d.get("current") or {}, d.get("daily") or {}
    days_out = []
    for i, day in enumerate(daily.get("time") or []):
        pick = lambda k: (daily.get(k) or [None] * (i + 1))[i]
        days_out.append({"date": day, "weather": WMO.get(pick("weather_code"), str(pick("weather_code"))),
                         "max": pick("temperature_2m_max"), "min": pick("temperature_2m_min"),
                         "rain_chance": pick("precipitation_probability_max")})
    return {"place": f"{loc['region']} {loc['name']}".strip(),
            "now": {"time": cur.get("time"), "weather": WMO.get(cur.get("weather_code"), str(cur.get("weather_code"))),
                    "temp": cur.get("temperature_2m"), "feels_like": cur.get("apparent_temperature"),
                    "humidity": cur.get("relative_humidity_2m"), "wind_kmh": cur.get("wind_speed_10m"),
                    "precipitation_mm": cur.get("precipitation")},
            "days": days_out, "source": "Open-Meteo"}


def _rss_items(xml: bytes, limit: int) -> list[dict]:
    root = ET.fromstring(xml)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        if not title:
            continue
        when = it.findtext("pubDate") or ""
        try:
            when = parsedate_to_datetime(when).astimezone(TZ).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            pass
        desc = re.sub(r"<[^>]+>", "", it.findtext("description") or "").strip()
        src = it.find("source")
        out.append({"title": title, "published": when, "summary": desc[:200] or None,
                    "source": (src.text.strip() if src is not None and src.text else None),
                    "link": (it.findtext("link") or "").strip() or None})
        if len(out) >= limit:
            break
    return out


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def get_news(topic: str = "", category: Literal["main", "society", "politics", "economy", "international",
                                                 "science", "sports"] = "main", limit: int = 8) -> dict:
    """Latest Japanese news headlines. With topic, searches news about it (Google News); otherwise the NHK headlines
    for the category. Returns title, time, short summary and link for each."""
    n = max(1, min(20, int(limit)))
    t = topic.strip()
    if t:
        q = urllib.parse.urlencode({"q": t, "hl": "ja", "gl": "JP", "ceid": "JP:ja"})
        items, src = _rss_items(_fetch(f"https://news.google.com/rss/search?{q}", 600), n), "Google ニュース"
    else:
        items, src = _rss_items(_fetch(f"https://www3.nhk.or.jp/rss/news/{NEWS_FEEDS.get(category, 'cat0')}.xml", 600), n), "NHK"
    return {"topic": t or None, "category": None if t else category, "source": src, "items": items}


# ----- mail that needs action -----

@mcp.tool(annotations=WRITE)
def save_mail(sender: str, subject: str, summary: str = "", received: str = "", url: str = "",
              external_id: str = "", status: MailStatus | None = None) -> dict:
    """Save an email that needs the user to act (reply, pay, submit, decide). summary: one line saying what is needed.
    received: date or ISO datetime. url: https link to open it (e.g. Gmail). external_id: the mail's thread or
    message id; saving the same external_id again updates it (and keeps its status unless status is given).
    status: open (needs action, default), waiting (waiting for someone else), done."""
    if not (sender.strip() or subject.strip()):
        raise ToolError("sender or subject is required")
    row = {"id": uuid.uuid4().hex[:12], "sender": sender.strip()[:200], "subject": subject.strip()[:300],
           "summary": summary.strip()[:500], "received": received.strip()[:40], "url": check_url(url),
           "external_id": external_id.strip()[:200], "status": status if status in MAIL_STATUSES else None,
           "now": now_ms()}
    with closing(db()) as conn, conn:
        old = conn.execute("SELECT id FROM mails WHERE external_id=? AND external_id<>''", (row["external_id"],)).fetchone()
        if old:
            row["id"] = old["id"]
            conn.execute("UPDATE mails SET sender=:sender, subject=:subject, summary=:summary, received=:received, "
                         "url=:url, status=COALESCE(:status, status), updated_at=:now WHERE id=:id", row)
        else:
            row["status"] = row["status"] or "open"
            conn.execute("INSERT INTO mails VALUES(:id,:sender,:subject,:summary,:received,:status,:url,:external_id,:now,:now)", row)
        return {**mail_out(conn.execute("SELECT * FROM mails WHERE id=?", (row["id"],)).fetchone()), "updated": bool(old)}


@mcp.tool(annotations=RO)
def list_mails(status: Literal["open", "waiting", "done", "all"] = "open", limit: int = 50) -> list[dict]:
    """List saved emails by status (default: open = still needs action), newest first."""
    n = max(1, min(200, int(limit)))
    with closing(db()) as conn:
        if status == "all":
            rows = conn.execute("SELECT * FROM mails ORDER BY received DESC, created_at DESC LIMIT ?", (n,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM mails WHERE status=? ORDER BY received DESC, created_at DESC LIMIT ?",
                                (status, n)).fetchall()
    return [mail_out(r) for r in rows]


@mcp.tool(annotations=WRITE)
def update_mail(id: str, status: MailStatus | None = None, summary: str | None = None) -> dict:
    """Change a saved email's status (open / waiting / done) or summary."""
    sets: dict[str, object] = {}
    if status is not None:
        sets["status"] = status
    if summary is not None:
        sets["summary"] = summary.strip()[:500]
    with closing(db()) as conn, conn:
        if sets:
            cols = ", ".join(f"{k}=:{k}" for k in sets)
            conn.execute(f"UPDATE mails SET {cols}, updated_at=:now WHERE id=:id", {**sets, "id": id, "now": now_ms()})
        row = conn.execute("SELECT * FROM mails WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no mail with id {id!r}")
        return mail_out(row)


@mcp.tool(annotations=DELETE)
def delete_mail(id: str) -> dict:
    """Remove a saved email from the list (does not touch the real mailbox)."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT * FROM mails WHERE id=?", (id,)).fetchone()
        if not row:
            raise ToolError(f"no mail with id {id!r}")
        conn.execute("DELETE FROM mails WHERE id=?", (id,))
        return {"deleted": mail_out(row)}


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


@mcp.custom_route("/login", methods=["GET", "POST"])
async def login(request: Request):
    return await oauth.login(request)


# ----- phone app (PWA) at /app -----

APP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app")
API_TOOLS = {f.__name__: f for f in (
    get_today, briefing, list_tasks, add_task, update_task, delete_task, add_transaction, list_transactions,
    delete_transaction, set_budget, add_event, list_events, update_event, delete_event, save_mail, list_mails,
    update_mail, delete_mail, set_account_balance, list_accounts, delete_account, money_trend, get_weather, get_news,
    log_activity, activity_summary, delete_activity, ask_muse, list_muse_requests, complete_muse_request, cancel_muse_request)}
NO_STORE = {"Cache-Control": "no-store"}


def _app_file(name: str, media_type: str | None = None, cache: str = "no-cache") -> Response:
    return FileResponse(os.path.join(APP_DIR, name), media_type=media_type, headers={"Cache-Control": cache})


@mcp.custom_route("/app", methods=["GET"])
async def app_index(request: Request):
    if not check_session(oauth, request):
        return app_login_page()
    resp = _app_file("index.html", "text/html; charset=utf-8")
    resp.headers.update({"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'",
                         "Referrer-Policy": "no-referrer"})
    return resp


@mcp.custom_route("/app/login", methods=["GET", "POST"])
async def app_login(request: Request):
    if request.method == "GET":
        return RedirectResponse("/app", status_code=302)
    form = await request.form()
    if not hmac.compare_digest(str(form.get("password", "")).strip().encode(), TOKEN.encode()):
        await asyncio.sleep(1.0)
        return app_login_page(error=True, status=401)
    resp = RedirectResponse("/app", status_code=303)
    resp.set_cookie(SESSION_COOKIE, create_session(oauth), max_age=SESSION_TTL, httponly=True,
                    secure=BASE_URL.startswith("https://"), samesite="lax", path="/")
    return resp


@mcp.custom_route("/app/logout", methods=["POST"])
async def app_logout(request: Request):
    end_session(oauth, request)
    resp = RedirectResponse("/app", status_code=303)
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@mcp.custom_route("/app/manifest.webmanifest", methods=["GET"])
async def app_manifest(request: Request):
    return _app_file("manifest.webmanifest", "application/manifest+json")


@mcp.custom_route("/app/sw.js", methods=["GET"])
async def app_sw(request: Request):
    resp = _app_file("sw.js", "text/javascript")
    resp.headers["Service-Worker-Allowed"] = "/app"
    return resp


@mcp.custom_route("/app/charts.js", methods=["GET"])
async def app_charts(request: Request):
    return _app_file("charts.js", "text/javascript")


@mcp.custom_route("/app/icon-{size:int}.png", methods=["GET"])
async def app_icon(request: Request):
    size = request.path_params["size"]
    if size not in (180, 192, 512):
        return PlainTextResponse("not found", status_code=404)
    return _app_file(f"icon-{size}.png", "image/png", "public, max-age=604800")


@mcp.custom_route("/api/call", methods=["POST"])
async def api_call(request: Request):
    # JSON body + custom header: a cross-site page cannot send this without a CORS preflight we never answer.
    if request.headers.get("x-vs") != "1" or "application/json" not in request.headers.get("content-type", ""):
        return JSONResponse({"error": "bad request"}, status_code=400, headers=NO_STORE)
    if not check_session(oauth, request):
        return JSONResponse({"error": "login required"}, status_code=401, headers=NO_STORE)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "invalid JSON"}, status_code=400, headers=NO_STORE)
    fn = API_TOOLS.get(str(body.get("tool", "")))
    args = body.get("args") or {}
    if not fn or not isinstance(args, dict):
        return JSONResponse({"error": "unknown tool"}, status_code=400, headers=NO_STORE)
    try:
        result = fn(**args)
    except ToolError as e:
        return JSONResponse({"error": str(e)}, status_code=400, headers=NO_STORE)
    except TypeError as e:
        return JSONResponse({"error": f"bad arguments: {e}"}, status_code=400, headers=NO_STORE)
    return JSONResponse({"result": result}, headers=NO_STORE)


# ----- talking to the phone app: Claude on this server, using the tools above -----

CHAT_MODEL = os.environ.get("ASSISTANT_MODEL", "claude-opus-5-5")
CHAT_TOOLS = [get_today, briefing, list_tasks, add_task, update_task, delete_task, add_transaction, list_transactions,
              delete_transaction, set_budget, add_event, list_events, update_event, delete_event, list_mails, update_mail,
              list_accounts, set_account_balance, money_trend, get_weather, get_news, log_activity, activity_summary,
              delete_activity, ask_muse, list_muse_requests, cancel_muse_request]
# Tools that reveal amounts; left out while the phone's money lock is on (recording an expense stays allowed).
MONEY_READ_TOOLS = {briefing, list_transactions, list_accounts, set_account_balance, money_trend, delete_transaction, set_budget}
CHAT_LIMIT_PER_HOUR = int(os.environ.get("ASSISTANT_CHAT_LIMIT", "60"))
_chat_times: list[float] = []


def _chat_system(lang: str, money_locked: bool) -> str:
    now = datetime.now(TZ)
    reply_lang = ("Reply in natural spoken English." if lang == "en"
                  else "Reply in the language the user used (Japanese by default).")
    lock = ("\nMoney is LOCKED on the user's screen: never say any amount, balance or total. If asked, say money is locked "
            "and can be unlocked from the lock button. Recording a new expense is fine, but don't repeat the amount."
            if money_locked else "")
    return (
        f"You are Voice Secretary, the user's personal assistant and easygoing companion, speaking through their phone. "
        f"Now: {now.strftime('%Y-%m-%d %A %H:%M')} (Asia/Tokyo). Home area for weather: {HOME_PLACE}.\n"
        "You manage their schedule, tasks, money, habits and emails that need action with your tools, check live weather "
        "and news with get_weather / get_news before talking about them, and you also just chat: small talk, advice, "
        "questions. Don't steer casual conversation back to tasks.\n"
        "Your reply is read aloud, so: 1-3 short sentences (a little longer for news or advice), warm and natural, with "
        "small reactions instead of report-style confirmations; no markdown, lists, emojis or URLs; amounts like "
        "'4万5千円' in Japanese or '45,000 yen' in English.\n"
        "Do the request with tools first, then say briefly what you did. Appointments with a time go in add_event, to-dos "
        "in add_task, habits like the gym in log_activity (mention this week's count or streak). Things only Meta Muse can "
        "do (Google Calendar, health apps) go to ask_muse as a complete instruction. Resolve relative dates from today. "
        "Ask a short question only when you really can't tell what they mean. " + reply_lang + lock)


def _as_text(fn):
    """The tool runner sends a tool's return value as the tool_result content, which must be text:
    return the server function's dict/list result as JSON, keeping its name, docstring and signature."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return json.dumps(fn(*args, **kwargs), ensure_ascii=False, default=str)
        except ToolError as e:          # e.g. unknown id or bad date: let Claude read it and recover
            return json.dumps({"error": str(e)}, ensure_ascii=False)
    return wrapper


def run_chat(messages: list[dict], lang: str, money_locked: bool) -> dict:
    import anthropic
    from anthropic import beta_tool

    tools = [beta_tool(_as_text(f)) for f in CHAT_TOOLS if not (money_locked and f in MONEY_READ_TOOLS)]
    params: dict = {"model": CHAT_MODEL, "max_tokens": 4000, "system": _chat_system(lang, money_locked),
                    "tools": tools, "messages": messages, "output_config": {"effort": "low"}, "max_iterations": 8}
    if CHAT_MODEL in ("claude-opus-5-5", "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5"):
        # If a safety classifier declines, the API retries on a fallback model inside the same call.
        params.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    used: list[str] = []
    last = None
    for message in client.beta.messages.tool_runner(**params):
        last = message
        used += [b.name for b in message.content if b.type == "tool_use"]
    if last is None:
        raise RuntimeError("no response")
    if last.stop_reason == "refusal":
        text = "That's not something I can help with." if lang == "en" else "ごめんなさい、それにはお答えできません。"
    else:
        text = "".join(b.text for b in last.content if b.type == "text").strip()
    return {"reply": text or ("Done." if lang == "en" else "はい、やっておきました。"), "tools": used, "model": last.model}


@mcp.custom_route("/api/features", methods=["GET"])
async def api_features(request: Request):
    if not check_session(oauth, request):
        return JSONResponse({"error": "login required"}, status_code=401, headers=NO_STORE)
    return JSONResponse({"chat": bool(os.environ.get("ANTHROPIC_API_KEY"))}, headers=NO_STORE)


@mcp.custom_route("/api/chat", methods=["POST"])
async def api_chat(request: Request):
    if request.headers.get("x-vs") != "1" or "application/json" not in request.headers.get("content-type", ""):
        return JSONResponse({"error": "bad request"}, status_code=400, headers=NO_STORE)
    if not check_session(oauth, request):
        return JSONResponse({"error": "login required"}, status_code=401, headers=NO_STORE)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return JSONResponse({"error": "サーバーに ANTHROPIC_API_KEY が設定されていません（fly secrets set で登録してください）"},
                            status_code=503, headers=NO_STORE)
    now = time.time()
    _chat_times[:] = [t for t in _chat_times if now - t < 3600]
    if len(_chat_times) >= CHAT_LIMIT_PER_HOUR:
        return JSONResponse({"error": "使いすぎ防止のため、1時間あたりの回数の上限に達しました。少し待ってください。"},
                            status_code=429, headers=NO_STORE)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "invalid JSON"}, status_code=400, headers=NO_STORE)
    raw = body.get("messages") if isinstance(body, dict) else None
    msgs = [{"role": m.get("role"), "content": str(m.get("content", ""))[:2000]}
            for m in (raw or [])[-12:] if isinstance(m, dict) and m.get("role") in ("user", "assistant") and str(m.get("content", "")).strip()]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    if not msgs or msgs[-1]["role"] != "user":
        return JSONResponse({"error": "no message"}, status_code=400, headers=NO_STORE)
    _chat_times.append(now)
    import anthropic
    try:
        out = await asyncio.to_thread(run_chat, msgs, "en" if body.get("lang") == "en" else "ja", bool(body.get("money_locked")))
    except anthropic.AuthenticationError:
        return JSONResponse({"error": "ANTHROPIC_API_KEY が正しくありません。キーを確認して登録し直してください。"}, status_code=502, headers=NO_STORE)
    except anthropic.PermissionDeniedError:
        return JSONResponse({"error": "この API キーではこのモデルを使えません（請求設定やクレジット残高を確認してください）。"}, status_code=502, headers=NO_STORE)
    except anthropic.RateLimitError:
        return JSONResponse({"error": "Claude が混み合っています。少し待ってからもう一度どうぞ。"}, status_code=429, headers=NO_STORE)
    except anthropic.BadRequestError as e:
        msg = str(getattr(e, "message", e))
        hint = "クレジット残高が足りないかもしれません（console.anthropic.com の Billing）。" if "credit" in msg.lower() else ""
        return JSONResponse({"error": f"{hint}（{msg[:200]}）"}, status_code=502, headers=NO_STORE)
    except anthropic.APIStatusError as e:
        return JSONResponse({"error": f"Claude からエラーが返りました（{e.status_code}）。少し待ってもう一度どうぞ。"}, status_code=502, headers=NO_STORE)
    except anthropic.APIConnectionError:
        return JSONResponse({"error": "Claude に接続できませんでした。少し待ってもう一度どうぞ。"}, status_code=502, headers=NO_STORE)
    return JSONResponse(out, headers=NO_STORE)


def build_app():
    security = None
    if PUBLIC_HOST:
        security = TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                             allowed_hosts=[PUBLIC_HOST, f"{PUBLIC_HOST}:*"],
                                             allowed_origins=[f"https://{PUBLIC_HOST}"])
    app = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=security,
                                  host=os.environ.get("HOST", "127.0.0.1"))
    return AdvertisePublicClients(app)


class AdvertisePublicClients:
    """Adds "none" to token_endpoint_auth_methods_supported in the authorization-server metadata.

    Public clients (Meta Muse, claude.ai) register without a secret and use PKCE; the SDK already
    accepts them, but its metadata only lists secret-based methods, which strict clients read as
    "public clients not supported".
    """

    PATH = "/.well-known/oauth-authorization-server"

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") != self.PATH:
            return await self.app(scope, receive, send)
        start, chunks = {}, []

        async def capture(message):
            if message["type"] == "http.response.start":
                start.update(message)
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body"):
                    body = b"".join(chunks)
                    try:
                        meta = json.loads(body)
                        for key in ("token_endpoint_auth_methods_supported", "revocation_endpoint_auth_methods_supported"):
                            if isinstance(meta.get(key), list) and "none" not in meta[key]:
                                meta[key].append("none")
                        body = json.dumps(meta).encode()
                    except ValueError:
                        pass
                    headers = [(k, v) for k, v in start.get("headers", []) if k.lower() != b"content-length"]
                    headers.append((b"content-length", str(len(body)).encode()))
                    await send({**start, "headers": headers})
                    await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, capture)


if __name__ == "__main__":
    import uvicorn

    n = migrate_calendar_tasks()
    if n:
        print(f"moved {n} calendar items from tasks to events", flush=True)

    uvicorn.run(build_app(), host=os.environ.get("HOST", "127.0.0.1"), port=PORT, proxy_headers=True,
                forwarded_allow_ips="*")
