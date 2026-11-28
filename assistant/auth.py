"""Single-user OAuth 2.1 authorization server for the Voice Secretary MCP server.

Clients such as claude.ai and Meta Muse register themselves (dynamic client
registration), send the user to /login, and the user proves ownership by
entering ASSISTANT_TOKEN once. Codes and tokens are stored hashed in SQLite so
they survive restarts. ASSISTANT_TOKEN itself also keeps working as a static
Bearer token for clients that take a header (Claude Code, curl).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Callable

from pydantic import AnyUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

ACCESS_TTL = 60 * 60  # 1 hour
REFRESH_TTL = 90 * 24 * 60 * 60  # 90 days
CODE_TTL = 5 * 60
LOGIN_TTL = 10 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS oauth_clients (client_id TEXT PRIMARY KEY, info TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_pending (id TEXT PRIMARY KEY, client_id TEXT NOT NULL, params TEXT NOT NULL, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_codes (hash TEXT PRIMARY KEY, data TEXT NOT NULL, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS oauth_tokens (hash TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL,
  expires_at REAL, family TEXT NOT NULL);
"""


def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class SingleUserOAuthProvider:
    def __init__(self, db_path: str, password: str, base_url: str):
        self.db_path, self.password, self.base_url = db_path, password, base_url.rstrip("/")
        with closing(self._db()) as conn:
            conn.executescript(SCHEMA)

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _sweep(self, conn: sqlite3.Connection) -> None:
        now = time.time()
        conn.execute("DELETE FROM oauth_pending WHERE expires_at < ?", (now,))
        conn.execute("DELETE FROM oauth_codes WHERE expires_at < ?", (now,))
        conn.execute("DELETE FROM oauth_tokens WHERE expires_at IS NOT NULL AND expires_at < ?", (now,))

    # ----- clients -----
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with closing(self._db()) as conn:
            row = conn.execute("SELECT info FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["info"]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        with closing(self._db()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO oauth_clients VALUES(?,?)",
                         (client_info.client_id, client_info.model_dump_json()))

    # ----- authorization -----
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        pending = secrets.token_urlsafe(24)
        with closing(self._db()) as conn, conn:
            self._sweep(conn)
            conn.execute("INSERT INTO oauth_pending VALUES(?,?,?,?)",
                         (pending, client.client_id, params.model_dump_json(), time.time() + LOGIN_TTL))
        return f"{self.base_url}/login?req={pending}"

    def _pending(self, req: str) -> tuple[str, AuthorizationParams] | None:
        with closing(self._db()) as conn:
            row = conn.execute("SELECT * FROM oauth_pending WHERE id=? AND expires_at>=?", (req, time.time())).fetchone()
        if not row:
            return None
        return row["client_id"], AuthorizationParams.model_validate_json(row["params"])

    def _issue_code(self, req: str, client_id: str, params: AuthorizationParams) -> str:
        code = secrets.token_urlsafe(32)
        data = AuthorizationCode(code=code, scopes=params.scopes or [], expires_at=time.time() + CODE_TTL,
                                 client_id=client_id, code_challenge=params.code_challenge,
                                 redirect_uri=params.redirect_uri,
                                 redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                                 resource=params.resource, subject="owner")
        with closing(self._db()) as conn, conn:
            conn.execute("DELETE FROM oauth_pending WHERE id=?", (req,))
            conn.execute("INSERT INTO oauth_codes VALUES(?,?,?)", (_h(code), data.model_dump_json(), data.expires_at))
        return code

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        with closing(self._db()) as conn:
            row = conn.execute("SELECT data FROM oauth_codes WHERE hash=? AND expires_at>=?",
                               (_h(authorization_code), time.time())).fetchone()
        if not row:
            return None
        code = AuthorizationCode.model_validate_json(row["data"])
        return code if code.client_id == client.client_id else None

    def _issue_tokens(self, conn: sqlite3.Connection, client_id: str, scopes: list[str], resource: str | None,
                      family: str) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = int(time.time())
        at = AccessToken(token="", client_id=client_id, scopes=scopes, expires_at=now + ACCESS_TTL,
                         resource=resource, subject="owner")
        rt = RefreshToken(token="", client_id=client_id, scopes=scopes, expires_at=now + REFRESH_TTL,
                          resource=resource, subject="owner")
        conn.execute("INSERT INTO oauth_tokens VALUES(?,?,?,?,?)", (_h(access), "access", at.model_dump_json(), at.expires_at, family))
        conn.execute("INSERT INTO oauth_tokens VALUES(?,?,?,?,?)", (_h(refresh), "refresh", rt.model_dump_json(), rt.expires_at, family))
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL, refresh_token=refresh,
                          scope=" ".join(scopes) or None)

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        with closing(self._db()) as conn, conn:
            cur = conn.execute("DELETE FROM oauth_codes WHERE hash=?", (_h(authorization_code.code),))
            if cur.rowcount == 0:
                raise TokenError(error="invalid_grant", error_description="authorization code already used")
            return self._issue_tokens(conn, client.client_id, authorization_code.scopes, authorization_code.resource,
                                      secrets.token_hex(8))

    # ----- tokens -----
    def _load(self, token: str, kind: str):
        with closing(self._db()) as conn:
            row = conn.execute("SELECT data, family FROM oauth_tokens WHERE hash=? AND kind=?", (_h(token), kind)).fetchone()
        if not row:
            return None, None
        model = (AccessToken if kind == "access" else RefreshToken).model_validate_json(row["data"])
        if model.expires_at is not None and model.expires_at < time.time():
            return None, None
        return model.model_copy(update={"token": token}), row["family"]

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        rt, _ = self._load(refresh_token, "refresh")
        return rt if rt and rt.client_id == client.client_id else None

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        with closing(self._db()) as conn, conn:
            row = conn.execute("SELECT family FROM oauth_tokens WHERE hash=? AND kind='refresh'", (_h(refresh_token.token),)).fetchone()
            if not row:
                raise TokenError(error="invalid_grant", error_description="refresh token is no longer valid")
            # Rotate: the whole old family (old access + refresh) is replaced.
            conn.execute("DELETE FROM oauth_tokens WHERE family=?", (row["family"],))
            return self._issue_tokens(conn, client.client_id, scopes or refresh_token.scopes, refresh_token.resource,
                                      row["family"])

    async def load_access_token(self, token: str) -> AccessToken | None:
        if hmac.compare_digest(token.encode(), self.password.encode()):
            return AccessToken(token=token, client_id="static-token", scopes=[], expires_at=None, subject="owner")
        at, _ = self._load(token, "access")
        return at

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        with closing(self._db()) as conn, conn:
            kind = "access" if isinstance(token, AccessToken) else "refresh"
            row = conn.execute("SELECT family FROM oauth_tokens WHERE hash=? AND kind=?", (_h(token.token), kind)).fetchone()
            if row:
                conn.execute("DELETE FROM oauth_tokens WHERE family=?", (row["family"],))

    # ----- login page -----
    async def login(self, request: Request) -> Response:
        if request.method == "GET":
            req = request.query_params.get("req", "")
            found = self._pending(req)
            if not found:
                return _page("リンクの期限が切れました", "<p>アプリに戻って、もう一度「接続」からやり直してください。</p>", 400)
            client = await self.get_client(found[0])
            return _page("ボイス秘書へのアクセスを許可", _form(req, _client_label(client, found[1])))

        form = await request.form()
        req = str(form.get("req", ""))
        found = self._pending(req)
        if not found:
            return _page("リンクの期限が切れました", "<p>アプリに戻って、もう一度「接続」からやり直してください。</p>", 400)
        client_id, params = found
        if not hmac.compare_digest(str(form.get("password", "")).strip().encode(), self.password.encode()):
            await asyncio.sleep(1.0)
            client = await self.get_client(client_id)
            return _page("ボイス秘書へのアクセスを許可", _form(req, _client_label(client, params), error=True), 401)
        code = self._issue_code(req, client_id, params)
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state),
                                status_code=302, headers={"Cache-Control": "no-store"})


def _client_label(client: OAuthClientInformationFull | None, params: AuthorizationParams) -> str:
    name = (client.client_name if client else None) or "不明なアプリ"
    host = AnyUrl(str(params.redirect_uri)).host or ""
    return f"{name}（{host}）"


def _form(req: str, label: str, error: bool = False) -> str:
    err = '<p class="err">合言葉が違います。もう一度入力してください。</p>' if error else ""
    return f"""
<p><b>{html.escape(label)}</b> が、あなたのタスクと家計簿の読み書きを求めています。</p>
<p class="sub">許可するなら、サーバーに登録した合言葉（ASSISTANT_TOKEN）を入力してください。</p>
{err}
<form method="post" action="/login">
  <input type="hidden" name="req" value="{html.escape(req)}">
  <label for="pw">合言葉</label>
  <input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
  <button type="submit">許可する</button>
</form>
<p class="sub">心当たりがなければ、このページを閉じてください。</p>"""


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#060a0f;color:#d9e7ef;
font:15px/1.7 "Hiragino Sans","Noto Sans JP",system-ui,sans-serif;padding:16px}}
main{{max-width:420px;width:100%;background:#0b131b;border:1px solid #1a2b38;border-radius:8px;padding:28px}}
h1{{font-size:18px;margin:0 0 14px;color:#56dbea}} .sub{{color:#7690a1;font-size:13px}} .err{{color:#ff6b6b}}
label{{display:block;font-size:13px;color:#7690a1;margin-top:10px}}
input[type=password]{{width:100%;box-sizing:border-box;padding:10px 12px;margin:6px 0 14px;background:#060a0f;
color:#d9e7ef;border:1px solid #243b4b;border-radius:6px;font:inherit}}
button{{width:100%;padding:11px;border:0;border-radius:6px;background:#56dbea;color:#06222a;font:600 15px inherit;cursor:pointer}}
</style></head><body><main><h1>{html.escape(title)}</h1>{body}</main></body></html>"""
    return HTMLResponse(doc, status_code=status, headers={
        "X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'",
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


# ----- browser sessions for the phone app (/app) -----
SESSION_COOKIE = "vs_session"
SESSION_TTL = 180 * 24 * 60 * 60  # 180 days


def create_session(provider: SingleUserOAuthProvider) -> str:
    token = secrets.token_urlsafe(32)
    with closing(provider._db()) as conn, conn:
        provider._sweep(conn)
        conn.execute("INSERT INTO oauth_tokens VALUES(?,?,?,?,?)",
                     (_h(token), "session", json.dumps({"created": time.time()}), time.time() + SESSION_TTL, "app"))
    return token


def check_session(provider: SingleUserOAuthProvider, request: Request) -> bool:
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token:
        auth = request.headers.get("authorization", "")
        return auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].strip().encode(), provider.password.encode())
    with closing(provider._db()) as conn:
        row = conn.execute("SELECT 1 FROM oauth_tokens WHERE hash=? AND kind='session' AND expires_at>=?",
                           (_h(token), time.time())).fetchone()
    return bool(row)


def end_session(provider: SingleUserOAuthProvider, request: Request) -> None:
    token = request.cookies.get(SESSION_COOKIE, "")
    if token:
        with closing(provider._db()) as conn, conn:
            conn.execute("DELETE FROM oauth_tokens WHERE hash=? AND kind='session'", (_h(token),))


def app_login_page(error: bool = False, status: int = 200) -> HTMLResponse:
    err = '<p class="err">合言葉が違います。</p>' if error else ""
    body = f"""<p class="sub">ボイス秘書アプリにログインします。サーバーの合言葉（ASSISTANT_TOKEN）を入力してください。一度ログインすると180日間そのまま使えます。</p>
{err}
<form method="post" action="/app/login">
  <input type="text" name="username" value="owner" autocomplete="username" hidden>
  <label for="pw">合言葉</label>
  <input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
  <button type="submit">ログイン</button>
</form>"""
    resp = _page("ボイス秘書", body, status)
    resp.headers["X-Frame-Options"] = "DENY"
    return resp
