"""Sign in with ChatGPT: use the user's own ChatGPT plan for the in-app chat.

Follows OpenAI's flow for open-source and locally run apps (preview, checked
2026-12-26): https://developers.openai.com/siwc/token-sharing-open-source
The user signs in on OpenAI's page in the browser; no password passes
through here. Tokens stay on this computer, outside the workspace folder, and
are never returned by the API or logged.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

log = logging.getLogger(__name__)

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
NEW_CLIENT = "dynamic_agent_client"
CALLBACK_PATH = "/auth/callback"
LOGIN_SECONDS = 600
# refresh errors after which only a new sign-in helps
_DEAD = {"invalid_grant", "invalid_refresh_token", "token_expired",
         "refresh_token_expired", "refresh_token_invalidated",
         "refresh_token_reused"}


class LoginError(Exception):
    pass


# --- storage: one small file in the user's own profile ---------------------

def _dir() -> Path:
    if os.environ.get("MITY_AUTH_DIR"):
        return Path(os.environ["MITY_AUTH_DIR"])
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return Path(base or Path.home() / "AppData/Local") / "mITyStudio"
    return Path.home() / ".config" / "mitystudio"


def _path() -> Path:
    return _dir() / "chatgpt-login.json"


_lock = threading.RLock()       # guards the file and serialises refreshes


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _host_id(data: dict) -> str:
    if not data.get("host_id"):
        data["host_id"] = f"urn:uuid:{uuid.uuid4()}"
        _save(data)
    return data["host_id"]


# --- sign-in ----------------------------------------------------------------

_attempt: dict = {}             # the sign-in in progress, or its last error


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _validate_id_token(token: str, client_id: str, nonce: str) -> dict:
    import jwt
    keys = httpx.get(DISCOVERY_URL, timeout=20).raise_for_status().json()
    signing = jwt.PyJWKClient(keys["jwks_uri"], timeout=20) \
        .get_signing_key_from_jwt(token)
    claims = jwt.decode(
        token, signing.key, algorithms=["RS256", "ES256", "PS256", "EdDSA"],
        audience=client_id, issuer=ISSUER, leeway=60,
        options={"require": ["exp", "iss", "aud", "sub"]})
    if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise LoginError("the sign-in answer does not belong to this attempt")
    return claims


def _token_request(form: dict) -> dict:
    r = httpx.post(TOKEN_URL, data=form, timeout=30)
    if r.status_code != 200:
        try:
            body = r.json()
        except ValueError:
            body = {}
        err = body.get("error") if isinstance(body, dict) else None
        code = err.get("code") if isinstance(err, dict) else err
        raise LoginError(str(code or f"HTTP {r.status_code}"))
    return r.json()


def _store_tokens(data: dict, client_id: str, tokens: dict,
                  claims: dict | None = None) -> None:
    session = {**data.get("session", {}),
               "client_id": client_id,
               "access_token": tokens["access_token"],
               "expires_at": time.time() + float(tokens.get("expires_in", 3600)),
               # rotating: the old refresh token stops working
               "refresh_token": tokens.get("refresh_token")
               or data.get("session", {}).get("refresh_token", "")}
    if tokens.get("id_token"):
        session["id_token"] = tokens["id_token"]
    if tokens.get("scope"):
        session["scope"] = tokens["scope"]
    if claims:
        session.update(sub=claims["sub"], email=claims.get("email", ""))
        data["registration"] = {"client_id": client_id, "sub": claims["sub"],
                                "email": claims.get("email", "")}
    data["session"] = session
    _save(data)


def _finish(attempt: dict, query: dict[str, str]) -> None:
    """Validate the browser callback and exchange its code for tokens."""
    if query.get("error"):
        raise LoginError("you cancelled the sign-in"
                         if query["error"] == "access_denied"
                         else f"ChatGPT refused the sign-in: {query['error']}")
    issued = query.get("client_id", "")
    if attempt["client_id"] == NEW_CLIENT:
        if not issued or issued == NEW_CLIENT:
            raise LoginError("ChatGPT did not complete the registration")
        client_id = issued
    else:
        client_id = attempt["client_id"]
        if issued and issued != client_id:
            raise LoginError("the sign-in answer is for another registration")
    if not query.get("code"):
        raise LoginError("ChatGPT sent no sign-in code")
    tokens = _token_request({
        "grant_type": "authorization_code", "client_id": client_id,
        "code": query["code"], "code_verifier": attempt["verifier"],
        "redirect_uri": attempt["redirect_uri"], "resource": RESOURCE})
    claims = _validate_id_token(tokens.get("id_token", ""), client_id,
                                attempt["nonce"])
    if PLAN_SCOPE not in str(tokens.get("scope", "")).split():
        raise LoginError("you are signed in, but did not allow mITyStudio to "
                         "use your ChatGPT plan")
    with _lock:
        data = _load()
        known = data.get("registration", {})
        if known.get("client_id") == client_id and known["sub"] != claims["sub"]:
            raise LoginError("this is a different ChatGPT account")
        # never mix the tokens of two registrations
        data.pop("session", None)
        _store_tokens(data, client_id, tokens, claims)


_PAGE = ("<!doctype html><meta charset=utf-8><title>mITyStudio</title>"
         "<body style='font:18px system-ui;display:grid;place-items:center;"
         "height:90vh'><p>{}</p>")


def _handler(attempt: dict):
    class Callback(BaseHTTPRequestHandler):
        timeout = 5      # browsers open spare connections that stay silent

        def do_GET(self) -> None:  # noqa: N802
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            # anything without our secret state is not the answer we wait for
            if url.path != CALLBACK_PATH or not secrets.compare_digest(
                    query.get("state", "").encode(), attempt["state"].encode()):
                self.send_error(404)
                return
            try:
                _finish(attempt, query)
                text = "Signed in. You can close this tab and go back to mITyStudio."
            except Exception as e:  # noqa: BLE001 — shown to the user
                if not isinstance(e, LoginError):
                    log.warning("ChatGPT sign-in failed: %s", type(e).__name__)
                attempt["error"] = str(e) if isinstance(e, LoginError) \
                    else f"sign-in failed ({type(e).__name__})"
                text = "Sign-in did not finish. Go back to mITyStudio to try again."
            body = _PAGE.format(text).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            attempt["pending"] = False

        def log_message(self, *_a) -> None:
            """The callback address holds a one-time code: never log it."""

    return Callback


def _listen(server: HTTPServer, attempt: dict) -> None:
    server.timeout = 1
    end = time.time() + LOGIN_SECONDS
    try:
        while attempt["pending"] and time.time() < end:
            server.handle_request()
    finally:
        server.server_close()
        if attempt["pending"]:
            attempt.update(pending=False, error=attempt.get("error")
                           or "the sign-in took too long")


def start_login(new_account: bool = False) -> dict:
    """Open ChatGPT's sign-in page in the browser and wait in the background."""
    global _attempt
    with _lock:
        data = _load()
        host_id = _host_id(data)
        known = {} if new_account else data.get("registration", {})
        if _attempt.get("pending"):
            _attempt.update(pending=False)         # replaced by the new one
        attempt = {"pending": True, "state": _b64(secrets.token_bytes(24)),
                   "nonce": _b64(secrets.token_bytes(24)),
                   "verifier": _b64(secrets.token_bytes(48)),
                   "client_id": known.get("client_id") or NEW_CLIENT}
        server = HTTPServer(("127.0.0.1", 0), _handler(attempt))
        attempt["redirect_uri"] = \
            f"http://127.0.0.1:{server.server_port}{CALLBACK_PATH}"
        params = {
            "client_id": attempt["client_id"], "ext_agent_host_id": host_id,
            "response_type": "code", "redirect_uri": attempt["redirect_uri"],
            "scope": SCOPES, "resource": RESOURCE, "state": attempt["state"],
            "nonce": attempt["nonce"], "code_challenge_method": "S256",
            "code_challenge": _b64(hashlib.sha256(
                attempt["verifier"].encode()).digest())}
        if attempt["client_id"] == NEW_CLIENT:
            params["agent_name_hint"] = "mITyStudio"
        elif known.get("email"):
            params["login_hint"] = known["email"]
        _attempt = attempt
    threading.Thread(target=_listen, args=(server, attempt), daemon=True).start()
    webbrowser.open(f"{AUTHORIZE_URL}?{urlencode(params)}")
    return status()


def status() -> dict:
    data = _load()
    session = data.get("session", {})
    return {"signed_in": bool(session.get("refresh_token")),
            "email": session.get("email", ""),
            "known_email": data.get("registration", {}).get("email", ""),
            "pending": bool(_attempt.get("pending")),
            "error": _attempt.get("error", "")}


def access_token() -> str:
    """A valid token, refreshed when needed. Raises LoginError."""
    with _lock:
        data = _load()
        session = data.get("session", {})
        if not session.get("refresh_token"):
            raise LoginError("sign in with ChatGPT first")
        if session["expires_at"] - time.time() > 300:
            return session["access_token"]
        try:
            tokens = _token_request({
                "grant_type": "refresh_token", "resource": RESOURCE,
                "client_id": session["client_id"],
                "refresh_token": session["refresh_token"]})
        except LoginError as e:
            if str(e) in _DEAD:
                data.pop("session", None)
                _save(data)
                raise LoginError("your ChatGPT session ended; sign in with "
                                 "ChatGPT again") from e
            raise
        except httpx.HTTPError as e:       # keep the login: only the network
            raise LoginError("ChatGPT could not be reached") from e
        _store_tokens(data, session["client_id"], tokens)
        return tokens["access_token"]


def sign_out() -> dict:
    """Revoke the session and forget its tokens. The registration stays, as
    OpenAI asks. Reports when the revocation could not be confirmed."""
    global _attempt
    with _lock:
        data = _load()
        session = data.pop("session", {})
        confirmed = True
        if session.get("refresh_token"):
            try:
                url = httpx.get(DISCOVERY_URL, timeout=10).raise_for_status() \
                    .json()["revocation_endpoint"]
                httpx.post(url, timeout=10, data={
                    "token": session["refresh_token"],
                    "token_type_hint": "refresh_token",
                    "client_id": session["client_id"]}).raise_for_status()
            except (httpx.HTTPError, KeyError, ValueError):
                confirmed = False
        _save(data)
        _attempt = {}
    return {**status(), "revoked": confirmed}
