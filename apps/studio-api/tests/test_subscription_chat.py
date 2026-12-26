"""In-app chat on the user's own subscription, against a fake OpenAI."""
from __future__ import annotations

import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

GOOD = '{"reply": "ok", "operations": []}'


class FakeOpenAI:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.scope = "openid chatgpt.tokens.use.direct"
        self.answers = [GOOD]
        self.requests: list[tuple[str, dict]] = []
        self.refresh_error = ""
        self.fail_code = ""
        self.sign_with = self.key
        self.refreshes = 0
        fake = self

        class H(BaseHTTPRequestHandler):
            def _send(self, code, body, kind="application/json"):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/jwks":
                    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(
                        fake.key.public_key()))
                    return self._send(200, {"keys": [
                        {**jwk, "kid": "k", "use": "sig", "alg": "RS256"}]})
                if self.path == "/v1/models":
                    return self._send(200, {"models": [
                        {"slug": "gpt-x", "visibility": "list"},
                        {"slug": "hidden", "visibility": "hide"}]})
                self._send(200, {"jwks_uri": f"{fake.url}/jwks",
                                 "revocation_endpoint": f"{fake.url}/revoke"})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if self.path == "/v1/responses":
                    fake.requests.append(("responses", {
                        **json.loads(raw), "_auth": self.headers["Authorization"]}))
                    if fake.fail_code:
                        return self._send(429, {"error": {"code": fake.fail_code}})
                    text = fake.answers.pop(0)
                    events = [
                        {"type": "response.output_text.delta", "delta": text[:5]},
                        {"type": "response.output_text.delta", "delta": text[5:]}]
                    if text != "CUT":
                        events.append({"type": "response.completed", "response": {
                            "usage": {"input_tokens": 7, "output_tokens": 3}}})
                    return self._send(200, "".join(
                        f"data: {json.dumps(e)}\n\n" for e in events).encode(),
                        "text/event-stream")
                form = {k: v[0] for k, v in parse_qs(raw).items()}
                fake.requests.append((self.path, form))
                if self.path == "/revoke":
                    return self._send(200, b"")
                if form["grant_type"] == "refresh_token":
                    if fake.refresh_error:
                        return self._send(400, {"error": fake.refresh_error})
                    fake.refreshes += 1
                    time.sleep(0.05)
                    return self._send(200, {
                        "access_token": f"a{fake.refreshes}", "expires_in": 3600,
                        "refresh_token": f"r{fake.refreshes}"})
                token = jwt.encode({
                    "iss": "https://auth.openai.com", "aud": form["client_id"],
                    "sub": "user1", "email": "jan@example.com",
                    "nonce": fake.nonce, "exp": time.time() + 600},
                    fake.sign_with, algorithm="RS256", headers={"kid": "k"})
                self._send(200, {"access_token": "a0", "refresh_token": "r0",
                                 "expires_in": 3600, "id_token": token,
                                 "scope": fake.scope})

            def log_message(self, *_a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture()
def openai(client, monkeypatch):
    from app.services.llm import chatgpt_login, subscription
    fake = FakeOpenAI()
    monkeypatch.setattr(chatgpt_login, "TOKEN_URL", f"{fake.url}/token")
    monkeypatch.setattr(chatgpt_login, "DISCOVERY_URL", f"{fake.url}/oidc")
    monkeypatch.setattr(chatgpt_login, "RESOURCE", f"{fake.url}/v1")
    monkeypatch.setattr(subscription, "RESPONSES_URL", f"{fake.url}/v1/responses")
    monkeypatch.setattr(chatgpt_login, "_attempt", {})
    fake.opened = []
    monkeypatch.setattr(chatgpt_login.webbrowser, "open", fake.opened.append)
    yield fake
    fake.server.shutdown()


def _login(client, fake, new_account=False, **callback):
    client.post("/api/settings/chatgpt/login", json={"new_account": new_account})
    q = {k: v[0] for k, v in parse_qs(urlsplit(fake.opened[-1]).query).items()}
    fake.nonce = q["nonce"]
    answer = {"code": "c", "state": q["state"], "client_id": "oaiapp_1", **callback}
    r = httpx.get(q["redirect_uri"], params=answer)
    for _ in range(100):
        state = client.get("/api/settings/chatgpt").json()
        if not state["pending"] or r.status_code == 404:
            return q, state
        time.sleep(0.02)
    raise AssertionError("still pending")


def _use(client, provider, model):
    r = client.put("/api/settings/llm", json={"provider": provider, "model": model})
    assert r.status_code == 200, r.text


def _chat(client):
    pid = client.post("/api/projects", json={"title": "t"}).json()["id"]
    return client.post(f"/api/projects/{pid}/chat",
                       json={"message": "make it faster"}).json()


def test_sign_in_and_chat(client, openai, workspace):
    q, state = _login(client, openai)
    assert q["client_id"] == "dynamic_agent_client"
    assert q["redirect_uri"].startswith("http://127.0.0.1:")
    assert state["signed_in"] and state["email"] == "jan@example.com"
    assert "a0" not in json.dumps(state) and "r0" not in json.dumps(state)
    models = client.get("/api/settings/llm/models?provider=chatgpt").json()
    assert models["models"] == ["gpt-x"]
    _use(client, "chatgpt", "gpt-x")
    openai.answers = ["just prose", GOOD]          # one retry for JSON
    out = _chat(client)
    assert out["reply"] == "ok" and out["usage"]["input_tokens"] == 14
    body = [b for kind, b in openai.requests if kind == "responses"][0]
    assert body["_auth"] == "Bearer a0"
    assert body["store"] is False and body["stream"] is True
    assert not {"temperature", "max_output_tokens"} & set(body)


@pytest.mark.parametrize("callback, reason", [
    ({"error": "access_denied"}, "cancelled"), ({"client_id": ""}, "registration")])
def test_unfinished_sign_in(client, openai, callback, reason):
    _q, state = _login(client, openai, **callback)
    assert not state["signed_in"] and reason in state["error"]


def test_forged_answers_are_refused(client, openai):
    _q, state = _login(client, openai, state="wrong")
    assert state["pending"] and not state["signed_in"]
    openai.sign_with = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _q, state = _login(client, openai)
    assert not state["signed_in"] and state["error"]


def test_plan_permission_is_required(client, openai):
    openai.scope = "openid"
    _q, state = _login(client, openai)
    assert not state["signed_in"] and "did not allow" in state["error"]


def _expire():
    from app.services.llm import chatgpt_login
    data = chatgpt_login._load()
    data["session"]["expires_at"] = 0
    chatgpt_login._save(data)


def test_parallel_requests_refresh_once(client, openai):
    from concurrent.futures import ThreadPoolExecutor
    from app.services.llm import chatgpt_login
    _login(client, openai)
    _expire()
    with ThreadPoolExecutor(4) as pool:
        tokens = set(pool.map(lambda _: chatgpt_login.access_token(), range(4)))
    assert tokens == {"a1"} and openai.refreshes == 1
    assert chatgpt_login._load()["session"]["refresh_token"] == "r1"


def test_ended_session_asks_to_sign_in_again(client, openai):
    _login(client, openai)
    _use(client, "chatgpt", "gpt-x")
    _expire()
    openai.refresh_error = "server_error"          # temporary: keep the login
    assert _chat(client)["usage"]["error_kind"]
    assert client.get("/api/settings/chatgpt").json()["signed_in"]
    openai.refresh_error = "invalid_grant"
    assert _chat(client)["usage"]["error_kind"] == "login"
    q, state = _login(client, openai)
    assert state["signed_in"] and q["client_id"] == "oaiapp_1"   # same registration
    assert "agent_name_hint" not in q


def test_plan_limit_and_cut_off_answer(client, openai):
    _login(client, openai)
    _use(client, "chatgpt", "gpt-x")
    openai.answers = ["CUT"]
    assert "before the answer was complete" in _chat(client)["reply"]
    openai.fail_code = "subscription_sharing_usage_limit_exceeded"
    assert _chat(client)["usage"]["error_kind"] == "plan_limit"


def test_sign_out_revokes(client, openai):
    _login(client, openai)
    out = client.post("/api/settings/chatgpt/logout").json()
    assert out["revoked"] and not out["signed_in"]
    assert openai.requests[-1] == ("/revoke", {
        "token": "r0", "token_type_hint": "refresh_token", "client_id": "oaiapp_1"})


# --- Claude Code, private use ------------------------------------------------

def test_claude_code_is_off_by_default(client):
    assert "claude_code" not in client.get("/api/settings/llm").json()["providers"]
    assert client.put("/api/settings/llm", json={
        "provider": "claude_code"}).status_code == 422


def test_claude_code_never_uses_an_api_key(client, workspace, monkeypatch):
    from app.services.llm import subscription
    workspace.local_settings_path.write_text('{"claude_code_personal": true}')
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setattr(subscription.shutil, "which", lambda _n: "claude")
    auth = {"loggedIn": True, "authMethod": "claude.ai"}
    calls = []

    def run(cmd, **kw):
        assert not any(k.startswith("ANTHROPIC") for k in kw["env"])
        calls.append(cmd)
        if cmd[1] == "auth":
            return subprocess.CompletedProcess(cmd, 0, json.dumps(auth), "")
        assert max(map(len, cmd)) < 500            # Windows command line limit
        system = cmd[cmd.index("--system-prompt-file") + 1]
        assert "OPERATIONS" in open(system, encoding="utf-8").read()
        assert cmd[cmd.index("--tools") + 1] == ""
        return subprocess.CompletedProcess(cmd, 0, json.dumps(
            {"is_error": False, "result": GOOD, "usage": {"input_tokens": 5}}), "")

    monkeypatch.setattr(subscription.subprocess, "run", run)
    _use(client, "claude_code", "")
    assert _chat(client)["reply"] == "ok"
    auth["authMethod"] = "api_key"
    before = len(calls)
    assert "API key" in _chat(client)["reply"]
    assert len(calls) == before + 1                # stopped before asking
