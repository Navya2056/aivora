"""ChatGPT connector: OAuth 2.1 + a scoped MCP endpoint, reachable through a public tunnel.

ChatGPT (cloud) can only use MCP servers that sign in with OAuth or no auth, and AIVORA uses
bearer tokens. This module adds:

* OAuth discovery (/.well-known/...), dynamic client registration, an authorize page and a token
  endpoint (authorization code + PKCE S256, refresh tokens).
* /chatgpt/mcp - a separate MCP server with memory + messaging tools only (no hand-offs, tasks,
  ledger or desktop actions). Every call runs as the registered agent `chatgpt`.
* A tunnel gate: requests that arrive through Cloudflare (Cf-Connecting-Ip header) may only reach
  the OAuth and /chatgpt/mcp paths. The dashboard and the REST API stay local-only.

Approving ChatGPT needs a one-time pairing code that is written to a file on this PC, so nobody
who only knows the public URL can connect. Tokens are stored hashed in <data_dir>/oauth.json.
"""

import base64
import hashlib
import html
import json
import secrets
import threading
import time
from typing import Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from mcp.server.fastmcp import Context, FastMCP

from app.auth import Principal, hash_token
from app.config import settings

AGENT_ID = "chatgpt"
SCOPE = "memory messages"
ACCESS_TTL = 3600  # 1 hour; ChatGPT refreshes
REFRESH_TTL = 90 * 24 * 3600
CODE_TTL = 300
PAIRING_TTL = 600
MAX_PAIRING_ATTEMPTS = 5
ALLOWED_REDIRECT_HOSTS = {"chatgpt.com", "chat.openai.com", "platform.openai.com"}
PUBLIC_PREFIXES = ("/.well-known/", "/oauth/", "/chatgpt/mcp")

_lock = threading.Lock()


# ------------------------------------------------------------------ storage
def _store_path():
    return settings.data_dir / "oauth.json"


def _load() -> dict:
    p = _store_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {"clients": {}, "codes": {}, "tokens": {}, "pairing": None}


def _save(data: dict) -> None:
    now = time.time()
    data["codes"] = {k: v for k, v in data["codes"].items() if v["exp"] > now}
    data["tokens"] = {k: v for k, v in data["tokens"].items() if v["exp"] > now}
    p = _store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(p)


def pairing_file():
    return settings.data_dir / "chatgpt-pairing.txt"


def _new_pairing(data: dict) -> None:
    code = f"{secrets.randbelow(10**8):08d}"
    data["pairing"] = {"hash": hash_token(code), "exp": time.time() + PAIRING_TTL, "attempts": 0}
    pairing_file().write_text(
        f"{code}\n\nAIVORA one-time code to approve ChatGPT. Valid 10 minutes, single use.\n", encoding="utf-8")


def _check_pairing(data: dict, code: str) -> bool:
    pr = data.get("pairing")
    if not pr or pr["exp"] < time.time() or pr["attempts"] >= MAX_PAIRING_ATTEMPTS:
        return False
    pr["attempts"] += 1
    if secrets.compare_digest(pr["hash"], hash_token(code.strip())):
        data["pairing"] = None
        try:
            pairing_file().unlink()
        except OSError:
            pass
        return True
    return False


def revoke_all() -> int:
    with _lock:
        data = _load()
        n = len(data["tokens"])
        data["tokens"] = {}
        data["codes"] = {}
        _save(data)
    return n


# ------------------------------------------------------------------ identity
def _agent_principal() -> Optional[Principal]:
    from app.db import SessionLocal
    from app.models import Agent

    db = SessionLocal()
    try:
        a = db.query(Agent).filter(Agent.id == AGENT_ID).first()
        if not a or a.revoked:
            return None
        return Principal(id=a.id, project_ids=list(a.project_ids or []), execution_level="supervised")
    finally:
        db.close()


def principal_from_access_token(token: Optional[str]) -> Optional[Principal]:
    if not token:
        return None
    with _lock:
        rec = _load()["tokens"].get(hash_token(token))
    if not rec or rec["kind"] != "access" or rec["exp"] < time.time():
        return None
    return _agent_principal()


def _bearer(request_headers) -> Optional[str]:
    auth = request_headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


def _base_url(request: Request) -> str:
    h = request.headers
    host = h.get("x-forwarded-host") or h.get("host") or request.url.netloc
    proto = h.get("x-forwarded-proto") or ("https" if h.get("cf-connecting-ip") else request.url.scheme)
    return f"{proto}://{host}"


# ------------------------------------------------------------------ OAuth routes
router = APIRouter()


def _as_metadata(base: str) -> dict:
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "scopes_supported": SCOPE.split(),
    }


@router.get("/.well-known/{rest:path}")
def well_known(rest: str, request: Request):
    base = _base_url(request)
    if rest.startswith("oauth-protected-resource"):
        return JSONResponse({"resource": f"{base}/chatgpt/mcp/", "authorization_servers": [base],
                             "scopes_supported": SCOPE.split(), "bearer_methods_supported": ["header"]})
    if rest.startswith("oauth-authorization-server") or rest.startswith("openid-configuration"):
        return JSONResponse(_as_metadata(base))
    return JSONResponse({"error": "not_found"}, status_code=404)


@router.post("/oauth/register")
async def register(request: Request):
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
    uris = body.get("redirect_uris") or []
    if not uris or not all(isinstance(u, str) and urlparse(u).scheme == "https"
                           and urlparse(u).hostname in ALLOWED_REDIRECT_HOSTS for u in uris):
        return JSONResponse({"error": "invalid_redirect_uri",
                             "error_description": "Only ChatGPT redirect URIs are accepted."}, status_code=400)
    client_id = "cgpt_" + secrets.token_urlsafe(16)
    method = body.get("token_endpoint_auth_method") or "none"
    rec = {"redirect_uris": uris, "name": str(body.get("client_name") or "ChatGPT")[:80],
           "auth_method": method, "created": int(time.time())}
    out = {"client_id": client_id, "client_id_issued_at": rec["created"], "redirect_uris": uris,
           "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
           "token_endpoint_auth_method": method, "client_name": rec["name"]}
    if method != "none":
        secret = secrets.token_urlsafe(32)
        rec["secret_hash"] = hash_token(secret)
        out["client_secret"] = secret
        out["client_secret_expires_at"] = 0
    with _lock:
        data = _load()
        data["clients"][client_id] = rec
        _save(data)
    return JSONResponse(out, status_code=201)


_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect ChatGPT to AIVORA</title><style>
body{{font-family:system-ui,Segoe UI,sans-serif;background:#0d1117;color:#e6edf3;display:flex;justify-content:center;padding:40px 16px}}
.card{{max-width:460px;width:100%;background:#161b22;border:1px solid #30363d;border-radius:12px;padding:28px}}
h1{{font-size:20px;margin:0 0 12px}} p,li{{color:#9da7b3;line-height:1.5;font-size:14px}}
code{{background:#0d1117;padding:2px 6px;border-radius:4px;color:#e6edf3}}
input{{width:100%;box-sizing:border-box;padding:12px;font-size:18px;letter-spacing:4px;border-radius:8px;border:1px solid #30363d;background:#0d1117;color:#e6edf3;margin:8px 0 14px}}
button{{width:100%;padding:12px;border:0;border-radius:8px;background:#2f81f7;color:#fff;font-size:15px;font-weight:600;cursor:pointer}}
.err{{color:#f85149}}</style></head><body><div class="card">
<h1>Connect ChatGPT to AIVORA</h1>
<p><b>{client}</b> wants access to your AIVORA shared memory and agent messages
(projects: {projects}). It cannot run tasks, hand-offs or anything on your PC.</p>
<p>To approve, open the one-time code on your PC:<br><code>notepad %USERPROFILE%\\.aivora\\chatgpt-pairing.txt</code></p>
{error}
<form method="post" action="/oauth/authorize">{hidden}
<input name="pairing_code" inputmode="numeric" autocomplete="one-time-code" placeholder="8-digit code" required autofocus>
<button type="submit">Approve</button></form></div></body></html>"""


def _authorize_params(src) -> Dict[str, str]:
    keys = ("client_id", "redirect_uri", "response_type", "state", "code_challenge", "code_challenge_method",
            "scope", "resource")
    return {k: (src.get(k) or "") for k in keys}


def _validate(params: Dict[str, str], data: dict) -> Optional[str]:
    client = data["clients"].get(params["client_id"])
    if not client:
        return "Unknown client. Remove the connector in ChatGPT and add it again."
    if params["redirect_uri"] not in client["redirect_uris"]:
        return "Redirect URI does not match the registered client."
    if params["response_type"] != "code":
        return "Only response_type=code is supported."
    if not params["code_challenge"] or params["code_challenge_method"] != "S256":
        return "PKCE (S256) is required."
    return None


def _render(params: Dict[str, str], data: dict, error: str = "") -> HTMLResponse:
    agent = _agent_principal()
    hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(v)}">' for k, v in params.items())
    return HTMLResponse(_PAGE.format(
        client=html.escape(data["clients"][params["client_id"]]["name"]),
        projects=html.escape(", ".join(agent.project_ids) if agent else "none"),
        error=f'<p class="err">{html.escape(error)}</p>' if error else "", hidden=hidden))


@router.get("/oauth/authorize")
def authorize_page(request: Request):
    params = _authorize_params(request.query_params)
    with _lock:
        data = _load()
        err = _validate(params, data)
        if err:
            return HTMLResponse(f"<p>{html.escape(err)}</p>", status_code=400)
        if not _agent_principal():
            return HTMLResponse("<p>The AIVORA agent 'chatgpt' is missing or revoked.</p>", status_code=400)
        _new_pairing(data)
        _save(data)
        return _render(params, data)


@router.post("/oauth/authorize")
async def authorize_submit(request: Request):
    form = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8")).items()}
    params = _authorize_params(form)
    with _lock:
        data = _load()
        err = _validate(params, data)
        if err:
            return HTMLResponse(f"<p>{html.escape(err)}</p>", status_code=400)
        if not _check_pairing(data, form.get("pairing_code", "")):
            _save(data)
            pr = data.get("pairing")
            msg = ("Wrong code." if pr and pr["attempts"] < MAX_PAIRING_ATTEMPTS and pr["exp"] > time.time()
                   else "Code expired or too many attempts. Start the connection again from ChatGPT.")
            return _render(params, data, msg)
        code = secrets.token_urlsafe(32)
        data["codes"][hash_token(code)] = {
            "client_id": params["client_id"], "redirect_uri": params["redirect_uri"],
            "challenge": params["code_challenge"], "exp": time.time() + CODE_TTL}
        _save(data)
    from app.events import bus
    bus.emit(AGENT_ID, "oauth.approved", "ChatGPT connector approved with the pairing code")
    q = {"code": code}
    if params["state"]:
        q["state"] = params["state"]
    sep = "&" if "?" in params["redirect_uri"] else "?"
    return RedirectResponse(params["redirect_uri"] + sep + urlencode(q), status_code=302)


def _client_ok(data: dict, form: dict, request: Request) -> Optional[str]:
    cid, secret = form.get("client_id", ""), form.get("client_secret", "")
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("basic "):
        try:
            cid, secret = base64.b64decode(auth[6:]).decode("utf-8").split(":", 1)
        except (ValueError, UnicodeDecodeError):
            return None
    client = data["clients"].get(cid)
    if not client:
        return None
    if client.get("secret_hash") and not secrets.compare_digest(client["secret_hash"], hash_token(secret or "")):
        return None
    return cid


def _issue(data: dict, client_id: str) -> dict:
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
    now = time.time()
    data["tokens"][hash_token(access)] = {"kind": "access", "client_id": client_id, "exp": now + ACCESS_TTL}
    data["tokens"][hash_token(refresh)] = {"kind": "refresh", "client_id": client_id, "exp": now + REFRESH_TTL}
    return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL,
            "refresh_token": refresh, "scope": SCOPE}


def _oauth_error(error: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status, headers={"Cache-Control": "no-store"})


@router.post("/oauth/token")
async def token(request: Request):
    form = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8")).items()}
    with _lock:
        data = _load()
        cid = _client_ok(data, form, request)
        if not cid:
            return _oauth_error("invalid_client", 401)
        grant = form.get("grant_type")
        if grant == "authorization_code":
            rec = data["codes"].pop(hash_token(form.get("code", "")), None)
            _save(data)  # a code is single-use even when the exchange fails
            if not rec or rec["exp"] < time.time() or rec["client_id"] != cid \
                    or rec["redirect_uri"] != form.get("redirect_uri", rec["redirect_uri"]):
                return _oauth_error("invalid_grant")
            verifier = form.get("code_verifier", "")
            calc = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if not verifier or not secrets.compare_digest(calc, rec["challenge"]):
                return _oauth_error("invalid_grant")
        elif grant == "refresh_token":
            rec = data["tokens"].pop(hash_token(form.get("refresh_token", "")), None)
            if not rec or rec["kind"] != "refresh" or rec["client_id"] != cid or rec["exp"] < time.time():
                _save(data)
                return _oauth_error("invalid_grant")
        else:
            return _oauth_error("unsupported_grant_type")
        out = _issue(data, cid)
        _save(data)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ scoped MCP server
chat_mcp = FastMCP("AIVORA for ChatGPT", stateless_http=True)
chat_mcp.settings.streamable_http_path = "/"
# The public host is a changing *.trycloudflare.com name. DNS-rebinding protection guards unauthenticated
# local servers; here every request already needs an OAuth token (AuthGate), so the host check is off.
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

chat_mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)


def _who(ctx: Context) -> Principal:
    req = getattr(ctx.request_context, "request", None)
    p = principal_from_access_token(_bearer(req.headers) if req is not None else None)
    if not p:
        raise PermissionError("AIVORA: not signed in - reconnect the AIVORA connector in ChatGPT")
    return p


@chat_mcp.tool()
def whoami(ctx: Context) -> str:
    """Show which AIVORA agent this connection is and which memory projects it can use."""
    p = _who(ctx)
    return json.dumps({"id": p.id, "project_ids": p.project_ids, "allowed": ["memory", "messages"]})


@chat_mcp.tool()
def recall(query: str, ctx: Context, top_k: int = 8) -> str:
    """Search ALL of AIVORA's shared memory this agent can see (the 'personal' project plus its other
    projects): saved Claude Code / OpenCode sessions, decisions, preferences. Use first when the user
    refers to earlier work or another AI's session."""
    from app.memory.retrieval import recall as _recall

    hits = _recall(_who(ctx), query, top_k)
    if not hits:
        return "No matching memories."
    return "\n\n---\n\n".join(
        f"[{h.memory.project_id} · {h.memory.source} · {h.memory.memory_type} · {str(h.memory.created_at)[:16]}]\n"
        f"{h.memory.subject}\n{h.memory.content}" for h in hits)


@chat_mcp.tool()
def memory_search(project_id: str, query: str, ctx: Context, top_k: int = 5) -> str:
    """Search one project's shared memory (e.g. 'personal')."""
    from app.memory.retrieval import build_context

    return build_context(_who(ctx), project_id, query, top_k).model_dump_json()


@chat_mcp.tool()
def memory_write(project_id: str, content: str, ctx: Context, subject: str = "", memory_type: str = "knowledge",
                 tags: Optional[List[str]] = None) -> str:
    """Save a memory (idea, decision, fact) into a project's shared memory so Claude Code and OpenCode
    can read it. Use project_id 'personal' unless told otherwise."""
    from app.memory.engine import memory_engine

    p = _who(ctx)
    if not p.can_access_project(project_id):
        return f"not_found: you can use {', '.join(p.project_ids)}"
    mem = memory_engine.save({"project_id": project_id, "memory_type": memory_type, "subject": subject or content[:80],
                              "content": content, "source": p.id, "confidence": 0.9, "tags": tags or [],
                              "visibility": "shared"})
    from app.events import bus

    bus.emit(p.id, "memory.saved", f"Memory saved in {project_id}: {subject or content[:80]}")
    return f"saved:{mem['id']}"


@chat_mcp.tool()
def send_message(recipient_id: str, content: str, ctx: Context) -> str:
    """Send a message to another AIVORA agent (e.g. 'claude-code-1', 'opencode-agent')."""
    from app.agents.registry import registry
    from app.communication.hub import hub

    p = _who(ctx)
    r = registry.get_agent(recipient_id)
    if not r or not set(r["project_ids"]) & set(p.project_ids):
        return "recipient_not_found"
    m = hub.send(sender_id=p.id, recipient_id=recipient_id, content=content)
    return f"sent:{m.get('id', '')}"


@chat_mcp.tool()
def read_messages(ctx: Context, limit: int = 20) -> str:
    """Read this agent's recent conversations with other AIVORA agents, newest last."""
    from app.communication.hub import hub

    p = _who(ctx)
    out = []
    for c in hub.conversations_for(p.id):
        msgs = hub.messages(c["id"])[-limit:]
        out.append({"conversation": c["id"], "with": c.get("agent_b_id") if c.get("agent_a_id") == p.id
                    else c.get("agent_a_id"), "messages": msgs})
    return json.dumps(out, default=str)[:20000]


class AuthGate:
    """ASGI wrapper: /chatgpt/mcp needs a valid OAuth access token; else 401 pointing at the metadata."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if principal_from_access_token(_bearer(headers)):
            return await self.app(scope, receive, send)
        host = headers.get("x-forwarded-host") or headers.get("host", "")
        proto = headers.get("x-forwarded-proto") or ("https" if headers.get("cf-connecting-ip") else "http")
        meta = f"{proto}://{host}/.well-known/oauth-protected-resource/chatgpt/mcp"
        body = json.dumps({"error": "invalid_token"}).encode()
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"),
            (b"www-authenticate", f'Bearer resource_metadata="{meta}", scope="{SCOPE}"'.encode())]})
        await send({"type": "http.response.body", "body": body})


class TunnelGate:
    """ASGI wrapper: traffic that came through the Cloudflare tunnel may only reach the connector paths."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            via_tunnel = any(k.lower() == b"cf-connecting-ip" for k, _ in scope.get("headers", []))
            if via_tunnel and not scope["path"].startswith(PUBLIC_PREFIXES):
                await send({"type": "http.response.start", "status": 404,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"Not found"})
                return
        await self.app(scope, receive, send)
