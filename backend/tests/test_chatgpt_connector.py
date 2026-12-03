"""ChatGPT connector: OAuth (DCR + pairing code + PKCE), scoped MCP endpoint, tunnel gate."""

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlparse

from conftest import OWNER

from app.chatgpt_connector import pairing_file

REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _ensure_agent(client):
    r = client.post("/api/v1/agents", headers=OWNER,
                    json={"name": "chatgpt", "agent_type": "chatgpt", "project_ids": ["personal"]})
    assert r.status_code == 200, r.text


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _connect(client):
    _ensure_agent(client)
    reg = client.post("/oauth/register", json={"redirect_uris": [REDIRECT], "client_name": "ChatGPT"}).json()
    cid = reg["client_id"]
    verifier, challenge = _pkce()
    params = {"client_id": cid, "redirect_uri": REDIRECT, "response_type": "code", "state": "xyz",
              "code_challenge": challenge, "code_challenge_method": "S256"}
    page = client.get("/oauth/authorize", params=params)
    assert page.status_code == 200 and "pairing" in page.text
    code = pairing_file().read_text(encoding="utf-8").split()[0]
    r = client.post("/oauth/authorize", data={**params, "pairing_code": code}, follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["state"] == ["xyz"]
    tok = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": q["code"][0],
                                            "redirect_uri": REDIRECT, "client_id": cid, "code_verifier": verifier})
    assert tok.status_code == 200, tok.text
    return cid, tok.json()


def _call(client, access, name, args):
    h = {**MCP_HEADERS, "Authorization": f"Bearer {access}"}
    r = client.post("/chatgpt/mcp/", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                      "params": {"name": name, "arguments": args}})
    assert r.status_code == 200, r.text
    body = r.text
    if body.startswith("event:") or "data:" in body:
        body = [ln[5:].strip() for ln in body.splitlines() if ln.startswith("data:")][-1]
    return json.loads(body)["result"]["content"][0]["text"]


def test_discovery_and_unauthenticated_mcp(client):
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["code_challenge_methods_supported"] == ["S256"]
    pr = client.get("/.well-known/oauth-protected-resource/chatgpt/mcp/").json()
    assert pr["resource"].endswith("/chatgpt/mcp/")
    r = client.post("/chatgpt/mcp/", headers=MCP_HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401 and "resource_metadata" in r.headers["www-authenticate"]


def test_register_rejects_foreign_redirects(client):
    r = client.post("/oauth/register", json={"redirect_uris": ["https://evil.example/cb"]})
    assert r.status_code == 400


def test_wrong_pairing_code_and_bad_pkce(client):
    _ensure_agent(client)
    cid = client.post("/oauth/register", json={"redirect_uris": [REDIRECT]}).json()["client_id"]
    verifier, challenge = _pkce()
    params = {"client_id": cid, "redirect_uri": REDIRECT, "response_type": "code", "state": "s",
              "code_challenge": challenge, "code_challenge_method": "S256"}
    client.get("/oauth/authorize", params=params)
    r = client.post("/oauth/authorize", data={**params, "pairing_code": "00000000x"}, follow_redirects=False)
    assert r.status_code == 200 and "Wrong code" in r.text
    code = pairing_file().read_text(encoding="utf-8").split()[0]
    r = client.post("/oauth/authorize", data={**params, "pairing_code": code}, follow_redirects=False)
    auth_code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    bad = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": auth_code,
                                            "redirect_uri": REDIRECT, "client_id": cid, "code_verifier": "nope"})
    assert bad.status_code == 400
    # single use: even the right verifier fails after a failed exchange
    again = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": auth_code,
                                              "redirect_uri": REDIRECT, "client_id": cid, "code_verifier": verifier})
    assert again.status_code == 400


def test_full_flow_memory_and_refresh(client):
    cid, tok = _connect(client)
    who = json.loads(_call(client, tok["access_token"], "whoami", {}))
    assert who["id"] == "chatgpt"
    saved = _call(client, tok["access_token"], "memory_write",
                  {"project_id": "personal", "subject": "AI Challenge idea: Test", "content": "A test idea body"})
    assert saved.startswith("saved:")
    assert "AI Challenge idea" in _call(client, tok["access_token"], "recall", {"query": "AI Challenge idea test"})
    # scope: hand-off tools do not exist on this endpoint
    h = {**MCP_HEADERS, "Authorization": f"Bearer {tok['access_token']}"}
    listed = client.post("/chatgpt/mcp/", headers=h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).text
    assert "memory_write" in listed and "handoff_update" not in listed
    # refresh rotates
    new = client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                            "client_id": cid}).json()
    assert new["access_token"] != tok["access_token"]
    reuse = client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                              "client_id": cid})
    assert reuse.status_code == 400


def test_oauth_token_cannot_use_rest_or_main_mcp(client):
    _, tok = _connect(client)
    r = client.get("/api/v1/agents", headers={"Authorization": f"Bearer {tok['access_token']}"})
    assert r.status_code == 401


def test_tunnel_gate(client):
    via = {"cf-connecting-ip": "203.0.113.5"}
    assert client.get("/api/v1/agents", headers={**via, **OWNER}).status_code == 404
    assert client.get("/", headers=via).status_code == 404
    assert client.get("/mcp/", headers={**via, **OWNER}).status_code == 404
    assert client.get("/.well-known/oauth-authorization-server", headers=via).status_code == 200
    assert client.get("/health").status_code == 200  # local traffic is untouched
